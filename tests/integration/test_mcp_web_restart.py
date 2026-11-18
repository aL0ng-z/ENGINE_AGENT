"""工程端持续运行时，Web 正常退出、崩溃及确认后的跨进程恢复。"""

import json
from pathlib import Path
import socket
import subprocess
import sys
from threading import Event, Thread
import time

import httpx
import pytest


def wait_until(check, *, timeout=50):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("等待受控进程超时")


def settings_for(root, url):
    from engine_agent.platform.settings import Settings
    return Settings.from_env({"ENGINE_AGENT_MCP_URL": url, "ENGINE_AGENT_DATA_DIR": str(root / "runtime")},
                             project_root=root)


def model_factory(mode):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    class RecoveryModel(BaseChatModel):
        identity: str

        @property
        def _llm_type(self):
            return "recovery-test"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            delegate = {"goal": "验证恢复", "allow_solver": True}
            specialty = "simulation" if mode == "confirmation" else "geometry"
            if isinstance(messages[-1], ToolMessage):
                if self.identity in {"chief", "conversation"}:
                    name, args = "TurnResult", {"status": "completed", "summary": "恢复完成", "issues": []}
                else:
                    name, args = "HandoffResult", {"status": "completed", "summary": "完成", "missing": []}
            elif self.identity == "conversation":
                name, args = "submit_background_task", {"goal": "验证恢复"}
            elif self.identity == "chief":
                name, args = "delegate_compressor", delegate
            elif self.identity == "compressor":
                name, args = "delegate_compressor_" + specialty, delegate
            elif specialty == "simulation":
                name, args = "cfd_simulation_tool", {}
            else:
                name, args = "compressor_geometry_tool", {"params_22d": [1.0] * 22}
            msg = AIMessage(content="", tool_calls=[{"id": "controlled_" + name, "name": name, "args": args}])
            return ChatResult(generations=[ChatGeneration(message=msg)])

    return lambda identity, planning_mode: RecoveryModel(identity=identity)


