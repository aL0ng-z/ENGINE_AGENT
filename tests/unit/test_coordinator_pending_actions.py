from __future__ import annotations

import pytest

from engine_agent.agents.compressor import coordinator
from engine_agent.agents.shared import task_results as task_result_contract
from engine_agent.agents.shared.callbacks import bind_task_result_callback
from engine_agent.agents.state import AgentNames


class _Memory:
    def __init__(self, assistant_text: str = "") -> None:
        self.assistant_text = assistant_text

    def snapshot(self) -> dict:
        history = []
        if self.assistant_text:
            history.append({"role": "assistant", "content": self.assistant_text})
        return {"conversation_history": history}


def _state(user_input: str = "请执行") -> dict:
    return {
        "component_id": "compressor",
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
        "collaboration_log": [],
        "_task_dispatches": [],
    }


def _pending_action() -> dict:
    return {
        "kind": "execute_task_plan",
        "task_queue": ["simulate"],
        "task_contexts": {"simulate": "对方案3执行结构强度校核"},
        "task_subtypes": {"simulate": "structural"},
        "task_conditions": {},
        "selected_scheme_indices": [3],
        "source_turn_id": "turn-old",
    }


def _evaluation(efficiency: float) -> dict:
    return {
        "第1个设计性能结果": {
            "mass flow rate（预测流量[kg/s]）": 15.0,
            "isentropic efficiency（预测等熵效率[-]）": efficiency,
            "total pressure ratio（预测总压比[-]）": 1.5,
        }
    }


def _install_initial_plan(monkeypatch, plan: dict) -> None:
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())
    monkeypatch.setattr(coordinator, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        coordinator,
        "parse_task_sequence",
        lambda *_args, **_kwargs: plan,
    )
    monkeypatch.setattr(
        coordinator,
        "analyze_intent_type",
        lambda *_args, **_kwargs: {
            "intent_type": "new",
            "use_existing_result": False,
        },
    )


def _conditional_optimize_plan() -> dict:
    return {
        "mode": "single",
        "tasks": ["optimize"],
        "task_contexts": {"optimize": "若效率低于0.85则优化"},
        "task_subtypes": {},
        "task_conditions": {"optimize": "若效率低于0.85"},
        "has_conditional_logic": True,
        "thinking": "按效率证据决定是否优化",
    }


def test_planner_characteristic_parameters_are_written_to_state(monkeypatch) -> None:
    plan = {
        "mode": "single",
        "tasks": ["simulate"],
        "task_contexts": {"simulate": "按70%、100%转速计算特性图"},
        "task_subtypes": {"simulate": "characteristic"},
        "task_conditions": {},
        "task_parameters": {
            "simulate": {
                "mode": "map",
                "speed_fractions": [0.7, 1.0],
            }
        },
        "has_conditional_logic": False,
        "thinking": "特性图",
    }
    _install_initial_plan(monkeypatch, plan)

    result = coordinator.coordinator_node(_state("按70%、100%转速计算特性图"))

    assert result["task_parameters"] == plan["task_parameters"]
    assert result["target_agent"] == AgentNames.SIMULATION_EXPERT


def test_confirmed_pending_action_bypasses_planner_and_dispatches(monkeypatch) -> None:
    events = []
    state = _state()
    state["pending_action"] = _pending_action()
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())
    monkeypatch.setattr(
        coordinator,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("planner must not run")),
    )

    with bind_task_result_callback(events.append):
        result = coordinator.coordinator_node(state)

    assert result["target_agent"] == AgentNames.SIMULATION_EXPERT
    assert result["task_subtypes"] == {"simulate": "structural"}
    assert result["pending_action"] is None
    assert result["_task_dispatches"][0]["task_id"] == "simulate"
    assert any(event["stage"] == "task_dispatched" for event in events)
    assert any(event["stage"] == "task_plan_normalized" for event in events)


def test_legacy_unique_confirmation_bypasses_planner(monkeypatch) -> None:
    state = _state("是")
    monkeypatch.setattr(
        coordinator,
        "get_memory",
        lambda: _Memory("方案2的CFD仿真已准备，是否现在执行？"),
    )
    monkeypatch.setattr(
        coordinator,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("planner must not run")),
    )

    result = coordinator.coordinator_node(state)

    assert result["target_agent"] == AgentNames.SIMULATION_EXPERT
    assert result["task_subtypes"] == {"simulate": "cfd"}
    assert result["selected_scheme_indices"] == [2]


