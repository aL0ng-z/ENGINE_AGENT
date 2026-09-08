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
    process = runtime.active_process(payload.run_id)
    repository = context.metadata.get("session_repository")
    row = repository.get_run(payload.run_id) if repository is not None else None
    persisted_status = str(row.get("status")) if isinstance(row, Mapping) else "unknown"
    if process is not None:
        task_status = TaskStatus.RUNNING
    elif persisted_status in {"failed", "cancelled", "interrupted"}:
        task_status = TaskStatus.ERROR
    elif persisted_status == "waiting":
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
