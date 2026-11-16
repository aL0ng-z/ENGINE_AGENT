"""PerformanceStageExecutor 合同：payload 与旧 _tool_request 分支逐字段一致。"""

from __future__ import annotations

from typing import Any, Mapping

import pytest
from pydantic import BaseModel

from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.core.workflow.model import Action, ComponentId, StageOutcome, StageSpec
from engine_agent.engineering.performance.application.stage_executor import (
    PerformanceStageExecutor,
)
from engine_agent.tooling.adapters.request_execution import RequestToolExecution
from engine_agent.tooling.contracts import ExecutionContext, ToolSpec
from engine_agent.tooling.registry import ToolRegistry


from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.engineering.performance.application.stage_executor import (
    PerformanceStageInputResolver,
)


def _execute(request, *, stage=None, action=None, parameters=None, state=None, stage_id=None):
    stage = stage or StageSpec(
        stage_id or f"performance.{action.value}",
        ComponentId.PERFORMANCE,
        action,
        "test",
        parameters=parameters or {},
    )
    identity = request.context
    context = StageContextSnapshot(
        ExecutionScopeSnapshot(identity.session_id, identity.turn_id, identity.execution_id)
    )
    executor = PerformanceStageExecutor(request.bind({} if state is None else state))
    payload = PerformanceStageInputResolver().resolve(stage, context)
    return executor.execute(stage, context, payload)


class OverallDesignInput(BaseModel):
    altitude_m: float = 10000.0
    mach: float = 0.8
    fuel_type: str = "RP3"
    target_thrust_n: float = 413.10980797848873
    compressor_inlet_actual_mass_flow_kg_s: float = 0.88
    candidate_count: int = 10
    top_k: int = 5
    batch_size: int = 200
    sampling_steps: int = 200
    seed: int = 20260830
    device: str | None = None


def _registry(captured: dict[str, Any]) -> ToolRegistry:
    registry = ToolRegistry()

    def handler(payload: Any, context: Any) -> TaskResult:
        captured["payload"] = payload.model_dump()
        captured["explicit_fields"] = payload.model_fields_set
        captured["context"] = context
        return TaskResult(
            TaskStatus.SUCCESS,
            message="总体多方案设计完成",
            data={
                "run_id": "r_3333333333333333",
                "candidates": [
                    {
                        "rank": 1,
                        "design_params": {"Compressor_pr": 4.6},
                        "performance": {"Actual_Thrust": 413.0},
                    },
                    {
                        "rank": 2,
                        "design_params": {"Compressor_pr": 4.7},
                        "performance": {"Actual_Thrust": 405.0},
                    },
                ],
            },
        )

    registry.register(
        ToolSpec(
            name="overall_design_tool",
            component="performance",
            capability="design",
            input_model=OverallDesignInput,
            handler=handler,
        )
    )
    return registry


def _context(metadata: Mapping[str, Any] | None = None) -> ExecutionContext:
    return ExecutionContext(
        session_id="session-perf-exec",
        execution_id="task_20260906_perf_exec",
        turn_id="turn-perf-exec",
        metadata=metadata,
    )


