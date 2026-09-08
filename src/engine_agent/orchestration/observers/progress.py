"""阶段事件观察者：复现既有 thinking/task_result/collaboration（PLAN.md 5A）。

核心执行器不直接知道 SSE 或 Web callback；观察者经回调 sink 复现旧事件
payload（thinking、task_result、component_id、phase、run_id）。工具级
checkpoint 继续由 Phase 3 的正式入口负责；此处只发阶段事件。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from engine_agent.core.workflow.model import StageOutcome, StageSpec, StageStatus
from engine_agent.core.immutable import thaw
from engine_agent.orchestration.domain.task_plan import component_task_contract


class ProgressObserver:
    """阶段 → 旧事件 payload（经注入的 thinking/task_result sink）。"""

    __slots__ = ("_thinking_sink", "_task_result_sink")

    def __init__(
        self,
        *,
        thinking_sink: Callable[[Mapping[str, Any]], None] | None = None,
        task_result_sink: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._thinking_sink = thinking_sink
        self._task_result_sink = task_result_sink

    @staticmethod
    def _emit(
        sink: Callable[[Mapping[str, Any]], None] | None,
        payload: Mapping[str, Any],
    ) -> None:
        if sink is None:
            return
        try:
            sink(payload)
        except Exception as exc:  # noqa: BLE001
            print(f"[ProgressObserver] 事件推送失败: {type(exc).__name__}")

    def stage_started(self, stage: StageSpec, context: Any) -> None:
        plan = getattr(context, "plan", None)
        total = len(plan.stages) if plan is not None else int(stage.metadata.get("total_tasks", 1))
        index = (
            plan.stage_ids.index(stage.stage_id) + 1
            if plan is not None
            else int(stage.metadata.get("task_index", 1))
        )

        self._emit(
            self._thinking_sink,
            {
                "stage": "thinking",
                "message": f"开始阶段 {stage.stage_id}",
                "thinking_type": "info",
                "task_index": index,
                "total_tasks": total,
                "progress": (index - 1) / max(1, total) * 100,
            },
        )

    def emit_task_result(self, payload: Mapping[str, Any]) -> None:
        """发布已由兼容展示器构建的事件，复用同一出口且不增加第二份事件。"""
        self._emit(self._task_result_sink, payload)

    def stage_finished(
        self,
        stage: StageSpec,
        outcome: StageOutcome,
        context: Any,
    ) -> None:
        plan = getattr(context, "plan", None)
        total = len(plan.stages) if plan is not None else int(stage.metadata.get("total_tasks", 1))
        index = (
            plan.stage_ids.index(stage.stage_id) + 1
            if plan is not None
            else int(stage.metadata.get("task_index", 1))
        )
        task_type, subtype = component_task_contract(stage.action.value)
        data = thaw(outcome.data)
        phase = {
            StageStatus.SUCCESS: "completed",
            StageStatus.PARTIAL: "partial",
            StageStatus.FAILED: "failed",
            StageStatus.STOPPED: "stopped",
            StageStatus.WAITING_FOR_USER: "waiting_for_user",
            StageStatus.SKIPPED: "skipped",
            StageStatus.PENDING: "pending",
            StageStatus.RUNNING: "running",
        }.get(outcome.status, "running")
        payload: dict[str, Any] = {
            "stage": "task_result",
            "task": stage.action.value if stage.action.value == "structural" else task_type,
            "phase": phase,
            "component_id": stage.component.value,
            "message": outcome.message,
            "result": outcome.message,
            "task_index": index,
            "total_tasks": total,
            "progress": index / max(1, total) * 100,
            "task_id": stage.metadata.get("task_id", stage.stage_id),
            "task_type": task_type,
            "subtype": subtype,
            "image_path": data.get("image_path") or data.get("visualization_path"),
            "json_path": data.get("json_path") or data.get("visualization_json_path"),
            "workspace_update": (
                {"component_id": stage.component.value, **thaw(context.component_workspace)}
                if context is not None
                else None
            ),
        }
        run_id = dict(outcome.data).get("run_id")
        if isinstance(run_id, str) and run_id:
            payload["run_id"] = run_id
        self.emit_task_result(payload)


__all__ = ["ProgressObserver"]
