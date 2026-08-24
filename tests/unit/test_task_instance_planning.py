from __future__ import annotations

import json

from langchain_core.messages import AIMessage
import pytest

from engine_agent.agents.compressor import planning


class BadLLM:
    def invoke(self, _messages):
        raise RuntimeError("offline")


def _evaluation(efficiency: float) -> dict:
    return {
        "第1个设计性能结果": {
            "mass flow rate（预测流量[kg/s]）": 15.0,
            "isentropic efficiency（预测等熵效率[-]）": efficiency,
            "total pressure ratio（预测总压比[-]）": 1.5,
        }
    }


def test_new_task_instances_preserve_repeated_types_and_subtypes() -> None:
    normalized = planning.normalize_task_plan(
        {
            "thinking": "independent engineering analyses",
            "task_instances": [
                {
                    "type": "simulate",
                    "subtype": "cfd",
                    "context": "对优化后的方案3执行CFD仿真",
                    "condition": None,
                },
                {
                    "type": "simulate",
                    "subtype": "structural",
                    "context": "对优化后的方案3执行结构强度校核",
                    "condition": None,
                },
            ],
        }
    )

    assert normalized["tasks"] == ["simulate", "simulate_2"]
    assert normalized["task_subtypes"] == {
        "simulate": "cfd",
        "simulate_2": "structural",
    }
    assert normalized["task_contexts"]["simulate_2"] == "对优化后的方案3执行结构强度校核"
    assert normalized["task_conditions"] == {}
    assert normalized["has_conditional_logic"] is False


def test_legacy_plan_and_checkpoint_are_normalized_without_broad_condition_inference() -> None:
    normalized = planning.normalize_task_plan(
        {
            "tasks": ["simulate", "simulate", "optimize"],
            "task_contexts": {
                "simulate": "执行CFD仿真",
                "simulate_2": "执行结构强度校核",
                "optimize": "在满足流量和压比设计目标的条件下使用PSO优化效率",
            },
            "has_conditional_logic": True,
        }
    )

    assert normalized["tasks"] == ["simulate", "simulate_2", "optimize"]
    assert normalized["task_subtypes"]["simulate_2"] == "structural"
    assert normalized["task_conditions"] == {}
    assert normalized["has_conditional_logic"] is False

    state = {
        "task_queue": ["evaluate", "optimize"],
        "task_contexts": {
            "evaluate": "评估性能",
            "optimize": "若效率低于0.85则执行优化",
        },
        "has_conditional_logic": False,
    }
    planning.normalize_task_state(state)
    assert state["task_conditions"] == {"optimize": "若效率低于0.85则"}
    assert state["has_conditional_logic"] is True


def test_parse_task_sequence_returns_instance_maps(monkeypatch) -> None:
    payload = {
        "thinking": "two simulations",
        "task_instances": [
            {
                "type": "simulate",
                "subtype": "cfd",
                "context": "run CFD",
                "condition": None,
            },
            {
                "type": "simulate",
                "subtype": "structural",
                "context": "run structural check",
                "condition": None,
            },
        ],
    }
    monkeypatch.setattr(
        planning,
        "track_llm_call",
        lambda *_args, **_kwargs: AIMessage(content=json.dumps(payload)),
    )

    result = planning.parse_task_sequence("run both", object())

    assert result["tasks"] == ["simulate", "simulate_2"]
    assert result["task_subtypes"]["simulate_2"] == "structural"
    assert set(result) >= {
        "tasks",
        "task_contexts",
        "task_subtypes",
        "task_conditions",
    }


