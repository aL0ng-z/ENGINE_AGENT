from __future__ import annotations

import concurrent.futures
from copy import deepcopy
import threading

import pytest

from engine_agent.agents.compressor import coordinator, simulation
from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE


def test_explicit_cfd_task_is_not_overridden_by_negated_characteristic_words() -> None:
    assert simulation._characteristic_requested_for_task(
        "cfd",
        "对方案1执行设计点CFD，不做特性线",
    ) is False
    assert simulation._characteristic_requested_for_task(
        None,
        "计算特性线",
    ) is True


def test_b2b_postprocess_uses_saved_cfd_run_when_design_task_id_is_missing(
    monkeypatch,
) -> None:
    state = _state()
    state.update(
        {
            "user_input": "我想看压气机95%叶高温度云图",
            "original_user_input": "我想看压气机95%叶高温度云图",
            "task_mode": "single",
            "task_queue": ["simulate"],
            "task_contexts": {"simulate": "我想看压气机95%叶高温度云图"},
            "task_subtypes": {"simulate": "postprocess"},
            "selected_scheme_indices": [1],
            "active_design_ref": {},
            "component_state": {
                "simulation_run_id": "r_1111111111111111",
                "design_version": 2,
            },
        }
    )
    state["design_params"] = _design_payload("unused", 1)
    state["design_params"].pop("task_id")
    memory = _Memory()
    memory.active_task_id = None
    calls = []

    monkeypatch.setattr(simulation, "get_memory", lambda: memory)
    monkeypatch.setattr(
        simulation,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("已有结果后处理不得调用LLM")
        ),
    )

    def render(_component, operation, **kwargs):
        calls.append((operation, dict(kwargs)))
        return {
            "run_id": "r_2222222222222222",
            "images": [
                {
                    "scheme_index": 1,
                    "version": 2,
                    "span": 0.95,
                    "label_zh": "静温",
                    "image_path": "/api/artifacts/a_2222222222222222",
                }
            ],
        }

    monkeypatch.setattr(simulation, "invoke_component_operation", render)

    result = simulation.simulation_expert_node(state)

    assert result.get("waiting_for_user") is not True
    assert "只运行CFX-Post" in result["final_result"]
    assert calls[0][0] == "render_b2b_contour"
    assert calls[0][1]["task_id"] is None
    assert calls[0][1]["source_run_id"] == "r_1111111111111111"
    assert calls[0][1]["spans"] == [0.95]


def _design_payload(task_id: str, scheme_count: int) -> dict:
    return {
        "status": "success",
        "parameter_contract": "centrifugal-22d-v1",
        "task_id": task_id,
        "scheme_count": scheme_count,
        "designs": [
            {"rank": index, "params_22d": list(BLADE_22D_BASELINE)}
            for index in range(1, scheme_count + 1)
        ],
    }


class _Memory:
    def __init__(self) -> None:
        self.current_state = {}
        self.version_fallback_calls = []
        self.active_task_id = "task_20260724_010000"
        self.recorded = []
        self.simulation_configs = {"cfd": {}, "structural": {}, "characteristic": {}}

    def get_active_task_id(self):
        return self.active_task_id

    def get_current_scheme_version(self, task_id, scheme_index):
        self.version_fallback_calls.append((task_id, scheme_index))
        return 9

    def get_scheme_csv_path(self, task_id, scheme_index, version):
        return f"unused/{task_id}/scheme{scheme_index}_v{version}.csv"

    def get_simulation_config(self, analysis_type):
        return dict(self.simulation_configs.get(analysis_type, {}))

    def needs_recalculation(self, *_args):
        return False

    def record_simulation_task(self, **kwargs):
        self.recorded.append(deepcopy(kwargs))
        return None

    def add_assistant_message(self, _message, turn_id=None):
        return None


class _Settings:
    def __init__(
        self,
        *,
        cfd_max_concurrency: int = 2,
        structural_max_concurrency: int = 2,
        cfx_solve_partitions: int = 20,
        cfx_max_iterations: int = 10,
    ) -> None:
        self.cfd_max_concurrency = cfd_max_concurrency
        self.structural_max_concurrency = structural_max_concurrency
        self.cfx_solve_partitions = cfx_solve_partitions
        self.cfx_max_iterations = cfx_max_iterations

    @staticmethod
    def environment_value(_name, default=None):
        return default


