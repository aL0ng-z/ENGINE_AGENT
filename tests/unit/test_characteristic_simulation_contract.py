from __future__ import annotations

from copy import deepcopy

import pytest

from engine_agent.agents.compressor import simulation
from engine_agent.agents.state import CHARACTERISTIC_CONFIG_DEFAULTS
from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE


class _Settings:
    cfd_max_concurrency = 2
    structural_max_concurrency = 2

    @staticmethod
    def environment_value(_name, default=None):
        return default


class _Memory:
    def __init__(self) -> None:
        self.current_state = {
            "simulation_results": {},
            "simulation_config": {
                "cfd": {"outlet_pressure": 1.8010919},
                "structural": {},
                "characteristic": deepcopy(CHARACTERISTIC_CONFIG_DEFAULTS),
            },
        }
        self.recorded = []
        self.cleared = []
        self.recalculate = False

    def get_active_task_id(self):
        return "task_20260724_010000"

    def get_current_scheme_version(self, _task_id, _scheme_index):
        return 1

    def get_scheme_csv_path(self, task_id, scheme_index, version):
        return f"unused/{task_id}/scheme{scheme_index}_v{version}.csv"

    def get_simulation_config(self, analysis_type):
        return deepcopy(self.current_state["simulation_config"].get(analysis_type, {}))

    def needs_recalculation(self, analysis_type, _task_id, _scheme_index):
        return analysis_type == "characteristic" and self.recalculate

    def clear_recalculation_flag(self, analysis_type, task_id, scheme_index):
        self.cleared.append((analysis_type, task_id, scheme_index))

    def record_characteristic_task(self, **kwargs):
        self.recorded.append(deepcopy(kwargs))

    def add_assistant_message(self, _message, turn_id=None):
        return None


def _state(*, scheme_count: int = 1, context: str = "计算设计转速特性线") -> dict:
    task_id = "task_20260724_010000"
    return {
        "user_input": context,
        "original_user_input": context,
        "language": "zh",
        "messages": [],
        "collaboration_log": [],
        "design_params": {
            "parameter_contract": "centrifugal-22d-v1",
            "task_id": task_id,
            "designs": [
                {
                    "rank": scheme_index,
                    "params_22d": list(BLADE_22D_BASELINE),
                    "params_by_name": {},
                }
                for scheme_index in range(1, scheme_count + 1)
            ],
        },
        "active_design_ref": {
            "design_task_id": task_id,
            "schemes": [
                {"scheme_index": scheme_index, "design_version": scheme_index + 1}
                for scheme_index in range(1, scheme_count + 1)
            ],
        },
        "selected_scheme_indices": list(range(1, scheme_count + 1)),
        "task_mode": "single",
        "task_queue": ["simulate"],
        "current_task_index": 0,
        "task_contexts": {"simulate": context},
        "task_subtypes": {"simulate": "characteristic"},
        "task_conditions": {},
        "task_parameters": {},
        "task_results": {},
    }


def _install_common(monkeypatch, memory: _Memory):
    monkeypatch.setattr(simulation, "get_memory", lambda: memory)
    monkeypatch.setattr(simulation, "current_execution_settings", lambda: _Settings())
    monkeypatch.setattr(simulation, "_send_task_result", lambda **_event: None)
    monkeypatch.setattr(
        simulation,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("显式 characteristic 不应调用 LLM")
        ),
    )

    def component_operation(
        _component,
        operation,
        task_id,
        scheme_index,
        version,
        **_kwargs,
    ):
        if operation == "resolve_published_cfd_source_identity":
            return None
        assert operation == "resolve_design_version_csv"
        return f"mock/{task_id}_scheme{scheme_index}_v{version}.csv"

    monkeypatch.setattr(simulation, "invoke_component_operation", component_operation)


def _successful_result(run_id: str = "r_1111111111111111") -> dict:
    return {
        "status": "success",
        "run_id": run_id,
        "completed_steps": ["characteristic_line"],
        "speed_results": {
            "1.0": {
                "success": True,
                "status": "success",
                "actual_points": 3,
                "data": [],
            }
        },
        "successful_speeds": [1.0],
        "failed_speeds": [],
        "actual_points": 3,
    }


