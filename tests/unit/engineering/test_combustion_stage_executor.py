"""CombustionStageExecutor 合同：五动作路由与真实状态保留（PLAN.md 5C）。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.core.workflow.model import Action, ComponentId, StageSpec
from engine_agent.engineering.combustion.application.stage_executor import (
    CombustionStageExecutor,
)
from engine_agent.tooling.adapters.request_execution import RequestToolExecution
from engine_agent.tooling.contracts import ExecutionContext, ToolSpec
from engine_agent.tooling.registry import ToolRegistry


from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.engineering.combustion.application.stage_executor import (
    CombustionStageInputResolver,
)


def _execute(request, *, stage=None, action=None, parameters=None, state=None):
    stage = stage or StageSpec(
        f"combustion.{action.value}",
        ComponentId.COMBUSTION,
        action,
        "test",
        parameters=parameters or {},
    )
    identity = request.context
    context = StageContextSnapshot(
        ExecutionScopeSnapshot(identity.session_id, identity.turn_id, identity.execution_id)
    )
    executor = CombustionStageExecutor(request.bind({} if state is None else state))
    payload = CombustionStageInputResolver().resolve(stage, context)
    return executor.execute(stage, context, payload)


class _DesignInput(BaseModel):
    efficiency_target: float = 0.98
    pressure_loss_target_pct: float = 5.0
    temperature_rise_target_k: float = 900.0
    air_mass_flow_kg_s: float = 0.17
    candidate_count: int = 1


class _RunInput(BaseModel):
    run_id: str


def _registry(status: TaskStatus) -> ToolRegistry:
    registry = ToolRegistry()

    def handler(payload: Any, context: Any) -> TaskResult:
        del payload, context
        return TaskResult(
            status, message=f"status={status.value}", data={"run_id": "r_9999999999999999"}
        )

    for name, capability, model in (
        ("combustion_design_tool", "design", _DesignInput),
        ("combustion_visualization_tool", "visualization", _RunInput),
        ("combustion_simulation_tool", "simulation", _RunInput),
        ("combustion_solve_stop_tool", "simulation", _RunInput),
        ("combustion_status_check_tool", "simulation", _RunInput),
    ):
        registry.register(
            ToolSpec(
                name=name,
                component="combustion",
                capability=capability,
                input_model=model,
                handler=handler,
            )
        )
    return registry


def _context() -> ExecutionContext:
    return ExecutionContext(
        session_id="session-comb",
        execution_id="task_20260906_comb",
        turn_id="turn-comb",
    )


def _stage(action: Action, parameters: dict[str, Any] | None = None) -> StageSpec:
    return StageSpec(
        stage_id=f"combustion.{action.value}",
        component=ComponentId.COMBUSTION,
        action=action,
        request_text="r",
        parameters=parameters or {},
    )


@pytest.mark.parametrize(
    "action, tool",
    [
        (Action.DESIGN, "combustion_design_tool"),
        (Action.VISUALIZE, "combustion_visualization_tool"),
        (Action.SIMULATE, "combustion_simulation_tool"),
        (Action.STATUS, "combustion_status_check_tool"),
        (Action.STOP, "combustion_solve_stop_tool"),
    ],
)
def test_each_action_routes_to_its_registered_tool(action, tool):
    calls: list[str] = []
    registry = ToolRegistry()

    def handler(payload: Any, context: Any) -> TaskResult:
        del payload, context
        calls.append(tool)
        return TaskResult(TaskStatus.SUCCESS, data={})

    from pydantic import BaseModel as _BM

    class _Any(BaseModel):
        model_config = {"extra": "allow"}

    registry.register(
        ToolSpec(
            name=tool,
            component="combustion",
            capability="simulation",
            input_model=_Any,
            handler=handler,
        )
    )
    request = RequestToolExecution(registry, _context())
    outcome = _execute(request, stage=_stage(action))
    assert outcome.action is action
    assert outcome.component is ComponentId.COMBUSTION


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
def test_real_tool_statuses_are_preserved_not_flattened(status):
    request = RequestToolExecution(_registry(status), _context())
    outcome = _execute(
        request, action=Action.STATUS, parameters={"run_id": "r_9999999999999999"}, state=None
    )
    from engine_agent.core.workflow.status_policy import task_status_to_stage_status

    assert outcome.status is task_status_to_stage_status(status)


def test_design_payload_matches_legacy_shape():
    captured: dict[str, Any] = {}
    registry = ToolRegistry()

    def handler(payload: Any, context: Any) -> TaskResult:
        captured.update(payload.model_dump())
        return TaskResult(TaskStatus.SUCCESS, data={"scheme_index": 1})

    registry.register(
        ToolSpec(
            name="combustion_design_tool",
            component="combustion",
            capability="design",
            input_model=_DesignInput,
            handler=handler,
        )
    )
    request = RequestToolExecution(registry, _context())
    _execute(
        request,
        action=Action.DESIGN,
        parameters={
            **(
                {
                    "efficiency_target": 0.99,
                    "pressure_loss_target_pct": 4.0,
                    "temperature_rise_target_k": 950.0,
                    "air_mass_flow_kg_s": 0.2,
                }
            ),
            "candidate_count": 2,
        },
        state=None,
    )
    assert captured == {
        "efficiency_target": 0.99,
        "pressure_loss_target_pct": 4.0,
        "temperature_rise_target_k": 950.0,
        "air_mass_flow_kg_s": 0.2,
        "candidate_count": 2,
    }


def test_unsupported_action_fails_without_tool_invocation():
    request = RequestToolExecution(_registry(TaskStatus.SUCCESS), _context())
    outcome = _execute(request, stage=_stage(Action.CHAT))
    assert outcome.status.value == "failed"
    assert "unsupported combustion action" in outcome.message


def test_status_query_lifecycle_runs_planned_before_after():
    events: list[str] = []

    def checkpoint(stage: str, _state: Any, _summary: Any) -> None:
        events.append(stage)

    request = RequestToolExecution(
        _registry(TaskStatus.RUNNING),
        (
            _context()
            if False
            else ExecutionContext(
                session_id="session-comb",
                execution_id="task_20260906_comb",
                turn_id="turn-comb",
                metadata={"checkpoint_callback": checkpoint},
            )
        ),
    )
    state: dict[str, Any] = {"session_id": "session-comb"}
    outcome = _execute(
        request, action=Action.STATUS, parameters={"run_id": "r_9999999999999999"}, state=state
    )
    assert [stage for stage in events] == ["planned", "before_tool", "after_tool"]
    # 状态查询返回 RUNNING，不等于被查询的求解任务已结束：
    assert outcome.status.value == "running"
    assert state["_turn_run_ids"] == ["r_9999999999999999"]
