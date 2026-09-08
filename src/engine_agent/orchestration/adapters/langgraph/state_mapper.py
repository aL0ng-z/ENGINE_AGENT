"""旧 state ↔ 显式应用上下文映射（PLAN.md Phase 5A 最小版）。

入口把总体独立设计调用链需要的旧 state 字段映射为显式参数；应用用例
不接受完整 ``MultiAgentState``。每个阶段结束后由 ``LegacyStateMapper``
在 adapter/projection 边界写回旧 state 字段，不修改真实 StageOutcome 状态。
本阶段只覆盖迁移链路使用的字段；Phase 8 再收敛其余全局字段。
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from engine_agent.core.workflow.model import StageOutcome
from engine_agent.core.immutable import thaw


class LegacyStateMapper:
    """Map ``MultiAgentState`` projections to/from application contexts.

    ``to_execution_scope`` 提取只读快照供应用层使用；``apply_stage_outcome``
    把一个阶段结果写回旧 state（component_state、component_workspaces、
    run_id、selected_scheme_indices 等），保留旧字段合同。
    """

    __slots__ = ("_state",)

    def __init__(self, state: dict[str, Any]):
        self._state = state

    def stage_started(self, stage, context) -> None:
        pass

    def stage_finished(self, stage, outcome, context) -> None:
        """只写兼容 DTO；工具 checkpoint 继续由 RequestToolExecution 保存。"""
        self._state["component_workspaces"] = thaw(context.scope.workspace_snapshot)
        if self._state.get("component_id") == stage.component.value:
            workspace = self._state["component_workspaces"].get(stage.component.value, {})
            self._state["component_state"] = workspace.get("component_state", {})
            if "design_params" in workspace:
                self._state["design_params"] = workspace["design_params"]

    @staticmethod
    def to_execution_scope(
        state: Mapping[str, Any],
        *,
        component_id: str,
    ) -> dict[str, Any]:
        """Return the read-only scope fields an application use case may read."""

        return {
            "session_id": str(state.get("session_id") or ""),
            "turn_id": str(state.get("turn_id") or ""),
            "execution_id": str(state.get("execution_id") or ""),
            "language": str(state.get("language") or "zh"),
            "planning_mode": str(state.get("planning_mode") or "deep"),
            "full_access_mode": bool(state.get("full_access_mode", False)),
            "workspace_snapshot": deepcopy(dict(state.get("component_workspaces") or {})),
            "component_id": component_id,
        }

    @staticmethod
    def component_state_for(
        state: Mapping[str, Any],
        component_id: str,
    ) -> dict[str, Any]:
        workspaces = state.get("component_workspaces") or {}
        workspace = workspaces.get(component_id, {}) if isinstance(workspaces, Mapping) else {}
        component_state = workspace.get("component_state") if isinstance(workspace, Mapping) else {}
        return deepcopy(dict(component_state or {}))

    @staticmethod
    def apply_stage_outcome(
        state: dict[str, Any],
        component_id: str,
        component_state: Mapping[str, Any],
        outcome: StageOutcome,
        *,
        workspaces: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a new state dict with the stage outcome projected back.

        不修改真实 StageOutcome.status；只投影旧字段（component_state、
        component_workspaces、run_id、selected_scheme_indices 等）。
        """

        new_state = deepcopy(dict(state))
        new_state["component_id"] = component_id
        workspaces = deepcopy(dict(workspaces or new_state.get("component_workspaces") or {}))
        workspace = deepcopy(dict(workspaces.get(component_id) or {}))
        workspace["component_state"] = deepcopy(dict(component_state))
        workspaces[component_id] = workspace
        new_state["component_workspaces"] = workspaces
        data = thaw(outcome.data)
        run_id = data.get("run_id")
        if isinstance(run_id, str) and run_id:
            new_state.setdefault("run_id", run_id)
        selected = data.get("selected_scheme_index")
        if isinstance(selected, int):
            new_state["selected_scheme_indices"] = [selected]
        return new_state


__all__ = ["LegacyStateMapper"]