def test_design_payload_matches_legacy_tool_request_shape():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(_registry(captured), _context())
    target = {
        "altitude_m": 10000.0,
        "mach": 0.8,
        "fuel_type": "RP3",
        "target_thrust_n": 413.10980797848873,
        "compressor_inlet_actual_mass_flow_kg_s": 0.88,
    }
    outcome = _execute(
        request,
        action=Action.DESIGN,
        parameters={
            **(dict(target)),
            "candidate_count": 5,
            "generation_sequence": 2,
            "request_include_parameters": False,
        },
        state={"session_id": "session-perf-exec"},
    )

    payload = captured["payload"]
    # 与旧 _tool_request 分支逐字段对照（input_model 默认 device=None 不由执行器提供）。
    assert payload == {
        **target,
        "candidate_count": 5,
        "top_k": 1,
        "batch_size": 50,
        "sampling_steps": 100,
        "seed": 20260830,  # 替身schema默认；执行器不再指定种子。
        "device": None,
    }
    # 无损 StageOutcome。
    assert outcome.status.value == "success"
    assert outcome.component is ComponentId.PERFORMANCE
    assert outcome.action is Action.DESIGN
    data = dict(outcome.data)
    assert data["generation_sequence"] == 2
    assert "seed" not in captured["explicit_fields"]
    assert "generation_seed" not in data
    assert data["selected_scheme_index"] == 1
    assert data["active_design"]["rank"] == 1
    assert data["design_params"] == {"Compressor_pr": 4.6}
    assert data["performance"] == {"Actual_Thrust": 413.0}
    # rank=1 的候选标记 active；其余候选 active=False（旧语义）。
    assert data["candidates"][0]["active"] is True
    assert data["candidates"][1]["active"] is False


def test_component_executor_protocol_entry_resolves_stage_parameters():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(_registry(captured), _context())
    stage = StageSpec(
        stage_id="overall.design",
        component=ComponentId.PERFORMANCE,
        action=Action.DESIGN,
        request_text="生成5个总体方案",
        parameters={
            "altitude_m": 10000.0,
            "mach": 0.8,
            "fuel_type": "RP3",
            "target_thrust_n": 413.10980797848873,
            "compressor_inlet_actual_mass_flow_kg_s": 0.88,
            "candidate_count": 5,
            "generation_sequence": 1,
            "request_include_parameters": False,
        },
    )
    outcome = _execute(request, stage=stage)
    assert isinstance(outcome, StageOutcome)
    assert "seed" not in captured["explicit_fields"]
    assert outcome.stage_id == "overall.design"


def test_checkpoint_lifecycle_flows_through_the_formal_entry():
    captured: dict[str, Any] = {}
    events: list[tuple[str, dict[str, Any]]] = []

    def checkpoint(stage: str, _state: Mapping[str, Any], summary: Mapping[str, str]) -> None:
        events.append((stage, dict(summary)))

    request = RequestToolExecution(
        _registry(captured),
        _context({"checkpoint_callback": checkpoint}),
    )
    state = {"session_id": "session-perf-exec"}
    _execute(
        request,
        action=Action.DESIGN,
        parameters={
            **(
                {
                    "altitude_m": 10000.0,
                    "mach": 0.8,
                    "fuel_type": "RP3",
                    "target_thrust_n": 413.10980797848873,
                    "compressor_inlet_actual_mass_flow_kg_s": 0.88,
                }
            ),
            "candidate_count": 5,
            "generation_sequence": 1,
            "request_include_parameters": False,
        },
        state=state,
    )
    assert [stage for stage, _ in events] == ["planned", "before_tool", "after_tool"]
    assert events[-1][1] == {
        "tool": "performance/overall_design_tool",
        "status": "success",
    }
    assert state["_turn_run_ids"] == ["r_3333333333333333"]


def _multi_tool_registry(captured: dict[str, Any]) -> ToolRegistry:
    registry = ToolRegistry()

    def make_handler(tool_name: str, capability: str, input_model: type[BaseModel]):
        def handler(payload: Any, context: Any) -> TaskResult:
            captured[tool_name] = payload.model_dump()
            return TaskResult(
                TaskStatus.SUCCESS,
                message=f"{tool_name} done",
                data={"run_id": f"r_{'a' * 16}", "tool": tool_name},
            )

        registry.register(
            ToolSpec(
                name=tool_name,
                component="performance",
                capability=capability,
                input_model=input_model,
                handler=handler,
            )
        )

    class OverallVisualizationInput(BaseModel):
        overall_run_id: str
        overall_scheme_index: int = 1
        compressor_json_artifact_id: str
        combustion_json_artifact_id: str
        turbine_json_artifact_id: str
        compressor_image_artifact_id: str
        combustion_image_artifact_id: str
        turbine_image_artifact_id: str

    class OverallWeakCouplingInput(BaseModel):
        overall_run_id: str
        candidate_id: int = 1
        altitude_m: float
        mach: float
        shaft_speed_rpm: float
        control_steps: int = 5

    class OverallPipelineSummaryInput(BaseModel):
        component_performance: dict[str, Any] = {}

    make_handler("overall_visualization_tool", "visualization", OverallVisualizationInput)
    make_handler("overall_weak_coupling_tool", "simulation", OverallWeakCouplingInput)
    make_handler("overall_pipeline_summary_tool", "simulation", OverallPipelineSummaryInput)
    return registry


