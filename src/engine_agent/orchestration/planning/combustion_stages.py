"""燃烧室阶段执行器（PLAN.md Phase 5C）。

把燃烧室 ``StageSpec`` 解析为对应工具 payload，经
``RequestToolExecution`` 正式入口调用，返回无损 ``StageOutcome``。
真实状态（RUNNING/PENDING/STOPPED）由 StageOutcome.status 完整保留；
公开 phase 与是否继续由 ``LegacyExecutionPolicy`` 决定，不在此处丢失
或映射为成功。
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
    Action.DESIGN: "combustion_design_tool",
    Action.VISUALIZE: "combustion_visualization_tool",
    Action.SIMULATE: "combustion_simulation_tool",
    Action.STATUS: "combustion_status_check_tool",
    Action.STOP: "combustion_solve_stop_tool",
}


class CombustionStageExecutor:
    supported_actions = frozenset(_TOOL_BY_ACTION)

    def __init__(self, tools: ToolInvoker):
        self._tools = tools

    def execute(
        self, stage: StageSpec, context: StageExecutionContext, resolved_payload: Mapping[str, Any]
    ) -> StageOutcome:
        if stage.component is not ComponentId.COMBUSTION:
            raise ValueError("executor component identity mismatch")
        if stage.action not in _TOOL_BY_ACTION:
            return StageOutcome(
                stage.stage_id,
                stage.component,
                stage.action,
                StageStatus.FAILED,
                message=f"unsupported combustion action: {stage.action}",
            )
        result = self._tools.invoke(
            "combustion", _TOOL_BY_ACTION[stage.action], resolved_payload, scope=context.scope
        )
        return task_result_to_stage_outcome(stage, result)


class CombustionStageInputResolver:
    def resolve(self, stage: StageSpec, context: StageExecutionContext) -> Mapping[str, Any]:
        payload = thaw(stage.parameters)
        return payload


__all__ = ["CombustionStageExecutor", "CombustionStageInputResolver"]