def test_map_without_speeds_waits_before_any_engineering_tool(monkeypatch) -> None:
    state = _state(context="算整个特性图")
    state["task_parameters"] = {"simulate": {"mode": "map"}}
    memory = _Memory()
    monkeypatch.setattr(simulation, "get_memory", lambda: memory)
    monkeypatch.setattr(
        simulation,
        "invoke_component_operation",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("缺转速时不得解析工程制品")),
    )
    monkeypatch.setattr(
        simulation,
        "invoke_registered_tool",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("缺转速时不得调用工具")),
    )

    result = simulation.simulation_expert_node(state)

    assert result["waiting_for_user"] is True
    assert result["pending_agent"] == simulation.AgentNames.SIMULATION_EXPERT
    assert result["task_parameters"]["simulate"] == {"mode": "map"}
    assert "不会启动求解器" in result["user_question"]


def test_pressure_ratio_percentage_map_waits_before_any_engineering_tool(
    monkeypatch,
) -> None:
    state = _state(context="计算压比提升5%的整个特性图")
    state["task_parameters"] = {"simulate": {"mode": "map"}}
    memory = _Memory()
    monkeypatch.setattr(simulation, "get_memory", lambda: memory)
    monkeypatch.setattr(
        simulation,
        "invoke_component_operation",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("性能百分比不得触发工程制品解析")
        ),
    )
    monkeypatch.setattr(
        simulation,
        "invoke_registered_tool",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("缺转速时不得调用工具")),
    )

    result = simulation.simulation_expert_node(state)

    assert result["waiting_for_user"] is True
    assert result["pending_agent"] == simulation.AgentNames.SIMULATION_EXPERT
    assert result["task_parameters"]["simulate"] == {"mode": "map"}
    assert "不会启动求解器" in result["user_question"]


def test_map_speed_followup_resumes_preserved_task(monkeypatch) -> None:
    state = _state(context="算整个特性图")
    state["task_parameters"] = {
        "simulate": {
            "mode": "map",
            "pressure_step": 500,
        }
    }
    memory = _Memory()
    monkeypatch.setattr(simulation, "get_memory", lambda: memory)
    monkeypatch.setattr(
        simulation,
        "invoke_registered_tool",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("第一次缺转速不得调用工具")),
    )

    simulation.simulation_expert_node(state)

    state["user_input"] = "70%、80%、100%"
    state["waiting_for_user"] = False
    _install_common(monkeypatch, memory)
    calls = []

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        calls.append((tool_name, deepcopy(payload)))
        return _successful_result()

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    result = simulation.simulation_expert_node(state)

    assert result.get("waiting_for_user") is False
    assert result["_characteristic_followup_context"] is None
    assert calls[0][1]["mode"] == "map"
    assert calls[0][1]["speed_fractions"] == [0.7, 0.8, 1.0]
    assert calls[0][1]["pressure_step"] == 500


def test_map_without_turn_speeds_reuses_valid_session_speed_set(monkeypatch) -> None:
    state = _state(context="算整个特性图")
    state["task_parameters"] = {"simulate": {"mode": "map"}}
    memory = _Memory()
    memory.current_state["simulation_config"]["characteristic"].update(
        {
            "mode": "map",
            "speed_fractions": [0.7, 0.8, 1.0],
        }
    )
    _install_common(monkeypatch, memory)
    calls = []

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        calls.append((tool_name, deepcopy(payload)))
        return _successful_result()

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    result = simulation.simulation_expert_node(state)

    assert result.get("waiting_for_user") is not True
    assert calls[0][1]["speed_fractions"] == [0.7, 0.8, 1.0]