def test_legacy_completed_optimization_restores_only_pending_cfd(monkeypatch) -> None:
    state = _state("请执行")
    monkeypatch.setattr(
        coordinator,
        "get_memory",
        lambda: _Memory("方案3的PSO优化已完成。是否现在执行方案3的CFD仿真？"),
    )
    monkeypatch.setattr(
        coordinator,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("planner must not run")),
    )

    result = coordinator.coordinator_node(state)

    assert result["target_agent"] == AgentNames.SIMULATION_EXPERT
    assert result["task_queue"] == ["simulate"]
    assert result["task_subtypes"] == {"simulate": "cfd"}
    assert result["selected_scheme_indices"] == [3]
    assert result["pending_action"] is None


def test_legacy_ambiguous_confirmation_asks_instead_of_choosing(monkeypatch) -> None:
    state = _state("是")
    monkeypatch.setattr(
        coordinator,
        "get_memory",
        lambda: _Memory("是否执行方案2的CFD仿真和结构强度校核？"),
    )

    result = coordinator.coordinator_node(state)

    assert result["waiting_for_user"] is True
    assert "多个可执行动作" in result["user_question"]
    assert result["_task_dispatches"] == []


def test_condition_unknown_returns_before_dispatch(monkeypatch) -> None:
    events = []
    state = _state()
    state.update(
        {
            "next_action": "to_coordinator",
            "task_mode": "sequential",
            "task_queue": ["evaluate", "optimize"],
            "task_contexts": {
                "evaluate": "评估性能",
                "optimize": "若效率低于0.85则优化",
            },
            "task_conditions": {"optimize": "若效率低于0.85"},
            "current_task_index": 1,
            "task_results": {"evaluate": {"done": True}},
        }
    )
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())

    with bind_task_result_callback(events.append):
        result = coordinator.coordinator_node(state)

    assert result["waiting_for_user"] is True
    assert result["pending_action"]["task_queue"] == ["optimize"]
    assert not any(event["stage"] == "task_dispatched" for event in events)


