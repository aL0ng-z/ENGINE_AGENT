"""真实 HTTP/SQLite/原生图，长工程和模型均使用可控替身。"""

from threading import Event

from engine_agent.orchestration.adapters.langgraph.native_graph import TurnResult
from engine_agent.web.factory import create_app
from engine_agent.web.services.background_tasks import BackgroundTaskService
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.tooling.adapters.agent_execution import current_tool_execution
from engine_agent.tooling.contracts import TaskResult, TaskStatus
from test_native_graph import call, report, setup_graph, turn_report


def test_background_notification_does_not_answer_an_unrelated_chat_turn(isolated_container):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    memory = isolated_container.session_registry.get("interleaved")
    memory.add_user_message("解释压比", turn_id="chat_turn")
    memory.add_assistant_message("后台几何已完成", turn_id="job_turn")
    memory.add_assistant_message("这是压比的解释", turn_id="chat_turn")
    history = app.test_client().get("/api/history?session_id=interleaved").json["history"]
    assert history[0]["assistant_response"] == "这是压比的解释"
    assert history[1]["assistant_response"] == "后台几何已完成"
    assert "user_message" not in history[1]


def test_chat_and_new_tasks_remain_available_during_long_task(isolated_container):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    started, finish = Event(), Event()
    calls = []

    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            if state["user_input"].startswith("执行"):
                return TurnResult(status="completed", summary=(submit_task(state["user_input"])["task_id"]))
            return TurnResult(status="completed", summary=("可以继续讨论压比"))

        def run_turn(self, state, **kwargs):
            execution = current_tool_execution()
            calls.append(
                (
                    state["user_input"],
                    execution.context.session_id,
                    execution.context.metadata["graph_thread_id"],
                )
            )
            started.set()
            assert finish.wait(5)
            execution.context.report(
                stage="agent_status", active_agent="compressor.geometry", message="正在建模"
            )
            return {
                **state,
                "workflow_status": "completed",
                "final_result": "几何完成",
                "component_workspaces": {
                    "compressor": {"component_state": {"geometry": "existing"}}
                },
            }

    services.runtime_config.workflow = Workflow()
    client = app.test_client()
    try:
        first = client.post("/api/conversation", json={"session_id": "shared", "message": "执行A"})
        assert first.status_code == 200
        assert started.wait(5)
        assert not finish.is_set()
        memory = isolated_container.session_registry.get("shared")
        restored = client.post("/api/sessions/shared/restore")
        assert restored.status_code == 200
        assert isolated_container.session_registry.get("shared") is memory
        chat = client.post(
            "/api/conversation", json={"session_id": "shared", "message": "解释压比"}
        )
        assert chat.status_code == 200
        assert chat.json["message"] == "可以继续讨论压比"
        second = client.post("/api/conversation", json={"session_id": "shared", "message": "执行B"})
        assert second.status_code == 200
        tasks = client.get("/api/tasks?session_id=shared").json["tasks"]
        assert {t["status"] for t in tasks} == {"running", "queued"}
        assert client.get("/api/tasks?session_id=another").json["tasks"] == []
        task_id = tasks[0]["task_id"]
        assert (
            client.post(f"/api/tasks/{task_id}/cancel", json={"session_id": "another"}).status_code
            == 400
        )
        finish.set()
        services.background_tasks.executor.submit(lambda: None).result(timeout=5)
        tasks = client.get("/api/tasks?session_id=shared").json["tasks"]
        assert all(t["status"] == "completed" for t in tasks)
        assert all(
            isolated_container.session_repository.get_run(t["task_id"])["finished_at"]
            for t in tasks
        )
        assert len(calls) == 2
        assert all(item[1] == "shared" for item in calls)
        assert len({item[2] for item in calls}) == 2
        history = client.get("/api/history?session_id=shared").json["history"]
        assert sum("几何完成" in item.get("assistant_response", "") for item in history) == 2
        assert (
            memory.current_state["component_workspaces"]["compressor"]["component_state"][
                "geometry"
            ]
            == "existing"
        )
    finally:
        finish.set()
        services.background_tasks.close()


