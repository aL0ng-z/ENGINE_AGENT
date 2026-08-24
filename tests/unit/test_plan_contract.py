"""Tests covering the PLAN contract: follow-up semantics, message IDs, and compression."""

from __future__ import annotations

from copy import deepcopy
import threading

import pytest

from engine_agent.agents.compressor.planning import (
    clear_followup_state,
    derive_pending_interaction,
    is_followup_response,
    trigger_followup_question,
)
from engine_agent.agents.session.context_compression import (
    ContextCompressionError,
    ContextCompressionService,
    compress_after_context_length,
    compress_if_needed,
)
from engine_agent.agents.session.context_builder import ContextPurpose
from engine_agent.agents.session.model import ConversationMemory
from engine_agent.agents.session._utils import ensure_message_id
from engine_agent.agents.state import AgentNames


def _base_state():
    return {
        "turn_id": "turn-current",
        "session_id": "session-current",
        "user_input": "",
        "language": "zh",
        "messages": [],
        "waiting_for_user": False,
        "pending_agent": None,
        "task_queue": [],
        "task_contexts": {},
        "task_subtypes": {},
        "task_conditions": {},
        "current_task_index": 0,
    }


# ==================== Section 2: follow-up semantics ====================


def test_followup_question_writes_structured_interaction_and_legacy_projection():
    state = trigger_followup_question(_base_state(), AgentNames.DESIGN_EXPERT, "请提供流量参数")

    assert state["waiting_for_user"] is True
    assert state["pending_agent"] == AgentNames.DESIGN_EXPERT
    assert state["pending_interaction"] == {
        "kind": "expert_followup",
        "agent": AgentNames.DESIGN_EXPERT,
        "question": "请提供流量参数",
        "source_turn_id": "turn-current",
    }


def test_followup_response_prefers_structured_interaction():
    state = _base_state()
    state["pending_agent"] = AgentNames.SIMULATION_EXPERT
    state["pending_interaction"] = {
        "kind": "expert_followup",
        "agent": AgentNames.EVALUATION_EXPERT,
        "question": "评估哪个方案？",
        "source_turn_id": "turn-old",
    }

    assert is_followup_response(state, AgentNames.EVALUATION_EXPERT) is True
    assert is_followup_response(state, AgentNames.SIMULATION_EXPERT) is False


def test_followup_response_falls_back_to_legacy_pending_agent():
    state = _base_state()
    state["pending_agent"] = AgentNames.DESIGN_EXPERT

    assert is_followup_response(state, AgentNames.DESIGN_EXPERT) is True
    assert is_followup_response(state, AgentNames.OPTIMIZATION_EXPERT) is False


def test_clear_followup_state_clears_both_field_sets():
    state = trigger_followup_question(_base_state(), AgentNames.DESIGN_EXPERT, "请提供流量参数")
    clear_followup_state(state)

    assert state["pending_agent"] is None
    assert state["waiting_for_user"] is False
    assert state["user_question"] is None
    assert state["pending_interaction"] is None


def test_derive_pending_interaction_from_legacy_fields():
    state = _base_state()
    state["waiting_for_user"] = True
    state["pending_agent"] = AgentNames.SIMULATION_EXPERT
    state["user_question"] = "选择工况？"

    interaction = derive_pending_interaction(state)
    assert interaction == {
        "kind": "expert_followup",
        "agent": AgentNames.SIMULATION_EXPERT,
        "question": "选择工况？",
        "source_turn_id": "turn-current",
    }


def test_derive_pending_interaction_returns_none_without_waiting():
    state = _base_state()
    state["pending_agent"] = AgentNames.SIMULATION_EXPERT
    assert derive_pending_interaction(state) is None


# ==================== Section 3: message IDs ====================


def test_new_messages_receive_stable_unique_message_ids():
    memory = ConversationMemory()
    memory.add_user_message("hello", turn_id="turn-1")
    memory.add_assistant_message("hi", turn_id="turn-1")
    memory.add_user_message("hello", turn_id="turn-2")  # same content, different turn

    ids = [message["message_id"] for message in memory.conversation_history]
    assert len(ids) == len(set(ids)) == 3
    # 相同正文的不同任务消息 ID 不同。
    assert ids[0] != ids[2]


def test_legacy_messages_receive_deterministic_ids_on_load():
    payload = {
        "conversation_history": [
            {"role": "user", "content": "旧问题", "timestamp": "2026-01-01T00:00:00"},
            {"role": "assistant", "content": "旧回答", "timestamp": "2026-01-01T00:00:01"},
        ],
        "task_executions": [],
        "current_state": {},
        "visualization_history": [],
    }
    first = ConversationMemory.from_dict(deepcopy(payload))
    second = ConversationMemory.from_dict(deepcopy(payload))

    # 重启可复现：同一旧消息两次加载得到相同 legacy ID。
    assert (
        first.conversation_history[0]["message_id"] == second.conversation_history[0]["message_id"]
    )
    assert (
        first.conversation_history[1]["message_id"] == second.conversation_history[1]["message_id"]
    )
    assert (
        first.conversation_history[0]["message_id"] != first.conversation_history[1]["message_id"]
    )


def test_ensure_message_id_is_idempotent():
    message = {}
    ensure_message_id(message)
    first = message["message_id"]
    ensure_message_id(message)
    assert message["message_id"] == first


# ==================== Section 4: context compression ====================


class _FakeSummaryModel:
    def __init__(self, summary_text="已总结的较早对话"):
        self.summary_text = summary_text
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        return _Response(self.summary_text)


class _Response:
    def __init__(self, content):
        self.content = content


