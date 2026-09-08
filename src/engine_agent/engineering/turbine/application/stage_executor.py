"""涡轮阶段执行器（PLAN.md Phase 5D）。

把涡轮 ``StageSpec`` 解析为对应工具 payload，经 ``RequestToolExecution``
正式入口调用，返回无损 ``StageOutcome``。方案选择与边界确认由调用方在
节点边界保持（Phase 7）；partial/STOPPED 等真实状态不丢失。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from engine_agent.application.ports.component_executor import StageExecutionContext
from engine_agent.application.ports.tool_invoker import ToolInvoker
from engine_agent.core.immutable import thaw
from engine_agent.core.workflow.model import (
    Action,
    ComponentId,
    StageSpec,
    StageOutcome,
    StageStatus,
)
from engine_agent.core.workflow.status_policy import task_result_to_stage_outcome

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


class TurbineStageExecutor:
    supported_actions = frozenset(_TOOL_BY_ACTION)

    def __init__(self, tools: ToolInvoker):
        self._tools = tools

    def execute(
        self, stage: StageSpec, context: StageExecutionContext, resolved_payload: Mapping[str, Any]
    ) -> StageOutcome:
        if stage.component is not ComponentId.TURBINE:
            raise ValueError("executor component identity mismatch")
        if stage.action not in _TOOL_BY_ACTION:
            return StageOutcome(
                stage.stage_id,
                stage.component,
                stage.action,
                StageStatus.FAILED,
                message=f"unsupported turbine action: {stage.action}",
            )
        result = self._tools.invoke(
            "turbine", _TOOL_BY_ACTION[stage.action], resolved_payload, scope=context.scope
        )
        return task_result_to_stage_outcome(stage, result)


class TurbineStageInputResolver:
    def resolve(self, stage: StageSpec, context: StageExecutionContext) -> Mapping[str, Any]:
        payload = thaw(stage.parameters)
        if stage.action is Action.DESIGN:
            payload = {"batch_size": 200, "sampling_steps": 200, "seed": 42, **payload}
        return payload


__all__ = ["TurbineStageExecutor", "TurbineStageInputResolver"]
