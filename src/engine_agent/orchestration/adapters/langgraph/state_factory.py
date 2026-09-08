"""Accepted-state construction for one chat turn.

These pure builders turn a previous checkpoint/workspace projection plus the
validated request inputs into the legacy ``MultiAgentState`` that the LangGraph
graph consumes.  They only assemble the DTO — they never touch Memory, the
checkpoint store, or the Web transport.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

from langchain_core.messages import HumanMessage

from engine_agent.orchestration.parsing.pending import (
    normalize_cfd_acceptance_decision,
    normalize_pending_action,
)
from engine_agent.agents.session.workspace import select_component_workspace

from .state import AgentNames, MultiAgentState, normalize_planning_mode


def build_initial_state(
    user_message: str,
    language: str,
    previous_state: MultiAgentState | None,
    *,
    component_id: str = "compressor",
    workspace_component_id: str | None = None,
    session_id: str,
    turn_id: str,
    execution_id: str,
    planning_mode: str | None = None,
    full_access_mode: bool = False,
) -> MultiAgentState:
    previous, component_workspaces = select_component_workspace(previous_state, component_id)
    inherited_planning_mode = (
        previous_state.get("planning_mode") if isinstance(previous_state, Mapping) else None
    )
    return {
        "session_id": session_id,
        "turn_id": turn_id,
        "execution_id": execution_id,
        "component_id": component_id,
        "workspace_component_id": workspace_component_id or component_id,
        "component_workspaces": component_workspaces,
        "component_state": deepcopy(previous.get("component_state")),
        "user_input": user_message,
        "messages": [HumanMessage(content=user_message)],
        "language": language,
        "planning_mode": normalize_planning_mode(
            planning_mode if planning_mode is not None else inherited_planning_mode
        ),
        "full_access_mode": bool(full_access_mode),
        "waiting_for_user": False,
        "user_question": None,
        "pending_agent": None,
        "pending_interaction": None,
        "current_agent": AgentNames.COORDINATOR,
        "target_agent": None,
        "agent_messages": [],
        "intent": "unknown",
        "performance_targets": deepcopy(previous.get("performance_targets") or {}),
        "design_params": deepcopy(previous.get("design_params")),
        "active_design_ref": deepcopy(previous.get("active_design_ref")),
        "selected_scheme_indices": deepcopy(previous.get("selected_scheme_indices", [])),
        "performance_by_scheme": deepcopy(previous.get("performance_by_scheme", {})),
        "partial_blade_params": {},
        "evaluation_results": deepcopy(previous.get("evaluation_results")),
        "visualization_path": None,
        "visualization_json_path": None,
        "optimization_history": [],
        "optimization_result": deepcopy(previous.get("optimization_result")),
        "iteration_count": 0,
        "max_iterations": 5,
        "collaboration_log": [],
        "error_message": None,
        "next_action": None,
        "final_result": None,
        "task_mode": "single",
        "task_queue": [],
        "task_contexts": {},
        "task_subtypes": {},
        "task_conditions": {},
        "has_conditional_logic": False,
        "current_task_index": 0,
        "task_results": deepcopy(previous.get("task_results", {})),
        "last_task": previous.get("last_task"),
        "last_task_time": previous.get("last_task_time"),
        "intent_type": "new",
        "use_existing_result": None,
        "awaiting_confirmation": False,
        "accumulated_results": [],
        "pending_action": normalize_pending_action(previous.get("pending_action")),
        "pending_cfd_acceptance": normalize_cfd_acceptance_decision(
            previous.get("pending_cfd_acceptance")
        ),
        "cfd_acceptance_by_scheme": deepcopy(previous.get("cfd_acceptance_by_scheme", {})),
        "run_id": None,
        "_task_dispatches": [],
        "_task_decisions": [],
        "_turn_run_ids": [],
        "_compressor_stage_outcomes": {},
        "_is_followup_response": False,
        "_followup_agent": None,
        "_sweep_context": None,
        "_sim_followup_context": None,
        "simulation_scheme_index": None,
        "simulation_target_task": None,
        "simulation_task_plan": None,
        "simulation_current_step": None,
        "simulation_status": None,
        "simulation_solve_in_progress": False,
        "simulation_stop_requested": False,
        "simulation_web_monitor_port": None,
    }


def build_accepted_state(
    user_message: str,
    language: str,
    previous_state: MultiAgentState | None,
    *,
    component_id: str = "compressor",
    workspace_component_id: str | None = None,
    session_id: str,
    turn_id: str,
    execution_id: str,
    checkpoint_stage: str | None = None,
    planning_mode: str | None = None,
    full_access_mode: bool = False,
) -> MultiAgentState:
    previous_workspace, component_workspaces = select_component_workspace(
        previous_state, component_id
    )
    previous_active_component = (
        str(previous_state.get("component_id") or "compressor")
        if isinstance(previous_state, Mapping)
        else None
    )
    cross_component_waiting = previous_active_component != component_id and (
        previous_workspace.get("pending_agent")
        or previous_workspace.get("pending_interaction")
        or (
            isinstance(previous_workspace.get("component_state"), Mapping)
            and previous_workspace["component_state"].get("pending_simulation_confirmation")
        )
    )
    if previous_workspace.get("waiting_for_user") and (
        checkpoint_stage == "waiting" or cross_component_waiting
    ):
        state = build_initial_state(
            user_message,
            language,
            previous_state,
            component_id=component_id,
            workspace_component_id=workspace_component_id,
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            planning_mode=planning_mode,
            full_access_mode=full_access_mode,
        )
        state.update(deepcopy(previous_workspace))
        state["messages"] = [HumanMessage(content=user_message)]
        state["waiting_for_user"] = False
        state["user_question"] = None
        state["user_input"] = user_message
        state["language"] = language
        state["planning_mode"] = normalize_planning_mode(
            planning_mode if planning_mode is not None else state.get("planning_mode")
        )
        state["full_access_mode"] = bool(full_access_mode)
        state["session_id"] = session_id
        state["turn_id"] = turn_id
        state["execution_id"] = execution_id
        state["component_id"] = component_id
        state["workspace_component_id"] = workspace_component_id or component_id
        state["component_workspaces"] = component_workspaces
        state["current_agent"] = AgentNames.COORDINATOR
        state["target_agent"] = None
        state["next_action"] = None
        state["final_result"] = None
        state["error_message"] = None
        state["run_id"] = None
        state["collaboration_log"] = []
        state["agent_messages"] = []
        state["_task_dispatches"] = []
        state["_task_decisions"] = []
        state["_turn_run_ids"] = []
        state["pending_action"] = normalize_pending_action(state.get("pending_action"))
        state["pending_cfd_acceptance"] = normalize_cfd_acceptance_decision(
            state.get("pending_cfd_acceptance")
        )
        # waiting 恢复时校验 checkpoint.stage == "waiting" 且 waiting_for_user=True；
        # 从旧字段推导结构化交互，旧会话无须迁移。
        if not isinstance(state.get("pending_interaction"), dict):
            pending_agent = state.get("pending_agent")
            if pending_agent:
                state["pending_interaction"] = {
                    "kind": "expert_followup",
                    "agent": pending_agent,
                    "question": previous_workspace.get("user_question"),
                    "source_turn_id": previous_workspace.get("turn_id"),
                }
        return state
    return build_initial_state(
        user_message,
        language,
        previous_state,
        component_id=component_id,
        workspace_component_id=workspace_component_id,
        session_id=session_id,
        turn_id=turn_id,
        execution_id=execution_id,
        planning_mode=planning_mode,
        full_access_mode=full_access_mode,
    )


__all__ = ["build_initial_state", "build_accepted_state"]
