"""真实 HTTP/SQLite/原生图，长工程和模型均使用可控替身。"""

from threading import Event
import pytest

from engine_agent.orchestration.adapters.langgraph.native_graph import TurnResult
from engine_agent.web.factory import create_app
from engine_agent.web.services.background_tasks import BackgroundTaskService
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.orchestration.adapters.langgraph.native_context import compact_tasks
from engine_agent.tooling.adapters.agent_execution import current_tool_execution
from engine_agent.tooling.contracts import TaskResult, TaskStatus
from test_native_graph import ScriptedModel, call, report, setup_graph, turn_report


@pytest.mark.parametrize("history_size", [4, 160])
def test_task_context_limit_and_poll_delta(isolated_container, monkeypatch, history_size):
    from engine_agent.agents.session import repository as repository_module

    session_id = "task-history"
    repository = isolated_container.session_repository
    stamp = "2020-11-01T00:00:00+00:00"
    monkeypatch.setattr(repository_module, "_utc_now", lambda: stamp)
    with repository.unit_of_work() as uow:
        for status in ("queued", "running", "waiting", "stopping"):
            uow.save_run(
                run_id=f"task_{status}", session_id=session_id, kind="agent_task",
                status=status, metadata={"goal": "活动任务"},
            )
        for index in range(history_size):
            time_index = index if index == history_size - 1 else index - index % 2
            stamp = (
                f"2020-11-01T00:00:{1 + time_index // 60:02d}."
                f"{time_index % 60 * 10_000:06d}+00:00"
            )
            uow.save_run(
                run_id=f"task_{index:03d}", session_id=session_id, kind="agent_task",
                status="succeeded", metadata={
                    "goal": f"历史任务 {index}", "message": f"工程结果 {index}",
                    "result": {"values": [0] * 100},
                },
            )
        cutoff = stamp
        uow.save_run(
            run_id="task_other", session_id="other-session", kind="agent_task", status="running"
        )

    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    summaries = compact_tasks(services.background_tasks.conversation_task_summaries(session_id))
    active = {f"task_{status}" for status in ("queued", "running", "waiting", "stopping")}
    assert {
        task["task_id"] for task in summaries
        if "task_id" in task and task["status"] != "completed"
    } == active
    terminal = [task for task in summaries if task.get("status") == "completed"]
    assert [(task["task_id"], task["goal"], task["message"]) for task in terminal] == [
        (f"task_{index:03d}", f"历史任务 {index}", f"工程结果 {index}")
        for index in reversed(range(max(history_size - 8, 0), history_size))
    ]
    counts = [task["older_terminal_task_count"] for task in summaries if "older_terminal_task_count" in task]
    assert counts == ([history_size - 8] if history_size > 8 else [])
    assert all("result" not in summary for summary in summaries)

    with repository.unit_of_work() as uow:
        uow.save_run(run_id="task_000", metadata={"goal": "更新后的任务"})
    client = app.test_client()
    query = {"session_id": session_id}
    full = client.get("/api/tasks", query_string=query).json["tasks"]
    assert len(full) == history_size + len(active)
    assert [task["task_id"] for task in terminal] == [task["task_id"] for task in full[:len(terminal)]]
    delta = client.get("/api/tasks", query_string={**query, "since": cutoff}).json["tasks"]
    assert {task["task_id"] for task in delta} == (active - {"task_waiting"}) | {
        "task_000", f"task_{history_size - 1:03d}"
    }
    updated = next(task for task in delta if task["task_id"] == "task_000")
    assert updated["updated_at"] == cutoff
    assert updated["revision"] == 2
    assert updated["goal"] == "更新后的任务"

    # 服务器时钟向后调整时，用完整结果替代未来游标。
    recovered = client.get(
        "/api/tasks", query_string={**query, "since": "2999-01-01T00:00:00+00:00"}
    ).json["tasks"]
    assert {task["task_id"] for task in recovered} == {task["task_id"] for task in full}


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