def _state() -> dict:
    task_id = "task_20260724_010000"
    return {
        "user_input": "对优化后的方案3执行 CFD 和结构校核",
        "original_user_input": "对优化后的方案3执行 CFD 和结构校核",
        "language": "zh",
        "messages": [],
        "design_params": _design_payload(task_id, 3),
        "active_design_ref": {
            "design_task_id": task_id,
            "schemes": [{"scheme_index": 3, "design_version": 2}],
        },
        "selected_scheme_indices": [3],
        "task_mode": "sequential",
        "task_queue": ["simulate", "simulate_2"],
        "current_task_index": 0,
        "task_contexts": {
            "simulate": "对优化后的第3个方案执行 CFD 验证",
            "simulate_2": "对优化后的第3个方案执行结构强度校核",
        },
        "task_subtypes": {"simulate": "cfd", "simulate_2": "structural"},
        "task_results": {},
    }


def _multi_scheme_pipeline_state(scheme_count: int = 5) -> dict:
    state = _state()
    task_id = state["active_design_ref"]["design_task_id"]
    state["user_input"] = "对所有方案执行 CFD 和结构强度校核"
    state["original_user_input"] = state["user_input"]
    state["task_contexts"] = {
        "simulate": "对所有方案执行 CFD 验证",
        "simulate_2": "对所有方案执行结构强度校核",
    }
    state["design_params"] = _design_payload(task_id, scheme_count)
    state["active_design_ref"] = {
        "design_task_id": task_id,
        "schemes": [
            {"scheme_index": index, "design_version": 2} for index in range(1, scheme_count + 1)
        ],
    }
    state["selected_scheme_indices"] = list(range(1, scheme_count + 1))
    return state


def _install_mocks(monkeypatch, *, run_ids, statuses=None, settings=None):
    memory = _Memory()
    tool_calls = []
    sse_events = []
    handled = []
    result_statuses = {"cfd": "success", "structural": "success"}
    result_statuses.update(statuses or {})
    execution_settings = settings or _Settings()

    monkeypatch.setattr(simulation, "get_memory", lambda: memory)
    monkeypatch.setattr(
        simulation,
        "current_execution_settings",
        lambda: execution_settings,
    )
    monkeypatch.setattr(
        simulation,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("显式 subtype 不应调用 intent LLM")
        ),
    )

    def component_operation(_component, operation, task_id, scheme_index, version, **_kwargs):
        assert operation == "resolve_design_version_csv"
        return f"mock/{task_id}_scheme{scheme_index}_v{version}.csv"

    monkeypatch.setattr(simulation, "invoke_component_operation", component_operation)

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        assert tool_name != "cfd_status_check_tool"
        tool_calls.append((tool_name, dict(payload)))
        subtype = "structural" if tool_name == "structural_simulation_tool" else "cfd"
        return {
            "status": result_statuses[subtype],
            "run_id": run_ids[subtype],
            "completed_steps": [payload["target_task"]],
            "results": (
                {
                    "solve": {
                        "status": "success",
                        "convergence_assessment": {"converged": True},
                    }
                }
                if subtype == "cfd"
                else {}
            ),
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)
    monkeypatch.setattr(simulation, "_send_task_result", lambda **event: sse_events.append(event))

    def handle_next(state, task_id, _summary, **_kwargs):
        handled.append(task_id)
        state["current_task_index"] += 1
        return state

    monkeypatch.setattr(simulation, "_handle_next_task", handle_next)
    return memory, tool_calls, sse_events, handled


@pytest.mark.parametrize(
    ("analysis_types", "task_count", "expected"),
    [
        (["cfd"], 5, 3),
        (["structural"], 5, 2),
        (["cfd"], 2, 2),
        (["characteristic"], 5, 1),
        (["cfd", "structural"], 5, 2),
        (["cfd"], 1, 1),
    ],
)
def test_simulation_worker_limit_uses_type_configuration_and_task_count(
    analysis_types,
    task_count,
    expected,
):
    settings = _Settings(cfd_max_concurrency=3, structural_max_concurrency=2)

    assert (
        simulation._resolve_simulation_max_workers(
            analysis_types,
            task_count,
            settings,
        )
        == expected
    )


def test_configured_single_worker_serializes_multi_task_batch():
    settings = _Settings(cfd_max_concurrency=1, structural_max_concurrency=1)

    assert simulation._resolve_simulation_max_workers(["cfd"], 5, settings) == 1
    assert simulation._resolve_simulation_max_workers(["structural"], 5, settings) == 1


def test_conditional_structural_task_is_not_pipeline_prefetched():
    state = _state()
    assert simulation._next_structural_pipeline_task(state, "simulate") == "simulate_2"

    state["task_conditions"] = {"simulate_2": "如果 CFD 效率超过目标则执行"}

    assert simulation._next_structural_pipeline_task(state, "simulate") is None


