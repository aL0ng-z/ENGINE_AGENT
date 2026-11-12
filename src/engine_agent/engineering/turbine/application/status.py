"""涡轮任务状态查询用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineRunInput,
)
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.runtime import TurbineRuntime
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _status_handler(
    payload: TurbineRunInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    del runtime
    repository = context.metadata.get("session_repository")
    record = repository.get_run(payload.run_id) if repository is not None else None
    if (
        record is None
        or record.get("session_id") != context.session_id
        or not str(record.get("kind") or "").startswith("turbine_")
    ):
        return TaskResult(TaskStatus.ERROR, message="未找到当前会话中的涡轮任务。")
    persisted = str(record.get("status") or "unknown")
    domain = (record.get("metadata") or {}).get("domain_status")
    effective = domain if persisted in {"succeeded", "recovered"} and domain else persisted
    status = {
        "running": TaskStatus.RUNNING,
        "waiting": TaskStatus.WAITING_FOR_USER,
        "pending": TaskStatus.PENDING,
        "success": TaskStatus.SUCCESS,
        "succeeded": TaskStatus.SUCCESS,
        "recovered": TaskStatus.SUCCESS,
        "partial": TaskStatus.PARTIAL,
        "stopped": TaskStatus.STOPPED,
        "cancelled": TaskStatus.STOPPED,
    }.get(effective, TaskStatus.ERROR)
    return TaskResult(
        status,
        message=f"涡轮任务当前状态：{effective}。",
        data={
            "component_id": COMPONENT_ID,
            "run_id": payload.run_id,
            "status": effective,
            "publication_status": (record.get("metadata") or {}).get("publication_status"),
            "active": persisted == "running",
        },
    )
