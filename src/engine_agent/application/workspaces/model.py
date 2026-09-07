"""工作区快照模型（PLAN.md Phase 5A 最小版）。

只覆盖总体独立设计调用链使用的字段；Phase 8 再收敛其余全局字段。
copy-on-write：所有更新返回新 dict，不原地修改传入 mapping。
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any


def workspace_snapshot(
    component_workspaces: Mapping[str, Any] | None,
    component_id: str,
) -> dict[str, Any]:
    """Return a detached copy of one component workspace."""

    workspaces = component_workspaces or {}
    workspace = workspaces.get(component_id)
    if not isinstance(workspace, Mapping):
        return {}
    return deepcopy(dict(workspace))


def merge_component_workspace(
    component_workspaces: Mapping[str, Any] | None,
    component_id: str,
    component_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Return new component workspaces with ``component_id`` state replaced.

    旧 workspace 其余键（design_params、performance_targets 等投影）由
    ``WorkspaceProjector`` 依据阶段结果补充；此处只做 state 替换。
    """

    workspaces = deepcopy(dict(component_workspaces or {}))
    workspaces[component_id] = {"component_state": deepcopy(dict(component_state))}
    return workspaces


def completed_stage_projection(
    component_id: str,
    component_state: Mapping[str, Any],
) -> dict[str, Any]:
    """投影一个已完成阶段对 Web 工作区的增量（与旧事件 payload 字段一致）。"""

    snapshot = deepcopy(dict(component_state))
    design_params = snapshot.get("design_params")
    projection: dict[str, Any] = {
        "component_id": component_id,
        "component_state": snapshot,
        "design_params": (
            deepcopy(dict(design_params)) if isinstance(design_params, Mapping) else None
        ),
    }
    return projection


__all__ = [
    "completed_stage_projection",
    "merge_component_workspace",
    "workspace_snapshot",
]
