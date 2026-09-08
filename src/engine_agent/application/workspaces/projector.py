"""工作区投影器：把阶段结果写回共享工作区快照（PLAN.md Phase 5A 最小版）。

原样提取 ``component_expert._component_stage_workspace_update`` 的总体投影
语义：组件 state 深拷贝、design_params/performance_targets 派生。copy-on-write，
不原地修改传入 mapping。后续部件迁移复用同一接口。
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any
from engine_agent.core.immutable import thaw

from engine_agent.application.workspaces.model import completed_stage_projection
from engine_agent.core.workflow.model import StageOutcome


class WorkspaceProjector:
    """把 ``StageOutcome.data`` 投影到组件工作区快照。

    应用执行器通过本类把阶段结果立即写回工作区，使下游 resolver 能读取
    更新后的状态，而非只在整条流水线结束时写回。
    """

    __slots__ = ()

    def apply(
        self,
        component_id: str,
        component_state: Mapping[str, Any],
        outcome: StageOutcome,
        component_workspaces: Mapping[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return ``(new_workspaces, workspace_update)`` for one stage outcome."""

        workspaces = deepcopy(dict(component_workspaces or {}))
        workspace = deepcopy(dict(workspaces.get(component_id) or {}))
        merged_state = deepcopy(dict(component_state))
        data = thaw(outcome.data)
        # 工具返回的设计参数与目标直接合并进 component_state（旧语义）。
        merged_state.update({k: v for k, v in data.items() if k != "error"})
        workspace["component_state"] = merged_state
        design_params = merged_state.get("design_params")
        if isinstance(design_params, Mapping):
            workspace["design_params"] = deepcopy(dict(design_params))
        target = merged_state.get("target")
        if isinstance(target, Mapping):
            workspace["performance_targets"] = deepcopy(dict(target))
        workspaces[component_id] = workspace
        return workspaces, completed_stage_projection(component_id, merged_state)


__all__ = ["WorkspaceProjector"]
