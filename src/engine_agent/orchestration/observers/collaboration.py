"""协作日志观察者：复现既有 collaboration_log 条目（PLAN.md 5A）。

观察者把阶段开始/结束追加进注入的协作日志列表（旧 state 的
``collaboration_log`` 投影），输出字典结构与 ``log_collaboration`` 一致。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from engine_agent.core.workflow.model import StageOutcome, StageSpec


class CollaborationRecorder:
    """记录阶段协作条目，输出与旧 ``log_collaboration`` 相同的字典结构。"""

    __slots__ = ("_entries",)

    def __init__(self, entries: list[dict[str, Any]] | None = None) -> None:
        self._entries = entries if entries is not None else []

    @property
    def entries(self) -> list[dict[str, Any]]:
        return self._entries

    def _append(self, from_agent: str, to_agent: str, action: str, details: Any) -> None:
        self._entries.append(
            {
                "from": from_agent,
                "to": to_agent,
                "action": action,
                "details": details,
                "timestamp": datetime.now().isoformat(),
            }
        )

    def stage_started(self, stage: StageSpec, context: Any) -> None:
        del context
        self._append(
            "coordinator",
            f"{stage.component.value}_expert",
            f"dispatch:{stage.stage_id}",
            {"component_id": stage.component.value, "action": stage.action.value},
        )

    def stage_finished(
        self,
        stage: StageSpec,
        outcome: StageOutcome,
        context: Any,
    ) -> None:
        del context
        self._append(
            f"{stage.component.value}_expert",
            "coordinator",
            f"return:{stage.stage_id}",
            {
                "component_id": stage.component.value,
                "action": stage.action.value,
                "phase": outcome.status.value,
                "run_id": dict(outcome.data).get("run_id"),
            },
        )


__all__ = ["CollaborationRecorder"]
