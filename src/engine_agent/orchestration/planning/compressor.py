"""压气机跨部件任务计划投影（PLAN.md Phase 7，从 component_expert 原样下移）。

``compressor_cross_component_plan`` 将规范压气机 planner 的任务序列投影为跨部件
动作；``parse_task_sequence``/``task_base_type``（仍位于 agents/compressor/planning）
经参数注入，避免 planning 反向依赖 legacy agents。
"""

from __future__ import annotations

from engine_agent.core.workflow.model import Action, ComponentId, ExecutionPlan, StageSpec
from engine_agent.orchestration.planning.compressor_rules import task_base_type as _task_base_type


def compressor_execution_plan(tasks, subtypes=None, request_text=""):
    """将既有任务实例队列编译为共享计划，保留 task ID 与顺序。"""
    subtypes = subtypes or {}
    stages = []
    for index, task_id in enumerate(tasks):
        base = _task_base_type(task_id)
        subtype = subtypes.get(task_id)
        action = (
            subtype
            if base == "simulate" and subtype in {"structural", "characteristic", "postprocess"}
            else base
        )
        stages.append(
            StageSpec(
                task_id,
                ComponentId.COMPRESSOR,
                Action(action),
                request_text,
                metadata={
                    "task_id": task_id,
                    "task_type": base,
                    "subtype": subtype,
                    "task_index": index + 1,
                    "total_tasks": len(tasks),
                },
            )
        )
    return ExecutionPlan(stages=tuple(stages))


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
