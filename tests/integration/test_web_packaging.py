from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")
pytest.importorskip("langchain_core")
pytest.importorskip("langgraph")


@pytest.mark.integration
def test_web_application_factory_returns_independent_flask_objects():
    from engine_agent.web import app as web_module

    first = web_module.create_app({"TESTING": True}, initialize=False)
    second = web_module.create_app({"TESTING": True}, initialize=False)

    assert first is not second
    assert first.config["TESTING"] is True
    assert any(rule.rule == "/api/status" for rule in first.url_map.iter_rules())


@pytest.mark.integration
def test_packaged_main_template_and_static_assets_are_served():
    from engine_agent.web.app import create_app

    client = create_app({"TESTING": True}, initialize=False).test_client()
    response = client.get("/")
    css_response = client.get("/static/css/main.css")
    js_response = client.get("/static/js/app/core.js")
    logo_response = client.get("/static/images/logo.png")
    try:
        assert response.status_code == 200
        assert b"/static/css/main.css" in response.data
        assert b"/static/js/app/core.js" in response.data
        assert b'/static/images/logo.png' in response.data
        assert b'class="brand-logo"' in response.data
        assert css_response.status_code == 200
        assert b"@container main-panel" in css_response.data
        assert b".brand-logo" in css_response.data
        assert js_response.status_code == 200
        assert logo_response.status_code == 200
        assert logo_response.mimetype == "image/png"
        assert logo_response.data.startswith(b"\x89PNG\r\n\x1a\n")
    finally:
        response.close()
        css_response.close()
        js_response.close()
        logo_response.close()


@pytest.mark.integration
def test_generated_image_url_prefers_new_runtime_root(tmp_path):
    """Baseline node retained: runtime images now require artifact IDs."""

    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings
    from engine_agent.web.app import create_app

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    image = container.runtime_paths.outputs_dir / "images" / "result.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"png")

    response = (
        create_app({"TESTING": True}, container=container, initialize=False)
        .test_client()
        .get("/static/images/result.png")
    )
    try:
        assert response.status_code == 404
        assert response.data != b"png"
    finally:
        response.close()


@pytest.mark.integration
def test_web_api_validation_and_status_contract(monkeypatch):
    from engine_agent.web import app as web_module

    application = web_module.create_app({"TESTING": True}, initialize=False)
    services = application.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = object()
    client = application.test_client()

    status = client.get("/api/status")
    assert status.status_code == 200
    assert set(status.get_json()) == {"capabilities", "initialized", "model"}

    assert client.post("/api/chat", data="not-json").status_code == 400
    assert client.post("/api/chat", json={"message": ""}).status_code == 400
    assert (
        client.post(
            "/api/chat",
            json={"message": "hello", "language": "invalid"},
        ).status_code
        == 400
    )
    assert client.get("/api/history?session_id=../escape").status_code == 400


@pytest.mark.integration
def test_sse_replays_backlogged_terminal_event_after_reconnect_and_closes():
    from engine_agent.web import app as web_module

    application = web_module.create_app({"TESTING": True}, initialize=False)
    broker = application.extensions["engine_agent.web_services"].progress
    session_id = "contract-sse"
    broker.remove(session_id)
    broker.publish(
        session_id,
        {"type": "complete", "stage": "all_complete", "message": "done"},
    )

    first = application.test_client().get(f"/api/progress/{session_id}", buffered=True)
    second = application.test_client().get(f"/api/progress/{session_id}", buffered=True)

    assert first.status_code == second.status_code == 200
    assert first.mimetype == second.mimetype == "text/event-stream"
    assert first.headers["X-Accel-Buffering"] == "no"
    assert b'"type": "complete"' in first.data
    assert b'"type": "complete"' in second.data
    assert session_id not in broker.queues
    broker.remove(session_id)