def test_native_background_confirmation_is_task_scoped(isolated_container, tmp_path):
    executed = []
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "conversation": [
                call("submit_background_task", {"goal": "启动指定方案的仿真"}),
                turn_report("已提交后台任务"),
                turn_report("压比是出口总压与入口总压的比值"),
            ],
            "chief": [
                call("delegate_compressor", {"goal": "仿真", "allow_solver": True}),
                turn_report("仿真已完成"),
            ],
            "compressor": [
                call("delegate_compressor_simulation", {"goal": "仿真", "allow_solver": True}),
                report(),
            ],
            "compressor.simulation": [call("cfd_simulation_tool", {"value": 1}), report()],
        },
        lambda p, c: executed.append(c.session_id)
        or TaskResult(TaskStatus.SUCCESS, data={"value": p.value}),
        tool_name="cfd_simulation_tool",
    )
    object.__setattr__(isolated_container, "tool_registry", registry)
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = workflow
    client = app.test_client()
    try:
        response = client.post(
            "/api/conversation", json={"session_id": "shared", "message": "启动仿真"}
        )
        assert response.status_code == 200
        services.background_tasks.executor.submit(lambda: None).result(timeout=10)
        task = client.get("/api/tasks?session_id=shared").json["tasks"][0]
        assert task["status"] == "waiting", task
        assert not executed
        assert workflow.checkpointer.get_tuple({"configurable": {"thread_id": "shared"}}) is None
        assert workflow.checkpointer.get_tuple({"configurable": {"thread_id": task["task_id"]}})
        assert (
            client.post(
                "/api/conversation", json={"session_id": "shared", "message": "解释压比"}
            ).status_code
            == 200
        )
        assert not executed
        assert client.get("/api/tasks?session_id=shared").json["tasks"][0]["status"] == "waiting"
        services.background_tasks.close()
        before_run = isolated_container.session_repository.get_run(task["task_id"])
        before_turn = isolated_container.session_repository.get_turn(task["turn_id"])
        checkpoint_config = {"configurable": {"thread_id": task["task_id"]}}
        before_checkpoint = workflow.checkpointer.get_tuple(checkpoint_config)
        services.runtime_config.workflow = None
        unavailable = client.post(
            f"/api/tasks/{task['task_id']}/reply", json={"session_id": "shared", "message": "确认"}
        )
        assert unavailable.status_code == 503
        assert isolated_container.session_repository.get_run(task["task_id"]) == before_run
        assert isolated_container.session_repository.get_turn(task["turn_id"]) == before_turn
        assert workflow.checkpointer.get_tuple(checkpoint_config) == before_checkpoint
        assert not executed
        workflow.close()
        workflow = NativeAgentWorkflow(
            settings=None,
            checkpoint_path=tmp_path / "graph.sqlite3",
            model_factory=workflow.model_factory,
        )
        services.runtime_config.workflow = workflow
        services.background_tasks = BackgroundTaskService(services)
        response = client.post(
            f"/api/tasks/{task['task_id']}/reply", json={"session_id": "shared", "message": "确认"}
        )
        assert response.status_code == 200
        services.background_tasks.executor.submit(lambda: None).result(timeout=10)
        final = client.get("/api/tasks?session_id=shared").json["tasks"][0]
        assert final["status"] == "completed", final
        assert executed == ["shared"]
        assert (
            client.post(
                f"/api/tasks/{task['task_id']}/reply",
                json={"session_id": "shared", "message": "确认"},
            ).status_code
            == 400
        )
        assert models["conversation"].cursor == 3
    finally:
        services.background_tasks.close()
        workflow.close()


def test_cancelled_queue_does_not_run_and_failure_keeps_chat_available(isolated_container):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    started, finish = Event(), Event()
    executed = []

    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            return (
                TurnResult(status="completed", summary=(submit_task(state["user_input"])["task_id"]
                if state["user_input"].startswith("任务")
                else "还可以聊天"))
            )

        def run_turn(self, state, **kwargs):
            executed.append(state["execution_id"])
            started.set()
            assert finish.wait(5)
            raise RuntimeError("受控工程失败")

    services.runtime_config.workflow = Workflow()
    client = app.test_client()
    try:
        assert (
            client.post(
                "/api/conversation", json={"session_id": "s", "message": "任务A"}
            ).status_code
            == 200
        )
        assert started.wait(5)
        second = client.post("/api/conversation", json={"session_id": "s", "message": "任务B"})
        task_id = second.json["message"]
        assert (
            client.post(f"/api/tasks/{task_id}/cancel", json={"session_id": "s"}).json["status"]
            == "stopped"
        )
        finish.set()
        services.background_tasks.executor.submit(lambda: None).result(timeout=5)
        assert len(executed) == 1
        tasks = client.get("/api/tasks?session_id=s").json["tasks"]
        assert {item["status"] for item in tasks} == {"stopped", "failed"}
        assert (
            client.post("/api/conversation", json={"session_id": "s", "message": "你好"}).json[
                "message"
            ]
            == "还可以聊天"
        )
    finally:
        finish.set()
        services.background_tasks.close()
