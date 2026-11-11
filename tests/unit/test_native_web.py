"""真实 Flask 入口与原生图的会话、历史、SSE 合同（工程进程使用替身）。"""

import json
from pathlib import Path

from langchain_core.messages import AIMessage

from engine_agent.bootstrap import create_application_container
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.platform import Settings
from engine_agent.web.app import create_app
from engine_agent.web.services import WebServices
from engine_agent.web.services.native_state import build_native_accepted_state
from test_native_graph import ScriptedModel, call, report


def test_legacy_waiting_keeps_results_but_never_inherits_execution():
    previous = {
        "component_id": "compressor", "waiting_for_user": True,
        "task_queue": ["simulate"], "pending_action": {"confirmed": True},
        "component_state": {"geometry_reference": "a_123", "pending_simulation_confirmation": True},
        "tool_results": {"geometry": {"data": {"geometry_reference": "a_123"}}},
    }
    state = build_native_accepted_state(
        "continue", "en", previous, session_id="s", turn_id="t", execution_id="e",
        checkpoint_stage="waiting",
    )
    assert state["component_id"] == "chief"
    assert "task_queue" not in state
    assert "pending_action" not in state
    assert state["component_state"] == {"geometry_reference": "a_123"}
    assert state["component_workspaces"]["compressor"]["tool_results"] == previous["tool_results"]


def test_native_http_interrupt_restart_history_and_cancel(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    services = WebServices.from_container(container)
    first = ScriptedModel(responses=[call("ask_user", {"question": "Which geometry?"})])
    workflow = NativeAgentWorkflow(
        settings=settings, checkpoint_path=tmp_path / "agent_graph.sqlite3",
        model_factory=lambda _identity, _mode: first,
    )
    services.runtime_config.workflow = workflow
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
    response = client.post("/api/chat", json={"session_id": "native-web", "message": "Show geometry", "planning_mode": "fast"})
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["requires_user_input"]
    assert payload["component_id"] == "chief"
    checkpoint = container.session_repository.get_checkpoint("native-web")
    assert checkpoint["state"]["native_checkpointing"]
    assert "messages" not in checkpoint["state"]
    events = [json.loads(item) for item in services.progress.backlogs[("native-web", payload["turn_id"])]]
    assert any(event.get("role") == "chief" and event.get("phase") == "waiting" for event in events)
    restored = client.post("/api/sessions/native-web/restore")
    assert restored.status_code == 200
    assert restored.get_json()["component_id"] == "performance"
    assert restored.get_json()["continuation"]["resumable"]
    assert restored.get_json()["collaboration_log"] == checkpoint["state"]["collaboration_log"]
    assert any(event.get("phase") == "waiting" for event in restored.get_json()["collaboration_log"])
    workflow.close()

    next_model = ScriptedModel(responses=[AIMessage(content="Geometry reference accepted")])
    workflow = NativeAgentWorkflow(
        settings=settings, checkpoint_path=tmp_path / "agent_graph.sqlite3",
        model_factory=lambda _identity, _mode: next_model,
    )
    services.runtime_config.workflow = workflow
    response = client.post("/api/chat", json={"session_id": "native-web", "message": "Existing geometry"})
    assert response.status_code == 200
    assert response.get_json()["message"] == "Geometry reference accepted"
    history = client.get("/api/history?session_id=native-web").get_json()["history"]
    assert [item["user_message"] for item in history] == ["Show geometry", "Existing geometry"]
    assert client.post("/api/chat/cancel", json={"session_id": "native-web"}).status_code == 200
    assert client.post("/api/chat/cancel", json={"session_id": "../invalid"}).status_code == 400
    workflow.close()
    container.close()


def test_fact_projection_preserves_gallery_views_and_component_identity():
    output = {}
    views = [{"image_path": "/api/artifacts/a_0000000000000001", "json_path": "", "label": "2D"},
             {"image_path": "/api/artifacts/a_0000000000000002", "json_path": "/api/artifacts/a_0000000000000003", "label": "3D"}]
    NativeAgentWorkflow._project_facts(output, [{
        "component": "compressor", "tool": "blade_visualization_tool", "status": "success",
        "data": {"views": views, "image_path": views[1]["image_path"], "json_path": views[1]["json_path"]},
    }])
    assert output["_visualization_all_schemes"] == views
    assert output["workspace_component_id"] == "compressor"
    assert output["visualization_json_path"] == views[1]["json_path"]
    assert output["component_workspaces"]["compressor"]["component_state"]["views"] == views
