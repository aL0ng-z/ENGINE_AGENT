"""关闭时保留运行目录所有权，使用真实服务与受控工作线程。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from engine_agent import cli
from engine_agent.composition.container import create_application_container
from engine_agent.platform.runtime_owner import RuntimeOwner
from engine_agent.platform.settings import Settings
from engine_agent.tooling.adapters.agent_execution import current_tool_execution
from engine_agent.tooling.contracts import TaskResult, TaskStatus
from engine_agent.web.factory import create_app
from engine_agent.web.services.runtime import ServiceClosing
from engine_agent.web.services import simulation_stop


def application(tmp_path):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        recover_runtime=True,
        viewer_launcher=lambda **kwargs: True,
        monitor_launcher=lambda *args, **kwargs: None,
    )
    app = create_app({"TESTING": True}, container=container, initialize=False)
    return container, app, app.extensions["engine_agent.web_services"]


def test_cli_shutdown_drains_worker_before_releasing_owner(tmp_path, monkeypatch):
    container, app, services = application(tmp_path)
    started, finish, stopping = Event(), Event(), Event()
    tasks, invoked, stop_calls, closed = [], [], [], []
    token = None

    class Workflow:
        def run_turn(self, state, **kwargs):
            nonlocal token
            invoked.append(state["execution_id"])
            token = current_tool_execution().context.cancellation_token
            container.run_manager.start(
                session_id=state["session_id"], turn_id=state["turn_id"],
                execution_id=state["execution_id"], design_task_id="design",
                scheme_index=1, design_version=1, kind="cfd",
            )
            started.set()
            assert finish.wait(10)
            return {**state, "workflow_status": "completed", "final_result": "done"}

        def close(self):
            closed.append(True)

    services.runtime_config.workflow = Workflow()

    def stop(service, **kwargs):
        stop_calls.append(kwargs)
        stopping.set()
        return {"matched_stop_handles": 1}

    def server_run(**kwargs):
        state = {"session_id": "shutdown", "user_input": "mock task"}
        tasks.append(services.background_tasks.submit(state, "A"))
        assert started.wait(5)
        tasks.append(services.background_tasks.submit(state, "B"))

    monkeypatch.setattr(simulation_stop, "request_solve_stop", stop)
    monkeypatch.setattr(cli, "_application_container", lambda: container)
    monkeypatch.setattr("engine_agent.web.factory.create_app", lambda **kwargs: app)
    monkeypatch.setattr(app, "run", server_run)
    with ThreadPoolExecutor(max_workers=1) as pool:
        shutdown = pool.submit(cli.web_main, [])
        try:
            assert stopping.wait(5)
            assert token.is_cancelled
            assert not shutdown.done()
            assert not closed
            assert container.session_repository.get_run(tasks[1]["task_id"])["status"] == "stopped"
            with pytest.raises(RuntimeError, match="运行所有者"):
                RuntimeOwner.acquire(container.runtime_paths.data_dir)
            with pytest.raises(ServiceClosing):
                services.background_tasks.submit({"session_id": "shutdown", "user_input": "late"}, "late")
            finish.set()
            assert shutdown.result(timeout=10) == 0
            assert invoked == [tasks[0]["task_id"]]
            assert container.session_repository.get_run(tasks[0]["task_id"])["status"] == "stopped"
            RuntimeOwner.acquire(container.runtime_paths.data_dir).close()
            services.close()
            assert len(stop_calls) == len(closed) == 1
        finally:
            finish.set()
    services.close()


def test_shutdown_waits_for_foreground_lease_and_rejects_new_work(tmp_path):
    container, app, services = application(tmp_path)
    started, finish, closing = Event(), Event(), Event()
    closed = []

    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            started.set()
            assert finish.wait(10)
            submit_task("late submission")

        def request_shutdown(self):
            closing.set()

        def close(self):
            closed.append(True)

    services.runtime_config.workflow = Workflow()
    with ThreadPoolExecutor(max_workers=2) as pool:
        request = pool.submit(lambda: app.test_client().post(
            "/api/conversation", json={"session_id": "foreground", "message": "chat"}
        ))
        shutdown = None
        try:
            assert started.wait(5)
            shutdown = pool.submit(services.close)
            assert closing.wait(5)
            assert not shutdown.done() and not closed
            with pytest.raises(RuntimeError, match="运行所有者"):
                RuntimeOwner.acquire(container.runtime_paths.data_dir)
            client = app.test_client()
            for endpoint in ("/api/chat", "/api/conversation"):
                response = client.post(endpoint, json={"session_id": "new", "message": "new"})
                assert response.status_code == 503
                assert response.json["type"] == "shutting_down"
            response = client.post("/api/tasks/task_unknown/reply", json={"session_id": "new", "message": "yes"})
            assert response.status_code == 503
            assert container.session_repository.get_session_status("new") is None
            finish.set()
            assert request.result(timeout=5).status_code == 503
            shutdown.result(timeout=5)
            assert container.session_repository.list_runs(kind="agent_task") == []
            assert closed == [True]
        finally:
            finish.set()
    services.close()


def test_shutdown_preserves_waiting_task_and_checkpoint(tmp_path):
    from test_native_graph import call, setup_graph, turn_report

    container, app, services = application(tmp_path)
    workflow, registry, _ = setup_graph(
        tmp_path, {"chief": [call("ask_user", {"question": "confirm?"}), turn_report("resumed")]}
    )
    object.__setattr__(container, "tool_registry", registry)
    services.runtime_config.workflow = workflow
    task = services.background_tasks.submit({"session_id": "waiting", "user_input": "design"}, "design")
    services.background_tasks.executor.submit(lambda: None).result(timeout=10)
    assert container.session_repository.get_run(task["task_id"])["status"] == "waiting"
    services.close()

    reopened, _, resumed = application(tmp_path)
    workflow2, _, _ = setup_graph(tmp_path, {"chief": [turn_report("resumed")]})
    object.__setattr__(reopened, "tool_registry", registry)
    resumed.runtime_config.workflow = workflow2
    try:
        assert reopened.session_repository.get_run(task["task_id"])["status"] == "waiting"
        resumed.background_tasks.reply("waiting", task["task_id"], "answer")
        resumed.background_tasks.executor.submit(lambda: None).result(timeout=10)
        assert reopened.session_repository.get_run(task["task_id"])["status"] == "succeeded"
    finally:
        resumed.close()


def test_shutdown_waits_for_session_write_request(tmp_path, monkeypatch):
    container, app, services = application(tmp_path)
    started, finish, closing = Event(), Event(), Event()
    original_save = container.session_registry.save
    original_close = services.runtime_config.begin_close

    def save(session_id):
        started.set()
        assert finish.wait(10)
        return original_save(session_id)

    def begin_close():
        original_close()
        closing.set()

    monkeypatch.setattr(container.session_registry, "save", save)
    monkeypatch.setattr(services.runtime_config, "begin_close", begin_close)
    with ThreadPoolExecutor(max_workers=2) as pool:
        saving = pool.submit(lambda: app.test_client().post(
            "/api/sessions/save", json={"session_id": "saving", "full_access_mode": False}
        ))
        try:
            assert started.wait(5)
            shutdown = pool.submit(services.close)
            assert closing.wait(5)
            assert not shutdown.done()
            with pytest.raises(RuntimeError, match="运行所有者"):
                RuntimeOwner.acquire(container.runtime_paths.data_dir)
            assert app.test_client().post("/api/sessions/save", json={"session_id": "late"}).status_code == 503
            finish.set()
            assert saving.result(timeout=5).status_code == 200
            shutdown.result(timeout=5)
            assert container.session_repository.load("saving") is not None
            assert container.session_repository.load("late") is None
        finally:
            finish.set()
    services.close()


@pytest.mark.parametrize("kind", list(simulation_stop.STOP_TOOLS))
def test_stop_dispatch_uses_exact_run_and_uncancelled_context(tmp_path, monkeypatch, kind):
    container, _, services = application(tmp_path)
    run = container.run_manager.start(
        session_id="stop", turn_id=None, execution_id="execution", design_task_id="design",
        scheme_index=2, design_version=1, kind=kind,
    )
    calls = []

    def invoke(component, name, payload, context):
        calls.append((component, name, payload))
        assert context.session_id == "stop"
        assert not context.cancellation_token.is_cancelled
        return TaskResult(TaskStatus.SUCCESS, data={"matched_stop_handles": 1})

    monkeypatch.setattr(container.tool_registry, "invoke", invoke)
    try:
        simulation_stop.request_solve_stop(services, session_id="stop", run_id=run.run_id)
        component, tool = simulation_stop.STOP_TOOLS[kind]
        assert calls[0][:2] == (component, tool)
        assert calls[0][2]["run_id"] == run.run_id
        with pytest.raises(ValueError, match="当前会话"):
            simulation_stop.request_solve_stop(services, session_id="other", run_id=run.run_id)
        assert len(calls) == 1
    finally:
        services.close()


def test_failed_stop_or_interrupted_drain_keeps_owner(tmp_path, monkeypatch):
    container, _, services = application(tmp_path)
    services.state.active_job_session_id = "stop-failure"
    container.run_manager.start(
        session_id="stop-failure", turn_id=None, execution_id="execution", design_task_id="design",
        scheme_index=1, design_version=1, kind="cfd",
    )
    def fail_stop(*args, **kwargs):
        raise RuntimeError("stop failed")
    monkeypatch.setattr(simulation_stop, "request_solve_stop", fail_stop)
    try:
        with pytest.raises(RuntimeError, match="所有权尚未释放"):
            services.close()
        with pytest.raises(RuntimeError, match="运行所有者"):
            RuntimeOwner.acquire(container.runtime_paths.data_dir)
        monkeypatch.setattr(simulation_stop, "request_solve_stop", lambda *a, **k: {})
        with monkeypatch.context() as interrupted:
            interrupted.setattr(services.background_tasks, "close", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
            with pytest.raises(KeyboardInterrupt):
                services.close()
            with pytest.raises(RuntimeError, match="运行所有者"):
                RuntimeOwner.acquire(container.runtime_paths.data_dir)
    finally:
        services.close()
