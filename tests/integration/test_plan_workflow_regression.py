from __future__ import annotations

import json

from langchain_core.messages import AIMessage

from engine_agent.agents.compressor import (
    coordinator,
    design_state,
    optimization,
    planning,
    simulation,
)
from engine_agent.agents.compressor.design_state import DESIGN_PARAMETER_KEYS
from engine_agent.agents.state import AgentNames
from engine_agent.agents.session.model import ConversationMemory
from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE


class _CoordinatorMemory:
    def snapshot(self) -> dict:
        return {"conversation_history": []}


class _OptimizationMemory(ConversationMemory):
    def get_active_task_id(self):
        return "task_20260724_110000_pso"

    def get_current_scheme_version(self, _task_id: str, _scheme_index: int) -> int:
        return 1

    def get_scheme_csv_path(
        self, task_id: str, scheme_index: int, version: int
    ) -> str:
        return f"C:\\tmp\\{task_id}_scheme{scheme_index}_v{version}.csv"


class _WorkflowMemory(ConversationMemory):
    # 本替身自行记录版本；不宣称支持受管理制品的恢复扫描接口。
    get_scheme_version_info = None

    def __init__(self, task_id: str) -> None:
        super().__init__()
        self.task_id = task_id
        self.scheme_versions = {(task_id, scheme_index): 1 for scheme_index in range(1, 6)}
        self.optimization_records = []
        self.version_records = []
        self.simulation_records = []

    def snapshot(self) -> dict:
        return {"conversation_history": []}

    def add_assistant_message(self, content: str, turn_id=None) -> None:
        self.current_state.setdefault("assistant_messages", []).append(content)

    def get_active_task_id(self) -> str:
        return self.task_id

    def get_current_scheme_version(self, task_id: str, scheme_index: int) -> int:
        return self.scheme_versions[(task_id, scheme_index)]

    def get_scheme_csv_path(self, task_id: str, scheme_index: int, version: int) -> str:
        return f"C:\\tmp\\{task_id}_scheme{scheme_index}_v{version}.csv"

    def record_scheme_version(
        self,
        task_id: str,
        scheme_index: int,
        version: int,
        _artifact_id: str,
        _modification_detail: str,
        **kwargs,
    ) -> int:
        self.version_records.append(
            {
                "task_id": task_id,
                "scheme_index": scheme_index,
                "version": version,
                **kwargs,
            }
        )
        self.scheme_versions[(task_id, scheme_index)] = version
        return version

    def set_active_design_ref(self, design_ref: dict, selected_scheme_indices: list[int]) -> None:
        self.current_state["active_design_ref"] = design_ref
        self.current_state["selected_scheme_indices"] = selected_scheme_indices

    def set_selected_scheme_version(
        self,
        task_id: str,
        scheme_index: int,
        version: int,
    ) -> None:
        found = False
        for record in self.version_records:
            record["selected"] = (
                record["task_id"] == task_id
                and record["scheme_index"] == scheme_index
                and record["version"] == version
            )
            found = found or record["selected"]
        assert found

    def set_selected_optimization_output(self, output: dict) -> None:
        self.current_state["selected_optimization_output"] = dict(output)

    def record_optimization_task(self, **record) -> None:
        self.optimization_records.append(record)

    def get_simulation_config(self, _analysis_type: str) -> dict:
        return {}

    def needs_recalculation(self, _analysis_type: str, _task_id: str, _scheme_index: int) -> bool:
        return False

    def record_simulation_task(self, **record) -> None:
        self.simulation_records.append(record)


def _base_coordinator_state(user_input: str) -> dict:
    return {
        "component_id": "compressor",
        "component_state": {},
        "turn_id": "turn-plan-regression",
        "session_id": "session-plan-regression",
        "user_input": user_input,
        "language": "zh",
        "messages": [],
        "task_results": {},
        "task_mode": "single",
        "task_queue": [],
        "task_contexts": {},
        "task_subtypes": {},
        "task_conditions": {},
        "current_task_index": 0,
        "awaiting_confirmation": False,
        "collaboration_log": [],
        "_task_dispatches": [],
    }