def test_fallback_preserves_full_seven_instance_sequence(monkeypatch) -> None:
    monkeypatch.setattr(
        planning,
        "track_llm_call",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    request = (
        "帮我设计一个叶片，评估性能，再可视化，然后用PSO优化，"
        "执行CFD仿真和结构强度校核，最后总结讨论。"
    )

    result = planning.parse_task_sequence(request, object())

    assert result["tasks"] == [
        "design",
        "evaluate",
        "visualize",
        "optimize",
        "simulate",
        "simulate_2",
        "chat",
    ]
    assert result["task_subtypes"] == {
        "simulate": "cfd",
        "simulate_2": "structural",
    }


def test_fallback_recognizes_structural_only_request() -> None:
    result = planning.parse_task_sequence(
        "请对方案3执行结构强度校核并检查应力与变形",
        BadLLM(),
    )

    assert result["tasks"] == ["simulate"]
    assert result["task_subtypes"] == {"simulate": "structural"}


def test_fallback_preserves_cfd_then_structural_instance_order() -> None:
    result = planning.parse_task_sequence(
        "先对方案3执行CFD仿真，再进行结构强度校核",
        BadLLM(),
    )

    assert result["tasks"] == ["simulate", "simulate_2"]
    assert result["task_subtypes"] == {
        "simulate": "cfd",
        "simulate_2": "structural",
    }


def test_fallback_preserves_repeated_cfd_instances_and_contexts() -> None:
    result = planning.parse_task_sequence(
        "先对方案1执行CFD，再对方案2执行CFD",
        BadLLM(),
    )

    assert result["tasks"] == ["simulate", "simulate_2"]
    assert result["task_subtypes"] == {
        "simulate": "cfd",
        "simulate_2": "cfd",
    }
    assert "方案1" in result["task_contexts"]["simulate"]
    assert "方案2" in result["task_contexts"]["simulate_2"]


def test_fallback_binds_condition_only_to_its_instance_and_first_gate_executes() -> None:
    result = planning.parse_task_sequence(
        "先评估性能若效率低于0.85则优化",
        BadLLM(),
    )

    assert result["tasks"] == ["evaluate", "optimize"]
    assert result["task_conditions"] == {"optimize": "若效率低于0.85则"}
    state = {
        "task_queue": result["tasks"],
        "task_contexts": result["task_contexts"],
        "task_subtypes": result["task_subtypes"],
        "task_conditions": result["task_conditions"],
        "current_task_index": 0,
        "messages": [],
    }

    planning.verify_and_rewrite_tasks(state, "")

    assert state["current_task_index"] == 0
    assert state.get("waiting_for_user") is not True


def test_store_task_result_uses_current_instance_id() -> None:
    state = {
        "task_queue": ["simulate", "simulate_2"],
        "current_task_index": 0,
        "task_results": {},
        "final_result": "cfd result",
    }
    planning.store_task_result(state, "simulate")
    state["current_task_index"] = 1
    state["final_result"] = "structural result"
    planning.store_task_result(state, "simulate")

    assert state["task_results"] == {
        "simulate": "cfd result",
        "simulate_2": "structural result",
    }


def test_next_task_transition_and_event_use_instance_metadata(monkeypatch) -> None:
    events = []
    monkeypatch.setattr(planning, "_send_task_result", lambda **payload: events.append(payload))
    state = {
        "task_queue": ["simulate", "simulate_2"],
        "task_subtypes": {"simulate": "cfd", "simulate_2": "structural"},
        "current_task_index": 0,
        "task_mode": "sequential",
        "language": "zh",
        "accumulated_results": [],
        "collaboration_log": [],
    }

    result = planning._handle_next_task(state, "simulate", "cfd complete")

    assert events[0]["task_id"] == "simulate"
    assert events[0]["task_type"] == "simulate"
    assert events[0]["subtype"] == "cfd"
    assert result["accumulated_results"][0]["task_id"] == "simulate"
    assert "结构强度校核" in result["final_result"]


def test_next_task_preserves_non_completed_phase_without_completion_hint(
    monkeypatch,
) -> None:
    events = []
    monkeypatch.setattr(planning, "_send_task_result", lambda **payload: events.append(payload))
    state = {
        "task_queue": ["simulate", "simulate_2"],
        "task_subtypes": {"simulate": "cfd", "simulate_2": "structural"},
        "current_task_index": 0,
        "task_mode": "sequential",
        "language": "zh",
        "accumulated_results": [],
        "collaboration_log": [],
    }

    result = planning._handle_next_task(
        state,
        "simulate",
        "CFD 提前结束结果可用",
        phase="partial",
    )

    assert events[0]["phase"] == "partial"
    assert result["accumulated_results"][0]["phase"] == "partial"
    assert "提前结束，结果可用" in result["final_result"]
    assert "正在进入" not in result["final_result"]


def _simulation_summary_state(structural_result: dict) -> dict:
    return {
        "task_queue": ["simulate", "simulate_2"],
        "task_subtypes": {"simulate": "cfd", "simulate_2": "structural"},
        "task_results": {
            "simulate": {
                "status": "success",
                "subtype": "cfd",
                "runs": [{"run_id": "r_1111111111111111", "subtype": "cfd"}],
            },
            "simulate_2": structural_result,
        },
        "current_task_index": 1,
        "task_mode": "sequential",
        "language": "zh",
        "messages": [],
        "accumulated_results": [
            {
                "task": "simulate",
                "task_id": "simulate",
                "subtype": "cfd",
                "task_name": "CFD仿真",
                "result": "CFD result",
            }
        ],
        "collaboration_log": [],
    }


def test_generic_summary_does_not_report_bad_simulation_complete(monkeypatch) -> None:
    monkeypatch.setattr(planning, "_send_task_result", lambda **_payload: None)
    state = _simulation_summary_state({"status": "partial", "subtype": "structural", "runs": []})

    result = planning._handle_next_task(state, "simulate", "structural failed")

    assert "多任务序列执行完成" not in result["final_result"]
    assert "已完成的任务" not in result["final_result"]
    assert "结构强度校核" in result["final_result"]
    assert "未通过完成校验" in result["final_result"]


def test_generic_summary_reports_valid_cfd_and_structural_complete(monkeypatch) -> None:
    monkeypatch.setattr(planning, "_send_task_result", lambda **_payload: None)
    state = _simulation_summary_state(
        {
            "status": "success",
            "subtype": "structural",
            "runs": [{"run_id": "r_2222222222222222", "subtype": "structural"}],
        }
    )

    result = planning._handle_next_task(state, "simulate", "structural complete")

    assert "✅ **多任务序列执行完成**" in result["final_result"]
    assert "已完成的任务: CFD仿真 → 结构强度校核 （共2个）" in result["final_result"]


def test_unconditional_optimize_never_uses_performance_threshold_to_skip() -> None:
    state = {
        "task_queue": ["optimize"],
        "current_task_index": 0,
        "task_contexts": {"optimize": "在满足流量和压比目标的条件下使用PSO优化效率"},
        "task_conditions": {},
        "has_conditional_logic": True,
        "evaluation_results": _evaluation(0.860),
        "performance_targets": {"efficiency": 0.85},
        "messages": [],
    }

    result = planning.verify_and_rewrite_tasks(state, "evaluate")

    assert result["current_task_index"] == 0
    assert result["task_conditions"] == {}
    assert result["has_conditional_logic"] is False
    assert result.get("waiting_for_user") is not True


def test_explicit_numeric_condition_uses_execute_skip_unknown_tristate() -> None:
    base = {
        "task_queue": ["optimize"],
        "current_task_index": 0,
        "task_contexts": {"optimize": "执行优化"},
        "task_conditions": {"optimize": "若效率低于0.85"},
        "messages": [],
    }

    execute_state = dict(base, evaluation_results=_evaluation(0.840))
    execute_state["messages"] = []
    result = planning.verify_and_rewrite_tasks(execute_state, "evaluate")
    assert result["current_task_index"] == 0

    skip_state = dict(base, evaluation_results=_evaluation(0.860))
    skip_state["messages"] = []
    result = planning.verify_and_rewrite_tasks(skip_state, "evaluate")
    assert result["current_task_index"] == 1

    unknown_state = dict(base)
    unknown_state["messages"] = []
    result = planning.verify_and_rewrite_tasks(unknown_state, "evaluate")
    assert result["current_task_index"] == 0
    assert result["waiting_for_user"] is True
    assert result["pending_task_decision"]["decision"] == "unknown"
    assert result["pending_action"]["kind"] == "execute_task_plan"
    assert result["pending_action"]["task_conditions"] == {}


def test_english_explicit_condition_is_numerically_decidable() -> None:
    state = {
        "evaluation_results": _evaluation(0.860),
        "selected_scheme_indices": [1],
    }

    result = planning.evaluate_task_condition("if efficiency is below 0.85", state)

    assert result["decision"] == "skip"
    assert result["evidence"][0]["actual"] == 0.860


def test_characteristic_line_defaults_to_design_speed_in_offline_fallback() -> None:
    result = planning.parse_task_sequence("算设计转速特性线", BadLLM())

    assert result["tasks"] == ["simulate"]
    assert result["task_subtypes"] == {"simulate": "characteristic"}
    assert result["task_parameters"]["simulate"] == {
        "mode": "line",
        "speed_fractions": [1.0],
    }


@pytest.mark.parametrize(
    "user_text",
    (
        "按18000 rpm计算特性线",
        "计算18000 rpm的特性线",
        "calculate characteristic line at 18000 rpm",
    ),
)
def test_characteristic_explicit_rpm_allows_chinese_or_space_suffix(
    user_text: str,
) -> None:
    assert planning.parse_characteristic_parameters(user_text) == {
        "mode": "line",
        "speed_fractions": [1.0],
        "design_speed_rpm": 18000.0,
    }


def test_characteristic_map_percentage_range_is_expanded_in_user_order() -> None:
    result = planning.parse_task_sequence("算 70%～100% 特性图", BadLLM())

    assert result["task_subtypes"] == {"simulate": "characteristic"}
    assert result["task_parameters"]["simulate"] == {
        "mode": "map",
        "speed_fractions": [0.7, 0.8, 0.9, 1.0],
    }


def test_performance_percentages_are_not_treated_as_speed_fractions() -> None:
    assert planning.parse_characteristic_parameters("计算效率87%的设计转速特性线") == {
        "mode": "line",
        "speed_fractions": [1.0],
    }
    assert planning.parse_characteristic_parameters("计算压比提升5%的整个特性图") == {
        "mode": "map",
    }


@pytest.mark.parametrize(
    "user_text",
    (
        "按70%、80%、90%、100% 转速计算特性图",
        "按70%～100% 转速计算特性图",
    ),
)
def test_explicit_speed_percentage_forms_remain_supported(user_text: str) -> None:
    assert planning.parse_characteristic_parameters(user_text) == {
        "mode": "map",
        "speed_fractions": [0.7, 0.8, 0.9, 1.0],
    }


def test_characteristic_map_accepts_decimal_speed_fraction_list() -> None:
    result = planning.parse_task_sequence(
        "按转速 0.7, 0.8, 1.0 计算性能映射",
        BadLLM(),
    )

    assert result["task_parameters"]["simulate"] == {
        "mode": "map",
        "speed_fractions": [0.7, 0.8, 1.0],
    }


def test_characteristic_map_without_speeds_keeps_missing_value_explicit() -> None:
    result = planning.parse_task_sequence("算整个特性图", BadLLM())

    assert result["task_parameters"]["simulate"] == {"mode": "map"}


def test_planner_cannot_invent_map_speeds_omitted_by_user() -> None:
    normalized = planning.normalize_task_plan(
        {
            "task_instances": [
                {
                    "type": "simulate",
                    "subtype": "characteristic",
                    "context": "算70%、80%、90%、100%特性图",
                    "parameters": {
                        "mode": "map",
                        "speed_fractions": [0.7, 0.8, 0.9, 1.0],
                    },
                }
            ]
        },
        "算整个特性图",
    )

    assert normalized["task_parameters"]["simulate"] == {"mode": "map"}


def test_characteristic_task_parameters_survive_plan_and_checkpoint_normalization() -> None:
    normalized = planning.normalize_task_plan(
        {
            "task_instances": [
                {
                    "type": "simulate",
                    "subtype": "characteristic",
                    "context": "按70%、80%转速计算特性图",
                    "parameters": {
                        "mode": "map",
                        "speed_fractions": [0.7, 0.8],
                        "initial_pressure": 7200,
                        "design_angular_velocity": 23000,
                    },
                }
            ]
        }
    )
    state = {
        "task_queue": normalized["tasks"],
        "task_contexts": normalized["task_contexts"],
        "task_subtypes": normalized["task_subtypes"],
        "task_conditions": normalized["task_conditions"],
        "task_parameters": normalized["task_parameters"],
    }

    planning.normalize_task_state(state)

    assert state["task_parameters"]["simulate"] == {
        "mode": "map",
        "speed_fractions": [0.7, 0.8],
        "design_speed_rpm": 23000.0,
        "initial_back_pressure": 7200.0,
    }


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"speed_fractions": []}, "不能为空"),
        ({"speed_fractions": [float("nan")]}, "有限"),
        ({"speed_fractions": [float("inf")]}, "有限"),
        ({"speed_fractions": [0]}, "正数"),
        ({"mode": "map", "speed_fractions": [1.0]}, "至少需要两个"),
        ({"mode": "line", "speed_fractions": [0.9, 1.0]}, "只能指定一个"),
        (
            {
                "min_choke_pressure": 7000,
                "initial_back_pressure": 6000,
                "max_stall_pressure": 20000,
            },
            "min_choke_pressure",
        ),
        ({"pressure_step": 0}, "pressure_step"),
        ({"pressure_step": 100.5}, "整数"),
        ({"initial_back_pressure": 6000.5}, "整数"),
        ({"max_iterations": -1}, "max_iterations"),
        ({"binary_search_tolerance": 0}, "binary_search_tolerance"),
    ],
)
def test_invalid_characteristic_parameters_fail_explicitly(parameters, message) -> None:
    with pytest.raises(ValueError, match=message):
        planning.normalize_characteristic_parameters(parameters)
