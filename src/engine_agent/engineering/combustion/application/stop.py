"""燃烧室 Fluent 停止用例（PLAN.md Phase 11B）。"""

from __future__ import annotations

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionRunInput,
)
from engine_agent.engineering.combustion.domain.flow_contract import COMPONENT_ID
from engine_agent.engineering.combustion.fluent_runner import terminate_process_tree
from engine_agent.engineering.combustion.runtime import CombustionRuntime
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _stop_handler(
    payload: CombustionRunInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    del context
    process = runtime.active_process(payload.run_id)
    if process is None:
        return TaskResult(
            TaskStatus.STOPPED,
            message="该燃烧室任务当前没有活动的 Fluent 进程。",
            data={"component_id": COMPONENT_ID, "run_id": payload.run_id, "matched": False},
        )
    terminate_process_tree(process)
    runtime.unregister_process(payload.run_id)
    return TaskResult(
        TaskStatus.STOPPED,
        message="已向燃烧室 Fluent 任务发送停止请求。",
        data={"component_id": COMPONENT_ID, "run_id": payload.run_id, "matched": True},
    )
