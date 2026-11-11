"""燃烧室 Fluent 停止用例（PLAN.md Phase 11B）。"""

from __future__ import annotations

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionRunInput,
)
from engine_agent.engineering.combustion.domain.flow_contract import COMPONENT_ID
from engine_agent.engineering.combustion.adapters.outbound.process import stop_fluent
from engine_agent.engineering.combustion.runtime import CombustionRuntime
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _stop_handler(
    payload: CombustionRunInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    repository = context.metadata.get("session_repository")
    record = repository.get_run(payload.run_id) if repository is not None else None
    if (
        record is None
        or record.get("session_id") != context.session_id
        or record.get("kind") != "combustion_simulation"
    ):
        return TaskResult(TaskStatus.ERROR, message="未找到当前会话中的燃烧室任务。")
    matched = stop_fluent(runtime, payload.run_id)
    details = {
        "component_id": COMPONENT_ID,
        "run_id": payload.run_id,
        "matched": matched,
        "matched_stop_handles": int(matched),
        "matched_run_ids": [payload.run_id] if matched else [],
        "stop_state": "stopped" if matched else "idle",
        "stop_confirm_timeout_seconds": None,
    }
    if not matched:
        return TaskResult(
            TaskStatus.STOPPED,
            message="该燃烧室任务当前没有活动的 Fluent 进程。",
            data=details,
        )
    message = "燃烧室 Fluent 已停止，正在整理已生成的诊断与产物。"
    repository.add_run_event(
        payload.run_id,
        "stop_confirmed",
        session_id=context.session_id,
        stage="stopping",
        status="stopped",
        detail={**details, "message": message},
    )
    return TaskResult(
        TaskStatus.STOPPED,
        message=message,
        data=details,
    )
