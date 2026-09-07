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

from engine_agent.core.results import TaskResult
from engine_agent.core.workflow.model import Action, ComponentId, StageOutcome
from engine_agent.core.workflow.status_policy import task_status_to_stage_status
from engine_agent.tooling.adapters.request_execution import RequestToolExecution

_TOOL_BY_ACTION = {
    Action.DESIGN: "combustion_design_tool",
    Action.VISUALIZE: "combustion_visualization_tool",
    Action.SIMULATE: "combustion_simulation_tool",
    Action.STATUS: "combustion_status_check_tool",
    Action.STOP: "combustion_solve_stop_tool",
}
_STAGE_ID_BY_ACTION = {
    Action.DESIGN: "combustion.design",
    Action.VISUALIZE: "combustion.visualization",
    Action.SIMULATE: "combustion.cfd",
    Action.STATUS: "combustion.status",
    Action.STOP: "combustion.stop",
}


class CombustionStageExecutor:
    """燃烧室阶段执行器：五动作统一经正式入口，RUNNING/PENDING/STOPPED 不丢失。"""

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
                component=ComponentId.COMBUSTION,
                action=stage.action,
                status=__import__(
                    "engine_agent.core.workflow.model", fromlist=["StageStatus"]
                ).StageStatus.FAILED,
                message=f"unsupported combustion action: {stage.action}",
            )
        result = self._request_execution.invoke_tool(
            "combustion",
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
            "combustion",
            "combustion_design_tool",
            {**target, "candidate_count": candidate_count},
            state=state,
        )
        return _to_outcome(Action.DESIGN, result)

    def execute_simulation(
        self,
        *,
        payload: Mapping[str, Any],
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        result = self._request_execution.invoke_tool(
            "combustion",
            "combustion_simulation_tool",
            dict(payload),
            state=state,
        )
        return _to_outcome(Action.SIMULATE, result)

    def execute_status(
        self,
        *,
        run_id: str,
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        result = self._request_execution.invoke_tool(
            "combustion",
            "combustion_status_check_tool",
            {"run_id": run_id},
            state=state,
        )
        return _to_outcome(Action.STATUS, result)

    def execute_stop(
        self,
        *,
        run_id: str,
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        result = self._request_execution.invoke_tool(
            "combustion",
            "combustion_solve_stop_tool",
            {"run_id": run_id},
            state=state,
        )
        return _to_outcome(Action.STOP, result)


def _to_outcome(action: Action, result: TaskResult) -> StageOutcome:
    return StageOutcome(
        stage_id=_STAGE_ID_BY_ACTION.get(action, "combustion"),
        component=ComponentId.COMBUSTION,
        action=action,
        status=task_status_to_stage_status(result.status),
        message=result.message,
        data=dict(result.data),
        artifacts=dict(result.artifacts),
    )


__all__ = ["CombustionStageExecutor"]
