"""真实用户流程：并行浏览、等待任务恢复及前台最终状态。"""

import json
from copy import deepcopy
from threading import Event

import pytest
from langchain_core.messages import AIMessage

from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow, TurnResult
from engine_agent.web.factory import create_app
from engine_agent.web.services.background_tasks import WorkflowUnavailable
from test_native_graph import ScriptedModel, turn_report


def application(container, workflow=None):
    app = create_app({"TESTING": True}, container=container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = workflow
    return app, services


def test_unconfigured_submit_does_not_create_task_or_turn(isolated_container):
    app, services = application(isolated_container)
    c = isolated_container
    c.session_registry.save("owner")
    before = c.session_repository.load("owner")
    try:
        with pytest.raises(WorkflowUnavailable):
            services.background_tasks.submit({"session_id": "owner", "user_input": "work"}, "work")
        assert c.session_repository.load("owner") == before
        assert c.session_repository.list_runs(session_id="owner", kind="agent_task") == []
        response = app.test_client().post("/api/conversation", json={"session_id": "owner", "message": "hello"})
        assert response.status_code == 503
        assert c.session_repository.load("owner") == before
    finally:
        services.background_tasks.close()


def test_restore_other_session_during_work_is_snapshot_only(isolated_container):
    entered, release = Event(), Event()

    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            return TurnResult(status="completed", summary=submit_task("work")["task_id"])

        def run_turn(self, state, **kwargs):
            entered.set()
            assert release.wait(10)
            return {**state, "workflow_status": "completed", "final_result": "done"}

    c = isolated_container
    app, services = application(c, Workflow())
    client = app.test_client()
    memory = c.session_registry.get("history_b")
    memory.add_user_message("saved question")
    c.session_registry.save("history_b")
    c.session_repository.save_checkpoint("history_b", {"native_checkpointing": True, "waiting_for_user": True, "user_question": "saved confirmation"}, "waiting")
    before_memory = memory.snapshot()
    before_checkpoint = c.session_repository.get_checkpoint("history_b")
    services.state.sessions["history_b"] = {"state": {"sentinel": "execution cache"}}
    before_cache = deepcopy(services.state.sessions)
    try:
        assert client.post("/api/conversation", json={"session_id": "running_a", "message": "work"}).status_code == 200
        assert entered.wait(5)
        for owner in ("history_b", "running_a"):
            response = client.post(f"/api/sessions/{owner}/restore")
            assert response.status_code == 200, response.json
        assert services.state.active_job_session_id == "running_a"
        assert services.state.sessions == before_cache
        assert memory.snapshot() == before_memory
        assert c.session_repository.get_checkpoint("history_b") == before_checkpoint
    finally:
        release.set()
        services.background_tasks.close()
    assert client.delete("/api/sessions/history_b", json={"confirm": "history_b"}).status_code == 200
    assert client.post("/api/sessions/history_b/restore").status_code == 409


@pytest.mark.parametrize("outcome,code,persisted", [("completed", 200, "succeeded"), ("partial", 200, "partial"), ("failed", 422, "failed"), ("missing_report", 422, "failed")])
def test_native_conversation_status_agrees_in_http_database_sse(isolated_container, tmp_path, outcome, code, persisted):
    issues = [] if outcome == "completed" else ["unresolved requirement"]
    missing = outcome == "missing_report"
    model = ScriptedModel(responses=[AIMessage(content="plain")] * 3 if missing else [turn_report("actual result", status=outcome, issues=issues)])
    workflow = NativeAgentWorkflow(settings=isolated_container.settings, checkpoint_path=tmp_path / "graph.sqlite3", model_factory=lambda *args: model)
    app, services = application(isolated_container, workflow)
    try:
        response = app.test_client().post("/api/conversation", json={"session_id": "owner", "message": "work"})
        assert response.status_code == code
        data = response.json
        if missing:
            outcome, issues = "failed", data["issues"]
            assert issues and model.cursor == 3
        assert data["workflow_status"] == outcome and data["issues"] == issues
        turn = isolated_container.session_repository.get_turn(data["turn_id"])
        assert turn["status"] == persisted
        assert turn["error"] == ({"issues": issues} if issues else None)
        events = [json.loads(item) for item in services.progress.backlogs[("owner", data["turn_id"])]]
        assert events[-1]["workflow_status"] == outcome
        assert events[-1]["issues"] == issues
        restored = app.test_client().post("/api/sessions/owner/restore").json
        assert restored["workflow_status"] == outcome and restored["issues"] == issues
    finally:
        services.background_tasks.close()
        workflow.close()


def test_failed_frontend_report_keeps_submitted_engineering_task(isolated_container):
    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            submit_task("already submitted")
            return TurnResult(status="failed", summary="report failed", issues=["missing final report"])

        def run_turn(self, state, **kwargs):
            return {**state, "workflow_status": "completed", "final_result": "completed geometry"}

    app, services = application(isolated_container, Workflow())
    try:
        response = app.test_client().post("/api/conversation", json={"session_id": "owner", "message": "work"})
        assert response.status_code == 422
        services.background_tasks.executor.submit(lambda: None).result(timeout=5)
        assert services.background_tasks.list_tasks("owner")[0]["status"] == "completed"
        assert "completed geometry" in str(isolated_container.session_registry.get("owner").snapshot())
    finally:
        services.background_tasks.close()


def test_conversation_exception_remains_http_500(isolated_container):
    class Workflow:
        def converse(self, *args, **kwargs):
            raise RuntimeError("connection failed")

    app, services = application(isolated_container, Workflow())
    try:
        response = app.test_client().post("/api/conversation", json={"message": "work"})
        assert response.status_code == 500
        assert response.json["workflow_status"] == "failed"
    finally:
        services.background_tasks.close()