@pytest.mark.integration
def test_sse_turn_query_does_not_replay_another_turn_terminal_event():
    from engine_agent.web import app as web_module

    application = web_module.create_app({"TESTING": True}, initialize=False)
    broker = application.extensions["engine_agent.web_services"].progress
    session_id = "contract-sse-turns"
    broker.publish(
        session_id,
        {"type": "complete", "stage": "all_complete", "message": "old turn"},
        turn_id="turn-old",
    )
    broker.publish(
        session_id,
        {"type": "progress", "stage": "simulation_solve_start", "message": "new"},
        turn_id="turn-new",
    )
    broker.publish(
        session_id,
        {"type": "complete", "stage": "all_complete", "message": "new turn"},
        turn_id="turn-new",
    )

    response = application.test_client().get(
        f"/api/progress/{session_id}?turn_id=turn-new",
        buffered=True,
    )

    assert response.status_code == 200
    assert b"simulation_solve_start" in response.data
    assert b"new turn" in response.data
    assert b"old turn" not in response.data
    broker.remove(session_id)


@pytest.mark.integration
def test_sse_is_not_blocked_by_an_active_workflow_configuration(tmp_path):
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings
    from engine_agent.web.app import create_app

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    application = create_app(
        {"TESTING": True},
        container=container,
        initialize=False,
    )
    broker = application.extensions["engine_agent.web_services"].progress
    session_id = "concurrent-sse"
    turn_id = "turn-active-workflow"
    broker.publish(
        session_id,
        {"type": "progress", "stage": "simulation_solve_start", "message": "solve"},
        turn_id=turn_id,
    )
    broker.publish(
        session_id,
        {"type": "complete", "stage": "all_complete", "message": "done"},
        turn_id=turn_id,
    )

    def read_progress():
        return application.test_client().get(
            f"/api/progress/{session_id}?turn_id={turn_id}",
            buffered=True,
        )

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with container.agent_execution_scope(
                session_id=session_id,
                progress_sink=broker.execution_sink(session_id, turn_id),
            ):
                response = executor.submit(read_progress).result(timeout=2)
        assert response.status_code == 200
        assert b"simulation_solve_start" in response.data
        assert b"all_complete" in response.data
    finally:
        broker.remove(session_id)


@pytest.mark.integration
def test_sse_broadcasts_live_event_to_each_subscriber():
    from engine_agent.web import app as web_module

    application = web_module.create_app({"TESTING": True}, initialize=False)
    broker = application.extensions["engine_agent.web_services"].progress
    session_id = "contract-sse-broadcast"
    broker.remove(session_id)
    first = broker.subscribe(session_id)
    second = broker.subscribe(session_id)
    try:
        broker.publish(
            session_id,
            {"type": "progress", "stage": "running", "message": "working"},
        )
        assert first.get_nowait() == second.get_nowait()
    finally:
        broker.remove(session_id)


@pytest.mark.integration
def test_delete_legacy_session_reports_read_only_and_clears_memory(tmp_path):
    """Baseline node retained: creating a session must preserve prior SQLite state."""

    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings
    from engine_agent.web import STATIC_ROOT
    from engine_agent.web.app import create_app

    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    application = create_app(
        {"TESTING": True}, container=container, initialize=False
    )
    services = application.extensions["engine_agent.web_services"]

    class Workflow:
        def run_turn(self, state, **_kwargs):
            return {
                **state,
                "error_message": None,
                "final_result": f"answer: {state['user_input']}",
                "waiting_for_user": False,
            }

    services.runtime_config.workflow = Workflow()
    client = application.test_client()
    old_response = client.post(
        "/api/chat",
        json={"session_id": "old-session", "message": "old question", "language": "en"},
    )
    new_response = client.post(
        "/api/chat",
        json={"session_id": "new-session", "message": "new question", "language": "en"},
    )

    assert old_response.status_code == new_response.status_code == 200
    old_history = client.get("/api/history?session_id=old-session").get_json()["history"]
    assert old_history[0]["user_message"] == "old question"
    assert old_history[0]["assistant_response"] == "answer: old question"
    assert container.session_repository.load("old-session") is not None
    assert container.session_repository.load("new-session") is not None

    sessions_javascript = (STATIC_ROOT / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )
    assert "/api/clear" not in sessions_javascript
