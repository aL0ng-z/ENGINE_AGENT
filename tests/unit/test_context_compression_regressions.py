from types import SimpleNamespace

import pytest

from engine_agent.agents.session.context_builder import ContextPurpose
from engine_agent.agents.session.context_compression import (
    CompressionOutcome,
    ContextCompressionError,
    ContextCompressionService,
    compress_if_needed,
)
from engine_agent.agents.session.model import ConversationMemory
from engine_agent.agents.shared import chat


class _CapturingSummaryModel:
    def __init__(self, summary: str = "较早对话的滚动摘要") -> None:
        self.summary = summary
        self.calls: list[list[str]] = []

    def invoke(self, messages):
        self.calls.append([str(message.content) for message in messages])
        return SimpleNamespace(content=self.summary)


def _memory_with_turns(*contents: str) -> ConversationMemory:
    memory = ConversationMemory()
    for index, content in enumerate(contents):
        turn_id = f"turn-{index}"
        if index % 2:
            memory.add_assistant_message(content, turn_id=turn_id)
        else:
            memory.add_user_message(content, turn_id=turn_id)
    return memory


def test_rolling_summary_is_visible_in_rebuilt_context() -> None:
    memory = _memory_with_turns("旧目标" * 80, "旧答复" * 80)
    model = _CapturingSummaryModel("目标压比为 2.1，约束保持不变")
    service = ContextCompressionService(
        context_window_tokens=100,
        summarization_model=model,
    )

    result = service.compress_projection(
        memory,
        {"turn_id": "turn-current", "user_input": "继续"},
        ContextPurpose.CHAT,
    )

    assert "较早对话摘要" in result.text
    assert "目标压比为 2.1，约束保持不变" in result.text


def test_oversized_oldest_message_is_fully_seen_before_its_id_is_summarized() -> None:
    oldest = "EARLIEST_START|" + ("A" * 1_200) + "|EARLIEST_END"
    memory = _memory_with_turns(oldest, "较新的消息")
    oldest_id = memory.conversation_history[0]["message_id"]
    model = _CapturingSummaryModel()
    service = ContextCompressionService(
        context_window_tokens=80,
        summarization_model=model,
    )

    service.compress_projection(
        memory,
        {"turn_id": "turn-current", "user_input": "继续"},
        ContextPurpose.CHAT,
    )

    model_input = "\n".join(part for call in model.calls for part in call)
    assert "EARLIEST_START" in model_input
    assert "EARLIEST_END" in model_input
    stored = memory.current_state["rolling_summary"]
    assert oldest_id in stored["summarized_message_ids"]


def test_compress_if_needed_rebuilds_until_request_fits() -> None:
    memory = _memory_with_turns(
        "A" * 700,
        "B" * 700,
        "C" * 700,
        "D" * 700,
    )
    model = _CapturingSummaryModel("短摘要")
    service = ContextCompressionService(
        context_window_tokens=100,
        summarization_model=model,
    )
    builds = 0

    def build_messages(context: str):
        nonlocal builds
        builds += 1
        return [SimpleNamespace(content=f"固定提示\n{context}")]

    _text, outcome = compress_if_needed(
        memory,
        {"turn_id": "turn-current", "user_input": "继续"},
        ContextPurpose.CHAT,
        build_messages,
        service=service,
        model=model,
    )

    assert outcome.triggered is True
    assert outcome.tokens_after <= service.context_window_tokens
    assert outcome.summarized_message_count >= 1
    assert builds >= 3
    assert not hasattr(outcome, "summary")


def test_compression_keeps_newer_unsummarized_message_when_oldest_batch_is_enough() -> None:
    memory = _memory_with_turns("A" * 320, "RECENT_MESSAGE")
    model = _CapturingSummaryModel("短摘要")
    service = ContextCompressionService(
        context_window_tokens=100,
        summarization_model=model,
    )

    text, outcome = compress_if_needed(
        memory,
        {"turn_id": "turn-current", "user_input": "继续"},
        ContextPurpose.CHAT,
        lambda context: [SimpleNamespace(content=("P" * 160) + context)],
        service=service,
        model=model,
    )

    assert outcome.tokens_after <= service.context_window_tokens
    assert "RECENT_MESSAGE" in text
    assert outcome.summarized_message_count == 1


