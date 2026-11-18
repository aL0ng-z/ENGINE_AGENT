"""当前 HTTP/启动入口的状态所有权与公开错误回归。"""

from concurrent.futures import ThreadPoolExecutor
from importlib import reload
from threading import Event

import pytest

from engine_agent.composition.container import create_application_container
from engine_agent.platform.settings import Settings
from engine_agent.web.factory import create_app


def test_busy_restore_does_not_replace_running_turn_memory(isolated_container):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    registry = isolated_container.session_registry
    registry.save("restore-race")
    memory = registry.get("restore-race")
    started, finish = Event(), Event()

    class Workflow:
        def run_turn(self, state, **_kwargs):
            started.set()
            assert finish.wait(10)
            return {**state, "final_result": "done", "waiting_for_user": False}

    services.runtime_config.workflow = Workflow()
    with ThreadPoolExecutor(max_workers=1) as pool:
        turn = pool.submit(
            lambda: app.test_client().post(
                "/api/chat",
                json={"session_id": "restore-race", "turn_id": "race-turn", "message": "hello"},
            )
        )
        try:
            assert started.wait(10)
            before = memory.snapshot()
            checkpoint = isolated_container.session_repository.get_checkpoint("restore-race")
            running_turn = isolated_container.session_repository.get_turn("race-turn")
            response = app.test_client().post("/api/sessions/restore-race/restore")
            assert response.status_code == 200
            assert response.json["status"] == "success"
            assert response.json["conversation_history"] == before["conversation_history"]
            assert response.json["last_turn_status"] == "running"
            assert registry.get("restore-race") is memory
            assert memory.snapshot() == before
            assert (
                isolated_container.session_repository.get_checkpoint("restore-race") == checkpoint
            )
            assert isolated_container.session_repository.get_turn("race-turn") == running_turn
        finally:
            finish.set()
        assert turn.result(timeout=10).status_code == 200
    assert app.test_client().post("/api/sessions/restore-race/restore").status_code == 200


@pytest.mark.parametrize("language", [[], {}, True, None])
def test_invalid_language_has_no_turn_side_effect(isolated_container, language):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    app.extensions["engine_agent.web_services"].runtime_config.workflow = object()
    response = app.test_client().post(
        "/api/chat", json={"message": "hello", "turn_id": "invalid-turn", "language": language}
    )
    assert response.status_code == 400
    assert isolated_container.session_repository.get_turn("invalid-turn") is None


@pytest.mark.parametrize("body", [[], [1], "text", 42, True, None])
@pytest.mark.parametrize(
    "method,url", [("POST", "/api/sessions/save"), ("DELETE", "/api/sessions/missing")]
)
def test_session_json_requires_an_object(isolated_container, body, method, url):
    import json

    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    response = app.test_client().open(
        url, method=method, data=json.dumps(body), content_type="application/json"
    )
    assert response.status_code == 400
    services = app.extensions["engine_agent.web_services"]

    def lock_available():
        assert services.state.begin_exclusive()
        services.state.end_exclusive()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(lock_available).result(timeout=5)


def test_wsgi_import_does_not_construct_an_application(monkeypatch):
    from engine_agent.web import app as module, factory

    def forbidden(**kwargs):
        pytest.fail("WSGI import constructed an application")

    with monkeypatch.context() as patch:
        patch.setattr(factory, "create_app", forbidden)
        reload(module)
        assert "app" in vars(module)
    reload(module)


