"""Per-component workspace projections for one shared conversation session."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any


COMPONENT_IDS = frozenset({"compressor", "performance", "turbine", "combustion"})

# These fields identify one HTTP/workflow turn or represent presentation output.
# Everything else belongs to the active engineering workspace and can be restored
# when the user switches the right-hand component view.
_SHARED_OR_EPHEMERAL_FIELDS = frozenset(
    {
        "component_workspaces",
        "session_id",
        "turn_id",
        "execution_id",
        "user_input",
        "messages",
        "language",
        "planning_mode",
        "full_access_mode",
        "component_id",
        "workspace_component_id",
        "current_agent",
        "target_agent",
        "agent_messages",
        "collaboration_log",
        "error_message",
        "next_action",
        "final_result",
        "run_id",
        "_tool_checkpoint",
        "_task_dispatches",
        "_task_decisions",
        "_turn_run_ids",
        "_component_requirement_query",
        "_unified_chat_query",
        "_forced_component_action",
        "_suppress_component_plan",
        "_organize_structured_answer",
    }
)


def project_component_workspace(state: Mapping[str, Any]) -> dict[str, Any]:
    """Return the restorable engineering state for the active component."""

    return deepcopy(
        {
            key: value
            for key, value in state.items()
            if key not in _SHARED_OR_EPHEMERAL_FIELDS
        }
    )


def collect_component_workspaces(state: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Merge the active workspace into the session's component workspace map."""

    if not isinstance(state, Mapping):
        return {}
    raw = state.get("component_workspaces")
    workspaces = {
        str(component): deepcopy(dict(snapshot))
        for component, snapshot in (raw.items() if isinstance(raw, Mapping) else ())
        if component in COMPONENT_IDS and isinstance(snapshot, Mapping)
    }
    # Checkpoints written before shared workspaces implicitly represented the
    # compressor workspace, so preserve that legacy default during migration.
    component_id = str(state.get("component_id") or "compressor").strip().lower()
    if component_id in COMPONENT_IDS:
        workspaces[component_id] = project_component_workspace(state)
    return workspaces


def select_component_workspace(
    state: Mapping[str, Any] | None,
    component_id: str,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Return one component snapshot plus the complete shared workspace map."""

    workspaces = collect_component_workspaces(state)
    return deepcopy(workspaces.get(component_id, {})), workspaces


def attach_component_workspace(state: dict[str, Any]) -> dict[str, Any]:
    """Update and attach the active component snapshot in place."""

    state["component_workspaces"] = collect_component_workspaces(state)
    return state


__all__ = [
    "COMPONENT_IDS",
    "attach_component_workspace",
    "collect_component_workspaces",
    "project_component_workspace",
    "select_component_workspace",
]