def test_single_simulation_task_does_not_create_thread_pool(monkeypatch):
    state = _state()
    _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def fail_thread_pool(*_args, **_kwargs):
        raise AssertionError("单任务不得创建线程池")

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", fail_thread_pool)

    simulation.simulation_expert_node(state)

    assert state["task_results"]["simulate"]["status"] == "success"


def test_simulation_result_uses_request_design_task_not_changed_active_task(
    monkeypatch,
):
    state = _state()
    state["task_queue"] = ["simulate"]
    state["task_contexts"] = {"simulate": "对方案3执行 CFD 验证"}
    state["task_subtypes"] = {"simulate": "cfd"}
    memory, _tool_calls, _sse_events, _handled = _install_mocks(
        monkeypatch,
        run_ids={
            "cfd": "r_1111111111111111",
            "structural": "r_2222222222222222",
        },
    )
    memory.active_task_id = "task_20260724_999999"

    simulation.simulation_expert_node(state)

    assert len(memory.recorded) == 1
    assert memory.recorded[0]["task_id"] == "task_20260724_010000"


@pytest.mark.parametrize(
    ("subtype", "expected_workers"),
    [("cfd", 3), ("structural", 2)],
)
def test_simulation_batch_reports_and_uses_effective_worker_limit(
    monkeypatch,
    capsys,
    subtype,
    expected_workers,
):
    state = _state()
    task_id = state["active_design_ref"]["design_task_id"]
    state["user_input"] = f"对所有方案执行{subtype}校核"
    state["original_user_input"] = state["user_input"]
    state["task_queue"] = ["simulate"]
    state["task_contexts"] = {"simulate": state["user_input"]}
    state["task_subtypes"] = {"simulate": subtype}
    state["design_params"] = _design_payload(task_id, 5)
    state["active_design_ref"] = {
        "design_task_id": task_id,
        "schemes": [{"scheme_index": index, "design_version": 2} for index in range(1, 6)],
    }
    settings = _Settings(cfd_max_concurrency=3, structural_max_concurrency=2)
    _memory, tool_calls, sse_events, _handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
        settings=settings,
    )
    real_thread_pool = concurrent.futures.ThreadPoolExecutor
    observed_workers = []

    def recording_thread_pool(*args, **kwargs):
        observed_workers.append(kwargs.get("max_workers", args[0] if args else None))
        return real_thread_pool(*args, **kwargs)

    monkeypatch.setattr(
        concurrent.futures,
        "ThreadPoolExecutor",
        recording_thread_pool,
    )

    simulation.simulation_expert_node(state)

    output = capsys.readouterr().out
    assert observed_workers == [expected_workers]
    assert f"max_workers={expected_workers}" in output
    assert any(f"最大并发 = {expected_workers}" in str(event["result"]) for event in sse_events)
    expected_tool = (
        "structural_simulation_tool" if subtype == "structural" else "cfd_simulation_tool"
    )
    assert [name for name, _payload in tool_calls] == [expected_tool] * 5


def test_explicit_cfd_and_structural_instances_share_active_v2_and_keep_run_ids(
    monkeypatch,
):
    state = _state()
    memory, tool_calls, sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    simulation.simulation_expert_node(state)
    simulation.simulation_expert_node(state)

    assert [name for name, _payload in tool_calls] == [
        "cfd_simulation_tool",
        "structural_simulation_tool",
    ]
    assert [payload["version"] for _name, payload in tool_calls] == [2, 2]
    assert [payload["scheme_index"] for _name, payload in tool_calls] == [3, 3]
    assert memory.version_fallback_calls == []
    assert handled == ["simulate", "simulate_2"]
    assert state["task_results"]["simulate"]["runs"][0]["run_id"] == ("r_1111111111111111")
    assert state["task_results"]["simulate_2"]["runs"][0]["run_id"] == ("r_2222222222222222")
    assert state["task_results"]["simulate"]["subtype"] == "cfd"
    assert state["task_results"]["simulate_2"]["subtype"] == "structural"
    assert [(event["task_id"], event["subtype"]) for event in sse_events] == [
        ("simulate", "cfd"),
        ("simulate_2", "structural"),
    ]
    assert [record["run_id"] for record in memory.recorded] == [
        "r_1111111111111111",
        "r_2222222222222222",
    ]


def test_cfd_session_solver_controls_are_forwarded_to_tool(monkeypatch) -> None:
    state = _state()
    memory, tool_calls, _events, _handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )
    memory.simulation_configs["cfd"] = {
        "outlet_pressure": 1.65,
        "partitions": 30,
        "max_iterations": 10,
    }

    simulation.simulation_expert_node(state)

    tool_name, payload = tool_calls[0]
    assert tool_name == "cfd_simulation_tool"
    assert payload["outlet_pressure"] == 1.65
    assert payload["partition"] == 30
    assert payload["max_iterations"] == 10


