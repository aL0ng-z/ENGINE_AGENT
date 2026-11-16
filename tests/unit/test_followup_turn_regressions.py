from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from engine_agent.agents.compressor import coordinator, evaluation
from engine_agent.agents.session.model import ConversationMemory
from engine_agent.agents.state import AgentNames, EdgeConditions


class _Memory:
    def snapshot(self) -> dict:
        return {"conversation_history": []}


def _followup_state(user_input: str) -> dict:
    question = "请选择要继续评估的方案"
    return {
        "component_id": "compressor",
        "planning_mode": "deep",  # 本组验证 LLM 分类；快速模式用例显式覆盖。
        "component_state": {},
        "turn_id": "turn-current",
        "session_id": "session-current",
        "user_input": user_input,
        "language": "zh",
        "messages": [],
        "task_results": {},
        "task_mode": "single",
        "task_queue": [],
        "task_contexts": {},
        "task_subtypes": {},
        "task_conditions": {},
        "task_parameters": {},
        "current_task_index": 0,
        "awaiting_confirmation": False,
        "waiting_for_user": False,
        "user_question": "旧字段中的问题",
        "pending_agent": AgentNames.EVALUATION_EXPERT,
        "pending_interaction": {
            "kind": "expert_followup",
            "agent": AgentNames.EVALUATION_EXPERT,
            "question": question,
            "source_turn_id": "turn-previous",
        },
        "collaboration_log": [],
        "_task_dispatches": [],
    }


def _install_switch_response(monkeypatch, content: str, prompts: list[str]) -> None:
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())
    monkeypatch.setattr(coordinator, "create_llm", lambda *_args, **_kwargs: object())

    def _track(_llm, messages, _agent, _operation):
        prompts.append(messages[0].content)
        return SimpleNamespace(content=content)

    monkeypatch.setattr(coordinator, "track_llm_call", _track)


@pytest.mark.parametrize(
    "llm_output",
    [
        "not-json",
        '{"is_task_switch": "false", "reason": "类型错误"}',
        '{"is_task_switch": 0, "reason": "类型错误"}',
    ],
)
def test_invalid_followup_switch_result_strictly_continues_original_task(
    monkeypatch, llm_output: str
) -> None:
    prompts: list[str] = []
    user_reply = "取消当前评估，帮我重新设计一个全新的叶片"
    state = _followup_state(user_reply)
    _install_switch_response(monkeypatch, llm_output, prompts)

    result = coordinator.coordinator_node(state)

    assert result["target_agent"] == AgentNames.EVALUATION_EXPERT
    assert result["next_action"] == EdgeConditions.TO_EVALUATION
    assert result["pending_agent"] == AgentNames.EVALUATION_EXPERT
    assert result["pending_interaction"]["question"] == "请选择要继续评估的方案"
    assert len(prompts) == 1
    assert "原问题：请选择要继续评估的方案" in prompts[0]
    assert f"当前专家：{AgentNames.EVALUATION_EXPERT}" in prompts[0]
    assert f"用户回复：{user_reply}" in prompts[0]


def test_followup_switch_llm_error_continues_original_task(monkeypatch) -> None:
    state = _followup_state("继续评估第二个方案")
    pending_interaction = deepcopy(state["pending_interaction"])
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())
    monkeypatch.setattr(coordinator, "create_llm", lambda *_args, **_kwargs: object())

    calls = []

    def _raise(*_args, **_kwargs):
        calls.append("classify")
        raise RuntimeError("分类模型不可用")

    monkeypatch.setattr(coordinator, "track_llm_call", _raise)

    result = coordinator.coordinator_node(state)

    assert calls == ["classify"]
    assert result["target_agent"] == AgentNames.EVALUATION_EXPERT
    assert result["next_action"] == EdgeConditions.TO_EVALUATION
    assert result["pending_agent"] == AgentNames.EVALUATION_EXPERT
    assert result["pending_interaction"] == pending_interaction


def test_valid_followup_cancel_clears_both_pending_fields(monkeypatch) -> None:
    prompts: list[str] = []
    state = _followup_state("取消")
    _install_switch_response(
        monkeypatch,
        '{"is_task_switch": true, "reason": "用户取消"}',
        prompts,
    )

    result = coordinator.coordinator_node(state)

    assert len(prompts) == 1
    assert result["pending_agent"] is None
    assert result["pending_interaction"] is None
    assert result["next_action"] == EdgeConditions.TO_END


def test_valid_followup_task_switch_clears_both_pending_fields(monkeypatch) -> None:
    prompts: list[str] = []
    state = _followup_state("改成重新设计一个叶片")
    _install_switch_response(
        monkeypatch,
        '{"is_task_switch": true, "reason": "切换到设计任务"}',
        prompts,
    )
    monkeypatch.setattr(
        coordinator,
        "parse_task_sequence",
        lambda *_args, **_kwargs: {
            "mode": "single",
            "tasks": ["design"],
            "task_contexts": {"design": "重新设计一个叶片"},
            "task_subtypes": {},
            "task_conditions": {},
            "task_parameters": {},
            "has_conditional_logic": False,
            "thinking": "切换到设计",
        },
    )
    monkeypatch.setattr(
        coordinator,
        "analyze_intent_type",
        lambda *_args, **_kwargs: {
            "intent_type": "new",
            "use_existing_result": False,
        },
    )
    monkeypatch.setattr(
        coordinator,
        "verify_and_rewrite_tasks",
        lambda current_state, _result: current_state,
    )

    result = coordinator.coordinator_node(state)

    assert len(prompts) == 1
    assert result["pending_agent"] is None
    assert result["pending_interaction"] is None


