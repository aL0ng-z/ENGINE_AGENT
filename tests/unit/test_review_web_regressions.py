"""审查修复：配置并发、本机来源边界、任务取消和 Viewer 状态复用。"""

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
import atexit

import pytest
from flask import Flask

from engine_agent.orchestration.adapters.langgraph.native_graph import TurnResult
from engine_agent.platform.http_security import install_http_security
from engine_agent.web.factory import create_app


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1:5002", "[::1]:5002", "192.168.1.10:5002"])
def test_allowed_hosts_and_browser_origins(host):
    app = Flask(__name__)
    install_http_security(app, host="192.168.1.10", allowed_origins=["https://trusted.example"])
    app.add_url_rule("/write", view_func=lambda: "ok", methods=["GET", "POST"])
    client = app.test_client()
    assert client.post("/write", headers={"Host": host}).status_code == 200
    assert client.post("/write", headers={"Host": host, "Origin": f"http://{host}"}).status_code == 200
    assert client.post("/write", headers={"Host": host, "Origin": "https://trusted.example"}).status_code == 200
    assert client.post("/write", headers={"Host": host, "Origin": "https://evil.example"}).status_code == 403
    assert client.post("/write", headers={"Host": host, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/write", headers={"Host": "rebind.example"}).status_code == 400


def test_configuration_cannot_close_active_conversation_or_queued_workflow(isolated_container, monkeypatch):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    entered, release = Event(), Event()
    closed = []

    class Workflow:
        def converse(self, *args, **kwargs):
            entered.set()
            assert release.wait(5)
            return TurnResult(status="completed", summary=("reply"))

        def close(self):
            closed.append(True)

    old = Workflow()
    services.runtime_config.workflow = old
    services.runtime_config.connection_tester = lambda *args: None
    services.runtime_config.workflow_factory = lambda: object()
    unregister = []
    monkeypatch.setattr(atexit, "unregister", lambda callback: unregister.append(callback))
    config = {"api_key": "test", "base_url": "https://example.com", "model_name": "test"}
    try:
        with ThreadPoolExecutor() as pool:
            conversation = pool.submit(lambda: app.test_client().post("/api/conversation", json={"message": "hello"}))
            assert entered.wait(5)
            try:
                assert app.test_client().post("/api/config", json=config).status_code == 409
                assert not closed
            finally:
                release.set()
            assert conversation.result().status_code == 200
        services.background_tasks._futures["pending"] = Future()
        assert app.test_client().post("/api/config", json=config).status_code == 409
        services.background_tasks._futures["pending"].cancel()
        assert app.test_client().post("/api/config", json=config).status_code == 200
        assert closed == [True]
        services.close()
        assert closed == [True]  # 替换后的统一关闭不重复关闭旧图。
        assert services.close in unregister
        assert old.close not in unregister
    finally:
        release.set()
        services.close()


def test_stale_running_task_cancel_and_constructor_do_not_corrupt_recovery(isolated_container):
    c = isolated_container
    c.session_registry.save("owner")
    c.session_repository.begin_turn("owner", "turn_old", status="running")
    c.session_repository.save_run(run_id="task_old", session_id="owner", turn_id="turn_old", kind="agent_task", status="running")
    c.session_repository.begin_turn("owner", "turn_queue", status="accepted")
    c.session_repository.save_run(run_id="task_queue", session_id="owner", turn_id="turn_queue", kind="agent_task", status="queued")
    app = create_app({"TESTING": True}, container=c, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    try:
        assert c.session_repository.get_run("task_queue")["status"] == "queued"
        result = app.test_client().post("/api/tasks/task_old/cancel", json={"session_id": "owner"})
        assert result.status_code == 200
        assert result.json["status"] == "interrupted"
    finally:
        services.background_tasks.close()


def test_late_cancel_wins_over_completed_return(isolated_container):
    from engine_agent.tooling.adapters.agent_execution import current_tool_execution

    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]

    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            return TurnResult(status="completed", summary=(submit_task("work")["task_id"]))

        def run_turn(self, state, **kwargs):
            current_tool_execution().context.cancellation_token.cancel()
            return {**state, "workflow_status": "completed", "final_result": "done"}

    services.runtime_config.workflow = Workflow()
    try:
        response = app.test_client().post("/api/conversation", json={"session_id": "owner", "message": "work"})
        assert response.status_code == 200
        services.background_tasks.executor.submit(lambda: None).result(timeout=5)
        assert services.background_tasks.list_tasks("owner")[0]["status"] == "stopped"
        assert services.background_tasks.list_tasks("owner")[0]["result"]["workflow_status"] == "stopped"
    finally:
        services.background_tasks.close()


def test_viewer_runtime_shares_locks_and_ready_mesh(isolated_container, monkeypatch):
    from importlib import import_module
    viewer = import_module("engine_agent.viewer.app")
    runtime = viewer.ViewerRuntime.from_settings(isolated_container.settings, isolated_container.runtime_paths)
    clone = runtime.with_default_artifact("a_0123456789abcdef")
    assert clone.viewer_states is runtime.viewer_states
    assert clone.viewer_states_lock is runtime.viewer_states_lock
    assert clone.scene_cleanup_lock is runtime.scene_cleanup_lock
    loads, verifies = [], []
    monkeypatch.setattr(viewer, "resolve_artifact_directory", lambda *args: verifies.append(True) or isolated_container.runtime_paths.data_dir)
    processor = object()
    monkeypatch.setattr(viewer, "load_folder", lambda *args: loads.append(True) or (processor, "cfd"))
    assert viewer.load_artifact("a_0123456789abcdef", runtime)[0] is processor
    assert viewer.load_artifact("a_0123456789abcdef", clone)[0] is processor
    assert len(loads) == 1 and len(verifies) == 2


def test_sandbox_screenshot_uses_current_canvas_and_rejects_other_window(node_executable):
    import json
    from pathlib import Path
    import subprocess
    from engine_agent.viewer.rendering.scene import _SCREENSHOT_BRIDGE

    template = (Path(__file__).parents[2] / "src/engine_agent/viewer/templates/index.html").read_text(encoding="utf-8")
    start = template.index("    async function captureScreenshot()")
    capture = template[start:template.index("    /*", start)]
    bridge = _SCREENSHOT_BRIDGE.removeprefix("<script>").removesuffix("</script>")
    script = r"""
const vm = require('vm'), assert = require('assert/strict');
const capture = JSON.parse(process.argv[1]), bridge = JSON.parse(process.argv[2]);
let receive, childReceive, downloads = 0, canvasReads = 0;
const png = new Blob(['current-camera-pixels'], {type: 'image/png'});
const parent = {}, button = {};
const child = {postMessage: message => {
    receive({source: {}, data: {type: 'engine-agent-screenshot-result', requestId: message.requestId, blob: png}});
    assert.equal(downloads, 0);
    childReceive({source: parent, data: message});
}};
parent.postMessage = message => receive({source: child, data: message});
const iframe = {src: 'http://localhost/static/scene.html', contentWindow: child};
const context = vm.createContext({
    Blob, console, Date,
    document: {
        getElementById: id => id === 'scene-frame' ? iframe : button,
        createElement: () => ({click() {downloads++;}, remove() {}}),
        body: {appendChild() {}}
    },
    window: {crypto: {randomUUID: () => 'request-1'},
        addEventListener: (_, fn) => receive = fn,
        removeEventListener: () => receive = null,
        setTimeout: () => 1, clearTimeout() {},
        URL: {createObjectURL: value => {assert.equal(value, png); return 'blob:current';}, revokeObjectURL() {}}},
    fetchWithTimeout: () => {throw new Error('server fallback must not replace current view');},
    alert: message => {throw new Error(message);}
});
vm.runInNewContext(bridge, {
    window: {parent, addEventListener: (_, fn) => childReceive = fn,
        global: {renderWindow: {captureImages(type, options) {
            assert.equal(type, 'image/png'); assert.equal(options.resetCamera, false);
            canvasReads++; return [Promise.resolve('data:image/png;base64,YQ==')];
        }}}},
    fetch: async url => {assert.ok(url.startsWith('data:image/png;')); return {blob: async () => png};}
});
vm.runInContext(capture, context);
(async () => {
    await childReceive({source: {}, data: {type: 'engine-agent-screenshot', requestId: 'spoof'}});
    assert.equal(canvasReads, 0);
    await context.captureScreenshot();
    assert.equal(canvasReads, 1); assert.equal(downloads, 1);
    assert.equal(button.disabled, false); assert.equal(receive, null);
    console.log('screenshot-verified');
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
    result = subprocess.run(
        [node_executable, "-e", script, json.dumps(capture), json.dumps(bridge)],
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "screenshot-verified" in result.stdout