def test_characteristic_payload_is_canonical_and_turn_parameters_win(monkeypatch) -> None:
    state = _state(context="按80%、100%转速计算特性图")
    state["task_parameters"] = {
        "simulate": {
            "mode": "map",
            "speed_fractions": [0.8, 1.0],
            "design_speed_rpm": 61000,
            "initial_back_pressure": 190000,
            "pressure_step": 5000,
            "min_choke_pressure": 100000,
            "max_stall_pressure": 250000,
            "max_iterations": 30,
            "binary_search_tolerance": 500,
            "generate_plots": False,
        }
    }
    memory = _Memory()
    memory.current_state["simulation_config"]["characteristic"].update(
        {
            "design_speed_rpm": 60000,
            "initial_back_pressure": 180000,
            "pressure_step": 4000,
        }
    )
    memory.recalculate = True
    _install_common(monkeypatch, memory)
    calls = []

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        calls.append((tool_name, deepcopy(payload)))
        return _successful_result()

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    result = simulation.simulation_expert_node(state)

    assert [name for name, _payload in calls] == ["characteristic_line_tool"]
    payload = calls[0][1]
    identity_fields = {"scheme_index", "csv_path", "task_id", "version"}
    assert set(payload) == identity_fields | set(CHARACTERISTIC_CONFIG_DEFAULTS)
    assert "initial_pressure" not in payload
    assert "design_angular_velocity" not in payload
    assert payload["mode"] == "map"
    assert payload["speed_fractions"] == [0.8, 1.0]
    assert payload["design_speed_rpm"] == 61000.0
    assert payload["initial_back_pressure"] == 190000
    assert payload["pressure_step"] == 5000
    assert payload["generate_plots"] is False
    assert result["task_parameters"]["simulate"] == {
        key: payload[key] for key in CHARACTERISTIC_CONFIG_DEFAULTS
    }
    assert memory.recorded[0]["config_used"] == result["task_parameters"]["simulate"]
    assert memory.cleared == [("characteristic", "task_20260724_010000", 1)]


def test_verified_published_cfd_pressure_precedes_session_cfd_fallback(
    monkeypatch,
) -> None:
    state = _state(context="计算设计转速特性线")
    memory = _Memory()
    memory.current_state["simulation_results"] = {
        "task_20260724_010000::1::v2::cfd": {
            "status": "success",
            "config_used": {"outlet_pressure": 1.8},
        }
    }
    _install_common(monkeypatch, memory)
    calls = []

    def component_operation(
        _component,
        operation,
        task_id,
        scheme_index,
        version,
        **_kwargs,
    ):
        if operation == "resolve_published_cfd_source_identity":
            return {
                "run_id": "r_2222222222222222",
                "design_version": version,
                "outlet_pressure": 190000,
            }
        assert operation == "resolve_design_version_csv"
        return f"mock/{task_id}_scheme{scheme_index}_v{version}.csv"

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        calls.append((tool_name, deepcopy(payload)))
        return _successful_result()

    monkeypatch.setattr(simulation, "invoke_component_operation", component_operation)
    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    simulation.simulation_expert_node(state)

    assert calls[0][1]["initial_back_pressure"] == 190000


@pytest.mark.parametrize(
    (
        "explicit",
        "session_initial",
        "published",
        "cfd_initial",
        "expected",
    ),
    [
        ({"initial_back_pressure": 170000}, 180000, 190000, 1.9, 170000),
        ({}, 180000, 190000, 1.9, 180000),
        ({}, None, 190000, 1.9, 190000),
        ({}, None, None, 1.9, 192518),
        ({}, None, None, None, 182496),
    ],
)
def test_initial_back_pressure_priority(
    explicit,
    session_initial,
    published,
    cfd_initial,
    expected,
) -> None:
    session = deepcopy(CHARACTERISTIC_CONFIG_DEFAULTS)
    session["initial_back_pressure"] = session_initial

    snapshot = simulation._resolve_characteristic_snapshot(
        {"mode": "line", "speed_fractions": [1.0], **explicit},
        session,
        published_cfd_pressure=published,
        session_cfd_pressure=cfd_initial,
    )

    assert snapshot["initial_back_pressure"] == expected


