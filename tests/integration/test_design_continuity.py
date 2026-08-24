from __future__ import annotations

import json
from pathlib import Path

from langchain_core.messages import AIMessage
from pydantic import BaseModel

from engine_agent.agents.compressor.design_state import (
    DESIGN_PARAMETER_KEYS,
    persist_manual_design,
    read_design_params,
    record_evaluated_performance,
    select_performance_superlative,
)
from engine_agent.agents.compressor.planning import BLADE_21D_PARAMS_ORDER
from engine_agent.agents.session import ConversationMemory, get_memory
from engine_agent.agents.session.codec import CheckpointCodec
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.component import _runtime_bound_spec
from engine_agent.engineering.compressor.geometry.step import save_versioned_scheme_csv
from engine_agent.platform import Settings
from engine_agent.tooling import TaskResult, TaskStatus, ToolSpec
from engine_agent.web.blueprints.chat import _initial_state


class _Input(BaseModel):
    value: int = 1


class _Progress:
    def emit(self, _event) -> None:
        return None


def _container(tmp_path, session_id: str, turn_id: str):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session_id, ConversationMemory(), expected_revision=0)
        uow.begin_turn(session_id, turn_id, status="running")
    return container


def _publish_five_schemes(container, session_id: str, turn_id: str, task_id: str):
    efficiencies = [0.83, 0.91, 0.86, 0.84, 0.82]

    def handler(_payload, _context):
        csv_paths = {}
        data = {"task_id": task_id, "scheme_count": 5}
        for scheme_index in range(1, 6):
            params = [float(scheme_index * 10 + offset) for offset in range(21)]
            csv_paths[scheme_index] = save_versioned_scheme_csv(
                task_id,
                scheme_index,
                1,
                params,
            )
            scheme = dict(zip(DESIGN_PARAMETER_KEYS, params, strict=True))
            scheme.update(
                {
                    "mass flow rate（预测流量[kg/s]）": 15.0 + scheme_index / 100,
                    "isentropic efficiency（预测等熵效率[-]）": efficiencies[
                        scheme_index - 1
                    ],
                    "total pressure ratio（预测总压比[-]）": 1.5,
                }
            )
            data[f"第{scheme_index}个设计结果"] = scheme
        data["csv_path"] = csv_paths[1]
        data["csv_dir"] = str(Path(csv_paths[1]).parent)
        data["scheme_csv_paths"] = csv_paths
        return TaskResult(TaskStatus.SUCCESS, data=data)

    spec = ToolSpec(
        name="blade_design_tool",
        component="compressor",
        capability="design",
        input_model=_Input,
        handler=handler,
    )
    context = container.execution_context(
        session_id=session_id,
        execution_id="task_20260722_080000",
        turn_id=turn_id,
        progress_sink=_Progress(),
        metadata={"design_task_id": task_id},
    )
    result = _runtime_bound_spec(
        spec,
        container.component_runtime("compressor"),
    ).invoke({"value": 5}, context)
    return result


def test_manual_21d_design_survives_a_new_turn_and_remains_optimizable(tmp_path):
    session_id = "session_manual_continuity"
    first_turn = "turn_manual_evaluation"
    container = _container(tmp_path, session_id, first_turn)
    params = {
        key: float(index)
        for index, key in enumerate(BLADE_21D_PARAMS_ORDER, start=1)
    }
    state = _initial_state(
        "评估这组完整的21维参数",
        "zh",
        None,
        session_id=session_id,
        turn_id=first_turn,
        execution_id="task_20260722_081000",
    )

    with container.agent_execution_scope(
        session_id=session_id,
        execution_id="task_20260722_081000",
        turn_id=first_turn,
        progress_sink=_Progress(),
    ):
        design = persist_manual_design(state, params)

    second_turn = "turn_manual_optimize"
    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn(session_id, second_turn, status="running")
    next_state = _initial_state(
        "继续用DE算法优化",
        "zh",
        state,
        session_id=session_id,
        turn_id=second_turn,
        execution_id="task_20260722_081500",
    )
    reference = design["design_ref"]["schemes"][0]

    with container.agent_execution_scope(
        session_id=session_id,
        execution_id="task_20260722_081500",
        turn_id=second_turn,
        progress_sink=_Progress(),
    ):
        restored = read_design_params(
            design["task_id"],
            reference["scheme_index"],
            reference["design_version"],
        )

    assert next_state["partial_blade_params"] == {}
    assert next_state["design_params"]["_source"] == "manual_input"
    assert next_state["active_design_ref"] == design["design_ref"]
    assert next_state["selected_scheme_indices"] == [1]
    assert restored == list(params.values())


