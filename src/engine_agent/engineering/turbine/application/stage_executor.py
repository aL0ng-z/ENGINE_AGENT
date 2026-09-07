"""涡轮阶段执行器（PLAN.md Phase 5D）。

把涡轮 ``StageSpec`` 解析为对应工具 payload，经 ``RequestToolExecution``
正式入口调用，返回无损 ``StageOutcome``。方案选择与边界确认由调用方在
节点边界保持（Phase 7）；partial/STOPPED 等真实状态不丢失。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine_agent.core.results import TaskResult
from engine_agent.core.workflow.model import Action, ComponentId, StageOutcome, StageStatus
from engine_agent.core.workflow.status_policy import task_status_to_stage_status
from engine_agent.tooling.adapters.request_execution import RequestToolExecution

_TOOL_BY_ACTION = {
    Action.DESIGN: "turbine_design_tool",
    Action.EVALUATE: "turbine_performance_evaluation_tool",
    Action.OPTIMIZE: "turbine_optimization_tool",
    Action.VISUALIZE: "turbine_visualization_tool",
    Action.SIMULATE: "turbine_simulation_tool",
    Action.CHARACTERISTIC: "turbine_characteristic_line_tool",
    Action.STRUCTURAL: "turbine_structural_simulation_tool",
    Action.STATUS: "turbine_status_check_tool",
    Action.STOP: "turbine_solve_stop_tool",
    Action.POSTPROCESS: "turbine_visualization_tool",
}
_STAGE_ID_BY_ACTION = {
    Action.DESIGN: "turbine.design",
    Action.EVALUATE: "turbine.evaluation",
    Action.OPTIMIZE: "turbine.optimization",
    Action.VISUALIZE: "turbine.visualization",
    Action.SIMULATE: "turbine.pipeline",
    Action.CHARACTERISTIC: "turbine.characteristic",
    Action.STRUCTURAL: "turbine.structural",
    Action.STATUS: "turbine.status",
    Action.STOP: "turbine.stop",
    Action.POSTPROCESS: "turbine.postprocess",
}


class TurbineStageExecutor:
    """涡轮阶段执行器：独立动作统一经正式入口，真实状态完整保留。"""

    __slots__ = ("_request_execution",)

    def __init__(self, request_execution: RequestToolExecution) -> None:
        self._request_execution = request_execution

    def execute(
        self,
        stage: Any,
        context: Any,
    ) -> StageOutcome:
        del context
        tool_name = _TOOL_BY_ACTION.get(stage.action)
        if tool_name is None:
            return StageOutcome(
                stage_id=stage.stage_id,
                component=ComponentId.TURBINE,
                action=stage.action,
                status=StageStatus.FAILED,
                message=f"unsupported turbine action: {stage.action}",
            )
        result = self._request_execution.invoke_tool(
            "turbine",
            tool_name,
            dict(stage.parameters),
            state=None,
        )
        return _to_outcome(stage.action, result)

    def execute_design(
        self,
        *,
        target: Mapping[str, Any],
        candidate_count: int,
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        result = self._request_execution.invoke_tool(
            "turbine",
            "turbine_design_tool",
            {
                **target,
                "candidate_count": candidate_count,
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": 42,
            },
            state=state,
        )
        return _to_outcome(Action.DESIGN, result)

    def execute_evaluation(
        self,
        *,
        params_66d: list[float],
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        result = self._request_execution.invoke_tool(
            "turbine",
            "turbine_performance_evaluation_tool",
            {"params_66d": params_66d},
            state=state,
        )
        return _to_outcome(Action.EVALUATE, result)


def _to_outcome(action: Action, result: TaskResult) -> StageOutcome:
    return StageOutcome(
        stage_id=_STAGE_ID_BY_ACTION.get(action, "turbine"),
        component=ComponentId.TURBINE,
        action=action,
        status=task_status_to_stage_status(result.status),
        message=result.message,
        data=dict(result.data),
        artifacts=dict(result.artifacts),
    )


__all__ = ["TurbineStageExecutor"]