def test_visualize_routes_to_overall_visualization_tool():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(_multi_tool_registry(captured), _context())
    payload = {
        "overall_run_id": "r_4444444444444444",
        "overall_scheme_index": 1,
        "compressor_json_artifact_id": "a_1111111111111111",
        "combustion_json_artifact_id": "a_2222222222222222",
        "turbine_json_artifact_id": "a_3333333333333333",
        "compressor_image_artifact_id": "a_4444444444444444",
        "combustion_image_artifact_id": "a_5555555555555555",
        "turbine_image_artifact_id": "a_6666666666666666",
    }
    outcome = _execute(
        request,
        stage_id="overall.visualization",
        action=Action.VISUALIZE,
        parameters=payload,
        state={"session_id": "session-perf-exec"},
    )
    assert outcome.stage_id == "overall.visualization"
    assert outcome.action is Action.VISUALIZE
    assert captured["overall_visualization_tool"]["overall_run_id"] == "r_4444444444444444"


def test_weak_coupling_routes_to_overall_weak_coupling_tool():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(_multi_tool_registry(captured), _context())
    payload = {
        "overall_run_id": "r_4444444444444444",
        "candidate_id": 1,
        "altitude_m": 10000.0,
        "mach": 0.8,
        "shaft_speed_rpm": 61000.0,
        "control_steps": 5,
    }
    outcome = _execute(
        request,
        stage_id="overall.weak_coupling",
        action=Action.SIMULATE,
        parameters=payload,
        state=None,
    )
    assert outcome.stage_id == "overall.weak_coupling"
    assert outcome.action is Action.SIMULATE
    assert captured["overall_weak_coupling_tool"]["control_steps"] == 5


def test_pipeline_summary_routes_to_summary_tool():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(_multi_tool_registry(captured), _context())
    outcome = _execute(
        request,
        stage_id="overall.summary",
        action=Action.REPORT,
        parameters={"component_performance": {"overall": {"Actual_Thrust": 413.0}}},
        state=None,
    )
    assert outcome.stage_id == "overall.summary"
    assert outcome.action is Action.REPORT
    assert captured["overall_pipeline_summary_tool"]["component_performance"] == {
        "overall": {"Actual_Thrust": 413.0}
    }


def test_protocol_entry_routes_each_action_to_its_tool():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(_multi_tool_registry(captured), _context())
    stage = StageSpec(
        stage_id="overall.visualization",
        component=ComponentId.PERFORMANCE,
        action=Action.VISUALIZE,
        request_text="装配整机几何",
        parameters={
            "overall_run_id": "r_4444444444444444",
            "overall_scheme_index": 1,
            "compressor_json_artifact_id": "a_1111111111111111",
            "combustion_json_artifact_id": "a_2222222222222222",
            "turbine_json_artifact_id": "a_3333333333333333",
            "compressor_image_artifact_id": "a_4444444444444444",
            "combustion_image_artifact_id": "a_5555555555555555",
            "turbine_image_artifact_id": "a_6666666666666666",
        },
    )
    outcome = _execute(request, stage=stage)
    assert outcome.stage_id == "overall.visualization"
    assert "overall_visualization_tool" in captured
