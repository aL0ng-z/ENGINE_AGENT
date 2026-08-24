from __future__ import annotations

import json

from engine_agent.web.blueprints.chat import (
    _accepted_state,
    _initial_state,
    _log_assistant_response_persisted,
)


def _pending_action() -> dict:
    return {
        "kind": "execute_task_plan",
        "task_queue": ["optimize"],
        "task_contexts": {"optimize": "优化方案3"},
        "task_subtypes": {},
        "task_conditions": {},
        "selected_scheme_indices": [3],
        "source_turn_id": "turn-old",
    }


def test_initial_state_preserves_cross_turn_projections_and_clears_trace() -> None:
    previous = {
        "component_state": {"active": True},
        "performance_targets": {"efficiency": 0.89},
        "design_params": {"scheme": [1, 2, 3]},
        "active_design_ref": {"task_id": "design-old"},
        "selected_scheme_indices": [3],
        "performance_by_scheme": {"3": {"efficiency": 0.88}},
        "evaluation_results": {"done": True},
        "pending_action": _pending_action(),
        "task_queue": ["simulate"],
        "_task_dispatches": [{"task_id": "simulate"}],
        "_turn_run_ids": ["run-old"],
        "run_id": "run-old",
    }

    state = _initial_state(
        "继续",
        "zh",
        previous,
        session_id="session",
        turn_id="turn-new",
        execution_id="execution-new",
    )

    assert state["performance_targets"] == {"efficiency": 0.89}
    assert state["design_params"] == {"scheme": [1, 2, 3]}
    assert state["pending_action"]["task_queue"] == ["optimize"]
    assert state["task_queue"] == []
    assert state["_task_dispatches"] == []
    assert state["_turn_run_ids"] == []
    assert state["run_id"] is None


def test_accepted_waiting_state_resets_terminal_and_per_turn_fields() -> None:
    previous = {
        "waiting_for_user": True,
        "messages": [],
        "pending_agent": "simulation_expert",
        "pending_action": _pending_action(),
        "final_result": "stale",
        "error_message": "stale",
        "next_action": "end",
        "target_agent": "simulation_expert",
        "current_agent": "simulation_expert",
        "run_id": "run-old",
        "collaboration_log": [{"old": True}],
        "agent_messages": [{"old": True}],
        "_task_dispatches": [{"task_id": "old"}],
        "_turn_run_ids": ["run-old"],
    }

    state = _accepted_state(
        "是",
        "zh",
        previous,
        session_id="session",
        turn_id="turn-new",
        execution_id="execution-new",
        checkpoint_stage="waiting",
    )

    assert state["pending_agent"] == "simulation_expert"
    assert state["pending_action"]["task_queue"] == ["optimize"]
    assert state["final_result"] is None
    assert state["error_message"] is None
    assert state["next_action"] is None
    assert state["target_agent"] is None
    assert state["_task_dispatches"] == []
    assert state["_turn_run_ids"] == []
    assert state["turn_id"] == "turn-new"


def test_persisted_log_is_structured_and_bounded(capsys) -> None:
    _log_assistant_response_persisted(
        turn_id="turn-safe",
        assistant_message="line one\n" + "x" * 500,
        workflow_status="completed",
    )

    line = capsys.readouterr().out.strip()
    assert line.startswith("[EngineAgentEvent] ")
    payload = json.loads(line.removeprefix("[EngineAgentEvent] "))
    assert payload["event"] == "assistant_response_persisted"
    assert payload["persisted"] is True
    assert len(payload["preview"]) <= 160
