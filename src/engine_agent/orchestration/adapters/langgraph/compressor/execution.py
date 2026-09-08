"""保留专家节点身份，将当前任务实例和恢复结果交给共享计划执行器。"""

from copy import deepcopy

from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.application.workflows.execute_plan import ExecutePlan
from engine_agent.compatibility.legacy_execution_policy import (
    LegacyExecutionPolicy,
    legacy_expert_stage_status,
)
from engine_agent.core.immutable import thaw
from engine_agent.core.workflow.model import ExecutionPlan, FailurePolicy, StageOutcome, StageStatus
from engine_agent.agents.session.workspace import collect_component_workspaces
from engine_agent.orchestration.planning.compressor import compressor_execution_plan
from engine_agent.orchestration.adapters.langgraph.linear_execution import (
    CallbackStageExecutor,
    LegacyWorkspaceProjection,
)
from engine_agent.tooling.adapters.agent_execution import current_tool_execution


def execute_expert_stage(state, handler, task_type):
    queue = list(state.get("task_queue") or [task_type])
    index = int(state.get("current_task_index") or 0)
    if index >= len(queue) or queue[index].split("_", 1)[0] != task_type:
        queue, index = [task_type], 0
    plan = compressor_execution_plan(
        queue, state.get("task_subtypes"), str(state.get("user_input") or "")
    )
    # LangGraph 的专家边控制何时调用下一节点；应用层执行当前前缀且不重放已完成工具。
    prefix = ExecutionPlan(
        stages=plan.stages[: index + 1], failure_policy=FailurePolicy.CONTINUE_INDEPENDENT
    )
    restored = state.get("_compressor_stage_outcomes") or {}
    completed = {}
    for stage in prefix.stages:
        saved = restored.get(stage.stage_id)
        if saved:
            if (saved["component"], saved["action"]) != (stage.component.value, stage.action.value):
                raise ValueError(f"restored compressor stage identity mismatch: {stage.stage_id}")
            if saved["status"] != StageStatus.WAITING_FOR_USER.value:
                completed[stage.stage_id] = StageOutcome(
                    stage.stage_id,
                    stage.component,
                    stage.action,
                    StageStatus(saved["status"]),
                    data=saved.get("data") or {},
                )
        elif stage is not prefix.stages[-1]:
            # 旧 checkpoint 或协调者按条件跳过的前缀，不据此重放工具。
            completed[stage.stage_id] = StageOutcome(
                stage.stage_id, stage.component, stage.action, StageStatus.SKIPPED
            )
    returned = state
    working = deepcopy(state)
    binding = current_tool_execution()
    count = len(binding.request_execution.tool_statuses) if binding else 0

    def execute(stage, context, payload):
        nonlocal returned
        returned = handler(state)
        working.update(returned)
        working["component_workspaces"] = collect_component_workspaces(working)
        statuses = binding.request_execution.tool_statuses[count:] if binding else ()
        return StageOutcome(
            stage.stage_id,
            stage.component,
            stage.action,
            legacy_expert_stage_status(returned, statuses),
            data={"tool_statuses": [item.value for item in statuses]},
        )

    scope = ExecutionScopeSnapshot(
        str(state.get("session_id") or "legacy"),
        str(state.get("turn_id") or "legacy"),
        str(state.get("execution_id") or "legacy"),
        workspace_snapshot=collect_component_workspaces(state),
    )
    result = ExecutePlan(
        executor=CallbackStageExecutor(execute),
        policy=LegacyExecutionPolicy(),
        projector=LegacyWorkspaceProjection(working),
    ).execute(prefix, StageContextSnapshot(scope), completed=completed)
    returned["_compressor_stage_outcomes"] = {
        item.stage_id: {
            "component": item.component.value,
            "action": item.action.value,
            "status": item.status.value,
            "data": thaw(item.data),
        }
        for item in result.outcome.stages
    }
    returned["component_workspaces"] = thaw(result.workspaces)
    return returned
