"""TurbineStageExecutor 合同：动作路由、66D 评估与真实状态保留（PLAN.md 5D）。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.core.workflow.model import Action, ComponentId, StageSpec
from engine_agent.engineering.turbine.application.stage_executor import (
    TurbineStageExecutor,
)
from engine_agent.tooling.adapters.request_execution import RequestToolExecution
from engine_agent.tooling.contracts import ExecutionContext, ToolSpec
from engine_agent.tooling.registry import ToolRegistry


from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.engineering.turbine.application.stage_executor import TurbineStageInputResolver


def _execute(request, *, stage=None, action=None, parameters=None, state=None, stage_id=None):
    stage = stage or StageSpec(
        stage_id or f"turbine.{action.value}",
        ComponentId.TURBINE,
        action,
        "test",
        parameters=parameters or {},
    )
    identity = request.context
    context = StageContextSnapshot(
        ExecutionScopeSnapshot(identity.session_id, identity.turn_id, identity.execution_id)
    )
    executor = TurbineStageExecutor(request.bind({} if state is None else state))
    payload = TurbineStageInputResolver().resolve(stage, context)
    return executor.execute(stage, context, payload)


class _Any(BaseModel):
    model_config = {"extra": "allow"}


def _registry_for(tool_name: str, status: TaskStatus, captured: dict[str, Any]) -> ToolRegistry:
    registry = ToolRegistry()

    def handler(payload: Any, context: Any) -> TaskResult:
        captured.update(payload.model_dump())
        return TaskResult(status, data={"run_id": "r_8888888888888888"})

    registry.register(
        ToolSpec(
            name=tool_name,
            component="turbine",
            capability="simulation",
            input_model=_Any,
            handler=handler,
        )
    )
    return registry


def _context() -> ExecutionContext:
    return ExecutionContext(
        session_id="session-turb",
        execution_id="task_20260906_turb",
        turn_id="turn-turb",
    )


def _stage(action: Action, parameters: dict[str, Any] | None = None) -> StageSpec:
    return StageSpec(
        stage_id=f"turbine.{action.value}",
        component=ComponentId.TURBINE,
        action=action,
        request_text="r",
        parameters=parameters or {},
    )


@pytest.mark.parametrize(
    "action, tool",
    [
        (Action.DESIGN, "turbine_design_tool"),
        (Action.EVALUATE, "turbine_performance_evaluation_tool"),
        (Action.OPTIMIZE, "turbine_optimization_tool"),
        (Action.VISUALIZE, "turbine_visualization_tool"),
        (Action.SIMULATE, "turbine_simulation_tool"),
        (Action.CHARACTERISTIC, "turbine_characteristic_line_tool"),
        (Action.STRUCTURAL, "turbine_structural_simulation_tool"),
        (Action.STATUS, "turbine_status_check_tool"),
        (Action.STOP, "turbine_solve_stop_tool"),
    ],
)
def test_each_action_routes_to_its_registered_tool(action, tool):
    captured: dict[str, Any] = {}
    request = RequestToolExecution(_registry_for(tool, TaskStatus.SUCCESS, captured), _context())
    outcome = _execute(request, stage=_stage(action))
    assert outcome.action is action
    # stage_id 与既有 _WHOLE_ENGINE_STAGE_ORDER 命名一致（evaluation/pipeline 等）。
    assert outcome.stage_id == f"turbine.{action.value}"


@pytest.mark.parametrize(
    "status",
    [
        TaskStatus.PENDING,
        TaskStatus.RUNNING,
        TaskStatus.SUCCESS,
        TaskStatus.PARTIAL,
        TaskStatus.ERROR,
        TaskStatus.STOPPED,
        TaskStatus.WAITING_FOR_USER,
    ],
)
def test_real_tool_statuses_are_preserved(status):
    captured: dict[str, Any] = {}
    request = RequestToolExecution(
        _registry_for("turbine_simulation_tool", status, captured), _context()
    )
    outcome = _execute(request, stage=_stage(Action.SIMULATE))
    from engine_agent.core.workflow.status_policy import task_status_to_stage_status

    assert outcome.status is task_status_to_stage_status(status)


def test_design_payload_matches_legacy_shape():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(
        _registry_for("turbine_design_tool", TaskStatus.SUCCESS, captured), _context()
    )
    _execute(
        request,
        action=Action.DESIGN,
        parameters={
            **(
                {
                    "mass_flow_kg_s": 0.8628,
                    "expansion_ratio": 2.073,
                    "isentropic_efficiency": 0.8743,
                }
            ),
            "candidate_count": 10,
        },
        state=None,
    )
    assert captured == {
        "mass_flow_kg_s": 0.8628,
        "expansion_ratio": 2.073,
        "isentropic_efficiency": 0.8743,
        "candidate_count": 10,
        "batch_size": 200,
        "sampling_steps": 200,
        "seed": 42,
    }


def test_evaluation_payload_carries_66d_vector():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(
        _registry_for("turbine_performance_evaluation_tool", TaskStatus.SUCCESS, captured),
        _context(),
    )
    params = [float(index) for index in range(66)]
    outcome = _execute(
        request,
        stage_id="turbine.evaluation",
        action=Action.EVALUATE,
        parameters={"params_66d": params},
        state=None,
    )
    assert captured == {"params_66d": params}
    assert outcome.action is Action.EVALUATE
    assert outcome.stage_id == "turbine.evaluation"


def test_unsupported_action_fails_without_tool_invocation():
    captured: dict[str, Any] = {}
    request = RequestToolExecution(
        _registry_for("turbine_design_tool", TaskStatus.SUCCESS, captured), _context()
    )
    outcome = _execute(request, stage=_stage(Action.CHAT))
    assert outcome.status.value == "failed"
    assert "unsupported turbine action" in outcome.message
    assert captured == {}