def test_recovery_requires_one_owner_and_read_only_build_keeps_running_turn(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    first = create_application_container(settings, recover_runtime=True)
    try:
        first.session_registry.save("owner-test")
        first.session_repository.begin_turn("owner-test", "owner-turn", status="running")
        second = create_application_container(settings, recover_runtime=False)
        second.close()
        assert first.session_repository.get_turn("owner-turn")["status"] == "running"
        with pytest.raises(RuntimeError, match="owner|所有者|运行"):
            create_application_container(settings, recover_runtime=True)
        assert first.session_repository.get_turn("owner-turn")["status"] == "running"
    finally:
        first.close()
    restarted = create_application_container(settings, recover_runtime=True)
    try:
        assert restarted.session_repository.get_turn("owner-turn")["status"] == "interrupted"
    finally:
        restarted.close()


def test_wsgi_and_default_factory_share_production_ownership(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from engine_agent.composition import agent
    from engine_agent.engineering import client, connection
    from engine_agent.engineering.storage import EngineeringRepository
    from engine_agent.platform.paths import RuntimePaths
    from engine_agent.platform.runtime_owner import RuntimeOwner
    from engine_agent.web import app as wsgi

    configured = Settings.from_env({}, project_root=tmp_path)
    paths = RuntimePaths.for_engineering(configured)
    engineering = EngineeringRepository(paths.state_db, runtime_root=paths.data_dir)
    engineering.create_context("owner-test")
    original, _ = engineering.accept_call("owner-test", "request", "slow_tool", {}, {})
    engineering.update_call(original["call_id"], "running")
    monkeypatch.setattr(agent, "load_project_settings", lambda: configured)
    monkeypatch.setattr(connection, "ensure_service", lambda settings: None)
    monkeypatch.setattr(client, "EngineeringClient", lambda *args: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(client, "build_remote_registry", lambda client: SimpleNamespace(tools={}))
    monkeypatch.setattr(wsgi, "_application", None)
    first = wsgi._get_application().extensions["engine_agent.web_services"]
    try:
        assert first.container.runtime_paths.data_dir == configured.data_dir / "agent"
        with pytest.raises(RuntimeError, match="runtime owner"):
            create_app()
        with pytest.raises(RuntimeError, match="runtime owner"):
            RuntimeOwner.acquire(configured.data_dir / "agent")
    finally:
        first.close()

    second = create_app().extensions["engine_agent.web_services"]
    second.close()
    assert engineering.get_call("owner-test", call_id=original["call_id"])["state"] == "running"


def test_restore_releases_lock_on_invalid_component_and_load_error(isolated_container, monkeypatch):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    isolated_container.session_registry.save("restore-error")
    client = app.test_client()
    assert (
        client.post("/api/sessions/restore-error/restore?component_id=invalid").status_code == 400
    )

    def broken(session_id):
        raise RuntimeError("temporary failure")

    with monkeypatch.context() as patch:
        patch.setattr(isolated_container.session_registry, "get", broken)
        assert client.post("/api/sessions/restore-error/restore").status_code == 500
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert (
            pool.submit(
                lambda: app.test_client().post("/api/sessions/restore-error/restore").status_code
            ).result(timeout=5)
            == 200
        )


def test_viewer_failure_uses_stable_public_error_in_all_details(isolated_container, monkeypatch):
    container = isolated_container
    app = create_app({"TESTING": True}, container=container, initialize=False)
    result = container.runtime_paths.runs_dir / "r_0000000000000001" / "result" / "viewer"
    result.mkdir(parents=True)
    (result / "surface.vtu").write_text("mesh", encoding="utf-8")
    artifact = container.artifact_store.register_existing(
        result, session_id="viewer-error", execution_id="viewer-exec", role="result", kind="cfd"
    )

    def broken(**kwargs):
        raise RuntimeError("C:/private/model.pth https://internal.invalid secret-placeholder")

    monkeypatch.setattr(container.component_runtime("compressor"), "viewer_launcher", broken)
    response = app.test_client().post(
        f"/api/visualization/{artifact.artifact_id}/activate", json={"session_id": "viewer-error"}
    )
    assert response.status_code == 503
    data = response.get_json()
    assert data["error_code"] == data["presentation"]["error_code"] == "viewer_launch_failed"
    assert data["presentation"]["retryable"] is True
    for private in ("C:/private", "internal.invalid", "secret-placeholder"):
        assert private not in response.get_data(as_text=True)
        assert private not in str(container.session_registry.get("viewer-error").snapshot())


def test_runtime_owner_cross_process_lock_and_exit_release(tmp_path):
    import subprocess
    import sys
    from engine_agent.platform.runtime_owner import RuntimeOwner

    script = (
        "from pathlib import Path\n"
        "import sys\n"
        "from engine_agent.platform.runtime_owner import RuntimeOwner\n"
        "try:\n"
        "    owner = RuntimeOwner.acquire(Path(sys.argv[1]))\n"
        "except RuntimeError:\n"
        "    sys.exit(2)\n"
    )
    owner = RuntimeOwner.acquire(tmp_path)
    try:
        assert (
            subprocess.run(
                [sys.executable, "-B", "-c", script, str(tmp_path)], timeout=30
            ).returncode
            == 2
        )
    finally:
        owner.close()
    assert (
        subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path)], timeout=30).returncode
        == 0
    )
    RuntimeOwner.acquire(tmp_path).close()
