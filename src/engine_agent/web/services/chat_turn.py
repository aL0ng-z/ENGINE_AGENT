"""Web adapters wiring concrete services to the chat turn application ports."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from uuid import uuid4

from engine_agent.agents.session import use_session_registry
from engine_agent.agents.session._utils import ensure_message_id as _ensure_message_id
from engine_agent.agents.session.revision import RevisionTracker
from engine_agent.agents.session.workspace import attach_component_workspace
from engine_agent.orchestration.adapters.langgraph.state import GRAPH_RECURSION_LIMIT
from engine_agent.orchestration.adapters.langgraph.native_graph import (
    NativeWorkflowError,
    NativeWorkflowCancelled,
)
from engine_agent.tooling.adapters.agent_execution import new_execution_id
from engine_agent.application.ports.workflow_runner import WorkflowRunOutcome
from engine_agent.application.turns.handle_chat_turn import HandleChatTurn
from engine_agent.platform.public_payload import (
    public_artifact_url_or_none,
    sanitize_public_payload,
    sanitize_public_text,
)

from .runtime import RuntimeConfigService
from .native_state import build_native_accepted_state, project_native_display, merge_native_result


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_turn_id() -> str:
    return f"turn_{uuid4().hex[:16]}"


def cancel_chat_turn(services, workflow, session_id):
    """停止当前图，或结束已经持久化的等待轮次。None 表示执行锁忙。"""
    if workflow is None:
        return False
    cancel_active = getattr(workflow, "cancel_active", None)
    if cancel_active is None:
        return bool(workflow.cancel(session_id))
    if cancel_active(session_id):
        return True
    if not services.state.begin_exclusive():
        return None
    try:
        lock = services.background_tasks.session_lifecycle_lock(session_id)
        with lock:
            repository = services.container.session_repository
            checkpoint = repository.get_checkpoint(session_id)
            if not checkpoint or checkpoint["stage"] != "waiting":
                return False
            state = checkpoint["state"]
            turn_id = state.get("turn_id")
            turn = repository.get_turn(turn_id) if turn_id else None
            if not turn or turn["session_id"] != session_id or turn["status"] != "waiting":
                return False

            call_id = state.get("pending_call_id")
            if services.engineering is not None and call_id:
                services.engineering.call("call_cancel", {
                    "context_id": session_id, "call_id": call_id,
                })
            message = "已取消本轮的后续步骤。"
            stopped = dict(state, waiting_for_user=False, workflow_status="stopped", final_result=message)
            for key in ("pending_interaction", "pending_agent", "user_question", "pending_call_id"):
                stopped.pop(key, None)
            with repository.unit_of_work() as uow:
                uow.save_checkpoint(
                    session_id, stopped, "terminal", expected_revision=checkpoint["revision"]
                )
                uow.update_turn(turn_id, status="stopped")
            services.state.get_or_create_state(session_id)["state"] = stopped
            # 业务终态先落库，清理失败时下一轮会在接受新消息前重试。
            workflow.discard_checkpoint(session_id)
            services.progress.publish(
                session_id,
                {"type": "complete", "stage": "stopped", "message": message, "progress": 100},
                turn_id=turn_id,
            )
            return True
    finally:
        services.state.end_exclusive()


def _log_assistant_response_persisted(
    *,
    turn_id: str,
    assistant_message: object,
    workflow_status: str,
) -> None:
    if isinstance(assistant_message, str):
        text = assistant_message
    else:
        try:
            text = json.dumps(assistant_message, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(type(assistant_message).__name__)
    safe_text = sanitize_public_text(text) or ""
    payload = {
        "event": "assistant_response_persisted",
        "persisted": True,
        "preview": " ".join(safe_text.split())[:160],
        "response_length": len(safe_text),
        "turn_id": turn_id,
        "workflow_status": workflow_status,
    }
    print("[EngineAgentEvent] " + json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _sanitize_visualization_schemes(value: object) -> list[object] | None:
    if not isinstance(value, list):
        return None
    return [sanitize_public_payload(item) for item in value]


def _stamp_new_messages(memory, start_index: int, turn_id: str) -> None:
    """Compatibility-only stamping of the current turn's ``message_id``.

    Same-turn user input is made idempotent by its stable turn identity, so a
    workflow that re-adds the current user message does not duplicate it.
    Assistant and system messages are never content-deduped, so different tasks
    producing identical text both keep their records.
    """

    with memory._lock:
        seen_user_turns: set[str] = set()
        current: list[dict] = []
        for message in memory.conversation_history[start_index:]:
            if isinstance(message, dict):
                message.setdefault("turn_id", turn_id)
                _ensure_message_id(message)
                if message.get("role") == "user":
                    stable_turn = str(message.get("turn_id") or "")
                    if stable_turn in seen_user_turns:
                        continue
                    seen_user_turns.add(stable_turn)
            current.append(message)
        memory.conversation_history[start_index:] = current


def _build_checkpoint_callback(
    repository,
    *,
    session_id: str,
    turn_id: str,
    execution_id: str,
    revision_tracker=None,
):
    """Build a bounded writer that cannot target another request or stale turn.

    ``revision_tracker`` serializes the checkpoint revision for one request and
    rejects stale writes.  ``expected_revision`` is threaded through every
    accepted/tool/waiting/terminal write so a downstream failure can never
    overwrite a newer accepted snapshot.
    """

    def persist(
        stage: str,
        state: Mapping[str, object],
        summary: Mapping[str, str],
    ) -> None:
        if stage not in {"planned", "before_tool", "after_tool"}:
            raise ValueError("unsupported request checkpoint stage")
        if not isinstance(state, Mapping):
            raise TypeError("checkpoint state must be a mapping")
        if (
            state.get("session_id") != session_id
            or state.get("turn_id") != turn_id
            or state.get("execution_id") != execution_id
        ):
            raise RuntimeError("checkpoint state identity does not match the active request")
        turn = repository.get_turn(turn_id)
        if turn is None or turn.get("session_id") != session_id or turn.get("status") != "running":
            raise RuntimeError("checkpoint target is not the active request turn")

        safe_summary = {}
        for key in ("tool", "status", "error"):
            value = summary.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                raise TypeError("checkpoint summary values must be strings")
            safe_summary[key] = value[:256]

        checkpoint_state = dict(state)
        checkpoint_state.pop("_tool_checkpoint", None)
        checkpoint_state["_tool_checkpoint"] = safe_summary
        expected = revision_tracker.expected() if revision_tracker is not None else None
        saved_revision = repository.save_checkpoint(
            session_id,
            checkpoint_state,
            stage,
            expected_revision=expected,
        )
        if revision_tracker is not None:
            _advance_checkpoint_revision(
                revision_tracker,
                expected=expected,
                saved_revision=saved_revision,
            )

    return persist


def _advance_checkpoint_revision(
    revision_tracker: RevisionTracker,
    *,
    expected: int | None,
    saved_revision: int,
) -> None:
    """Advance the request tracker to the revision committed by the repository."""

    tracked_revision = revision_tracker.advance(expected)
    if tracked_revision != saved_revision:
        raise RuntimeError(
            "checkpoint revision 与请求 tracker 不一致: "
            f"数据库 {saved_revision}，tracker {tracked_revision}"
        )


class WebExecutionLease:
    def __init__(self, state) -> None:
        self._state = state

    def acquire(self, session_id: str) -> bool:
        return self._state.begin_exclusive(session_id)

    def release(self) -> None:
        self._state.end_exclusive(clear_active_job=True)


class SqliteTurnRepository:
    def __init__(self, repository) -> None:
        self._repository = repository

    def get_turn(self, turn_id: str):
        return self._repository.get_turn(turn_id)

    def get_checkpoint(self, session_id: str):
        return self._repository.get_checkpoint(session_id)

    def update_turn(self, turn_id: str, **fields):
        return self._repository.update_turn(turn_id, **fields)

    def unit_of_work(self):
        return self._repository.unit_of_work()

    def new_revision_tracker(self, initial: int = 0) -> RevisionTracker:
        return RevisionTracker(initial)

    def build_checkpoint_callback(
        self,
        *,
        session_id: str,
        turn_id: str,
        execution_id: str,
        revision_tracker,
    ):
        return _build_checkpoint_callback(
            self._repository,
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            revision_tracker=revision_tracker,
        )

    def advance_checkpoint_revision(self, revision_tracker, *, expected, saved_revision) -> None:
        _advance_checkpoint_revision(
            revision_tracker,
            expected=expected,
            saved_revision=saved_revision,
        )


class WebRequestExecutionScope:
    def __init__(self, registry, callbacks, container) -> None:
        self._registry = registry
        self._callbacks = callbacks
        self._container = container

    @contextmanager
    def bind(
        self,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str,
        progress_sink,
        metadata,
    ):
        with (
            use_session_registry(self._registry),
            self._callbacks.bind(session_id, turn_id),
            self._container.agent_execution_scope(
                session_id=session_id,
                execution_id=execution_id,
                turn_id=turn_id,
                progress_sink=progress_sink,
                metadata=metadata,
            ),
        ):
            yield


class WebWorkflowRunner:
    def run(
        self,
        workflow,
        initial_state,
        *,
        memory,
        persist_memory,
        recursion_limit: int,
        revision_tracker,
    ) -> WorkflowRunOutcome:
        try:
            final_state = project_native_display(
                workflow.run_turn(
                    initial_state,
                    history=memory.conversation_history,
                    recursion_limit=recursion_limit,
                )
            )
        except NativeWorkflowCancelled as exc:
            final_state = project_native_display(exc.recovery_state)
        except NativeWorkflowError as exc:
            recovery_state = project_native_display(exc.recovery_state)
            return WorkflowRunOutcome(
                state=None,
                recovery_state=recovery_state,
                recovery_memory=memory.snapshot(),
                failed=True,
                node_count=0,
                error=exc.cause,
            )
        persist_memory()
        from engine_agent.tooling.adapters.agent_execution import current_tool_execution

        execution = current_tool_execution()
        if execution is not None and final_state is not None:
            run_ids = list(final_state.get("_turn_run_ids") or [])
            for run_id in execution.request_execution.run_ids:
                if run_id not in run_ids:
                    run_ids.append(run_id)
            final_state["_turn_run_ids"] = run_ids
        return WorkflowRunOutcome(
            state=final_state,
            recovery_state=None,
            recovery_memory=None,
            failed=False,
            node_count=0,
        )


class WebClock:
    def now(self) -> str:
        return _now()


class WebIdGenerator:
    def new_turn_id(self) -> str:
        return _new_turn_id()

    def new_execution_id(self, prefix: str = "agent") -> str:
        return new_execution_id(prefix)


def build_chat_turn_use_case(services) -> HandleChatTurn:
    """Assemble the application use case from the Web service graph."""

    container = services.container
    repository = SqliteTurnRepository(container.session_repository)

    def make_presentation_sink(session_id: str, turn_id: str):
        factory = getattr(services.callbacks, "presentation_sink", None)
        return factory(session_id, turn_id) if factory is not None else None

    def restore_memory(memory, data):
        return type(memory).from_dict(data)

    return HandleChatTurn(
        lease=WebExecutionLease(services.state),
        registry=container.session_registry,
        repository=repository,
        cached_state=services.state,
        progress=services.progress,
        scope=WebRequestExecutionScope(
            container.session_registry,
            services.callbacks,
            container,
        ),
        runner=WebWorkflowRunner(),
        clock=WebClock(),
        ids=WebIdGenerator(),
        graph_recursion_limit=GRAPH_RECURSION_LIMIT,
        settings=services.runtime_config.settings,
        build_state=build_native_accepted_state,
        resolve_component=lambda *_args, **_kwargs: "chief",
        attach_workspace=attach_component_workspace,
        extract_final=RuntimeConfigService.extract_final_message,
        stamp_messages=_stamp_new_messages,
        restore_memory=restore_memory,
        log_response=_log_assistant_response_persisted,
        make_presentation_sink=make_presentation_sink,
        sanitize_payload=sanitize_public_payload,
        public_artifact_url_or_none=public_artifact_url_or_none,
        sanitize_visualization_schemes=_sanitize_visualization_schemes,
        merge_native_result=merge_native_result,
    )


__all__ = ["build_chat_turn_use_case"]
