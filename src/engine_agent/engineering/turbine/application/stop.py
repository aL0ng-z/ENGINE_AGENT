"""涡轮 CFX 停止用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineRunInput,
)
from engine_agent.engineering.turbine.adapters.outbound.solver_stop import (
    request_turbine_stop_details,
)
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.runtime import TurbineRuntime
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _stop_handler(
    payload: TurbineRunInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    repository = context.metadata.get("session_repository")
    record = repository.get_run(payload.run_id) if repository is not None else None
    if record is None or record.get("session_id") != context.session_id:
        return TaskResult(TaskStatus.ERROR, message="未找到当前会话中的涡轮任务。")
    details = request_turbine_stop_details(
        runtime,
        repository,
        session_id=context.session_id,
        run_id=payload.run_id,
    )
    matched = int(details.get("matched_stop_handles") or 0)
    stopped = int(details.get("stopped") or 0)
    if not matched:
        return TaskResult(
            TaskStatus.PARTIAL,
            message="停止请求已记录，但当前尚未发现活动的 CFX 求解目录。",
            data={"component_id": COMPONENT_ID, "run_id": payload.run_id, "matched": 0},
        )
    return TaskResult(
        TaskStatus.STOPPED if stopped else TaskStatus.PARTIAL,
        message=f"已向 {stopped}/{matched} 个涡轮 CFX 求解实例发送停止命令。",
        data={
            "component_id": COMPONENT_ID,
            "run_id": payload.run_id,
            "matched": matched,
            "stopped": stopped,
        },
    )
