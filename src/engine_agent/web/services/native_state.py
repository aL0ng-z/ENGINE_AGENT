"""用户可见状态投影；图执行位置仅由 LangGraph checkpointer 保存。"""

from collections.abc import Mapping
from copy import deepcopy

from engine_agent.agents.session.workspace import collect_component_workspaces
from engine_agent.orchestration.adapters.langgraph.state import normalize_planning_mode

_ENGINEERING_FIELDS = {
    "component_state",
    "design_params",
    "active_design_ref",
    "performance_targets",
    "selected_scheme_indices",
    "performance_by_scheme",
    "evaluation_results",
    "optimization_result",
    "task_results",
    "design_tasks",
    "scheme_versions",
    "visualization_path",
    "visualization_json_path",
    "_visualization_all_schemes",
    "artifacts",
    "artifact_refs",
    "references",
    "tool_results",
}
_DISPLAY_FIELDS = _ENGINEERING_FIELDS | {
    "session_id",
    "turn_id",
    "execution_id",
    "component_id",
    "workspace_component_id",
    "component_workspaces",
    "language",
    "planning_mode",
    "full_access_mode",
    "user_input",
    "final_result",
    "error_message",
    "waiting_for_user",
    "pending_call_id",
    "user_question",
    "pending_agent",
    "collaboration_log",
    "agent_messages",
    "intent",
    "_turn_run_ids",
    "_component_intermediate_results",
    "current_agent",
    "role",
    "expert",
    "tool",
    "phase",
    "native_checkpointing",
    "workflow_status",
    "issues",
    "technical_details_requested",
}
_LEGACY_EXECUTION_FIELDS = {
    "pending_simulation_confirmation",
    "pending_action",
    "pending_cfd_acceptance",
    "pending_interaction",
    "task_queue",
    "current_task_index",
    "awaiting_confirmation",
    "solver_authorized",
    "simulation_task_plan",
    "simulation_current_step",
}


def _completed_data(value):
    if isinstance(value, Mapping):
        return {
            key: _completed_data(item)
            for key, item in value.items()
            if key not in _LEGACY_EXECUTION_FIELDS
        }
    if isinstance(value, list):
        return [_completed_data(item) for item in value]
    return deepcopy(value)


def project_native_display(state):
    """业务库仅保存历史、结果及等待提示，不复制图消息与执行队列。"""
    display = {key: _completed_data(value) for key, value in state.items() if key in _DISPLAY_FIELDS}
    pending = state.get("pending_interaction") or {}
    if pending.get("kind") == "solver_confirmation" and pending.get("call_id"):
        display["pending_call_id"] = pending["call_id"]
    return display


def merge_native_result(current, result, *, baseline=None):
    """把本次新增事实合入最新工作区，不重放等待前的快照。调用方持有 memory 锁。"""
    from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow

    baseline = baseline or {}
    workspaces = collect_component_workspaces(current)
    previous = deepcopy(workspaces)
    old_facts = {
        (fact.get("request_id"), fact.get("fact_id")): fact
        for fact in baseline.get("tool_results", [])
        if isinstance(fact, Mapping)
    }
    facts = [
        fact
        for fact in result.get("tool_results", [])
        if old_facts.get((fact.get("request_id"), fact.get("fact_id"))) != fact
    ]
    projection = {"component_workspaces": workspaces}
    if facts:
        NativeAgentWorkflow._project_facts(projection, facts)
        workspaces = projection["component_workspaces"]
    elif not result.get("tool_results"):
        # 兼容注入的工作流和没有工程工具事实的直接展示结果，仅合并改变的键。
        for component, workspace in result.get("component_workspaces", {}).items():
            old = baseline.get("component_workspaces", {}).get(component, {})
            target = workspaces.setdefault(component, {})
            for key, value in workspace.items():
                if value != old.get(key):
                    if isinstance(value, Mapping) and isinstance(target.get(key), Mapping):
                        old_value = old.get(key) or {}
                        target[key].update(
                            {k: deepcopy(v) for k, v in value.items() if v != old_value.get(k)}
                        )
                    else:
                        target[key] = deepcopy(value)
    for key in _ENGINEERING_FIELDS:
        if key in result and result[key] != baseline.get(key):
            current[key] = deepcopy(result[key])
    current.update(component_id="chief", native_checkpointing=True, component_workspaces=workspaces)
    return {key: deepcopy(value) for key, value in workspaces.items() if value != previous.get(key)}


def build_native_accepted_state(
    user_message,
    language,
    previous_state,
    *,
    component_id="chief",
    workspace_component_id=None,
    session_id,
    turn_id,
    execution_id,
    checkpoint_stage=None,
    planning_mode=None,
    full_access_mode=False,
):
    previous = previous_state if isinstance(previous_state, Mapping) else {}
    workspaces = {
        component: {
            key: _completed_data(value)
            for key, value in snapshot.items()
            if key in _ENGINEERING_FIELDS
        }
        for component, snapshot in collect_component_workspaces(previous).items()
    }
    state = {
        key: _completed_data(value) for key, value in previous.items() if key in _ENGINEERING_FIELDS
    }
    state.update(
        session_id=session_id,
        turn_id=turn_id,
        execution_id=execution_id,
        component_id="chief",
        workspace_component_id=workspace_component_id or "performance",
        component_workspaces=workspaces,
        user_input=user_message,
        language=language,
        planning_mode=normalize_planning_mode(planning_mode or previous.get("planning_mode")),
        full_access_mode=bool(full_access_mode),
        waiting_for_user=False,
        current_agent="chief",
        collaboration_log=[],
        native_checkpointing=True,
    )
    return state