def test_new_plan_preserves_subtypes_and_dispatches_first_instance(monkeypatch) -> None:
    events = []
    state = _state("执行CFD和结构强度校核")
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())
    monkeypatch.setattr(coordinator, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        coordinator,
        "parse_task_sequence",
        lambda *_args, **_kwargs: {
            "mode": "sequential",
            "tasks": ["simulate", "simulate_2"],
            "task_contexts": {
                "simulate": "执行CFD",
                "simulate_2": "执行结构强度校核",
            },
            "task_subtypes": {
                "simulate": "cfd",
                "simulate_2": "structural",
            },
            "task_conditions": {},
            "has_conditional_logic": False,
            "thinking": "两项独立仿真",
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

    with bind_task_result_callback(events.append):
        result = coordinator.coordinator_node(state)

    assert result["task_queue"] == ["simulate", "simulate_2"]
    assert result["task_subtypes"]["simulate_2"] == "structural"
    assert result["target_agent"] == AgentNames.SIMULATION_EXPERT
    assert result["_task_dispatches"][0]["subtype"] == "cfd"
    assert any(event["stage"] == "task_plan_normalized" for event in events)
    assert any(event["stage"] == "task_dispatched" for event in events)


@pytest.mark.parametrize(
    ("efficiency", "expected_decision", "should_dispatch"),
    [
        (0.860, "condition_skip", False),
        (0.840, "condition_execute", True),
    ],
)
def test_initial_single_condition_is_verified_before_dispatch(
    monkeypatch,
    efficiency: float,
    expected_decision: str,
    should_dispatch: bool,
) -> None:
    events = []
    state = _state("若效率低于0.85则优化")
    state["evaluation_results"] = _evaluation(efficiency)
    _install_initial_plan(monkeypatch, _conditional_optimize_plan())

    with bind_task_result_callback(events.append):
        result = coordinator.coordinator_node(state)

    assert expected_decision in [
        event.get("decision") for event in events if event.get("stage") == "task_decision"
    ]
    dispatches = [event for event in events if event.get("stage") == "task_dispatched"]
    assert bool(dispatches) is should_dispatch
    if should_dispatch:
        assert result["target_agent"] == AgentNames.OPTIMIZATION_EXPERT
        assert result["current_task_index"] == 0
    else:
        assert result["next_action"] == "to_end"
        assert result["target_agent"] is None
        assert "未分派任何任务" in result["final_result"]


def test_initial_sequence_skips_first_condition_and_dispatches_second(monkeypatch) -> None:
    events = []
    state = _state("若效率低于0.85则优化，然后总结")
    state["evaluation_results"] = _evaluation(0.860)
    _install_initial_plan(
        monkeypatch,
        {
            "mode": "sequential",
            "tasks": ["optimize", "chat"],
            "task_contexts": {
                "optimize": "若效率低于0.85则优化",
                "chat": "总结现有结果",
            },
            "task_subtypes": {},
            "task_conditions": {"optimize": "若效率低于0.85"},
            "has_conditional_logic": True,
            "thinking": "条件优化后总结",
        },
    )

    with bind_task_result_callback(events.append):
        result = coordinator.coordinator_node(state)

    assert result["current_task_index"] == 1
    assert result["target_agent"] == AgentNames.CHAT_EXPERT
    assert result["_task_dispatches"][0]["task_id"] == "chat"
    decisions = [event.get("decision") for event in events if event.get("stage") == "task_decision"]
    assert decisions == ["condition_skip", "unconditional_execute"]


def test_initial_condition_unknown_waits_without_dispatch(monkeypatch) -> None:
    events = []
    state = _state("若效率低于0.85则优化")
    _install_initial_plan(monkeypatch, _conditional_optimize_plan())

    with bind_task_result_callback(events.append):
        result = coordinator.coordinator_node(state)

    assert result["waiting_for_user"] is True
    assert result["pending_action"]["task_queue"] == ["optimize"]
    assert not any(event.get("stage") == "task_dispatched" for event in events)
    assert any(
        event.get("decision") == "condition_unknown"
        for event in events
        if event.get("stage") == "task_decision"
    )


def _completed_simulation_sequence(task_results: dict) -> dict:
    state = _state("继续")
    state.update(
        {
            "next_action": "to_coordinator",
            "task_mode": "sequential",
            "task_queue": ["simulate", "simulate_2"],
            "task_contexts": {
                "simulate": "执行 CFD 仿真",
                "simulate_2": "执行结构强度校核",
            },
            "task_subtypes": {
                "simulate": "cfd",
                "simulate_2": "structural",
            },
            "current_task_index": 2,
            "task_results": task_results,
        }
    )
    return state


@pytest.mark.parametrize(
    "envelope",
    [
        {
            "status": "error",
            "subtype": "cfd",
            "runs": [{"run_id": "r_1111111111111111", "subtype": "cfd"}],
        },
        {
            "status": "partial",
            "subtype": "cfd",
            "runs": [{"run_id": "r_1111111111111111", "subtype": "cfd"}],
        },
        {
            "status": "success",
            "subtype": "structural",
            "runs": [{"run_id": "r_1111111111111111", "subtype": "structural"}],
        },
        {"status": "success", "subtype": "cfd", "runs": []},
        {
            "status": "success",
            "subtype": "cfd",
            "runs": [{"run_id": "", "subtype": "cfd"}],
        },
    ],
)
def test_simulation_completion_contract_rejects_bad_envelopes(envelope) -> None:
    state = {
        "task_subtypes": {"simulate": "cfd"},
        "task_results": {"simulate": envelope},
    }

    assert not task_result_contract.simulation_result_is_complete(state, "simulate")


def test_coordinator_does_not_report_bad_simulations_complete(monkeypatch) -> None:
    state = _completed_simulation_sequence(
        {
            "simulate": {
                "status": "error",
                "subtype": "cfd",
                "runs": [{"run_id": "r_1111111111111111", "subtype": "cfd"}],
            },
            "simulate_2": {
                "status": "partial",
                "subtype": "structural",
                "runs": [],
            },
        }
    )
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())

    result = coordinator.coordinator_node(state)

    assert "✅ **所有任务已完成**" not in result["final_result"]
    assert "**CFD仿真**: 已完成" not in result["final_result"]
    assert "**结构强度校核**: 已完成" not in result["final_result"]
    assert result["final_result"].count("未通过完成校验") == 3


def test_coordinator_reports_valid_cfd_and_structural_results_complete(
    monkeypatch,
) -> None:
    state = _completed_simulation_sequence(
        {
            "simulate": {
                "status": "success",
                "subtype": "cfd",
                "runs": [{"run_id": "r_1111111111111111", "subtype": "cfd"}],
            },
            "simulate_2": {
                "status": "success",
                "subtype": "structural",
                "runs": [{"run_id": "r_2222222222222222", "subtype": "structural"}],
            },
        }
    )
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())

    result = coordinator.coordinator_node(state)

    assert "✅ **所有任务已完成**" in result["final_result"]
    assert "🧪 **CFD仿真**: 已完成" in result["final_result"]
    assert "🧪 **结构强度校核**: 已完成" in result["final_result"]
