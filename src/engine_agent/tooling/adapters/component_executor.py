"""把 ToolRegistry 的 TaskResult 无损映射为 StageOutcome（PLAN.md Phase 3）。

``RegistryComponentExecutor`` 经过正式调用入口接收 ``TaskResult``，
再按 :mod:`engine_agent.core.workflow.status_policy` 的唯一映射转成
``StageOutcome``：不调用 ``task_result_to_legacy_payload``、不要求工程 handler
在 ``data`` 中重复写 status、保留 ``message``/``data``/``artifacts``。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from engine_agent.application.ports.component_executor import StageExecutionContext
from engine_agent.application.ports.tool_invoker import ToolInvoker
from engine_agent.core.workflow.model import StageSpec, StageOutcome
from engine_agent.core.workflow.status_policy import task_result_to_stage_outcome


class RegistryComponentExecutor:
    def __init__(self, tools: ToolInvoker):
        self._tools = tools

    def execute(
        self, stage: StageSpec, context: StageExecutionContext, resolved_payload: Mapping[str, Any]
    ) -> StageOutcome:
        tool_name = stage.metadata.get("tool_name")
        if not isinstance(tool_name, str) or not tool_name:
            raise ValueError("registry stage requires an explicit tool_name")
        result = self._tools.invoke(
            stage.component.value, tool_name, resolved_payload, scope=context.scope
        )
        return task_result_to_stage_outcome(stage, result)


__all__ = ["RegistryComponentExecutor"]