def test_cfd_design_targets_pass_and_start_structural_automatically(monkeypatch):
    state = _state()
    state["performance_targets"] = {
        "MassOut": 15.0,
        "PressRatio": 1.5,
        "IsEff2": 0.85,
    }
    state["optimization_config"] = {
        "MassOut_tolerance": 0.005,
        "PressRatio_tolerance": 0.005,
    }
    _memory, tool_calls, _sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        tool_calls.append((tool_name, dict(payload)))
        if tool_name == "cfd_simulation_tool":
            return {
                "status": "success",
                "run_id": "r_1111111111111111",
                "completed_steps": ["solve", "post", payload["target_task"]],
                "results": {
                    "solve": {"status": "success", "converged": True},
                    "post": {
                        "status": "success",
                        "performance": {
                            "MassOut": "15.004 [kg/s]",
                            "PressRatio": "1.495 [-]",
                            "IsEff2": "0.85 [-]",
                        },
                    },
                    payload["target_task"]: {"status": "success"},
                },
            }
        return {
            "status": "success",
            "run_id": "r_2222222222222222",
            "completed_steps": [payload["target_task"]],
            "results": {payload["target_task"]: {"status": "success"}},
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    simulation.simulation_expert_node(state)

    assert [name for name, _payload in tool_calls] == [
        "cfd_simulation_tool",
        "structural_simulation_tool",
    ]
    assert state.get("waiting_for_user") is not True
    assert state["cfd_acceptance_by_scheme"]["3"]["passed"] is True
    assert state["task_results"]["simulate"]["design_target_acceptance"]["3"]["passed"] is True
    assert state["task_results"]["simulate_2"]["awaiting_user_schemes"] == []
    assert handled == ["simulate"]


def test_usable_partial_cfd_participates_in_acceptance_and_starts_structural(
    monkeypatch,
):
    state = _state()
    state["performance_targets"] = {
        "MassOut": 15.0,
        "PressRatio": 1.5,
        "IsEff2": 0.85,
    }
    _memory, tool_calls, _sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        tool_calls.append((tool_name, dict(payload)))
        if tool_name == "cfd_simulation_tool":
            return {
                "status": "partial",
                "usable": True,
                "publish_partial": True,
                "result_file_valid": True,
                "termination_reason": "user_requested",
                "stop_mode": "graceful",
                "postprocessing_succeeded": True,
                "run_id": "r_1111111111111111",
                "completed_steps": ["solve", "post", payload["target_task"]],
                "results": {
                    "solve": {
                        "status": "partial",
                        "convergence_assessment": {"converged": True},
                    },
                    "post": {
                        "status": "success",
                        "performance": {
                            "MassOut": 15.0,
                            "PressRatio": 1.5,
                            "IsEff2": 0.86,
                        },
                    },
                    payload["target_task"]: {"status": "success"},
                },
            }
        return {
            "status": "success",
            "run_id": "r_2222222222222222",
            "completed_steps": [payload["target_task"]],
            "results": {payload["target_task"]: {"status": "success"}},
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    simulation.simulation_expert_node(state)

    assert [name for name, _payload in tool_calls] == [
        "cfd_simulation_tool",
        "structural_simulation_tool",
    ]
    assert state.get("waiting_for_user") is not True
    assert state["cfd_acceptance_by_scheme"]["3"]["passed"] is True
    assert state["task_results"]["simulate"]["status"] == "partial"
    assert state["task_results"]["simulate"]["phase"] == "partial"
    assert state["task_results"]["simulate"]["usable_partial_items"] == 1
    assert state["task_results"]["simulate_2"]["status"] == "success"
    assert handled == ["simulate"]


def test_partial_cfd_with_failed_postprocessing_cannot_start_structural():
    item = {
        "analysis_type": "cfd",
        "result": {
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "result_file_valid": True,
            "postprocessing_succeeded": False,
            "run_id": "r_1111111111111111",
            "results": {
                "post": {
                    "status": "error",
                    "message": "CFX-Post 提取失败",
                }
            },
        },
    }

    assert simulation._simulation_result_passes_pipeline_gate(item) is False


def test_unknown_convergence_does_not_block_when_gate_is_disabled_and_no_targets():
    item = {
        "scheme_index": 1,
        "version": 1,
        "analysis_type": "cfd",
        "result": {
            "status": "success",
            "run_id": "r_1111111111111111",
            "results": {"solve": {"status": "success"}},
        },
    }
    state = {}

    assessment = simulation._assess_cfd_pipeline_result(item, state)

    assert assessment["applicable"] is False
    assert assessment["operational_passed"] is True
    assert assessment["solver_convergence"]["status"] == "unknown"
    assert assessment["passed"] is True
    assert assessment["pipeline_gate_passed"] is True
    assert assessment["awaiting_user"] is False


def test_partial_cfd_blocked_by_convergence_gate_cannot_start_structural():
    item = {
        "analysis_type": "cfd",
        "result": {
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "result_file_valid": True,
            "postprocessing_succeeded": True,
            "convergence_gate_blocked": True,
            "run_id": "r_1111111111111111",
        },
    }

    assert simulation._simulation_result_passes_pipeline_gate(item) is False


def test_partial_cfd_with_unconfirmed_convergence_waits_without_targets(
    monkeypatch,
):
    state = _state()
    _memory, tool_calls, sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        tool_calls.append((tool_name, dict(payload)))
        assert tool_name == "cfd_simulation_tool"
        return {
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "result_file_valid": True,
            "postprocessing_succeeded": True,
            "convergence_gate_blocked": True,
            "run_id": "r_1111111111111111",
            "completed_steps": ["solve", "post"],
            "results": {
                "solve": {
                    "status": "partial",
                    "converged": False,
                },
                "post": {
                    "status": "success",
                    "performance": {
                        "MassOut": 15.0,
                        "PressRatio": 1.5,
                        "IsEff2": 0.85,
                    },
                },
            },
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    simulation.simulation_expert_node(state)

    assert [name for name, _payload in tool_calls] == ["cfd_simulation_tool"]
    assessment = state["cfd_acceptance_by_scheme"]["3"]
    assert assessment["applicable"] is False
    assert assessment["recoverable"] is True
    assert assessment["awaiting_user"] is True
    assert state["waiting_for_user"] is True
    assert state["task_results"]["simulate_2"]["status"] == "waiting"
    assert state["task_results"]["simulate_2"]["awaiting_user_schemes"] == [3]
    assert any(
        event.get("task_id") == "simulate" and event.get("phase") == "partial"
        for event in sse_events
    )
    assert any(
        event.get("task_id") == "simulate_2" and event.get("phase") == "waiting"
        for event in sse_events
    )
    assert handled == []


@pytest.mark.parametrize(
    ("result", "expected_phase"),
    [
        (
            {
                "status": "partial",
                "usable": True,
                "publish_partial": True,
                "result_file_valid": True,
                "postprocessing_succeeded": True,
                "run_id": "r_1111111111111111",
                "completed_steps": ["solve", "post"],
                "results": {"post": {"status": "success"}},
            },
            "partial",
        ),
        (
            {
                "status": "stopped",
                "usable": False,
                "publish_partial": False,
                "result_file_valid": False,
                "run_id": "r_1111111111111111",
                "completed_steps": [],
                "results": {},
            },
            "cancelled",
        ),
        (
            {
                "status": "error",
                "completed_steps": [],
                "results": {},
            },
            "failed",
        ),
    ],
)
def test_standalone_incomplete_cfd_emits_truthful_terminal_phase(
    monkeypatch,
    result,
    expected_phase,
):
    state = _state()
    state["task_queue"] = ["simulate"]
    state["task_contexts"] = {"simulate": state["task_contexts"]["simulate"]}
    state["task_subtypes"] = {"simulate": "cfd"}
    _memory, _tool_calls, sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )
    monkeypatch.setattr(
        simulation,
        "invoke_registered_tool",
        lambda *_args, **_kwargs: deepcopy(result),
    )

    simulation.simulation_expert_node(state)

    assert any(
        event.get("task_id") == "simulate" and event.get("phase") == expected_phase
        for event in sse_events
    )
    assert handled == []


def test_stopped_unusable_cfd_skips_acceptance_and_structural(monkeypatch):
    state = _state()
    state["performance_targets"] = {
        "MassOut": 15.0,
        "PressRatio": 1.5,
        "IsEff2": 0.85,
    }
    _memory, tool_calls, sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        tool_calls.append((tool_name, dict(payload)))
        assert tool_name == "cfd_simulation_tool"
        return {
            "status": "stopped",
            "usable": False,
            "publish_partial": False,
            "result_file_valid": False,
            "termination_reason": "user_requested",
            "stop_mode": "forced",
            "run_id": "r_1111111111111111",
            "completed_steps": [],
            "results": {},
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    simulation.simulation_expert_node(state)

    assert [name for name, _payload in tool_calls] == ["cfd_simulation_tool"]
    assessment = state["cfd_acceptance_by_scheme"]["3"]
    assert assessment["applicable"] is False
    assert assessment["skipped"] is True
    assert assessment["upstream_status"] == "cancelled"
    assert state.get("waiting_for_user") is not True
    assert state.get("pending_cfd_acceptance") is None
    assert state["task_results"]["simulate"]["status"] == "cancelled"
    assert state["task_results"]["simulate"]["phase"] == "cancelled"
    assert state["task_results"]["simulate_2"]["status"] == "skipped"
    assert state["task_results"]["simulate_2"]["phase"] == "skipped"
    assert state["task_results"]["simulate_2"]["skipped_schemes"] == [3]
    assert any(
        event.get("decision") == "skip" and event.get("phase") == "skipped" for event in sse_events
    )
    assert handled == ["simulate"]


def test_cfd_design_target_failure_pauses_structural_and_builds_both_continuations(
    monkeypatch,
):
    state = _state()
    state["turn_id"] = "turn-cfd"
    state["task_queue"].append("chat")
    state["task_contexts"]["chat"] = "总结整个设计流程"
    state["task_subtypes"]["chat"] = "summary"
    state["performance_targets"] = {
        "MassOut": 15.0,
        "PressRatio": 1.5,
        "IsEff2": 0.85,
    }
    state["optimization_config"] = {
        "algorithm": "de",
        "MassOut_tolerance": 0.02,
        "PressRatio_tolerance": 0.02,
    }
    _memory, tool_calls, sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        tool_calls.append((tool_name, dict(payload)))
        assert tool_name == "cfd_simulation_tool"
        return {
            "status": "success",
            "run_id": "r_1111111111111111",
            "completed_steps": ["solve", "post", payload["target_task"]],
            "results": {
                "solve": {"status": "success", "converged": True},
                "post": {
                    "status": "success",
                    "performance": {
                        "MassOut": 15.31,
                        "PressRatio": 1.5,
                        "IsEff2": 0.86,
                    },
                },
                payload["target_task"]: {"status": "success"},
            },
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)
    monkeypatch.setattr(coordinator, "get_memory", lambda: _Memory())

    simulation.simulation_expert_node(state)

    assert [name for name, _payload in tool_calls] == ["cfd_simulation_tool"]
    assert handled == []
    assert state["waiting_for_user"] is True
    assert state["pending_agent"] == simulation.AgentNames.COORDINATOR
    assert state["task_results"]["simulate_2"]["status"] == "waiting"
    assert state["task_results"]["simulate_2"]["phase"] == "waiting"
    assert state["task_results"]["simulate_2"]["awaiting_user_schemes"] == [3]
    assert state["task_results"]["simulate"]["design_target_acceptance"]["3"]["passed"] is False
    assert "CFD 求解收敛" in state["user_question"]
    assert "CFD 性能校核" in state["user_question"]
    assert "流量" in state["user_question"] and "相对误差" in state["user_question"]
    assert "继续强度校核" in state["user_question"]
    assert "继续优化方案" in state["user_question"]
    assert any(
        event.get("decision") == "wait" and event.get("phase") == "waiting" for event in sse_events
    )

    structural_choice = deepcopy(state)
    structural_choice["user_input"] = "继续强度校核"
    structural_choice["waiting_for_user"] = False
    structural_result = coordinator.coordinator_node(structural_choice)
    assert structural_result["pending_cfd_acceptance"] is None
    assert structural_result["task_subtypes"][structural_result["task_queue"][0]] == ("structural")
    assert structural_result["task_queue"][-1] == "chat"
    assert structural_result["selected_scheme_indices"] == [3]

    optimize_choice = deepcopy(state)
    optimize_choice["user_input"] = "继续优化方案"
    optimize_choice["waiting_for_user"] = False
    optimize_result = coordinator.coordinator_node(optimize_choice)
    assert optimize_result["pending_cfd_acceptance"] is None
    assert optimize_result["task_queue"][-1] == "chat"
    assert [
        simulation.task_base_type(task_id) for task_id in optimize_result["task_queue"][:3]
    ] == ["optimize", "simulate", "simulate"]
    assert [
        optimize_result["task_subtypes"].get(task_id)
        for task_id in optimize_result["task_queue"][1:3]
    ] == ["cfd", "structural"]


def test_failed_cfd_prefetches_skipped_structural_result_and_advances(monkeypatch):
    state = _state()
    _memory, tool_calls, _sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "not-a-run", "structural": "r_2222222222222222"},
    )

    simulation.simulation_expert_node(state)

    assert handled == ["simulate"]
    assert state["current_task_index"] == 1
    assert state["task_results"]["simulate"]["status"] == "error"
    assert state["task_results"]["simulate"]["runs"] == []
    assert state["task_results"]["simulate_2"]["status"] == "skipped"
    assert state["task_results"]["simulate_2"]["phase"] == "skipped"
    assert state["task_results"]["simulate_2"]["skipped_schemes"] == [3]
    assert [name for name, _payload in tool_calls] == ["cfd_simulation_tool"]

    simulation.simulation_expert_node(state)

    assert handled == ["simulate", "simulate_2"]
    assert [name for name, _payload in tool_calls] == ["cfd_simulation_tool"]


def test_multi_scheme_pipeline_overlaps_structural_with_remaining_cfd(
    monkeypatch,
):
    state = _multi_scheme_pipeline_state()
    settings = _Settings(cfd_max_concurrency=2, structural_max_concurrency=1)
    _memory, tool_calls, sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
        settings=settings,
    )
    structural_started = threading.Event()
    event_lock = threading.Lock()
    execution_events = []

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        subtype = "structural" if tool_name == "structural_simulation_tool" else "cfd"
        scheme_index = payload["scheme_index"]
        with event_lock:
            execution_events.append(("start", subtype, scheme_index))
            tool_calls.append((tool_name, dict(payload)))
        if subtype == "structural":
            structural_started.set()
        elif scheme_index >= 3:
            assert structural_started.wait(timeout=2)
        with event_lock:
            execution_events.append(("end", subtype, scheme_index))
        return {
            "status": "success",
            "run_id": ("r_2222222222222222" if subtype == "structural" else "r_1111111111111111"),
            "completed_steps": [payload["target_task"]],
            "results": (
                {
                    "solve": {
                        "status": "success",
                        "convergence_assessment": {"converged": True},
                    }
                }
                if subtype == "cfd"
                else {}
            ),
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)
    real_thread_pool = concurrent.futures.ThreadPoolExecutor
    observed_workers = []

    def recording_thread_pool(*args, **kwargs):
        observed_workers.append(kwargs.get("max_workers", args[0] if args else None))
        return real_thread_pool(*args, **kwargs)

    monkeypatch.setattr(
        concurrent.futures,
        "ThreadPoolExecutor",
        recording_thread_pool,
    )

    simulation.simulation_expert_node(state)

    assert structural_started.is_set()
    assert observed_workers == [2, 1]
    assert any(
        "CFD 最大并发 = 2" in str(event.get("result"))
        and "结构最大并发 = 1" in str(event.get("result"))
        for event in sse_events
    )
    structural_start_events = [
        event
        for event in sse_events
        if event.get("phase") == "started" and event.get("subtype") == "structural"
    ]
    assert len(structural_start_events) == 5
    assert {
        (event.get("task_id"), event.get("task_index")) for event in structural_start_events
    } == {("simulate_2", 2)}
    first_structural_start = next(
        index
        for index, event in enumerate(execution_events)
        if event[0:2] == ("start", "structural")
    )
    last_cfd_end = max(
        index for index, event in enumerate(execution_events) if event[0:2] == ("end", "cfd")
    )
    assert first_structural_start < last_cfd_end
    assert state["task_results"]["simulate"]["status"] == "success"
    assert state["task_results"]["simulate_2"]["status"] == "success"
    assert handled == ["simulate"]

    simulation.simulation_expert_node(state)

    assert handled == ["simulate", "simulate_2"]
    assert len([name for name, _payload in tool_calls if name == "structural_simulation_tool"]) == 5


