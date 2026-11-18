"""真实 Flask 入口与原生图的会话、历史、SSE 合同（工程进程使用替身）。"""

import json
from pathlib import Path
import sqlite3
import pytest

from langchain_core.messages import AIMessage

from engine_agent.bootstrap import create_application_container
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.platform import Settings
from engine_agent.web.app import create_app
from engine_agent.web.services import WebServices
from engine_agent.web.services.native_state import build_native_accepted_state
from test_native_graph import ScriptedModel, call, report, turn_report, setup_graph
from engine_agent.tooling.contracts import TaskResult, TaskStatus


def test_legacy_waiting_keeps_results_but_never_inherits_execution():
    previous = {
        "component_id": "compressor",
        "waiting_for_user": True,
        "task_queue": ["simulate"],
        "pending_action": {"confirmed": True},
        "component_state": {"geometry_reference": "a_123", "pending_simulation_confirmation": True},
        "tool_results": {"geometry": {"data": {"geometry_reference": "a_123"}}},
    }
    state = build_native_accepted_state(
        "continue",
        "en",
        previous,
        session_id="s",
        turn_id="t",
        execution_id="e",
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
        settings=settings,
        checkpoint_path=tmp_path / "agent_graph.sqlite3",
        model_factory=lambda _identity, _mode: first,
    )
    services.runtime_config.workflow = workflow
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
    response = client.post(
        "/api/chat",
        json={"session_id": "native-web", "message": "Show geometry", "planning_mode": "fast"},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["requires_user_input"]
    assert payload["component_id"] == "chief"
    checkpoint = container.session_repository.get_checkpoint("native-web")
    assert checkpoint["state"]["native_checkpointing"]
    assert "messages" not in checkpoint["state"]
    events = [
        json.loads(item) for item in services.progress.backlogs[("native-web", payload["turn_id"])]
    ]
    assert any(event.get("role") == "chief" and event.get("phase") == "waiting" for event in events)
    restored = client.post("/api/sessions/native-web/restore")
    assert restored.status_code == 200
    assert restored.get_json()["component_id"] == "performance"
    assert restored.get_json()["continuation"]["resumable"]
    assert restored.get_json()["collaboration_log"] == checkpoint["state"]["collaboration_log"]
    assert any(
        event.get("phase") == "waiting" for event in restored.get_json()["collaboration_log"]
    )
    workflow.close()

    next_model = ScriptedModel(responses=[turn_report("Geometry reference accepted")])
    workflow = NativeAgentWorkflow(
        settings=settings,
        checkpoint_path=tmp_path / "agent_graph.sqlite3",
        model_factory=lambda _identity, _mode: next_model,
    )
    services.runtime_config.workflow = workflow
    response = client.post(
        "/api/chat", json={"session_id": "native-web", "message": "Existing geometry"}
    )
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
    views = [
        {"image_path": "/api/artifacts/a_0000000000000001", "json_path": "", "label": "2D"},
        {
            "image_path": "/api/artifacts/a_0000000000000002",
            "json_path": "/api/artifacts/a_0000000000000003",
            "label": "3D",
        },
    ]
    NativeAgentWorkflow._project_facts(
        output,
        [
            {
                "component": "compressor",
                "tool": "blade_visualization_tool",
                "status": "success",
                "data": {
                    "views": views,
                    "image_path": views[1]["image_path"],
                    "json_path": views[1]["json_path"],
                },
            }
        ],
    )
    projected = output["_visualization_all_schemes"]
    assert [{key: item[key] for key in view} for item, view in zip(projected, views)] == views
    assert all(
        item["component_id"] == "compressor" and item["display_target"] == "gallery"
        for item in projected
    )
    assert output["workspace_component_id"] == "compressor"
    assert output["visualization_json_path"] == views[1]["json_path"]
    assert output["component_workspaces"]["compressor"]["component_state"]["views"] == views


@pytest.mark.parametrize("cleanup_failure", [False, True])
def test_direct_waiting_cancel_updates_restore_and_recovers_old_interrupt(
    isolated_container, tmp_path, monkeypatch, cleanup_failure
):
    workflow, registry, models = setup_graph(
        tmp_path,
        {"chief": [call("ask_user", {"question": "旧任务工况？"}), turn_report("新任务答复")]},
    )
    object.__setattr__(isolated_container, "tool_registry", registry)
    services = WebServices.from_container(isolated_container)
    services.runtime_config.workflow = workflow
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
    session = "cancel-waiting"
    config = {"configurable": {"thread_id": session}}

    def fail_cleanup(_thread_id):
        raise sqlite3.OperationalError("database is locked")

    try:
        waiting = client.post("/api/chat", json={"session_id": session, "message": "旧请求"})
        assert waiting.status_code == 200 and waiting.json["requires_user_input"]
        turn_id = waiting.json["turn_id"]
        with monkeypatch.context() as patch:
            if cleanup_failure:
                patch.setattr(workflow.checkpointer, "delete_thread", fail_cleanup)
            cancelled = client.post("/api/chat/cancel", json={"session_id": session})
            assert cancelled.status_code == 200 and cancelled.json["cancelled"]
            assert bool(workflow.checkpointer.get_tuple(config)) is cleanup_failure
            restored = client.post(f"/api/sessions/{session}/restore")
            assert restored.json["last_turn_status"] == "stopped"
            assert restored.json["continuation"]["resumable"] is False
            assert "user_question" not in restored.json["continuation"]
            snapshot = client.get(f"/api/progress/{session}/snapshot?turn_id={turn_id}")
            assert snapshot.json["turn_status"] == "stopped"
            if cleanup_failure:
                blocked = client.post("/api/chat", json={"session_id": session, "message": "请重试"})
                assert blocked.status_code == 500
                assert models["chief"].cursor == 1
        fresh = client.post("/api/chat", json={"session_id": session, "message": "新请求"})
        assert fresh.status_code == 200 and fresh.json["message"] == "新任务答复"
        assert models["chief"].seen[-1][-1].content == "新请求"
    finally:
        services.close()


@pytest.mark.parametrize("outcome", ["partial", "failed"])
def test_native_http_outcome_sse_snapshot_and_restore_agree(tmp_path, outcome):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    services = WebServices.from_container(container)
    issues = ["第二个方案缺少几何"]

    def handler(payload, context):
        if outcome == "partial" and payload.value == 1:
            return TaskResult(TaskStatus.SUCCESS, data={"value": 7})
        return TaskResult(TaskStatus.ERROR, message=issues[0])

    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "两个方案"}),
                turn_report(
                    "第一个方案完成，第二个未完成" if outcome == "partial" else "没有完成方案",
                    outcome,
                    issues,
                ),
            ],
            "compressor": [
                call("delegate_compressor_geometry", {"goal": "两个方案"}),
                report("failed"),
            ],
            "compressor.geometry": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            **call("compressor_geometry_tool", {"value": 1}).tool_calls[0],
                            "id": "scheme1",
                        }
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            **call("compressor_geometry_tool", {"value": 2}).tool_calls[0],
                            "id": "scheme2",
                        }
                    ],
                ),
                report("failed"),
            ],
        },
        handler,
    )
    object.__setattr__(container, "tool_registry", registry)
    services.runtime_config.workflow = workflow
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
    try:
        response = client.post(
            "/api/chat", json={"session_id": "outcome", "message": "生成两个方案"}
        )
        assert response.status_code == (200 if outcome == "partial" else 422)
        payload = response.get_json()
        assert payload["workflow_status"] == outcome
        assert payload["issues"] == issues
        assert payload["type"] == ("response" if outcome == "partial" else "error")
        assert (payload["error"] is None) == (outcome == "partial")
        turn = container.session_repository.get_turn(payload["turn_id"])
        assert turn["status"] == outcome
        assert turn["finished_at"]
        events = [
            json.loads(event)
            for event in services.progress.backlogs[("outcome", payload["turn_id"])]
        ]
        assert events[-1]["workflow_status"] == outcome
        assert events[-1]["type"] == ("complete" if outcome == "partial" else "error")
        snapshot = client.get(
            f'/api/progress/outcome/snapshot?turn_id={payload["turn_id"]}'
        ).get_json()
        restored = client.post("/api/sessions/outcome/restore").get_json()
        assert snapshot["turn_status"] == restored["last_turn_status"] == outcome
        assert snapshot["issues"] == restored["issues"] == issues
        assert restored["workflow_status"] == outcome
        if outcome == "partial":
            assert payload["component_state"]["value"] == 7
            assert snapshot["component_workspaces"]["compressor"]["component_state"]["value"] == 7
    finally:
        workflow.close()
        container.close()