def web_process(root, url, mode, phase):
    from engine_agent.composition.agent import create_agent_container
    from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
    from engine_agent.web.factory import create_app

    container = create_agent_container(settings_for(root, url))
    app = create_app({"TESTING": True}, container=container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    workflow = NativeAgentWorkflow(settings=container.settings, checkpoint_path=container.runtime_paths.graph_state_db,
                                  model_factory=model_factory(mode), loop_runner=container.engineering.loop_runner)
    services.runtime_config.workflow = workflow
    client = app.test_client()
    body = {"session_id": "recovery", "message": "验证恢复"}
    if phase == "start":
        if mode == "direct":
            def direct_chat():
                response = client.post("/api/chat", json={**body, "turn_id": "turn_direct"})
                if response.json.get("type") != "detached":
                    (root / "direct_result").write_text(str(response.json), encoding="utf-8")
            thread = Thread(target=direct_chat)
            thread.start()
        else:
            reply = client.post("/api/conversation", json=body)
            assert reply.status_code == 200, reply.json
            if mode == "confirmation":
                services.background_tasks.executor.submit(lambda: None).result(timeout=40)
                task = client.get("/api/tasks?session_id=recovery").json["tasks"][0]
                assert task["status"] == "waiting", task
                (root / "waiting").write_text(task["task_id"])
        wait_until(lambda: (root / "close").exists())
    else:
        services.background_tasks.resume_pending(workflow)
        if mode == "confirmation":
            task_id = (root / "waiting").read_text()
            response = client.post(f"/api/tasks/{task_id}/reply", json={**body, "message": "确认"})
            assert response.status_code == 200, response.json
        (root / "attached").touch()
        services.background_tasks.executor.submit(lambda: None).result(timeout=50)
        if mode == "direct":
            history = client.get("/api/history?session_id=recovery").json
            assert history["last_turn_status"] == "succeeded", history
            assert len(history["history"]) == 1, history
        else:
            task = client.get("/api/tasks?session_id=recovery").json["tasks"][0]
            assert task["status"] == "completed", task
            assert task["result"]["tool_results"][0]["data"]["controlled"]
        if mode == "confirmation":
            # 等待授权时从两种 Web 入口取消，工程端释放该上下文。
            for entry in ("chat", "conversation"):
                session = "cancel_" + entry
                response = client.post("/api/" + entry, json={**body, "session_id": session})
                assert response.status_code == 200, response.json
                services.background_tasks.executor.submit(lambda: None).result(timeout=20)
                if entry == "conversation":
                    task = client.get("/api/tasks?session_id=" + session).json["tasks"][0]
                    path = f"/api/tasks/{task['task_id']}/cancel"
                else:
                    path = "/api/chat/cancel"
                response = client.post(path, json={"session_id": session})
                assert response.status_code == 200, response.json
                saved = container.engineering.call("host_context_status", {"context_id": session, "status": "archived"})
                assert saved["status"] == "archived"
    services.close()


@pytest.mark.parametrize("mode", ["direct", "crash", "confirmation"])
def test_web_process_reattaches_same_call(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    from dataclasses import replace
    from engine_agent.composition.container import create_engineering_container
    from engine_agent.engineering import server
    from engine_agent.engineering.command import serve
    from engine_agent.engineering.connection import connection_settings
    from engine_agent.core.results import TaskResult
    from pydantic import BaseModel

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
    url = base + "/mcp"
    settings = settings_for(tmp_path, url)
    container = create_engineering_container(settings)
    started, release = Event(), Event()
    executions = []
    name = "cfd_simulation_tool" if mode == "confirmation" else "compressor_geometry_tool"
    original = container.registry.get("compressor", name)

    def controlled(_payload, context):
        executions.append(context.execution_id)
        started.set()
        assert release.wait(80)
        return TaskResult("success", "完成", {"controlled": True})

    if mode == "confirmation":
        # 只替换本用例的 CFD 工程输入与计算，确认机制、队列和等待均经过原服务。
        class SolverInputs(BaseModel):
            partition: int
            max_iterations: int
        original = replace(original, input_model=SolverInputs)
    monkeypatch.setitem(container.registry._tools, original.key, replace(original, handler=controlled))
    monkeypatch.setattr(server, "create_engineering_container", lambda _: container)
    thread = Thread(target=serve, args=(settings,), daemon=True)
    thread.start()

    def web(phase):
        return subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(tmp_path), url, mode, phase],
            cwd=tmp_path, stdout=output, stderr=output, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    log = tmp_path / "web.log"
    process = None
    def child_ready(check):
        if (tmp_path / "direct_result").exists():
            pytest.fail((tmp_path / "direct_result").read_text(encoding="utf-8"))
        if process.poll() is not None:
            pytest.fail(log.read_text(errors="replace")[-4000:])
        return check()

    try:
        with log.open("wb") as output, httpx.Client(trust_env=False) as http:
            def healthy():
                try:
                    return http.get(base + "/health", timeout=1).is_success
                except httpx.TransportError:
                    return False
            wait_until(healthy)
            process = web("start")
            if mode == "confirmation":
                wait_until(lambda: child_ready(lambda: (tmp_path / "waiting").exists()))
                assert not started.is_set()
            else:
                wait_until(lambda: child_ready(started.is_set))
            if mode == "crash":
                process.kill()
                process.wait(timeout=15)
                release.set()
            else:
                (tmp_path / "close").touch()
                assert process.wait(timeout=25) == 0, log.read_text(errors="replace")[-4000:]
            process = web("restore")
            wait_until(lambda: child_ready(lambda: (tmp_path / "attached").exists()))
            release.set()
            assert process.wait(timeout=55) == 0, log.read_text(errors="replace")[-4000:]
            assert len(executions) == 1
    finally:
        release.set()
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if thread.is_alive():
            _, token = connection_settings(settings)
            with httpx.Client(trust_env=False) as http:
                http.post(base + "/shutdown", headers={"Authorization": "Bearer " + token})
            thread.join(timeout=20)


if __name__ == "__main__":
    web_process(Path(sys.argv[1]), *sys.argv[2:])
