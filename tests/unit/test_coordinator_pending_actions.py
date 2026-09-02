from __future__ import annotations

import pytest

from engine_agent.agents.compressor import coordinator, planning
from engine_agent.agents.pending_actions import classify_pending_reply
from engine_agent.agents.shared import task_results as task_result_contract
from engine_agent.agents.shared.callbacks import bind_task_result_callback
from engine_agent.agents.state import AgentNames


class _Memory:
    def __init__(
        self,
        assistant_text: str = "",
        *,
        cfd_config: dict | None = None,
    ) -> None:
        self.assistant_text = assistant_text
        self.cfd_config = {
            "outlet_pressure": 1.8010919,
            "partitions": 20,
            "max_iterations": 10,
            **(cfd_config or {}),
        }

    def snapshot(self) -> dict:
        history = []
        if self.assistant_text:
            history.append({"role": "assistant", "content": self.assistant_text})
        return {"conversation_history": history}

    def get_simulation_config(self, analysis_type: str) -> dict:
        return dict(self.cfd_config) if analysis_type == "cfd" else {}

    def update_simulation_config(self, analysis_type: str, updates: dict) -> dict:
        if analysis_type != "cfd":
            return {"success": False, "updated_params": []}
        changed = []
        for name, value in updates.items():
            if name not in self.cfd_config or self.cfd_config[name] == value:
                continue
            old = self.cfd_config[name]
            self.cfd_config[name] = value
            changed.append({"param": name, "old": old, "new": value})
        return {"success": bool(changed), "updated_params": changed}


def test_deepseek_planner_uses_native_output_token_limit(monkeypatch) -> None:
    class _Settings:
        openai_api_key = "test-key"
        openai_base_url = "https://api.deepseek.com"
        openai_model_name = "deepseek-v4-pro"

        @staticmethod
        def environment_value(_name: str, default: str) -> str:
            return default

    monkeypatch.setattr(planning, "current_execution_settings", lambda: _Settings())
    llm = planning.create_llm(
        timeout_seconds=120.0,
        max_retries=0,
        max_tokens=1024,
    )
    params = llm._get_invocation_params()

    assert params["extra_body"] == {"max_tokens": 1024}
    assert params.get("max_completion_tokens") is None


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


def _pending_cfd_action() -> dict:
    return {
        "kind": "execute_task_plan",
        "task_queue": ["simulate"],
        "task_contexts": {"simulate": "对方案3执行CFD仿真"},
        "task_subtypes": {"simulate": "cfd"},
        "task_conditions": {},
        "selected_scheme_indices": [3],
        "source_turn_id": "turn-old",
    }


def _evaluation(efficiency: float) -> dict:
    return {
        "status": "success",
        "parameter_contract": "centrifugal-22d-v1",
        "performance_fields": ["IsEff2", "MassOut", "PressRatio"],
        "predictions": [
            {
                "performance": {
                    "IsEff2": efficiency,
                    "MassOut": 0.856,
                    "PressRatio": 4.675,
                }
            }
        ],
    }


@pytest.mark.parametrize(
    "reply",
    ["取消，不启动仿真", "不用启动这个 CFD", "不要执行了", "do not start it"],
)
def test_pending_reply_accepts_natural_negative_phrases(reply: str) -> None:
    assert classify_pending_reply(reply) == "reject"


@pytest.mark.parametrize("reply", ["确认执行", "确认开始", "可以启动", "同意执行"])
def test_pending_reply_accepts_natural_confirmation_phrases(reply: str) -> None:
    assert classify_pending_reply(reply) == "confirm"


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