def test_unconditional_pso_reaches_optimization_tool_once_above_design_baseline(
    monkeypatch,
) -> None:
    optimizer_calls = []

    def fake_tool(_component, tool_name, payload, *, state):
        del state
        if tool_name == "blade_performance_evaluation_tool":
            return {
                "predictions": [
                    {
                        "rank": 1,
                        "performance": {
                            "IsEff2": 0.860,
                            "MassOut": 0.8566,
                            "PressRatio": 4.6757,
                        },
                    }
                ]
            }
        assert tool_name == "blade_optimization_tool"
        optimizer_calls.append(payload)
        return {"success": False, "error": "mock optimizer stopped after invocation"}

    extracted = json.dumps(
        {
            "algorithm": "pso",
            "MassOut_target": "equal",
            "MassOut_value": 0.8566,
            "IsEff2_target": "maximize",
            "IsEff2_value": None,
            "PressRatio_target": "equal",
            "PressRatio_value": 4.6757,
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(optimization, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        optimization,
        "track_llm_call",
        lambda *_args, **_kwargs: AIMessage(content=extracted),
    )
    monkeypatch.setattr(
        optimization,
        "extract_task_specific_schemes",
        lambda *_args, **_kwargs: [1],
    )
    monkeypatch.setattr(optimization, "_extract_version_info", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(optimization, "get_memory", lambda: _OptimizationMemory())
    monkeypatch.setattr(
        optimization,
        "read_design_params",
        lambda *_args, **_kwargs: list(BLADE_22D_BASELINE),
    )
    monkeypatch.setattr(optimization, "invoke_registered_tool", fake_tool)

    design = dict(zip(DESIGN_PARAMETER_KEYS, BLADE_22D_BASELINE, strict=True))
    state = {
        "user_input": "请执行",
        "original_user_input": (
            "方案1当前效率为0.860；设计基准效率为0.85。"
            "在满足流量15和压比1.5设计目标的条件下，使用PSO优化效率。"
        ),
        "language": "zh",
        "messages": [],
        "collaboration_log": [],
        "task_mode": "single",
        "task_queue": ["optimize"],
        "current_task_index": 0,
        "task_contexts": {"optimize": "在满足流量15和压比1.5设计目标的条件下，使用PSO优化效率"},
        "task_subtypes": {},
        "task_conditions": {},
        "has_conditional_logic": False,
        "selected_scheme_indices": [1],
        "performance_targets": {
            "MassOut": 0.8566,
            "IsEff2": 0.7568,
            "PressRatio": 4.6757,
        },
        "performance_by_scheme": {
            "1": {"MassOut": 0.8566, "IsEff2": 0.860, "PressRatio": 4.6757}
        },
        "design_params": {
            "task_id": "task_20260724_110000_pso",
            "parameter_contract": "centrifugal-22d-v1",
            "designs": [
                {
                    "rank": 1,
                    "params_22d": list(design.values()),
                    "params_by_name": design,
                    "predicted_performance": {
                        "IsEff2": 0.860,
                        "MassOut": 0.8566,
                        "PressRatio": 4.6757,
                    },
                }
            ],
        },
        "task_results": {},
        "optimization_config": None,
        "use_existing_result": True,
    }

    result = optimization.optimization_expert_node(state)

    assert len(optimizer_calls) == 1
    call = optimizer_calls[0]
    assert call["algorithm"] == "pso"
    assert call["initial_performance"]["IsEff2"] == 0.860
    assert call["optimization_config"] == {
        "MassOut_target": "equal",
        "MassOut_value": 0.8566,
        "IsEff2_target": "maximize",
        "IsEff2_value": None,
        "PressRatio_target": "equal",
        "PressRatio_value": 4.6757,
        "constraint_mode": "hard",
        "MassOut_tolerance": 0.02,
        "IsEff2_tolerance": 0.02,
        "PressRatio_tolerance": 0.02,
        "MassOut_penalty_weight": 0.01,
        "IsEff2_penalty_weight": 0.01,
        "PressRatio_penalty_weight": 0.01,
    }
    assert "mock optimizer stopped after invocation" in result["error_message"]


def test_full_seven_instance_plan_dispatches_both_simulations_independently(
    monkeypatch,
) -> None:
    request = (
        "设计五个叶片方案，评估并可视化方案3，然后在满足流量15和压比1.5"
        "设计目标的条件下用GA、PSO和DE独立优化方案3效率，接着对优化后的方案3执行CFD"
        "仿真和结构强度校核，最后总结。"
    )
    normalized = planning.normalize_task_plan(
        {
            "thinking": "按依赖顺序执行七个任务实例",
            "task_instances": [
                {
                    "type": "design",
                    "context": "设计五个方案，目标流量15、效率0.85、压比1.5",
                    "condition": None,
                },
                {"type": "evaluate", "context": "评估方案3", "condition": None},
                {"type": "visualize", "context": "可视化方案3", "condition": None},
                {
                    "type": "optimize",
                    "context": (
                        "在满足流量15和压比1.5设计目标的条件下，" "使用GA、PSO和DE独立优化方案3效率"
                    ),
                    "condition": None,
                },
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
                {"type": "chat", "context": "总结结果", "condition": None},
            ],
        },
        request,
    )

    task_id = "task_20260724_120000_regression"
    memory = _WorkflowMemory(task_id)
    optimizer_calls = []
    simulation_calls = []
    base_design = dict(zip(DESIGN_PARAMETER_KEYS, BLADE_22D_BASELINE, strict=True))

    def fake_component_operation(_component, operation, *args, **_kwargs):
        if operation == "write_versioned_scheme_csv":
            return None
        if operation == "describe_design_version":
            design_task_id, scheme_index, design_version = args
            return {
                "artifact_id": "a_3333333333333333",
                "design_task_id": design_task_id,
                "scheme_index": scheme_index,
                "design_version": design_version,
            }
        if operation == "resolve_design_version_csv":
            design_task_id, scheme_index, design_version = args
            return f"C:\\tmp\\{design_task_id}_scheme{scheme_index}_v" f"{design_version}.csv"
        raise AssertionError(f"unexpected component operation: {operation}")

    def fake_optimization_tool(_component, tool_name, payload, *, state):
        del state
        if tool_name == "blade_performance_evaluation_tool":
            return {
                "predictions": [
                    {
                        "rank": 3,
                        "performance": {
                            "IsEff2": 0.760,
                            "MassOut": 0.8566,
                            "PressRatio": 4.6757,
                        },
                    }
                ]
            }
        assert tool_name == "blade_optimization_tool"
        optimizer_calls.append(dict(payload))
        initial = dict(payload["initial_performance"])
        optimized_by_algorithm = {
            "ga": {"IsEff2": 0.762, "MassOut": 0.8566, "PressRatio": 4.6757},
            "pso": {"IsEff2": 0.768, "MassOut": 0.8566, "PressRatio": 4.6757},
            "de": {"IsEff2": 0.765, "MassOut": 0.8566, "PressRatio": 4.6757},
        }
        algorithm_results = []
        for offset, name in enumerate(payload["algorithms"], start=1):
            optimized = optimized_by_algorithm[name]
            algorithm_results.append(
                {
                    "algorithm": name,
                    "status": "success",
                    "success": True,
                    "feasible": True,
                    "constraint_violation": 0.0,
                    "optimized_design": [
                        value + offset * 0.00001 for value in payload["params_22d"]
                    ],
                    "initial_performance": initial,
                    "optimized_performance": optimized,
                    "improvement": {
                        metric: {
                            "before": initial[metric],
                            "after": optimized[metric],
                            "percent": (
                                (optimized[metric] - initial[metric]) / initial[metric] * 100
                            ),
                        }
                        for metric in ("IsEff2", "MassOut", "PressRatio")
                    },
                    "history": [],
                }
            )
        selected = algorithm_results[1]
        return {
            "success": True,
            "status": "success",
            "feasible": True,
            "constraint_violation": 0.0,
            "optimized_design": selected["optimized_design"],
            "initial_performance": initial,
            "optimized_performance": selected["optimized_performance"],
            "improvement": selected["improvement"],
            "algorithm_used": "pso",
            "selected_algorithm": "pso",
            "selected_output": selected,
            "algorithm_results": algorithm_results,
            "total_generations": 1,
        }

    run_ids = {
        "cfd_simulation_tool": "r_1111111111111111",
        "structural_simulation_tool": "r_2222222222222222",
    }
    call_names = {
        "cfd_simulation_tool": "cfd_pipeline_tool",
        "structural_simulation_tool": "structural_analysis_tool",
    }

    def fake_simulation_tool(_component, tool_name, payload, *, state):
        del state
        assert tool_name in run_ids
        simulation_calls.append(
            {
                "tool_name": call_names[tool_name],
                "registered_tool": tool_name,
                "payload": dict(payload),
            }
        )
        target_task = payload["target_task"]
        results = {target_task: {"status": "success"}}
        if tool_name == "cfd_simulation_tool":
            results.update(
                {
                    "solve": {"status": "success", "converged": True},
                    "post": {
                        "status": "success",
                        "performance": {
                            "IsEff2": 0.765,
                            "MassOut": 0.8566,
                            "PressRatio": 4.6757,
                        },
                    },
                }
            )
        return {
            "status": "success",
            "success": True,
            "run_id": run_ids[tool_name],
            "completed_steps": [target_task],
            "results": results,
        }

    class _ExecutionSettings:
        cfd_max_concurrency = 2
        structural_max_concurrency = 2
        cfx_solve_partitions = 30
        cfx_max_iterations = 10

        @staticmethod
        def environment_value(_name: str, default: str) -> str:
            return default

    monkeypatch.setattr(coordinator, "get_memory", lambda: memory)
    monkeypatch.setattr(coordinator, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        coordinator,
        "parse_task_sequence",
        lambda *_args, **_kwargs: normalized,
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
        lambda state, _completed_task: state,
    )
    monkeypatch.setattr(optimization, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        optimization,
        "track_llm_call",
        lambda *_args, **_kwargs: AIMessage(
            content=json.dumps(
                {
                    "algorithm": "pso",
                    "MassOut_target": "equal",
                    "MassOut_value": 0.8566,
                    "IsEff2_target": "maximize",
                    "PressRatio_target": "equal",
                    "PressRatio_value": 4.6757,
                    "constraint_mode": "hard",
                },
                ensure_ascii=False,
            )
        ),
    )
    monkeypatch.setattr(
        optimization,
        "extract_task_specific_schemes",
        lambda *_args, **_kwargs: [3],
    )
    monkeypatch.setattr(optimization, "_extract_version_info", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(optimization, "get_memory", lambda: memory)
    monkeypatch.setattr(
        optimization,
        "read_design_params",
        lambda *_args, **_kwargs: list(base_design.values()),
    )
    monkeypatch.setattr(optimization, "invoke_component_operation", fake_component_operation)
    monkeypatch.setattr(optimization, "invoke_registered_tool", fake_optimization_tool)
    monkeypatch.setattr(design_state, "get_memory", lambda: memory)
    monkeypatch.setattr(design_state, "invoke_component_operation", fake_component_operation)
    monkeypatch.setattr(simulation, "get_memory", lambda: memory)
    monkeypatch.setattr(simulation, "invoke_component_operation", fake_component_operation)
    monkeypatch.setattr(simulation, "invoke_registered_tool", fake_simulation_tool)
    monkeypatch.setattr(simulation, "current_execution_settings", lambda: _ExecutionSettings())
    monkeypatch.setattr(
        simulation,
        "create_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("explicit simulation instances must not invoke an LLM")
        ),
    )
    monkeypatch.setattr("engine_agent.agents.session.get_memory", lambda: memory)

    state = coordinator.coordinator_node(_base_coordinator_state(request))
    assert state["target_agent"] == AgentNames.DESIGN_EXPERT

    queue = list(state["task_queue"])
    active_queue = list(queue)
    dispatches_before_confirmation = []
    while state.get("next_action") != "to_end" or state.get("pending_action"):
        if state.get("pending_action"):
            dispatches_before_confirmation = list(state["_task_dispatches"])
            state["user_input"] = "确认执行"
            state = coordinator.coordinator_node(state)
            active_queue = list(state["task_queue"])
            continue
        current_task = active_queue[state["current_task_index"]]
        target_agent = state["target_agent"]
        assert state["_task_dispatches"][-1]["task_id"] == current_task

        if target_agent == AgentNames.DESIGN_EXPERT:
            design_ref = {
                "design_task_id": task_id,
                "schemes": [
                    {
                        "artifact_id": "a_0303030303030303",
                        "scheme_index": 3,
                        "design_version": 1,
                    }
                ],
            }
            design_params = {
                "task_id": task_id,
                "scheme_count": 5,
                "parameter_contract": "centrifugal-22d-v1",
                "design_ref": design_ref,
                "designs": [
                    {
                        "rank": scheme_index,
                        "params_22d": list(base_design.values()),
                        "params_by_name": dict(base_design),
                        "predicted_performance": {
                            "IsEff2": 0.760,
                            "MassOut": 0.8566,
                            "PressRatio": 4.6757,
                        },
                    }
                    for scheme_index in range(1, 6)
                ],
            }
            state["design_params"] = design_params
            state["active_design_ref"] = design_ref
            state["selected_scheme_indices"] = [3]
            state["performance_targets"] = {
                "MassOut": 0.8566,
                "IsEff2": 0.7568,
                "PressRatio": 4.6757,
            }
            state["task_results"][current_task] = design_params
            memory.set_active_design_ref(design_ref, [3])
            state = planning._handle_next_task(state, current_task, "设计完成")
        elif target_agent == AgentNames.EVALUATION_EXPERT:
            state["evaluation_results"] = {"status": "completed", "scheme_index": 3}
            state["performance_by_scheme"] = {
                "3": {
                    "MassOut": 0.8566,
                    "IsEff2": 0.760,
                    "PressRatio": 4.6757,
                }
            }
            state["task_results"][current_task] = state["evaluation_results"]
            state = planning._handle_next_task(state, current_task, "评估完成")
        elif target_agent == AgentNames.VISUALIZATION_EXPERT:
            state["task_results"][current_task] = {
                "status": "completed",
                "scheme_index": 3,
                "image_path": "/api/artifacts/a_4444444444444444",
            }
            state = planning._handle_next_task(
                state,
                current_task,
                "可视化完成",
                image_path="/api/artifacts/a_4444444444444444",
            )
        elif target_agent == AgentNames.OPTIMIZATION_EXPERT:
            state = optimization.optimization_expert_node(state)
        elif target_agent == AgentNames.SIMULATION_EXPERT:
            state = simulation.simulation_expert_node(state)
        elif target_agent == AgentNames.CHAT_EXPERT:
            state["task_results"][current_task] = {
                "status": "completed",
                "task_id": current_task,
            }
            state = planning._handle_next_task(state, current_task, "总结完成")
        else:
            raise AssertionError(f"unexpected target agent: {target_agent}")

        if state.get("next_action") == "to_coordinator":
            state = coordinator.coordinator_node(state)

    assert queue == [
        "design",
        "evaluate",
        "visualize",
        "optimize",
        "simulate",
        "simulate_2",
        "chat",
    ]
    all_dispatches = [*dispatches_before_confirmation, *state["_task_dispatches"]]
    assert [
        (item["task_id"], item["task_type"], item["subtype"]) for item in all_dispatches
    ] == [
        ("design", "design", None),
        ("evaluate", "evaluate", None),
        ("visualize", "visualize", None),
        ("optimize", "optimize", None),
        ("simulate", "simulate", "cfd"),
        ("simulate_2", "simulate", "structural"),
        ("chat", "chat", None),
    ]
    assert len(optimizer_calls) == 1
    assert optimizer_calls[0]["algorithm"] == "ga"
    assert optimizer_calls[0]["algorithms"] == ["ga", "pso", "de"]
    assert optimizer_calls[0]["optimization_config"]["constraint_mode"] == "hard"
    assert [call["tool_name"] for call in simulation_calls] == [
        "cfd_pipeline_tool",
        "structural_analysis_tool",
    ]
    assert [call["registered_tool"] for call in simulation_calls] == [
        "cfd_simulation_tool",
        "structural_simulation_tool",
    ]
    assert [call["payload"]["scheme_index"] for call in simulation_calls] == [3, 3]
    assert [call["payload"]["version"] for call in simulation_calls] == [3, 3]
    assert [item["version"] for item in memory.version_records] == [2, 3, 4]
    assert [item["algorithm"] for item in memory.version_records] == [
        "ga",
        "pso",
        "de",
    ]
    assert {item["source_version"] for item in memory.version_records} == {1}
    assert [item["selected"] for item in memory.version_records] == [
        False,
        True,
        False,
    ]
    assert state["selected_optimization_output"] == {
        "scheme_index": 3,
        "version": 3,
        "algorithm": "pso",
        "artifact_id": "a_3333333333333333",
    }
    assert memory.scheme_versions[(task_id, 3)] == 4

    cfd_result = state["task_results"]["simulate"]
    structural_result = state["task_results"]["simulate_2"]
    assert cfd_result["subtype"] == "cfd"
    assert structural_result["subtype"] == "structural"
    assert cfd_result["runs"] == [
        {
            "run_id": "r_1111111111111111",
            "subtype": "cfd",
            "scheme_index": 3,
            "design_version": 3,
            "status": "success",
        }
    ]
    assert structural_result["runs"] == [
        {
            "run_id": "r_2222222222222222",
            "subtype": "structural",
            "scheme_index": 3,
            "design_version": 3,
            "status": "success",
        }
    ]
    assert cfd_result != structural_result
    assert len(memory.optimization_records) == 1
    assert len(memory.simulation_records) == 2
    assert "CFD仿真" in state["final_result"]
    assert "结构强度校核" in state["final_result"]
