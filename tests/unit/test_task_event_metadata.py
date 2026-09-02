from __future__ import annotations

import json

import pytest

from engine_agent.agents.shared.callbacks import (
    TASK_RESULT_PHASES,
    _send_task_result,
    bind_task_result_callback,
)
from engine_agent.agents.compressor.planning import _handle_next_task
from engine_agent.agents.compressor.visualization import _report_visualization_progress
from engine_agent.agents.state import bind_agent_status_callback, push_agent_status
from engine_agent.web.services.progress import ProgressBroker


def test_task_result_metadata_is_optional_and_backward_compatible() -> None:
    events = []

    with bind_task_result_callback(events.append):
        _send_task_result("仿真", "完成", 1, 2)
        _send_task_result(
            "结构强度校核",
            "已分派",
            2,
            2,
            phase="started",
            task_id="simulate_2",
            task_type="simulate",
            subtype="structural",
            decision="execute",
            run_id="run-current",
            component_id="turbine",
        )

    assert "task_id" not in events[0]
    assert events[0]["phase"] == "completed"
    assert events[1]["phase"] == "started"
    expected = {
        "task_id": "simulate_2",
        "task_type": "simulate",
        "subtype": "structural",
        "decision": "execute",
        "run_id": "run-current",
        "component_id": "turbine",
    }
    assert expected.items() <= events[1].items()


@pytest.mark.parametrize("phase", sorted(TASK_RESULT_PHASES))
def test_task_result_accepts_only_standardized_phases(phase: str) -> None:
    events = []

    with bind_task_result_callback(events.append):
        _send_task_result("仿真", phase, 1, 1, phase=phase)

    assert events[0]["phase"] == phase


def test_task_result_rejects_unknown_phase() -> None:
    with pytest.raises(ValueError, match="非法 task_result phase"):
        _send_task_result("仿真", "已分派", 1, 1, phase="dispatched")


def test_progress_adapter_passes_through_structured_task_metadata() -> None:
    broker = ProgressBroker()
    subscriber = broker.subscribe("session", "turn")

    broker.forward_engineering_event(
        "session",
        {
            "stage": "task_dispatched",
            "message": "已分派结构强度校核",
            "task_id": "simulate_2",
            "task_type": "simulate",
            "subtype": "structural",
            "decision": "execute",
        },
        turn_id="turn",
    )

    event = json.loads(subscriber.get_nowait())
    assert event["task_id"] == "simulate_2"
    assert event["task_type"] == "simulate"
    assert event["subtype"] == "structural"
    assert event["decision"] == "execute"


def test_compressor_multitask_result_routes_and_updates_shared_workspace() -> None:
    events = []
    state = {
        "component_id": "compressor",
        "task_queue": ["design", "evaluate"],
        "task_subtypes": {},
        "current_task_index": 0,
        "current_agent": "design_expert",
        "language": "zh",
        "design_params": {"designs": [{"params_22d": [0.5] * 22}]},
        "component_workspaces": {},
    }

    with bind_task_result_callback(events.append):
        result = _handle_next_task(state, "design", "设计完成")

    assert result["next_action"] == "to_coordinator"
    assert events[0]["component_id"] == "compressor"
    update = events[0]["workspace_update"]
    assert update["component_id"] == "compressor"
    assert update["design_params"]["designs"][0]["params_22d"] == [0.5] * 22
    assert "compressor" in result["component_workspaces"]


def test_compressor_visualization_fallback_routes_images_to_compressor_workspace() -> None:
    events = []

    with bind_task_result_callback(events.append):
        _report_visualization_progress(
            "visualization_image",
            50,
            "二维叶型截面与子午面已生成",
            image_path="/api/artifacts/a_1111111111111111",
        )

    assert events[0]["stage"] == "visualization_image"
    assert events[0]["component_id"] == "compressor"


def test_agent_status_preserves_instance_ids_and_exposes_task_subtypes() -> None:
    events = []
    state = {
        "component_id": "turbine",
        "task_queue": ["simulate", "simulate_2"],
        "current_task_index": 1,
        "task_subtypes": {"simulate": "cfd", "simulate_2": "structural"},
    }

    with bind_agent_status_callback(events.append):
        push_agent_status("coordinator", "simulation_expert", "分派仿真任务", state)

    assert events[0]["task_queue"] == ["simulate", "simulate_2"]
    assert events[0]["task_subtypes"] == {
        "simulate": "cfd",
        "simulate_2": "structural",
    }
    assert events[0]["component_id"] == "turbine"

    broker = ProgressBroker()
    subscriber = broker.subscribe("session", "turn")
    broker.forward_engineering_event("session", events[0], turn_id="turn")
    projected = json.loads(subscriber.get_nowait())
    assert projected["task_subtypes"]["simulate_2"] == "structural"
    assert projected["component_id"] == "turbine"