def test_pipeline_isolates_one_cfd_failure_to_matching_structural_scheme(
    monkeypatch,
):
    state = _multi_scheme_pipeline_state(3)
    _memory, tool_calls, sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        tool_calls.append((tool_name, dict(payload)))
        scheme_index = payload["scheme_index"]
        if tool_name == "cfd_simulation_tool" and scheme_index == 2:
            return {
                "status": "error",
                "completed_steps": [],
                "results": {},
                "message": "scheme 2 CFD failed",
            }
        subtype = "structural" if tool_name == "structural_simulation_tool" else "cfd"
        return {
            "status": "success",
            "run_id": ("r_2222222222222222" if subtype == "structural" else "r_1111111111111111"),
            "completed_steps": [payload["target_task"]],
            "results": (
                {
                    "solve": {
                        "status": "success",
                        "convergence_assessment": {"converged": True},
                    }
                }
                if subtype == "cfd"
                else {}
            ),
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    simulation.simulation_expert_node(state)

    cfd_schemes = [
        payload["scheme_index"] for name, payload in tool_calls if name == "cfd_simulation_tool"
    ]
    structural_schemes = [
        payload["scheme_index"]
        for name, payload in tool_calls
        if name == "structural_simulation_tool"
    ]
    assert sorted(cfd_schemes) == [1, 2, 3]
    assert sorted(structural_schemes) == [1, 3]
    assert state["task_results"]["simulate"]["status"] == "partial"
    assert state["task_results"]["simulate_2"]["status"] == "partial"
    assert state["task_results"]["simulate_2"]["skipped_schemes"] == [2]
    assert any(
        event.get("task_id") == "simulate_2"
        and event.get("subtype") == "structural"
        and event.get("decision") == "skip"
        for event in sse_events
    )
    assert handled == ["simulate"]

    simulation.simulation_expert_node(state)

    assert handled == ["simulate", "simulate_2"]
    assert sorted(
        payload["scheme_index"]
        for name, payload in tool_calls
        if name == "structural_simulation_tool"
    ) == [1, 3]


def test_pipeline_runs_passing_schemes_and_holds_only_target_rejection(
    monkeypatch,
):
    state = _multi_scheme_pipeline_state(3)
    state["performance_targets"] = {
        "MassOut": 15.0,
        "PressRatio": 1.5,
        "IsEff2": 0.85,
    }
    state["optimization_config"] = {
        "MassOut_tolerance": 0.02,
        "PressRatio_tolerance": 0.02,
    }
    _memory, tool_calls, _sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
    )

    def invoke_tool(_component, tool_name, payload, *, state):
        del state
        tool_calls.append((tool_name, dict(payload)))
        scheme_index = payload["scheme_index"]
        if tool_name == "cfd_simulation_tool":
            return {
                "status": "success",
                "run_id": "r_1111111111111111",
                "completed_steps": ["solve", "post", payload["target_task"]],
                "results": {
                    "solve": {"status": "success", "converged": True},
                    "post": {
                        "status": "success",
                        "performance": {
                            "MassOut": 15.31 if scheme_index == 2 else 15.0,
                            "PressRatio": 1.5,
                            "IsEff2": 0.86,
                        },
                    },
                    payload["target_task"]: {"status": "success"},
                },
            }
        return {
            "status": "success",
            "run_id": "r_2222222222222222",
            "completed_steps": [payload["target_task"]],
            "results": {payload["target_task"]: {"status": "success"}},
        }

    monkeypatch.setattr(simulation, "invoke_registered_tool", invoke_tool)

    simulation.simulation_expert_node(state)

    assert sorted(
        payload["scheme_index"] for name, payload in tool_calls if name == "cfd_simulation_tool"
    ) == [1, 2, 3]
    assert sorted(
        payload["scheme_index"]
        for name, payload in tool_calls
        if name == "structural_simulation_tool"
    ) == [1, 3]
    assert state["waiting_for_user"] is True
    assert state["pending_cfd_acceptance"]["scheme_indices"] == [2]
    assert state["task_results"]["simulate"]["status"] == "success"
    assert state["task_results"]["simulate_2"]["status"] == "partial"
    assert state["task_results"]["simulate_2"]["awaiting_user_schemes"] == [2]
    assert handled == []


