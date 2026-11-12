"""燃烧室 Fluent 状态查询用例（PLAN.md Phase 11B）。"""

from __future__ import annotations

from typing import Mapping

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionRunInput,
)
from engine_agent.engineering.combustion.domain.flow_contract import COMPONENT_ID
from engine_agent.engineering.combustion.runtime import CombustionRuntime
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _status_handler(
    payload: CombustionRunInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    repository = context.metadata.get("session_repository")
    row = repository.get_run(payload.run_id) if repository is not None else None
    if (
        not isinstance(row, Mapping)
        or row.get("session_id") != context.session_id
        or row.get("kind") != "combustion_simulation"
    ):
        return TaskResult(TaskStatus.ERROR, message="未找到当前会话中的燃烧室仿真任务")
    process = runtime.active_process(payload.run_id)
    persisted_status = str(row.get("status")) if isinstance(row, Mapping) else "unknown"
    domain = (row.get("metadata") or {}).get("domain_status")
    if persisted_status in {"succeeded", "recovered"} and domain:
        persisted_status = domain
    if process is not None:
        task_status = TaskStatus.RUNNING
    elif persisted_status in {"stopped", "cancelled"}:
        task_status = TaskStatus.STOPPED
    elif persisted_status == "partial":
        task_status = TaskStatus.PARTIAL
    elif persisted_status in {"failed", "error", "interrupted", "unknown"}:
        task_status = TaskStatus.ERROR
    elif persisted_status in {"waiting", "pending", "running"}:
        task_status = TaskStatus.PENDING
    else:
        task_status = TaskStatus.SUCCESS
    return TaskResult(
        task_status,
        message="燃烧室 Fluent 正在运行。" if process is not None else "燃烧室任务当前未运行。",
        data={
            "component_id": COMPONENT_ID,
            "run_id": payload.run_id,
            "active": process is not None,
            "pid": process.pid if process is not None else None,
            "status": "running" if process is not None else persisted_status,
        },
    )
