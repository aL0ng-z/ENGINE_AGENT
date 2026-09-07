"""跨部件计划执行用例（PLAN.md Phase 6A）。

复用 Phase 5A 边界执行跨部件阶段序列。既有的 full access 前置、逐阶段
workspace 写回、失败即停止语义原样保留。计划编译（stage plan + task
投影）由装配层注入——application 不导入 orchestration（依赖规则：
application 位于 orchestration 之下）；child 组件执行经注入的
``ComponentStageDispatcher``（迁移期由旧节点边界提供）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

SolverActions = frozenset({"simulate", "structural", "characteristic"})


class ExecuteCrossComponentPlan:
    """执行跨部件计划：顺序、失败停止、workspace 写回与 full access 前置。

    注入合同：
    - ``stage_planner(request_text) -> list[stage]``：每项含
      ``component_id``/``action``/``request_text``/``task_id``/``task_type``/
      ``task_subtypes``（整体投影一次）/``subtype``。
    - ``dispatcher(**kwargs)``：执行单个组件动作，返回 child 结果 dict。
    - ``workspace_writer(**kwargs)``：把阶段结果写回共享工作区。
    - ``event_sink(payload)``：task_result 事件。
    """

    __slots__ = (
        "_stage_planner",
        "_dispatcher",
        "_workspace_writer",
        "_event_sink",
    )

    def __init__(
        self,
        *,
        stage_planner: Callable[[str], list[dict[str, Any]]],
        dispatcher: Callable[..., Any],
        workspace_writer: Callable[..., Any],
        event_sink: Callable[..., Any] | None = None,
    ) -> None:
        self._stage_planner = stage_planner
        self._dispatcher = dispatcher
        self._workspace_writer = workspace_writer
        self._event_sink = event_sink

    def execute(
        self,
        *,
        request_text: str,
        performance_state: Mapping[str, Any],
        state: Mapping[str, Any],
        full_access_mode: bool,
        language: str = "zh",
    ) -> dict[str, Any]:
        plan = self._stage_planner(request_text)
        if not plan:
            return {
                "error": "没有从请求中解析出可执行的跨部件阶段。",
                "results_usable": False,
            }
        if any(stage["action"] in SolverActions for stage in plan) and not full_access_mode:
            return {
                "error": "跨部件任务包含求解器阶段。请开启完全访问模式后重新提交，或分部件确认边界条件。",
                "results_usable": False,
                "requires_full_access": True,
            }

        task_ids = [stage["task_id"] for stage in plan]
        task_subtypes = next(
            (dict(stage["task_subtypes"]) for stage in plan if stage.get("task_subtypes")),
            {},
        )
        intermediate: list[dict[str, Any]] = []
        stage_records: list[dict[str, Any]] = []
        failed = False

        for index, stage in enumerate(plan, start=1):
            component = stage["component_id"]
            action = stage["action"]
            task_id = stage["task_id"]
            task_type = stage["task_type"]
            subtype = stage.get("subtype")
            child_result = self._dispatcher(
                component=component,
                action=action,
                request_text=stage["request_text"],
                state=state,
                language=language,
                index=index,
                total=len(plan),
                task_id=task_id,
                task_type=task_type,
                subtype=subtype,
            )
            workspace_update = self._workspace_writer(
                component=component,
                action=action,
                result=child_result,
                state=state,
            )
            summary = str(child_result.get("final_result") or child_result.get("summary") or "")
            run_id = child_result.get("run_id")
            error = child_result.get("error") or child_result.get("error_message")
            phase = "failed" if error else "completed"
            if self._event_sink is not None:
                self._event_sink(
                    {
                        "stage": "task_result",
                        "task": action if action == "structural" else task_type,
                        "result": summary,
                        "task_index": index,
                        "total_tasks": len(plan),
                        "image_path": child_result.get("visualization_path"),
                        "json_path": child_result.get("visualization_json_path"),
                        "phase": phase,
                        "task_id": task_id,
                        "task_type": task_type,
                        "subtype": subtype,
                        "run_id": run_id,
                        "component_id": component,
                        "workspace_update": workspace_update,
                    }
                )
            intermediate.append(
                {
                    "task": action if action == "structural" else task_type,
                    "task_id": task_id,
                    "task_type": task_type,
                    "subtype": subtype,
                    "component_id": component,
                    "component_action": action,
                    "result": summary,
                    "phase": phase,
                    "run_id": run_id,
                }
            )
            stage_records.append(
                {
                    "component_id": component,
                    "action": action,
                    "task_id": task_id,
                    "phase": phase,
                    "run_id": run_id,
                }
            )
            if error:
                failed = True
                break

        completed = len(stage_records)
        summary = (
            f"跨部件动态任务编排{'失败' if failed else '完成'}："
            f"已执行 {completed}/{len(plan)} 个阶段。"
        )
        return {
            "run_id": next(
                (item.get("run_id") for item in reversed(stage_records) if item.get("run_id")),
                None,
            ),
            "multi_component_workflow": {
                "task_queue": task_ids,
                "task_subtypes": task_subtypes,
                "stage_plan": [
                    {
                        k: v
                        for k, v in stage.items()
                        if k not in ("task_id", "task_type", "subtype", "task_subtypes")
                    }
                    for stage in plan
                ],
                "stages": stage_records,
                "intermediate_results": intermediate,
                "status": "failed" if failed else "success",
            },
            "summary": summary,
            "results_usable": not failed,
            "error": summary if failed else None,
        }


__all__ = ["ExecuteCrossComponentPlan", "SolverActions"]
