"""压气机跨部件任务计划投影（PLAN.md Phase 7，从 component_expert 原样下移）。

``compressor_cross_component_plan`` 将规范压气机 planner 的任务序列投影为跨部件
动作；``parse_task_sequence``/``task_base_type``（仍位于 agents/compressor/planning）
经参数注入，避免 planning 反向依赖 legacy agents。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any


def compressor_cross_component_plan(
    text: str,
    *,
    parse_task_sequence: Callable[..., Any],
    task_base_type: Callable[[str], str],
) -> list[str]:
    """Project the canonical compressor planner into cross-component actions."""

    normalized = parse_task_sequence(text, None, None)
    tasks = list(normalized.get("tasks") or [])
    subtypes = normalized.get("task_subtypes")
    subtypes = subtypes if isinstance(subtypes, Mapping) else {}
    actions: list[str] = []
    for task_id in tasks:
        task_id = str(task_id)
        task_type = task_base_type(task_id)
        subtype = str(subtypes.get(task_id) or "")
        action = (
            subtype
            if task_type == "simulate"
            and subtype in {"structural", "characteristic", "postprocess"}
            else "simulate" if task_type == "simulate" else task_type
        )
        if action != "chat" and action not in actions:
            actions.append(action)
    return actions


__all__ = ["compressor_cross_component_plan"]