@pytest.mark.parametrize(
    ("planning_mode", "expects_llm"),
    [("deep", True), ("fast", False)],
)
def test_compressor_uses_one_shared_planning_mode_without_second_llm(
    monkeypatch, planning_mode: str, expects_llm: bool
) -> None:
    created: list[object] = []
    create_options: list[dict[str, object]] = []
    planner_llms: list[object] = []
    intent_llms: list[object] = []
    sentinel = object()

    def fake_create_llm(*_args, **kwargs):
        created.append(sentinel)
        create_options.append(dict(kwargs))
        return sentinel

    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())
    monkeypatch.setattr(coordinator, "create_llm", fake_create_llm)
    monkeypatch.setattr(
        coordinator,
        "parse_task_sequence",
        lambda _text, llm, _state: planner_llms.append(llm)
        or {
            "mode": "single",
            "tasks": ["design"],
            "task_contexts": {"design": "生成压气机方案"},
            "task_subtypes": {},
            "task_conditions": {},
            "task_parameters": {},
            "has_conditional_logic": False,
            "thinking": "生成一个方案",
        },
    )
    monkeypatch.setattr(
        coordinator,
        "analyze_intent_type",
        lambda _state, _text, llm: intent_llms.append(llm)
        or {"intent_type": "new", "use_existing_result": False},
    )

    state = _state("生成一个压气机方案")
    state["planning_mode"] = planning_mode
    result = coordinator.coordinator_node(state)

    assert created == ([sentinel] if expects_llm else [])
    assert create_options == (
        [
            {
                "timeout_seconds": 120.0,
                "max_retries": 0,
                "max_tokens": 1024,
            }
        ]
        if expects_llm
        else []
    )
    assert planner_llms == ([sentinel] if expects_llm else [None])
    assert intent_llms == [None]
    assert result["planning_mode"] == planning_mode
    assert result["target_agent"] == AgentNames.DESIGN_EXPERT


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


def test_pending_cfd_iteration_edit_updates_confirmation_without_dispatch(monkeypatch) -> None:
    memory = _Memory(cfd_config={"max_iterations": 605})
    state = _state("仿真轮数设为10")
    state["pending_action"] = _pending_cfd_action()
    state["component_state"] = {
        "overall_simulation_controls": {"cores": 20, "iterations": 605}
    }
    monkeypatch.setattr(coordinator, "get_memory", lambda: memory)
    monkeypatch.setattr(
        coordinator,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("planner must not run while editing a pending CFD gate")
        ),
    )

    updated = coordinator.coordinator_node(state)

    assert memory.get_simulation_config("cfd")["max_iterations"] == 10
    assert updated["component_state"]["overall_simulation_controls"]["iterations"] == 10
    assert updated["waiting_for_user"] is True
    assert updated["target_agent"] is None
    assert updated["_task_dispatches"] == []
    assert "已确认求解设置" in updated["user_question"]
    assert "最大迭代轮数=10" in updated["user_question"]
    assert "最大迭代轮数：10" not in updated["user_question"]
    assert "尚未启动求解" in updated["user_question"]

    updated["user_input"] = "确认执行"
    dispatched = coordinator.coordinator_node(updated)

    assert dispatched["target_agent"] == AgentNames.SIMULATION_EXPERT
    assert dispatched["_task_dispatches"][0]["subtype"] == "cfd"


def test_pending_cfd_iteration_edit_is_idempotent_at_default_ten(monkeypatch) -> None:
    memory = _Memory(cfd_config={"max_iterations": 10})
    state = _state("仿真轮数设为10")
    state["pending_action"] = _pending_cfd_action()
    state["component_state"] = {
        "overall_simulation_controls": {"cores": 20, "iterations": 10}
    }
    monkeypatch.setattr(coordinator, "get_memory", lambda: memory)

    result = coordinator.coordinator_node(state)

    assert result["waiting_for_user"] is True
    assert result["_task_dispatches"] == []
    assert "已确认求解设置" in result["user_question"]
    assert "最大迭代轮数=10" in result["user_question"]
    assert "最大迭代轮数：10" not in result["user_question"]