def test_persisted_summary_is_reused_without_resummarizing_after_restart() -> None:
    memory = _memory_with_turns("A" * 900, "B" * 900)
    model = _CapturingSummaryModel("稳定的短摘要")
    service = ContextCompressionService(
        context_window_tokens=100,
        summarization_model=model,
    )
    state = {"turn_id": "turn-current", "user_input": "继续"}

    def build_messages(context: str):
        return [SimpleNamespace(content=context)]

    _text, first = compress_if_needed(
        memory,
        state,
        ContextPurpose.CHAT,
        build_messages,
        service=service,
        model=model,
    )
    calls_after_first = len(model.calls)
    _text, second = compress_if_needed(
        memory,
        state,
        ContextPurpose.CHAT,
        build_messages,
        service=service,
        model=model,
    )

    restarted = ConversationMemory.from_dict(memory.to_dict())
    _text, after_restart = compress_if_needed(
        restarted,
        state,
        ContextPurpose.CHAT,
        build_messages,
        service=service,
        model=model,
    )

    assert first.triggered is True
    assert second.triggered is False
    assert second.summarized_message_count == 2
    assert after_restart.triggered is False
    assert after_restart.summarized_message_count == 2
    assert len(model.calls) == calls_after_first


def test_incompressible_structured_request_raises_controlled_error() -> None:
    memory = ConversationMemory()
    model = _CapturingSummaryModel()
    service = ContextCompressionService(
        context_window_tokens=20,
        summarization_model=model,
    )

    with pytest.raises(ContextCompressionError, match="没有可继续压缩"):
        compress_if_needed(
            memory,
            {"turn_id": "turn-current", "user_input": "继续"},
            ContextPurpose.CHAT,
            lambda _context: [SimpleNamespace(content="X" * 400)],
            service=service,
            model=model,
        )


def test_chat_passes_created_model_to_compression(monkeypatch) -> None:
    llm = object()
    observed = {}
    service = SimpleNamespace(is_context_length_error=lambda _exc: False)
    outcome = CompressionOutcome(False, 1, 1, 0)

    monkeypatch.setattr(chat, "default_context_compression_service", lambda: service)

    def fake_compress(_memory, _state, _purpose, _build, **kwargs):
        observed["model"] = kwargs["model"]
        return "context", outcome

    monkeypatch.setattr(chat, "compress_if_needed", fake_compress)
    monkeypatch.setattr(
        chat,
        "track_llm_stream",
        lambda *_args, **_kwargs: iter([SimpleNamespace(content="回答")]),
    )

    response = chat._stream_contextual_chat_response(
        llm,
        object(),
        {},
        "context",
        lambda context: f"prompt:{context}",
    )

    assert observed["model"] is llm
    assert response == "回答"


def test_chat_retries_context_error_once_before_first_chunk(monkeypatch) -> None:
    class _ContextError(RuntimeError):
        pass

    service = SimpleNamespace(is_context_length_error=lambda exc: isinstance(exc, _ContextError))
    outcome = CompressionOutcome(False, 1, 1, 0)
    stream_prompts: list[str] = []
    retry_calls = 0

    monkeypatch.setattr(chat, "default_context_compression_service", lambda: service)
    monkeypatch.setattr(
        chat,
        "compress_if_needed",
        lambda *_args, **_kwargs: ("original", outcome),
    )

    def fake_compress_after(*_args, **_kwargs):
        nonlocal retry_calls
        retry_calls += 1
        return "compressed"

    def fake_stream(_llm, messages, *_args):
        stream_prompts.append(messages[0].content)
        if len(stream_prompts) == 1:
            raise _ContextError("maximum context length")
        yield SimpleNamespace(content="成功")

    monkeypatch.setattr(chat, "compress_after_context_length", fake_compress_after)
    monkeypatch.setattr(chat, "track_llm_stream", fake_stream)

    response = chat._stream_contextual_chat_response(
        object(),
        object(),
        {},
        "original",
        lambda context: f"prompt:{context}",
    )

    assert response == "成功"
    assert retry_calls == 1
    assert stream_prompts == ["prompt:original", "prompt:compressed"]


def test_chat_does_not_retry_after_a_stream_chunk(monkeypatch) -> None:
    class _ContextError(RuntimeError):
        pass

    service = SimpleNamespace(is_context_length_error=lambda _exc: True)
    outcome = CompressionOutcome(False, 1, 1, 0)
    retry_calls = 0

    monkeypatch.setattr(chat, "default_context_compression_service", lambda: service)
    monkeypatch.setattr(
        chat,
        "compress_if_needed",
        lambda *_args, **_kwargs: ("original", outcome),
    )

    def fake_compress_after(*_args, **_kwargs):
        nonlocal retry_calls
        retry_calls += 1
        return "compressed"

    def failing_stream(*_args, **_kwargs):
        yield SimpleNamespace(content="partial")
        raise _ContextError("maximum context length")

    monkeypatch.setattr(chat, "compress_after_context_length", fake_compress_after)
    monkeypatch.setattr(chat, "track_llm_stream", failing_stream)

    with pytest.raises(ContextCompressionError, match="流式输出开始后"):
        chat._stream_contextual_chat_response(
            object(),
            object(),
            {},
            "original",
            lambda context: f"prompt:{context}",
        )

    assert retry_calls == 0
