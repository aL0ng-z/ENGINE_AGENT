"""把 ToolRegistry 的 TaskResult 无损映射为 StageOutcome（PLAN.md Phase 3）。

``RegistryComponentExecutor`` 经过正式调用入口接收 ``TaskResult``，
再按 :mod:`engine_agent.core.workflow.status_policy` 的唯一映射转成
``StageOutcome``：不调用 ``task_result_to_legacy_payload``、不要求工程 handler
在 ``data`` 中重复写 status、保留 ``message``/``data``/``artifacts``。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine_agent.core.results import TaskResult
from engine_agent.core.workflow.model import Action, ComponentId, StageOutcome
from engine_agent.core.workflow.status_policy import task_status_to_stage_status
from engine_agent.tooling.adapters.request_execution import RequestToolExecution


class RegistryComponentExecutor:
    """Map a ``ToolRegistry`` invocation to a ``StageOutcome`` without flattening.

    组件差异通过注册与策略对象解决，不在此处写 ``if component == ...``。
    ``component_id``/``action``/``stage_id`` 由调用方（应用用例或计划编译器）
    提供，本执行器只做调用与无损映射。
    """

    __slots__ = ("_request_execution",)

    def __init__(self, request_execution: RequestToolExecution) -> None:
        self._request_execution = request_execution

    def execute(
        self,
        *,
        stage_id: str,
        component: ComponentId,
        action: Action,
        tool_name: str,
        payload: Mapping[str, Any],
        state: Mapping[str, Any] | None = None,
    ) -> StageOutcome:
        result = self._request_execution.invoke_tool(
            str(component.value) if hasattr(component, "value") else str(component),
            tool_name,
            payload,
            state=state,
        )
        return _result_to_outcome(stage_id, component, action, result)


def _result_to_outcome(
    stage_id: str,
    component: ComponentId,
    action: Action,
    result: TaskResult,
) -> StageOutcome:
    return StageOutcome(
        stage_id=stage_id,
        component=component,
        action=action,
        status=task_status_to_stage_status(result.status),
        message=result.message,
        data=result.data,
        artifacts=result.artifacts,
    )


__all__ = ["RegistryComponentExecutor"]
