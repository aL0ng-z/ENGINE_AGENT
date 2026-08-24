"""Two-phase context compression for requests that exceed the model window.

The service only transforms the LLM projection, never the full
``ConversationMemory``, frontend history, or audit records.  It consumes
LangMem's official ``langmem.short_term.summarize_messages`` functional API and
persists the rolling summary as ordinary JSON in the memory document, so the
strict checkpoint codec never receives a LangMem dataclass.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any, Mapping

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.messages.utils import count_tokens_approximately
from langmem.short_term.summarization import RunningSummary, summarize_messages

from .context_builder import ContextBuildResult, ContextBuilder, ContextInputs, ContextPurpose
from .context_projection import _planner_active_design, _project_task_results_compact
from .context_projection import build_memory_context
from .model import ConversationMemory

DEFAULT_CONTEXT_WINDOW_TOKENS = 200_000

_CONTEXT_LENGTH_HINTS = (
    "context_length",
    "context length",
    "maximum context length",
    "max context",
    "context window",
    "token limit",
    "input is too long",
    "prompt is too long",
)


class ContextCompressionError(RuntimeError):
    """Raised when compression or the retried LLM request still fails."""


@dataclass(frozen=True, slots=True)
class CompressionOutcome:
    """Auditable result of one compression pass."""

    triggered: bool
    tokens_before: int
    tokens_after: int
    summarized_message_count: int
    retried_after_context_length: bool = False


class ContextCompressionService:
    """Estimate request size, compress older messages, and retry once."""

    def __init__(
        self,
        *,
        context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS,
        summarization_model: Any | None = None,
    ) -> None:
        if context_window_tokens < 1:
            raise ValueError("context_window_tokens 必须是正整数")
        self.context_window_tokens = int(context_window_tokens)
        self.summarization_model = summarization_model

    def estimate_tokens(self, text: str) -> int:
        """Approximate the token count of one assembled LLM request projection.

        CJK-heavy engineering prompts average roughly four characters per token,
        which is a conservative and stable approximation for overflow detection.
        """

        length = len(text or "")
        return max(0, int(length / 4))

    def request_exceeds_window(self, text: str) -> bool:
        return self.estimate_tokens(text) > self.context_window_tokens

    def _persist_summary(self, memory: ConversationMemory, running: RunningSummary) -> None:
        """Persist a rolling summary as ordinary JSON in the memory document."""

        stored = {
            "summary": str(running.summary),
            "summarized_message_ids": sorted(str(item) for item in running.summarized_message_ids),
            "last_summarized_message_id": running.last_summarized_message_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        with memory._lock:
            current = memory.current_state.setdefault("rolling_summary", {})
            if isinstance(current, dict):
                current.update(stored)
            else:
                memory.current_state["rolling_summary"] = stored

    def _load_summary(self, memory: ConversationMemory) -> RunningSummary | None:
        with memory._lock:
            stored = memory.current_state.get("rolling_summary")
        if not isinstance(stored, Mapping):
            return None
        message_ids = stored.get("summarized_message_ids") or []
        return RunningSummary(
            summary=str(stored.get("summary") or ""),
            summarized_message_ids=set(str(item) for item in message_ids),
            last_summarized_message_id=stored.get("last_summarized_message_id"),
        )

    def _conversation_messages(
        self,
        memory: ConversationMemory,
        *,
        current_turn_id: str | None,
    ) -> list[AnyMessage]:
        """Convert memory conversation history into LangChain messages.

        Current-turn messages and presentation-only ``agent_update`` events are
        excluded; they are rebuilt by the caller from the uncompressed memory.
        """

        with memory._lock:
            history = deepcopy(memory.conversation_history)
        messages: list[AnyMessage] = []
        for item in history:
            if not isinstance(item, Mapping):
                continue
            role = item.get("role")
            if role not in {"user", "assistant"}:
                continue
            if current_turn_id is not None and item.get("turn_id") == current_turn_id:
                continue
            content = item.get("content")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            message_id = item.get("message_id")
            if role == "user":
                messages.append(HumanMessage(content=content, id=message_id))
            else:
                messages.append(AIMessage(content=content, id=message_id))
        return messages

    def _max_summary_tokens(self) -> int:
        """Return LangMem's accounting budget without making it a fixed batch size."""

        return min(2_048, self.context_window_tokens // 10)

    def _available_summary_input_tokens(self, running: RunningSummary | None) -> int:
        """Return the input capacity LangMem leaves after an existing summary."""

        if running is None:
            return self.context_window_tokens
        summary_tokens = count_tokens_approximately([SystemMessage(content=running.summary)])
        return self.context_window_tokens - summary_tokens

    def _invoke_summary_batch(
        self,
        messages: list[AnyMessage],
        *,
        running: RunningSummary | None,
        model: Any,
    ) -> RunningSummary:
        """Summarize one fully visible batch and reject any implicit LangMem trim."""

        batch_tokens = count_tokens_approximately(messages)
        available_tokens = self._available_summary_input_tokens(running)
        if not messages or batch_tokens > available_tokens:
            raise ContextCompressionError("摘要批次无法完整放入摘要模型窗口")
        try:
            result = summarize_messages(
                messages,
                running_summary=running,
                model=model,
                max_tokens=self.context_window_tokens,
                # Only reach the threshold at the batch end, so LangMem sees and
                # summarizes the complete explicitly bounded batch.
                max_tokens_before_summary=batch_tokens,
                max_summary_tokens=self._max_summary_tokens(),
                token_counter=count_tokens_approximately,
            )
        except Exception as exc:
            raise ContextCompressionError(f"上下文压缩失败: {type(exc).__name__}") from exc

        updated = result.running_summary
        expected_ids = {str(message.id) for message in messages if message.id is not None}
        if updated is None or not expected_ids.issubset(updated.summarized_message_ids):
            raise ContextCompressionError("摘要批次未完整覆盖预期消息")
        return updated

    @staticmethod
    def _chunk_message(
        message: AnyMessage,
        content: str,
        *,
        chunk_id: str,
    ) -> AnyMessage:
        if isinstance(message, HumanMessage):
            return HumanMessage(content=content, id=chunk_id)
        return AIMessage(content=content, id=chunk_id)

    def _largest_fitting_prefix(
        self,
        message: AnyMessage,
        content: str,
        *,
        chunk_id: str,
        available_tokens: int,
    ) -> int:
        """Find a non-partial LangMem input chunk using its own token counter."""

        low, high = 1, len(content)
        best = 0
        while low <= high:
            middle = (low + high) // 2
            chunk = self._chunk_message(message, content[:middle], chunk_id=chunk_id)
            if count_tokens_approximately([chunk]) <= available_tokens:
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        return best

    def _summarize_oversized_message(
        self,
        message: AnyMessage,
        *,
        running: RunningSummary | None,
        model: Any,
    ) -> RunningSummary:
        """Feed every part of one oversized message before marking its real ID."""

        if message.id is None:
            raise ContextCompressionError("可压缩历史消息缺少 message_id")
        content = message.content if isinstance(message.content, str) else str(message.content)
        if not content:
            raise ContextCompressionError("单条历史消息无法完整放入摘要模型窗口")

        original_id = str(message.id)
        base_ids = set(running.summarized_message_ids) if running else set()
        scratch = running
        offset = 0
        while offset < len(content):
            available_tokens = self._available_summary_input_tokens(scratch)
            chunk_id = f"{original_id}:compression:{offset}"
            chunk_length = self._largest_fitting_prefix(
                message,
                content[offset:],
                chunk_id=chunk_id,
                available_tokens=available_tokens,
            )
            if chunk_length < 1:
                raise ContextCompressionError("滚动摘要已无空间容纳下一批历史消息")
            chunk = self._chunk_message(
                message,
                content[offset : offset + chunk_length],
                chunk_id=chunk_id,
            )
            scratch = self._invoke_summary_batch([chunk], running=scratch, model=model)
            offset += chunk_length

        # Synthetic chunk IDs are internal only. Persist the original ID after
        # every part of the message has reached the summarization model.
        return RunningSummary(
            summary=scratch.summary,
            summarized_message_ids=base_ids | {original_id},
            last_summarized_message_id=original_id,
        )

    def _summarize_oldest_batch(
        self,
        messages: list[AnyMessage],
        *,
        running: RunningSummary | None,
        model: Any,
        minimum_batch_tokens: int,
    ) -> RunningSummary:
        """Summarize the oldest complete messages that fit in one safe batch."""

        summarized_ids = running.summarized_message_ids if running else set()
        candidates = [
            message
            for message in messages
            if message.id is not None and str(message.id) not in summarized_ids
        ]
        if not candidates:
            raise ContextCompressionError("没有可继续压缩的历史消息")

        available_tokens = self._available_summary_input_tokens(running)
        batch: list[AnyMessage] = []
        batch_tokens = 0
        for message in candidates:
            if batch and batch_tokens >= minimum_batch_tokens:
                break
            message_tokens = count_tokens_approximately([message])
            if message_tokens > available_tokens and not batch:
                return self._summarize_oversized_message(
                    message,
                    running=running,
                    model=model,
                )
            if batch_tokens + message_tokens > available_tokens:
                break
            batch.append(message)
            batch_tokens += message_tokens

        if not batch:
            raise ContextCompressionError("没有可继续压缩的历史消息")
        return self._invoke_summary_batch(batch, running=running, model=model)

    def compress_projection(
        self,
        memory: ConversationMemory,
        state: Mapping[str, Any],
        purpose: ContextPurpose | str,
        *,
        model: Any | None = None,
        minimum_batch_tokens: int = 1,
    ) -> ContextBuildResult:
        """Compress older conversation messages and rebuild the projection.

        The caller has already detected that the full request exceeds the window.
        This method returns a fresh projection whose conversation section is a
        rolling summary plus the newest unsummarized messages.
        """

        resolved = purpose if isinstance(purpose, ContextPurpose) else ContextPurpose(purpose)
        summary_model = model if model is not None else self.summarization_model
        if summary_model is None:
            raise ContextCompressionError("压缩需要可用的 summarization model")
        current_turn_id = (state or {}).get("turn_id")
        messages = self._conversation_messages(memory, current_turn_id=current_turn_id)
        if not messages:
            raise ContextCompressionError("没有可继续压缩的历史消息")

        running = self._load_summary(memory)
        updated = self._summarize_oldest_batch(
            messages,
            running=running,
            model=summary_model,
            minimum_batch_tokens=max(1, int(minimum_batch_tokens)),
        )
        self._persist_summary(memory, updated)
        return _rebuild_with_summary(memory, state, resolved, updated)

    @staticmethod
    def is_context_length_error(exc: Exception) -> bool:
        """Detect a model-service context-length rejection for a single retry."""

        message = " ".join(
            part for part in (str(getattr(exc, "message", "") or ""), str(exc)) if part
        ).lower()
        return any(hint in message for hint in _CONTEXT_LENGTH_HINTS)


def _summary_message_count(memory: ConversationMemory) -> int:
    with memory._lock:
        stored = memory.current_state.get("rolling_summary")
    if not isinstance(stored, Mapping):
        return 0
    ids = stored.get("summarized_message_ids") or []
    return len(ids)


def default_context_compression_service() -> ContextCompressionService:
    """Build a service from the current execution settings window."""

    try:
        from ..tool_execution import current_execution_settings

        settings = current_execution_settings()
    except Exception:
        settings = None
    window = DEFAULT_CONTEXT_WINDOW_TOKENS
    if settings is not None:
        try:
            window = int(
                settings.environment_value("ENGINE_AGENT_CONTEXT_WINDOW_TOKENS", "") or window
            )
        except (TypeError, ValueError):
            window = DEFAULT_CONTEXT_WINDOW_TOKENS
    return ContextCompressionService(context_window_tokens=window)


def compress_if_needed(
    memory: ConversationMemory,
    state: Mapping[str, Any],
    purpose: ContextPurpose | str,
    build_messages: Any,
    *,
    service: ContextCompressionService | None = None,
    model: Any | None = None,
) -> tuple[str, CompressionOutcome]:
    """Build the projection and compress older messages only when over the window.

    ``build_messages(context_text)`` reassembles the complete LLM request from one
    context projection text.  The local estimate is performed on the assembled
    request, not on the context text alone.  When the request fits, the context is
    returned unchanged with ``triggered=False``.
    """

    resolved = purpose if isinstance(purpose, ContextPurpose) else ContextPurpose(purpose)
    svc = service or default_context_compression_service()
    running = svc._load_summary(memory)
    result = (
        _rebuild_with_summary(memory, state, resolved, running)
        if running is not None
        else build_memory_context(memory, state, resolved)
    )
    before = svc.estimate_tokens(_assemble_for_estimate(build_messages, result.text))
    if before <= svc.context_window_tokens:
        return result.text, CompressionOutcome(
            triggered=False,
            tokens_before=before,
            tokens_after=before,
            summarized_message_count=_summary_message_count(memory),
        )

    compressed = result
    after = before
    count = _summary_message_count(memory)
    while after > svc.context_window_tokens:
        previous_count = count
        compressed = svc.compress_projection(
            memory,
            state,
            resolved,
            model=model,
            minimum_batch_tokens=max(1, after - svc.context_window_tokens),
        )
        count = _summary_message_count(memory)
        if count <= previous_count:
            raise ContextCompressionError("上下文压缩未取得可验证进展")
        after = svc.estimate_tokens(_assemble_for_estimate(build_messages, compressed.text))
    return compressed.text, CompressionOutcome(
        triggered=True,
        tokens_before=before,
        tokens_after=after,
        summarized_message_count=count,
    )


def compress_after_context_length(
    memory: ConversationMemory,
    state: Mapping[str, Any],
    purpose: ContextPurpose | str,
    *,
    service: ContextCompressionService | None = None,
    model: Any | None = None,
) -> str:
    """Compress once after a model-service context-length error and rebuild the context.

    The caller retries its original LLM call with the returned context text exactly
    once.  A second failure is the caller's responsibility to surface as a
    controlled error; this helper never mutates the full conversation memory.
    """

    resolved = purpose if isinstance(purpose, ContextPurpose) else ContextPurpose(purpose)
    svc = service or default_context_compression_service()
    compressed = svc.compress_projection(memory, state, resolved, model=model)
    return compressed.text


def run_contextual_llm_call(
    llm: Any,
    memory: ConversationMemory,
    state: Mapping[str, Any],
    purpose: ContextPurpose | str,
    *,
    build_messages: Any,
    invoke: Any,
    service: ContextCompressionService | None = None,
) -> tuple[Any, CompressionOutcome]:
    """Build, compress-on-overflow, invoke, and retry-once a contextual LLM request.

    ``build_messages(context_text)`` returns the message list for one LLM request
    from a context projection text.  ``invoke(messages)`` performs the actual call
    (typically ``track_llm_call``).  When the local estimate exceeds the unified
    window, older messages are compressed before the first call.  When the local
    estimate does not trigger compression but the model returns an explicit
    context-length error, one compression is performed and the original call is
    retried exactly once.  A second failure raises ``ContextCompressionError``
    without rewriting the full conversation memory.
    """

    resolved = purpose if isinstance(purpose, ContextPurpose) else ContextPurpose(purpose)
    svc = service or default_context_compression_service()

    if state is None:
        # No workflow state: there is no projection to compress; call directly.
        return invoke(build_messages("")), CompressionOutcome(
            triggered=False,
            tokens_before=0,
            tokens_after=0,
            summarized_message_count=0,
        )

    context_text, outcome = compress_if_needed(
        memory,
        state,
        resolved,
        build_messages,
        service=svc,
        model=llm,
    )
    try:
        response = invoke(build_messages(context_text))
        return response, outcome
    except Exception as exc:
        if not svc.is_context_length_error(exc):
            raise
        compressed = compress_after_context_length(
            memory,
            state,
            resolved,
            service=svc,
            model=llm,
        )
        after = svc.estimate_tokens(_assemble_for_estimate(build_messages, compressed))
        count = _summary_message_count(memory)
        try:
            response = invoke(build_messages(compressed))
            return response, CompressionOutcome(
                triggered=True,
                tokens_before=outcome.tokens_before,
                tokens_after=after,
                summarized_message_count=count,
                retried_after_context_length=True,
            )
        except Exception as retry_exc:
            raise ContextCompressionError(
                f"上下文压缩后重试仍失败: {type(retry_exc).__name__}"
            ) from retry_exc


def _assemble_for_estimate(build_messages: Any, context_text: str) -> str:
    """Render the assembled messages to a single text for token estimation."""

    parts: list[str] = []
    for message in build_messages(context_text):
        content = getattr(message, "content", None)
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.append(" ".join(str(item) for item in content))
        else:
            parts.append(str(content))
    return "\n\n".join(parts)


def _rebuild_with_summary(
    memory: ConversationMemory,
    state: Mapping[str, Any],
    purpose: ContextPurpose,
    running: RunningSummary | None,
) -> ContextBuildResult:
    """Rebuild a projection where the oldest conversation is a summary message."""

    snapshot = memory.snapshot()
    history = list(snapshot.get("conversation_history", ()))
    if running is not None:
        summary_message = {
            "role": "system",
            "event_type": "rolling_summary",
            "content": running.summary,
            "message_id": "rolling_summary",
        }
        remaining = [
            item
            for item in history
            if not isinstance(item, Mapping)
            or item.get("message_id") not in running.summarized_message_ids
        ]
        history = [summary_message, *remaining]
    return build_memory_context_from_history(memory, state, purpose, history)


def build_memory_context_from_history(
    memory: ConversationMemory,
    state: Mapping[str, Any],
    purpose: ContextPurpose | str,
    history: list[Mapping[str, Any]],
) -> ContextBuildResult:
    """Rebuild a projection using an explicit conversation history override."""

    snapshot = memory.snapshot()
    workflow_state = dict(state or {})
    current_state = snapshot.get("current_state", {})
    resolved_purpose = purpose if isinstance(purpose, ContextPurpose) else ContextPurpose(purpose)
    turn_id = workflow_state.get("turn_id")
    old_tasks = [
        task
        for task in snapshot.get("task_executions", ())
        if isinstance(task, Mapping) and task.get("turn_id") != turn_id
    ]
    if resolved_purpose is ContextPurpose.PLANNER:
        active_design = _planner_active_design(workflow_state, current_state)
    else:
        active_design = {
            "active_task_id": current_state.get("active_task_id"),
            "design_params": current_state.get("design_params"),
            "evaluation_results": current_state.get("evaluation_results"),
        }
    return ContextBuilder().build(
        resolved_purpose,
        ContextInputs(
            explicit_references=workflow_state.get("explicit_references", ()),
            active_design=active_design,
            current_run={
                key: workflow_state.get(key)
                for key in (
                    "run_id",
                    "simulation_status",
                    "simulation_target_task",
                    "current_agent",
                    "current_task_index",
                )
                if workflow_state.get(key) is not None
            }
            | (
                {"task_results": _project_task_results_compact(workflow_state["task_results"])}
                if workflow_state.get("task_results") is not None
                else {}
            ),
            conversation_history=history,
            old_tasks=old_tasks,
            current_turn_id=turn_id,
            current_input=workflow_state.get("user_input"),
        ),
    )


__all__ = [
    "DEFAULT_CONTEXT_WINDOW_TOKENS",
    "CompressionOutcome",
    "ContextCompressionError",
    "ContextCompressionService",
    "build_memory_context",
    "build_memory_context_from_history",
    "compress_after_context_length",
    "compress_if_needed",
    "default_context_compression_service",
    "run_contextual_llm_call",
]