def test_exact_published_cfd_version_is_used_per_scheme_and_snapshot_is_detached(
    monkeypatch,
) -> None:
    state = _state(
        scheme_count=2,
        context="对所有方案按70%、100%转速计算特性图",
    )
    state["task_parameters"] = {
        "simulate": {
            "mode": "map",
            "speed_fractions": [0.7, 1.0],
        }
    }
    memory = _Memory()
    memory.current_state["simulation_results"] = {
        "task_20260724_010000::1::v2::cfd": {
            "status": "success",
            "config_used": {"outlet_pressure": 1.8},
        },
        "task_20260724_010000::1::v9::cfd": {
            "status": "success",
            "config_used": {"outlet_pressure": 1.99},
        },
        "task_20260724_010000::2::v3::cfd": {
            "status": "completed",
            "config_used": {"outlet_pressure": 1.9},
        },
    }
    _install_common(monkeypatch, memory)
    calls = []

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        assert tool_name == "characteristic_line_tool"
        calls.append(deepcopy(payload))
        if payload["scheme_index"] == 1:
            memory.current_state["simulation_config"]["characteristic"]["pressure_step"] = 9999
        return _successful_result(
            "r_1111111111111111" if payload["scheme_index"] == 1 else "r_2222222222222222"
        )

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    first_result = simulation.simulation_expert_node(state)

    by_scheme = {payload["scheme_index"]: payload for payload in calls}
    assert by_scheme[1]["initial_back_pressure"] == 182385
    assert by_scheme[2]["initial_back_pressure"] == 192518
    assert by_scheme[1]["pressure_step"] == 5000
    assert by_scheme[2]["pressure_step"] == 5000
    assert [item["config_used"]["initial_back_pressure"] for item in memory.recorded] == [
        182385,
        192518,
    ]
    assert first_result["task_parameters"]["simulate"] == {
        "mode": "map",
        "speed_fractions": [0.7, 1.0],
    }
    snapshots = first_result["characteristic_config_by_scheme"]["simulate"]
    assert snapshots["task_20260724_010000::1::v2"]["initial_back_pressure"] == 182385
    assert snapshots["task_20260724_010000::2::v3"]["initial_back_pressure"] == 192518

    # 模拟 checkpoint 恢复后重新进入同一任务：派生自方案1的背压不得变成
    # 任务级显式参数并覆盖方案2自己的已发布 CFD 工况。
    resumed_state = deepcopy(first_result)
    simulation.simulation_expert_node(resumed_state)
    assert [payload["initial_back_pressure"] for payload in calls[-2:]] == [
        182385,
        192518,
    ]


def test_characteristic_partial_is_usable_but_not_full_success(monkeypatch) -> None:
    state = _state(context="计算设计转速特性线")
    memory = _Memory()
    memory.recalculate = True
    _install_common(monkeypatch, memory)

    monkeypatch.setattr(
        simulation,
        "invoke_registered_tool",
        lambda *_args, **_kwargs: {
            "status": "partial",
            "run_id": "r_1111111111111111",
            "completed_steps": ["characteristic_line"],
            "speed_results": {
                "1.0": {
                    "success": False,
                    "usable": True,
                    "status": "partial",
                    "actual_points": 2,
                },
                "0.9": {
                    "success": False,
                    "status": "error",
                    "actual_points": 0,
                },
            },
            "successful_speeds": [],
            "partial_speeds": [1.0],
            "failed_speeds": [0.9],
            "successful_lines": 0,
            "partial_lines": 1,
            "failed_lines": 1,
            "actual_points": 2,
            "message": "one line usable",
        },
    )

    result = simulation.simulation_expert_node(state)

    envelope = result["task_results"]["simulate"]
    assert envelope["status"] == "partial"
    assert envelope["usable_partial_items"] == 1
    assert envelope["runs"][0]["run_id"] == "r_1111111111111111"
    assert "部分完成" in result["final_result"]
    assert "完整转速线 0" in result["final_result"]
    assert "部分转速线 1" in result["final_result"]
    assert "失败转速线 1" in result["final_result"]
    assert result.get("error_message") is None
    assert memory.cleared == []


def test_characteristic_cancelled_without_points_is_not_reported_as_failure(
    monkeypatch,
) -> None:
    state = _state(context="计算设计转速特性线")
    memory = _Memory()
    _install_common(monkeypatch, memory)
    monkeypatch.setattr(
        simulation,
        "invoke_registered_tool",
        lambda *_args, **_kwargs: {
            "status": "cancelled",
            "completed_steps": [],
            "speed_results": {},
            "successful_lines": 0,
            "partial_lines": 0,
            "failed_lines": 0,
            "actual_points": 0,
            "message": "cancelled before first point",
        },
    )

    result = simulation.simulation_expert_node(state)

    envelope = result["task_results"]["simulate"]
    assert envelope["status"] == "cancelled"
    assert envelope["stopped_items"] == 1
    assert "⏹️" in result["final_result"]
    assert "提前结束/取消" in result["final_result"]
    assert "暂停" not in result["final_result"]
    assert "❌ 失败" not in result["final_result"]
    assert result.get("error_message") is None
