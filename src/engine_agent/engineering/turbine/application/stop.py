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
    if (
        record is None
        or record.get("session_id") != context.session_id
        or record.get("kind") not in {"turbine_simulation", "turbine_characteristic"}
    ):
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
            message="当前未发现可停止的涡轮 CFX 求解目录。",
            data={"component_id": COMPONENT_ID, "run_id": payload.run_id, **details},
        )
    accepted = details.get("stop_state") in {"stop_requested", "graceful_stopping"}
    message = (
        "已接受涡轮停止请求，等待当前工况退出；后续工况不再启动。"
        if accepted
        else "涡轮 CFX 停止命令执行失败，求解状态尚未改变。"
    )
    return TaskResult(
        TaskStatus.RUNNING if accepted else TaskStatus.ERROR,
        message=message,
        data={
            "component_id": COMPONENT_ID,
            "run_id": payload.run_id,
            "matched": matched,
            "stopped": stopped,
            **details,
        },
    )