def test_span_contour_request_supersedes_stale_cfd_confirmation(monkeypatch) -> None:
    state = _state("我想看压气机95%叶高温度云图")
    state["pending_action"] = _pending_cfd_action()
    plan = {
        "mode": "single",
        "tasks": ["simulate"],
        "task_contexts": {"simulate": state["user_input"]},
        "task_subtypes": {"simulate": "postprocess"},
        "task_conditions": {},
        "task_parameters": {},
        "has_conditional_logic": False,
        "thinking": "读取已有CFD结果",
    }
    _install_initial_plan(monkeypatch, plan)

    result = coordinator.coordinator_node(state)

    assert result["pending_action"] is None
    assert result.get("waiting_for_user") is not True
    assert result["task_subtypes"] == {"simulate": "postprocess"}
    assert result["target_agent"] == AgentNames.SIMULATION_EXPERT
    assert result["_task_dispatches"][0]["subtype"] == "postprocess"


@pytest.mark.parametrize("reply", ["仿真轮数设为0", "使用257核"])
def test_pending_cfd_solver_edit_rejects_out_of_range_without_dispatch(
    monkeypatch,
    reply: str,
) -> None:
    memory = _Memory(cfd_config={"max_iterations": 605})
    state = _state(reply)
    state["pending_action"] = _pending_cfd_action()
    monkeypatch.setattr(coordinator, "get_memory", lambda: memory)

    result = coordinator.coordinator_node(state)

    assert result["waiting_for_user"] is True
    assert result["target_agent"] is None
    assert result["_task_dispatches"] == []
    assert "必须在" in result["user_question"]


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


def test_new_cfd_plan_preserves_subtypes_and_waits_for_boundary_confirmation(
    monkeypatch,
) -> None:
    events = []
    state = _state("执行CFD和结构强度校核")
    state["component_state"] = {
        "overall_simulation_boundaries": {
            "inlet_total_temperature_k": 251.783,
            "inlet_total_pressure_pa": 39962.457,
            "outlet_static_pressure_pa": 166504.487,
            "rotation_speed_rpm": 61000,
        },
        "overall_simulation_controls": {"cores": 30, "iterations": 100},
        "overall_simulation_boundary_source": "overall_thermodynamic_design_point",
    }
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
    assert result["target_agent"] is None
    assert result["waiting_for_user"] is True
    assert result["pending_action"]["task_subtypes"] == {
        "simulate": "cfd",
        "simulate_2": "structural",
    }
    assert "入口总温：251.783 K" in result["user_question"]
    assert "出口静压：166504.487 Pa" in result["user_question"]
    assert "并行核数：30" in result["user_question"]
    assert "最大迭代轮数" not in result["user_question"]
    assert result["component_state"]["overall_simulation_controls"]["iterations"] == 100
    assert result["_task_dispatches"] == []
    assert any(event["stage"] == "task_plan_normalized" for event in events)
    assert not any(event["stage"] == "task_dispatched" for event in events)


def test_full_access_mode_dispatches_compressor_cfd_without_confirmation(
    monkeypatch,
) -> None:
    state = _state("执行CFD仿真")
    state["full_access_mode"] = True
    state["component_state"] = {
        "overall_simulation_boundaries": {
            "inlet_total_temperature_k": 251.783,
            "inlet_total_pressure_pa": 39962.457,
            "outlet_static_pressure_pa": 166504.487,
            "rotation_speed_rpm": 61000,
        },
        "overall_simulation_controls": {"cores": 30, "iterations": 10},
    }
    memory = _Memory()
    monkeypatch.setattr(coordinator, "get_memory", lambda: memory)
    monkeypatch.setattr(coordinator, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        coordinator,
        "parse_task_sequence",
        lambda *_args, **_kwargs: {
            "mode": "single",
            "tasks": ["simulate"],
            "task_contexts": {"simulate": "执行CFD仿真"},
            "task_subtypes": {"simulate": "cfd"},
            "task_conditions": {},
            "has_conditional_logic": False,
            "thinking": "执行设计点CFD",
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

    result = coordinator.coordinator_node(state)

    assert result["waiting_for_user"] is False
    assert result["pending_action"] is None
    assert result["target_agent"] == AgentNames.SIMULATION_EXPERT
    assert result["_task_dispatches"][0]["subtype"] == "cfd"
    assert memory.cfd_config["partitions"] == 30
    assert memory.cfd_config["max_iterations"] == 10
    assert memory.cfd_config["outlet_pressure"] == pytest.approx(166504.487 / 101325.0)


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
