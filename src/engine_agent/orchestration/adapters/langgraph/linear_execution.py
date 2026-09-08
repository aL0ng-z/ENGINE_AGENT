"""将既有节点阶段映射到唯一 ExecutePlan 循环，保留节点侧状态/展示适配。"""

from copy import deepcopy

from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.application.workflows.execute_plan import ExecutePlan
from engine_agent.compatibility.legacy_execution_policy import LegacyExecutionPolicy
from engine_agent.core.workflow.model import ExecutionPlan


class CallbackStageExecutor:
    def __init__(self, execute_stage):
        self._execute_stage = execute_stage

    def execute(self, stage, context, resolved_payload):
        return self._execute_stage(stage, context, resolved_payload)


class LegacyWorkspaceProjection:
    def __init__(self, state):
        self._state = state

    def apply(self, component, component_state, outcome, workspaces):
        snapshot = deepcopy(self._state.get("component_workspaces") or {})
        return snapshot, {"component_id": component, **deepcopy(snapshot.get(component) or {})}


def run_stage_sequence(stages, state, execute_stage, *, use_case_type=ExecutePlan, policy=None):
    scope = ExecutionScopeSnapshot(
        str(state.get("session_id") or "legacy"),
        str(state.get("turn_id") or "legacy"),
        str(state.get("execution_id") or "legacy"),
        str(state.get("language") or "zh"),
        str(state.get("planning_mode") or "deep"),
        bool(state.get("full_access_mode")),
        deepcopy(state.get("component_workspaces") or {}),
    )
    use_case = use_case_type(
        executor=CallbackStageExecutor(execute_stage),
        policy=policy or LegacyExecutionPolicy(),
        projector=LegacyWorkspaceProjection(state),
    )
    return use_case.execute(ExecutionPlan(stages=tuple(stages)), StageContextSnapshot(scope))