def test_completed_status_with_valid_run_id_is_completed_and_advanced(monkeypatch):
    state = _state()
    _memory, _tool_calls, _sse_events, handled = _install_mocks(
        monkeypatch,
        run_ids={"cfd": "r_1111111111111111", "structural": "r_2222222222222222"},
        statuses={"cfd": "completed"},
    )

    simulation.simulation_expert_node(state)

    assert handled == ["simulate"]
    assert state["current_task_index"] == 1
    assert state["task_results"]["simulate"]["status"] == "success"
    assert state["task_results"]["simulate"]["runs"] == [
        {
            "run_id": "r_1111111111111111",
            "subtype": "cfd",
            "scheme_index": 3,
            "design_version": 2,
            "status": "completed",
        }
    ]


def test_structural_missing_design_uses_subtype_aware_early_error(monkeypatch, capsys):
    state = _state()
    state["current_task_index"] = 1
    state["design_params"] = None
    state["active_design_ref"] = {}
    state["task_results"] = {}
    monkeypatch.setattr(simulation, "get_memory", _Memory)

    simulation.simulation_expert_node(state)

    output = capsys.readouterr().out
    assert state["waiting_for_user"] is True
    assert "结构强度校核需要叶片设计方案" in state["user_question"]
    assert "CFD" not in state["user_question"]
    assert "开始处理结构强度校核任务" in output
    assert "开始处理CFD" not in output