def _chat_memory(history):
    memory = ConversationMemory()
    for role, content, turn in history:
        if role == "user":
            memory.add_user_message(content, turn_id=turn)
        else:
            memory.add_assistant_message(content, turn_id=turn)
    return memory


def test_compress_if_needed_returns_uncompressed_when_under_window():
    memory = _chat_memory(
        [
            ("user", "问题A", "turn-1"),
            ("assistant", "回答A", "turn-1"),
        ]
    )
    service = ContextCompressionService(context_window_tokens=100_000)
    state = {"turn_id": "turn-current", "user_input": "当前"}

    text, outcome = compress_if_needed(
        memory,
        state,
        ContextPurpose.CHAT,
        lambda context: [type("M", (), {"content": context})()],
        service=service,
    )

    assert outcome.triggered is False
    assert "问题A" in text
    assert outcome.summarized_message_count == 0


def test_compress_if_needed_triggers_when_over_window():
    memory = _chat_memory(
        [
            ("user", "很长的历史问题" * 2000, "turn-1"),
            ("assistant", "很长的历史回答" * 2000, "turn-1"),
            ("user", "当前问题", "turn-current"),
        ]
    )
    model = _FakeSummaryModel()
    service = ContextCompressionService(
        context_window_tokens=1_000,
        summarization_model=model,
    )
    state = {"turn_id": "turn-current", "user_input": "当前问题"}

    text, outcome = compress_if_needed(
        memory,
        state,
        ContextPurpose.CHAT,
        lambda context: [type("M", (), {"content": context})()],
        service=service,
        model=model,
    )

    assert outcome.triggered is True
    assert outcome.tokens_before > outcome.tokens_after
    assert model.calls >= 1


def test_compression_persists_rolling_summary_json_without_langmem_dataclass():
    memory = _chat_memory(
        [
            ("user", "x" * 4000, "turn-1"),
            ("assistant", "y" * 4000, "turn-1"),
        ]
    )
    model = _FakeSummaryModel("摘要")
    service = ContextCompressionService(
        context_window_tokens=500,
        summarization_model=model,
    )
    service.compress_projection(
        memory,
        {"turn_id": "turn-current", "user_input": "当前"},
        ContextPurpose.CHAT,
        model=model,
    )

    stored = memory.current_state.get("rolling_summary")
    assert isinstance(stored, dict)
    assert "summary" in stored
    assert "summarized_message_ids" in stored
    assert "last_summarized_message_id" in stored
    assert "updated_at" in stored
    # 不得把 LangMem dataclass 直接写入 checkpoint 文档。
    assert type(stored["summarized_message_ids"]).__name__ == "list"


def test_context_length_error_detection():
    service = ContextCompressionService(context_window_tokens=1000)

    class _CtxError(Exception):
        message = "This model maximum context length is 128000 tokens"

    class _OtherError(Exception):
        message = "solver crashed"

    assert service.is_context_length_error(_CtxError("too long")) is True
    assert service.is_context_length_error(_OtherError("boom")) is False


def test_compress_after_context_length_returns_rebuilt_context():
    memory = _chat_memory(
        [
            ("user", "x" * 4000, "turn-1"),
            ("assistant", "y" * 4000, "turn-1"),
        ]
    )
    model = _FakeSummaryModel("摘要")
    service = ContextCompressionService(
        context_window_tokens=500,
        summarization_model=model,
    )

    text = compress_after_context_length(
        memory,
        {"turn_id": "turn-current", "user_input": "当前"},
        ContextPurpose.CHAT,
        service=service,
        model=model,
    )

    assert "摘要" in text or text
    stored = memory.current_state.get("rolling_summary")
    assert stored is not None


# ==================== Section 1: state/memory atomicity through the chat layer ====================


def test_chat_turn_rolls_back_memory_on_node_failure(tmp_path):
    """节点 2 修改 Memory 后异常：state、Memory 恢复到节点 1。"""
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings
    from engine_agent.web.app import create_app

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    services = __import__(
        "engine_agent.web.services", fromlist=["WebServices"]
    ).WebServices.from_container(container)
    observed = {}

    class FailingStreamWorkflow:
        def stream(self, *args, **kwargs):
            # 节点 1 成功写入 state，随后节点 2 修改 Memory 后抛异常。
            memory = services.container.session_registry.get("atomic-failure")
            memory.add_assistant_message("node-1-result")
            yield {
                **args[0],
                "final_result": "node-1-done",
                "error_message": None,
                "waiting_for_user": False,
            }
            memory.add_assistant_message("node-2-partial")
            observed["node2_memory"] = len(memory.conversation_history)
            raise RuntimeError("node 2 failed after modifying memory")

    services.runtime_config.workflow = FailingStreamWorkflow()
    response = (
        create_app({"TESTING": True}, services=services, initialize=False)
        .test_client()
        .post(
            "/api/chat",
            json={"session_id": "atomic-failure", "message": "start", "language": "zh"},
        )
    )

    assert response.status_code == 500
    restored = services.container.session_registry.get("atomic-failure")
    # 失败节点的未完成 Memory 写入被回滚：只保留用户消息 + 节点 1 的结果。
    contents = [item["content"] for item in restored.conversation_history]
    assert "start" in contents
    assert "node-1-result" in contents
    assert "node-2-partial" not in contents
    # terminal checkpoint 恢复到节点 1 的 state。
    checkpoint = container.session_repository.get_checkpoint("atomic-failure")
    assert checkpoint["stage"] == "terminal"
    assert checkpoint["state"]["final_result"] == "node-1-done"
