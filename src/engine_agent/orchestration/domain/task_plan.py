"""任务计划领域模型：动作到任务实例合同的原语义投影（PLAN.md Phase 4）。

``_ACTION_TASK_CONTRACT``/``_normalized_component_tasks`` 从
``agents/component_expert.py`` 原样下移；不改变 subtype、task_id 编号规则。
"""

from __future__ import annotations

from typing import Mapping

ACTION_TASK_CONTRACT: Mapping[str, tuple[str, str | None]] = {
    "design": ("design", None),
    "evaluate": ("evaluate", None),
    "report": ("evaluate", "report"),
    "optimize": ("optimize", None),
    "visualize": ("visualize", None),
    "simulate": ("simulate", "cfd"),
    "characteristic": ("simulate", "characteristic"),
    "weak_coupling": ("simulate", "weak_coupling"),
    "structural": ("simulate", "structural"),
    "postprocess": ("simulate", "postprocess"),
    "integrated": ("simulate", "integrated"),
    "multi_component": ("simulate", "multi_component"),
    "status": ("simulate", "status"),
    "stop": ("simulate", "stop"),
    "chat": ("chat", None),
}


def component_task_contract(action: str) -> tuple[str, str | None]:
    return ACTION_TASK_CONTRACT.get(action, ("chat", None))


def normalized_component_tasks(
    actions: list[str],
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Project component actions onto the compressor task-instance contract."""

    counts: dict[str, int] = {}
    task_ids: list[str] = []
    task_subtypes: dict[str, str] = {}
    actions_by_task_id: dict[str, str] = {}
    for action in actions:
        task_type, subtype = component_task_contract(action)
        counts[task_type] = counts.get(task_type, 0) + 1
        count = counts[task_type]
        task_id = task_type if count == 1 else f"{task_type}_{count}"
        task_ids.append(task_id)
        actions_by_task_id[task_id] = action
        if subtype:
            task_subtypes[task_id] = subtype
    return task_ids, task_subtypes, actions_by_task_id


__all__ = [
    "ACTION_TASK_CONTRACT",
    "component_task_contract",
    "normalized_component_tasks",
]