@pytest.mark.parametrize("outcome", ["completed", "failed", "stopped"])
def test_tool_results_are_visible_before_model_finishes(
    isolated_container, tmp_path, monkeypatch, outcome
):
    from engine_agent.web.services import background_tasks

    started, finish, published = Event(), Event(), Event()
    merge = background_tasks.merge_native_result

    def observe_merge(*args, **kwargs):
        result = merge(*args, **kwargs)
        published.set()
        return result

    monkeypatch.setattr(background_tasks, "merge_native_result", observe_merge)

    class SlowSummary(ScriptedModel):
        def _generate(self, *args, **kwargs):
            if self.cursor == 1:
                started.set()
                assert finish.wait(10)
            return super()._generate(*args, **kwargs)

    designs = [{"rank": 1, "predicted_performance": {"MassOut": 0.835}, "feasible": False}]
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "conversation": [
                call("submit_background_task", {"goal": "生成压气机方案"}),
                turn_report("已提交"), turn_report("解释气动设计步骤"),
            ],
            "chief": [call("delegate_compressor", {"goal": "设计"}), turn_report()],
            "compressor": [call("delegate_compressor_design", {"goal": "设计"}), report()],
            "compressor.design": [
                call("blade_design_tool"),
                RuntimeError("模型响应失败") if outcome == "failed" else report(),
            ],
        },
        lambda p, c: TaskResult(TaskStatus.SUCCESS, data={"designs": designs}),
        tool_name="blade_design_tool",
    )
    models["compressor.design"] = SlowSummary(responses=models["compressor.design"].responses)
    object.__setattr__(isolated_container, "tool_registry", registry)
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = workflow
    client = app.test_client()
    try:
        assert client.post("/api/conversation", json={"session_id": "live", "message": "设计"}).status_code == 200
        assert started.wait(5)
        assert published.wait(5), "设计已返回、模型仍等待时应发布工具结果"
        task = client.get("/api/tasks?session_id=live").json["tasks"][0]
        assert task["status"] == "running"
        assert task["messages"] == []  # 不能把阶段结果当成最终答复。
        assert len(task["agent_events"]) >= 3
        assert all(event["timestamp"] for event in task["agent_events"])
        assert len({event["event_id"] for event in task["agent_events"]}) == len(task["agent_events"])
        assert task["result"]["component_workspaces"]["compressor"]["component_state"]["designs"] == designs
        assert not finish.is_set()
        memory = isolated_container.session_registry.get("live")
        assert memory.current_state["component_workspaces"]["compressor"]["component_state"]["designs"] == designs
        assert client.post("/api/conversation", json={"session_id": "live", "message": "解释步骤"}).json["message"] == "解释气动设计步骤"
        restored = client.post("/api/sessions/live/restore?component_id=compressor")
        assert restored.status_code == 200
        assert restored.json["component_state"]["designs"] == designs
        assert restored.json["has_design"] is True
        assert client.get("/api/tasks?session_id=other").json["tasks"] == []
        if outcome == "stopped":
            client.post(f"/api/tasks/{task['task_id']}/cancel", json={"session_id": "live"})
        finish.set()
        services.background_tasks.executor.submit(lambda: None).result(timeout=10)
        final = client.get("/api/tasks?session_id=live").json["tasks"][0]
        assert final["status"] == outcome
        assert final["result"]["component_workspaces"]["compressor"]["component_state"]["designs"] == designs
        assert len(final["messages"]) == 1
        services.progress.clear("live", turn_id=task["turn_id"])
        reloaded = client.get("/api/tasks?session_id=live").json["tasks"][0]
        assert reloaded["agent_event"]["active_agent"]
        assert reloaded["agent_event"]["sequence"] > 0
        assert reloaded["agent_events"] == final["agent_events"]
        assert reloaded["status"] == outcome
    finally:
        finish.set()
        services.background_tasks.close()
        workflow.close()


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
        assert first.json["message"] == "已提交工程任务，结果就绪后会通知你。"
        assert first.json["submitted_tasks"][0]["task_id"].startswith("task_")
        assert first.json["technical_details_requested"] is False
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


def test_explicit_technical_answer_metadata_is_persisted_per_message(isolated_container):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]

    class Workflow:
        def converse(self, state, **kwargs):
            technical = state["user_input"] == "查询运行ID"
            return TurnResult(status="completed", summary="run_id = r_0123456789abcdef" if technical else "可以继续设计",
                              technical_details_requested=technical)

    services.runtime_config.workflow = Workflow()
    client = app.test_client()
    try:
        for query, flag in [("查询运行ID", True), ("你好", False)]:
            reply = client.post("/api/conversation", json={"session_id":"technical", "message":query}).json
            assert reply["technical_details_requested"] is flag
            assert reply["submitted_tasks"] == []
        restored = client.post("/api/sessions/technical/restore").json["conversation_history"]
        answers = [msg for msg in restored if msg["role"] == "assistant"]
        assert answers[0]["technical_details_requested"] is True
        assert not answers[1].get("technical_details_requested", False)
    finally:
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


@pytest.mark.parametrize("phase", ["queued", "waiting_question", "waiting_confirmation"])
def test_background_solver_uses_saved_session_permission(isolated_container, tmp_path, phase):
    executed = []
    delegate = {"goal": "仿真", "allow_solver": True}
    ask = call("ask_user", {"question": "请指定工况"})
    chief = [call("delegate_compressor", delegate), turn_report()]
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "conversation": [call("submit_background_task", {"goal": "仿真"}), turn_report()],
            "chief": [ask, *chief] if phase == "waiting_question" else chief,
            "compressor": [call("delegate_compressor_simulation", delegate), report()],
            "compressor.simulation": [call("cfd_simulation_tool"), report()],
        },
        lambda payload, _context: executed.append(payload.value) or TaskResult(TaskStatus.SUCCESS),
        tool_name="cfd_simulation_tool",
    )
    object.__setattr__(isolated_container, "tool_registry", registry)
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = workflow
    client = app.test_client()

    def save(mode):
        result = client.post("/api/sessions/save", json={"session_id": "s", "full_access_mode": mode})
        assert result.status_code == 200 and result.json["full_access_mode"] is mode

    def wait_for_task():
        services.background_tasks.executor.submit(lambda: None).result(timeout=10)
        return client.get("/api/tasks?session_id=s").json["tasks"][0]

    def reply(task, message):
        response = client.post(
            f"/api/tasks/{task['task_id']}/reply", json={"session_id": "s", "message": message}
        )
        assert response.status_code == 200
        return wait_for_task()

    try:
        save(phase != "waiting_confirmation")
        with services.state.execution_lock:
            response = client.post("/api/conversation", json={"session_id": "s", "message": "仿真"})
            assert response.status_code == 200 and response.json["submitted_tasks"]
            if phase == "queued":
                save(False)
        task = wait_for_task()
        assert task["status"] == "waiting"
        assert executed == []
        if phase == "waiting_question":
            assert task["message"] == "请指定工况"
            save(False)
            task = reply(task, "设计点")
            assert task["status"] == "waiting"
        assert "是否启动 cfd_simulation_tool" in task["message"]
        assert executed == []
        if phase == "waiting_confirmation":
            save(True)
            reply(task, "设计点")
            assert executed == []
        else:
            assert reply(task, "确认")["status"] == "completed"
            assert executed == [1]
    finally:
        services.close()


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
        task_id = second.json["submitted_tasks"][0]["task_id"]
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
