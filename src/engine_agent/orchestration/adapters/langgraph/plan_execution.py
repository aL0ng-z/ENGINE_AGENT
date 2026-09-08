"""兼容 LangGraph DTO 到统一执行用例的请求适配。"""

from copy import deepcopy

from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.compatibility.legacy_tool_invoker import LegacyToolInvoker
from engine_agent.composition.component_execution import (
    build_component_use_case,
    build_registered_stage_use_case,
)
from engine_agent.core.immutable import thaw
from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.core.workflow.model import ComponentId, Action, StageSpec, ExecutionPlan
from engine_agent.tooling.langchain import task_result_to_legacy_payload
from engine_agent.tooling.adapters.agent_execution import current_tool_execution


def _request_context(component, component_state, state, invoke):
    execution = current_tool_execution()
    if execution is not None:
        request = execution.request_execution
        tools = request.bind(state)
        identity = request.context
        scope_ids = (identity.session_id, identity.turn_id, identity.execution_id)
        registry = request.registry
    else:
        # 旧公开节点允许显式注入无副作用调用者；此选择发生在所有工具副作用之前。
        tools = LegacyToolInvoker(invoke, state)
        scope_ids = (
            str(state.get("session_id") or "legacy"),
            str(state.get("turn_id") or "legacy"),
            str(state.get("execution_id") or "legacy"),
        )
        registry = None
    workspaces = deepcopy(state.get("component_workspaces") or {})
    workspaces[component] = {
        **workspaces.get(component, {}),
        "component_state": deepcopy(component_state),
    }
    scope = ExecutionScopeSnapshot(
        *scope_ids,
        language=state.get("language", "zh"),
        planning_mode=state.get("planning_mode", "deep"),
        full_access_mode=bool(state.get("full_access_mode")),
        workspace_snapshot=workspaces,
    )
    return tools, registry, scope


def _legacy_result(result):
    outcome = result.outcome.stages[-1]
    status = (
        TaskStatus.ERROR if outcome.status.value == "failed" else TaskStatus(outcome.status.value)
    )
    return task_result_to_legacy_payload(
        TaskResult(status, outcome.message, thaw(outcome.data), thaw(outcome.artifacts))
    )


def execute_component_action(
    component, action, parameters, component_state, state, *, invoke, stage_id=None
):
    tools, registry, scope = _request_context(component, component_state, state, invoke)
    stage = StageSpec(
        stage_id or f"{component}.{action}",
        ComponentId(component),
        Action(action),
        str(state.get("user_input") or ""),
        parameters=parameters,
    )
    use_case = build_component_use_case(component, tools, registry=registry)
    result = use_case.execute(ExecutionPlan(stages=(stage,)), StageContextSnapshot(scope))
    state["component_workspaces"] = thaw(result.workspaces)
    return _legacy_result(result)


def execute_registered_action(component, tool_name, payload, component_state, state, *, invoke):
    tools, registry, scope = _request_context(component, component_state, state, invoke)
    use_case, action = build_registered_stage_use_case(
        component, tool_name, tools, registry=registry
    )
    stage = StageSpec(
        tool_name,
        ComponentId(component),
        action,
        str(state.get("user_input") or ""),
        parameters=payload,
        metadata={"tool_name": tool_name},
    )
    result = use_case.execute(ExecutionPlan(stages=(stage,)), StageContextSnapshot(scope))
    state["component_workspaces"] = thaw(result.workspaces)
    return _legacy_result(result)