def test_fast_mode_followup_task_switch_never_calls_llm(monkeypatch) -> None:
    state = _followup_state("取消")
    state["planning_mode"] = "fast"
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())
    monkeypatch.setattr(
        coordinator,
        "create_llm",
        lambda *_args, **_kwargs: pytest.fail("快速模式的追问判断不得调用 LLM"),
    )

    result = coordinator.coordinator_node(state)

    assert result["planning_mode"] == "fast"
    assert result["pending_agent"] is None
    assert result["pending_interaction"] is None
    assert result["next_action"] == EdgeConditions.TO_END


def test_pending_action_rejection_clears_structured_interaction(monkeypatch) -> None:
    state = _followup_state("算了")
    state.update(
        {
            "pending_agent": AgentNames.COORDINATOR,
            "pending_action": {
                "kind": "execute_task_plan",
                "task_queue": ["simulate"],
                "task_contexts": {"simulate": "执行 CFD 仿真"},
                "task_subtypes": {"simulate": "cfd"},
                "task_conditions": {},
                "selected_scheme_indices": [1],
                "source_turn_id": "turn-previous",
            },
        }
    )
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())

    result = coordinator.coordinator_node(state)

    assert result["pending_agent"] is None
    assert result["pending_interaction"] is None
    assert result["next_action"] == EdgeConditions.TO_END


def test_identical_legacy_messages_use_index_in_stable_ids() -> None:
    message = {
        "role": "assistant",
        "event_type": "task_completed",
        "content": "完全相同的旧消息",
        "timestamp": "2026-01-01T00:00:00",
        "turn_id": "turn-old",
    }
    payload = {
        "conversation_history": [deepcopy(message), deepcopy(message)],
        "task_executions": [],
        "current_state": {},
        "visualization_history": [],
    }

    first = ConversationMemory.from_dict(deepcopy(payload))
    restarted = ConversationMemory.from_dict(deepcopy(payload))
    first_ids = [item["message_id"] for item in first.conversation_history]
    restarted_ids = [item["message_id"] for item in restarted.conversation_history]

    assert first_ids[0] != first_ids[1]
    assert restarted_ids == first_ids


class _EvaluationMemory:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def record_evaluation_task(self, **kwargs) -> None:
        self.calls.append(kwargs)


def test_direct_evaluation_record_includes_current_turn_id(monkeypatch) -> None:
    memory = _EvaluationMemory()
    parameters = {
        key: evaluation.BLADE_22D_PARAMS[key]["default"]
        for key in evaluation.BLADE_22D_PARAMS_ORDER
    }
    eval_result = {
        "第1个设计性能结果": {
            "mass flow rate（预测流量[kg/s]）": 15.0,
            "isentropic efficiency（预测等熵效率[-]）": 0.88,
            "total pressure ratio（预测总压比[-]）": 1.5,
        }
    }
    eval_result = {
        "status": "success",
        "parameter_contract": "centrifugal-22d-v1",
        "performance_fields": ["IsEff2", "MassOut", "PressRatio"],
        "predictions": [
            {
                "params_22d": list(parameters.values()),
                "performance": {
                    "IsEff2": 0.88,
                    "MassOut": 0.856,
                    "PressRatio": 4.675,
                },
            }
        ],
    }
    state = {
        "turn_id": "turn-evaluate",
        "user_input": "",
        "language": "zh",
        "messages": [],
        "task_results": {},
        "partial_blade_params": parameters,
        "task_mode": "single",
        "task_queue": [],
        "collaboration_log": [],
    }
    monkeypatch.setattr(evaluation, "validate_blade_params", lambda _params: (True, []))
    monkeypatch.setattr(evaluation, "persist_manual_design", lambda *_args: {})
    monkeypatch.setattr(evaluation, "record_evaluated_performance", lambda *_args: None)
    monkeypatch.setattr(evaluation, "store_task_result", lambda *_args: None)
    monkeypatch.setattr(evaluation, "get_memory", lambda: memory)
    monkeypatch.setattr(
        evaluation,
        "invoke_registered_tool",
        lambda *_args, **_kwargs: eval_result,
    )

    result = evaluation.evaluation_expert_node(state)

    assert result.get("error_message") is None
    assert memory.calls[0]["turn_id"] == "turn-evaluate"
    assert "| 方案 | 流量 (kg/s) | 总压比 | 等熵效率 |" in result["final_result"]
    assert "| 方案1 | 0.856 | 4.675 | 0.88 |" in result["final_result"]