def test_compound_top5_highest_evaluated_efficiency_de_v2_then_cfd_same_identity(
    tmp_path, monkeypatch
):
    from engine_agent.agents.compressor import optimization, simulation, visualization

    session_id = "session_compound_design_flow"
    turn_id = "turn_compound_design_flow"
    task_id = "task_20260722_082000"
    container = _container(tmp_path, session_id, turn_id)
    design_result = _publish_five_schemes(container, session_id, turn_id, task_id)
    design_params = {
        key: value
        for key, value in design_result.data.items()
        if key.startswith("第")
    }
    design_params.update(
        {
            "task_id": task_id,
            "scheme_count": 5,
            "design_ref": design_result.data["design_ref"],
        }
    )
    evaluated = {
        "1": {"efficiency": 0.85},
        "2": {"efficiency": 0.87},
        "3": {"efficiency": 0.94},
        "4": {"efficiency": 0.88},
        "5": {"efficiency": 0.86},
    }
    instruction = (
        "给我五个方案，可视化效率最高的方案，然后进一步用DE算法进行优化，"
        "最后对优化后的方案进行CFD验证。"
    )
    state = _initial_state(
        instruction,
        "zh",
        None,
        session_id=session_id,
        turn_id=turn_id,
        execution_id="task_20260722_082500",
    )
    state.update(
        {
            "original_user_input": instruction,
            "design_params": design_params,
            "task_results": {"design": design_params},
            "active_design_ref": design_result.data["design_ref"],
            "selected_scheme_indices": [1],
            "performance_by_scheme": evaluated,
            "use_existing_result": True,
        }
    )

    assert select_performance_superlative(
        "可视化效率最高的方案",
        design_params,
        evaluated,
    ) == 3

    visual_calls = []
    real_visual_operation = visualization.invoke_component_operation

    def fake_visual_operation(component, operation, *args, **kwargs):
        if operation == "visualize_schemes_versioned":
            visual_calls.append((component, args, kwargs))
            return {
                "status": "success",
                "visualizations": {
                    3: {
                        "image_path": "/api/artifacts/a_1111111111111111",
                        "json_path": "/api/artifacts/a_2222222222222222",
                    }
                },
            }
        return real_visual_operation(component, operation, *args, **kwargs)

    monkeypatch.setattr(visualization, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(visualization, "_extract_version_info", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(visualization, "invoke_component_operation", fake_visual_operation)

    optimization_calls = []

    def fake_optimization_tool(_component, tool_name, payload, *, state):
        del state
        if tool_name == "blade_performance_evaluation_tool":
            return {
                "第1个设计性能结果": {
                    "mass flow rate（预测流量[kg/s]）": 15.0,
                    "isentropic efficiency（预测等熵效率[-]）": 0.94,
                    "total pressure ratio（预测总压比[-]）": 1.5,
                }
            }
        assert tool_name == "blade_optimization_tool"
        optimization_calls.append(payload)
        assert payload["algorithm"] == "de"
        optimized = [float(value) + 0.25 for value in payload["initial_design"]]
        return {
            "success": True,
            "optimized_design": optimized,
            "initial_performance": payload["initial_performance"],
            "optimized_performance": {
                "flow": 15.0,
                "efficiency": 0.95,
                "pressure_ratio": 1.5,
            },
            "improvement": {
                "flow": {"before": 15.0, "after": 15.0, "percent": 0.0},
                "efficiency": {"before": 0.94, "after": 0.95, "percent": 1.06},
                "pressure_ratio": {"before": 1.5, "after": 1.5, "percent": 0.0},
            },
            "algorithm_used": "de",
            "total_generations": 3,
        }

    optimization_json = json.dumps(
        {"algorithm": "de", "efficiency_target": "maximize"},
        ensure_ascii=False,
    )
    monkeypatch.setattr(optimization, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        optimization,
        "track_llm_call",
        lambda *_args, **_kwargs: AIMessage(content=optimization_json),
    )
    monkeypatch.setattr(optimization, "_extract_version_info", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(optimization, "invoke_registered_tool", fake_optimization_tool)

    simulation_calls = []

    def fake_simulation_tool(_component, tool_name, payload, *, state):
        del state
        if tool_name == "cfd_status_check_tool":
            return {
                "status": "success",
                "all_schemes": {
                    index: {"completed_steps": [], "ready_for": ["geometry"]}
                    for index in range(1, 6)
                },
            }
        assert tool_name == "cfd_simulation_tool"
        simulation_calls.append(payload)
        return {
            "status": "success",
            "completed_steps": ["geometry", "mesh_pre", "solve", "post"],
            "results": {},
            "message": "fake CFD completed",
        }

    simulation_json = json.dumps(
        {
            "analysis_types": ["cfd"],
            "scheme_indices": [1],
            "target_tasks": {"cfd": "cfd_visualization"},
            "reason": "fake solver contract",
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(simulation, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        simulation,
        "track_llm_call",
        lambda *_args, **_kwargs: AIMessage(content=simulation_json),
    )
    monkeypatch.setattr(simulation, "_extract_version_info", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(simulation, "invoke_registered_tool", fake_simulation_tool)

    with container.agent_execution_scope(
        session_id=session_id,
        execution_id="task_20260722_082500",
        turn_id=turn_id,
        progress_sink=_Progress(),
    ):
        memory = get_memory()
        memory.record_design_task(
            performance_targets={"flow_rate": 15.0, "efficiency": 0.85, "pressure_ratio": 1.5},
            generated_schemes=[
                design_params[f"第{index}个设计结果"] for index in range(1, 6)
            ],
            top_k=5,
            batch_size=5,
            timesteps=10,
            task_id=task_id,
            design_ref=design_result.data["design_ref"],
        )

        state["user_input"] = "可视化效率最高的方案"
        state["original_user_input"] = state["user_input"]
        state = visualization.visualization_expert_node(state)
        assert state["selected_scheme_indices"] == [3]
        assert visual_calls[0][1][1] == [3]

        state["user_input"] = "进一步用DE算法进行优化"
        state["original_user_input"] = state["user_input"]
        state = optimization.optimization_expert_node(state)
        assert len(optimization_calls) == 1
        assert state["optimization_result"]["scheme_idx"] == 3
        assert state["optimization_result"]["version"] == 2
        assert state["active_design_ref"]["schemes"][0]["scheme_index"] == 3
        assert state["active_design_ref"]["schemes"][0]["design_version"] == 2
        assert memory.get_current_scheme_version(task_id, 3) == 2

        state["user_input"] = "最后对优化后的方案进行CFD验证"
        state["original_user_input"] = state["user_input"]
        state = simulation.simulation_expert_node(state)

    assert len(simulation_calls) == 1
    assert simulation_calls[0]["task_id"] == task_id
    assert simulation_calls[0]["scheme_index"] == 3
    assert simulation_calls[0]["version"] == 2
    assert Path(simulation_calls[0]["csv_path"]).name == "scheme3_v2.csv"
    assert state["simulation_scheme_indices"] == [3]


def test_evaluated_performance_uses_checkpoint_safe_scheme_keys(tmp_path):
    state = {}
    result = {
        "第1个设计性能结果": {
            "mass flow rate（预测流量[kg/s]）": 15.0,
            "isentropic efficiency（预测等熵效率[-]）": 0.864,
            "total pressure ratio（预测总压比[-]）": 1.5,
        }
    }

    performance = record_evaluated_performance(state, [4], result)

    assert performance == {
        "4": {
            "flow_rate": 15.0,
            "efficiency": 0.864,
            "pressure_ratio": 1.5,
        }
    }
    codec = CheckpointCodec(tmp_path)
    assert codec.loads(codec.dumps(state)) == state
