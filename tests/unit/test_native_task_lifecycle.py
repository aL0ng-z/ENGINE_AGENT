"""原生任务在连续使用、恢复和取消时保留准确的会话事实。"""

from copy import deepcopy
from threading import Event, Thread

import pytest
from langchain_core.messages import AIMessage

from engine_agent.orchestration.adapters.langgraph.native_graph import TurnResult
from engine_agent.web.factory import create_app
from engine_agent.tooling.contracts import TaskResult, TaskStatus, ToolSpec
from engine_agent.platform.design_identity import design_task_id_for_execution
from test_native_graph import Params, call, report, setup_graph, turn_report


def application(container, workflow, registry=None):
    if registry is not None:
        object.__setattr__(container, "tool_registry", registry)
    app = create_app({"TESTING": True}, container=container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = workflow
    return app, services


def drain(services):
    services.background_tasks.executor.submit(lambda: None).result(timeout=15)


def fact(tool, value, *, component="compressor", key="first"):
    return {
        "component": component,
        "tool": tool,
        "status": "success",
        "message": "ok",
        "request_id": "request",
        "fact_id": key,
        "data": {"active_design_ref": value},
    }


def test_native_cross_component_followup_preserves_workspace_types(isolated_container, tmp_path):
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "conversation": [
                call("submit_background_task", {"goal": "turbine"}),
                turn_report("queued"),
                call("submit_background_task", {"goal": "compressor"}),
                turn_report("queued"),
            ],
            "chief": [call("delegate_turbine", {"goal": "geometry"}), turn_report(), turn_report()],
            "turbine": [call("delegate_turbine_geometry", {"goal": "geometry"}), report()],
            "turbine.geometry": [call("turbine_geometry_tool"), report()],
        },
    )
    registry.register(
        ToolSpec(
            "turbine_geometry_tool",
            "turbine",
            "geometry",
            Params,
            lambda p, c: TaskResult(
                TaskStatus.SUCCESS, data={"active_design_ref": {"task_id": "TURBINE"}}
            ),
            "geometry",
        )
    )
    app, services = application(isolated_container, workflow, registry)
    client = app.test_client()
    try:
        for component in ("turbine", "compressor"):
            assert (
                client.post(
                    "/api/conversation",
                    json={
                        "session_id": "s",
                        "message": component,
                        "component_id": component,
                    },
                ).status_code
                == 200
            )
            drain(services)
        tasks = client.get("/api/tasks?session_id=s").json["tasks"]
        assert {task["status"] for task in tasks} == {"completed"}
        state = isolated_container.session_registry.get("s").current_state
        assert state["component_id"] == "chief"
        assert state["component_workspaces"]["turbine"]["active_design_ref"] == {
            "task_id": "TURBINE"
        }
        assert not state["component_workspaces"].get("compressor", {}).get("active_design_ref")
        assert "TURBINE" not in models["chief"].seen[-1][0].content
    finally:
        services.background_tasks.close()
        workflow.close()


def test_queued_context_refreshes_but_explicit_reference_stays_fixed(isolated_container):
    started, finish = Event(), Event()
    states = []

    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            return TurnResult(status="completed", summary=(submit_task(state["user_input"], input_refs={"source_run_id": "EXPLICIT"})[
                "task_id"
            ]))

        def run_turn(self, state, **kwargs):
            states.append(deepcopy(state))
            if len(states) == 1:
                started.set()
                assert finish.wait(10)
            return {
                **state,
                "workflow_status": "completed",
                "final_result": "done",
                "tool_results": [fact("design", {"task_id": "NEW"})],
            }

    app, services = application(isolated_container, Workflow())
    client = app.test_client()
    try:
        client.post(
            "/api/conversation",
            json={"session_id": "s", "message": "generate", "component_id": "turbine"},
        )
        assert started.wait(10)
        client.post(
            "/api/conversation",
            json={"session_id": "s", "message": "evaluate latest", "component_id": "turbine"},
        )
        finish.set()
        drain(services)
        assert states[1]["component_workspaces"]["compressor"]["active_design_ref"] == {
            "task_id": "NEW"
        }
        assert states[1]["input_refs"] == {"source_run_id": "EXPLICIT"}
        assert "evaluate latest" in states[1]["user_input"]
        assert client.post("/api/sessions/s/restore").json["component_id"] == "turbine"
    finally:
        finish.set()
        services.background_tasks.close()


def test_waiting_task_resume_merges_only_new_facts(isolated_container):
    first = fact("design", "A", key="A")
    other = fact("evaluation", "B", key="B")
    resumed = fact("geometry", "A geometry", key="C")
    states = []

    class Workflow:
        def converse(self, state, *, submit_task, **kwargs):
            return TurnResult(status="completed", summary=(submit_task(state["user_input"])["task_id"]))

        def run_turn(self, state, **kwargs):
            states.append(deepcopy(state))
            if len(states) == 1:
                return {
                    **state,
                    "waiting_for_user": True,
                    "user_question": "confirm",
                    "tool_results": [first],
                }
            return {
                **state,
                "waiting_for_user": False,
                "workflow_status": "completed",
                "final_result": "done",
                "tool_results": [other] if len(states) == 2 else [first, resumed],
            }

    app, services = application(isolated_container, Workflow())
    client = app.test_client()
    try:
        a = client.post("/api/conversation", json={"session_id": "s", "message": "A"}).json[
            "submitted_tasks"
        ][0]["task_id"]
        drain(services)
        client.post("/api/conversation", json={"session_id": "s", "message": "B"})
        drain(services)
        assert client.post(f"/api/tasks/{a}/reply", json={"session_id": "s", "message": "confirm"}).status_code == 200
        drain(services)
        workspace = isolated_container.session_registry.get("s").current_state[
            "component_workspaces"
        ]["compressor"]
        assert set(workspace["tool_results"]) == {"design", "evaluation", "geometry"}
        assert (
            not states[2]
            .get("component_workspaces", {})
            .get("compressor", {})
            .get("tool_results", {})
            .get("evaluation")
        )
    finally:
        services.background_tasks.close()


def test_running_conversation_restore_and_delete_are_coordinated(isolated_container):
    started, finish, restored = Event(), Event(), Event()
    responses = {}

    class Workflow:
        def converse(self, state, **kwargs):
            if state["user_input"] == "first":
                started.set()
                assert finish.wait(10)
            return TurnResult(status="completed", summary=(state["user_input"] + " answer"))

    app, services = application(isolated_container, Workflow())
    client = app.test_client()
    thread = Thread(
        target=lambda: responses.update(
            conversation=app.test_client().post(
                "/api/conversation", json={"session_id": "s", "message": "first"}
            )
        )
    )

    def restore():
        responses["restore"] = app.test_client().post("/api/sessions/s/restore")
        restored.set()

    restore_thread = Thread(target=restore)
    try:
        thread.start()
        assert started.wait(10)
        original = isolated_container.session_registry.get("s")
        assert isolated_container.session_registry.context.is_active("s")
        restore_thread.start()
        assert restored.wait(3), "恢复不能等待模型调用结束"
        assert not finish.is_set() and thread.is_alive()
        assert isolated_container.session_registry.context.is_active("s")
        assert responses["restore"].status_code == 200
        history = responses["restore"].json["conversation_history"]
        assert any(item.get("content") == "first" for item in history)
        assert not any(item.get("content") == "first answer" for item in history)
        assert isolated_container.session_registry.get("s") is original
        assert client.post("/api/sessions/s/archive").status_code == 409
        assert client.delete("/api/sessions/s", json={"confirm": "s"}).status_code == 409
        finish.set()
        thread.join(10)
        assert responses["conversation"].status_code == 200
        client.post("/api/conversation", json={"session_id": "s", "message": "second"})
        stored = isolated_container.session_repository.load("s")
        assert any(x.get("content") == "first answer" for x in stored["conversation_history"])
        assert client.delete("/api/sessions/s", json={"confirm": "s"}).status_code == 200
        assert (
            client.post(
                "/api/conversation", json={"session_id": "s", "message": "deleted"}
            ).status_code
            == 409
        )
    finally:
        finish.set()
        thread.join(10)
        if restore_thread.ident is not None:
            restore_thread.join(10)
        services.background_tasks.close()


@pytest.mark.parametrize("operation", ["archive", "trash"])
def test_restore_coordinates_lifecycle_writes_without_blocking_other_sessions(
    isolated_container, monkeypatch, operation
):
    from engine_agent.web.blueprints import sessions as routes

    app, services = application(isolated_container, object())
    registry = isolated_container.session_registry
    for session_id in ("s", "other"):
        registry.get(session_id).add_user_message(session_id)
        registry.save(session_id)
    reading, finish = Event(), Event()
    responses = {}
    original_gallery = routes._artifact_gallery

    def gallery(services, session_id, component_id):
        if session_id == "s":
            reading.set()
            assert finish.wait(10)
        return original_gallery(services, session_id, component_id)

    monkeypatch.setattr(routes, "_artifact_gallery", gallery)
    reader = Thread(target=lambda: responses.update(
        restore=app.test_client().post("/api/sessions/s/restore")
    ))
    other_done = Event()

    def restore_other():
        responses["other"] = app.test_client().post("/api/sessions/other/restore")
        other_done.set()

    other_reader = Thread(target=restore_other)
    client = app.test_client()

    def mutate():
        if operation == "archive":
            return client.post("/api/sessions/s/archive")
        return client.delete("/api/sessions/s", json={"confirm": "s"})

    try:
        reader.start()
        assert reading.wait(3)
        original_memory = registry.get("s")
        assert mutate().status_code == 409
        assert registry.get("s") is original_memory
        assert isolated_container.session_repository.get_session_status("s") == "active"
        other_reader.start()
        assert other_done.wait(3), "不同会话的恢复不应共用生命周期锁"
        assert responses["other"].status_code == 200
        assert reader.is_alive() and not finish.is_set()
        finish.set()
        reader.join(10)
        assert responses["restore"].status_code == 200
        assert mutate().status_code == 200
        if operation == "trash":
            assert client.post("/api/sessions/s/restore").status_code == 409
    finally:
        finish.set()
        reader.join(10)
        if other_reader.ident is not None:
            other_reader.join(10)
        services.background_tasks.close()


@pytest.mark.parametrize("operation", ["untrash", "purge"])
def test_trash_actions_respect_lifecycle_lock(isolated_container, operation):
    app, services = application(isolated_container, object())
    client = app.test_client()
    registry = isolated_container.session_registry
    for session_id in ("s", "other"):
        registry.get(session_id)
        registry.save(session_id)
        assert client.delete(f"/api/sessions/{session_id}", json={"confirm": session_id}).status_code == 200
    locked, finish = Event(), Event()

    def hold_read():
        with services.background_tasks.session_lifecycle_lock("s"):
            locked.set()
            assert finish.wait(10)

    reader = Thread(target=hold_read)

    def mutate():
        if operation == "untrash":
            return client.post("/api/sessions/s/untrash")
        return client.delete("/api/sessions/trashed", json={"confirm": "purge_all_trashed_sessions"})

    try:
        reader.start()
        assert locked.wait(3)
        response = mutate()
        assert response.status_code == (409 if operation == "untrash" else 207)
        assert isolated_container.session_repository.get_session_status("s") == "trashed"
        if operation == "purge":
            assert response.json["purged_session_ids"] == ["other"]
            assert [item["session_id"] for item in response.json["failures"]] == ["s"]
        finish.set()
        reader.join(10)
        assert mutate().status_code == 200
        if operation == "purge":
            assert client.post("/api/sessions/s/restore").status_code == 404
        else:
            assert client.post("/api/sessions/s/restore").status_code == 200
    finally:
        finish.set()
        reader.join(10)
        services.background_tasks.close()


def test_native_cancel_keeps_completed_tool_and_stable_call_context(isolated_container, tmp_path):
    started, finish = Event(), Event()
    contexts = []

    def handler(payload, context):
        contexts.append(context)
        if payload.value == 2:
            started.set()
            assert finish.wait(10)
            context.check_cancelled()
        return TaskResult(TaskStatus.SUCCESS, data={"active_design_ref": {"task_id": "SAVED"}})

    calls = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    **call("compressor_geometry_tool", {"value": value}).tool_calls[0],
                    "id": f"call{value}",
                }
            ],
        )
        for value in (1, 2)
    ]
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "conversation": [call("submit_background_task", {"goal": "two steps"}), turn_report()],
            "chief": [call("delegate_compressor", {"goal": "two steps"}), turn_report()],
            "compressor": [call("delegate_compressor_geometry", {"goal": "two steps"}), report()],
            "compressor.geometry": [*calls, report()],
        },
        handler,
    )
    app, services = application(isolated_container, workflow, registry)
    client = app.test_client()
    try:
        client.post("/api/conversation", json={"session_id": "s", "message": "two steps"})
        assert started.wait(10)
        task = client.get("/api/tasks?session_id=s").json["tasks"][0]
        client.post(f"/api/tasks/{task['task_id']}/cancel", json={"session_id": "s"})
        finish.set()
        drain(services)
        final = client.get("/api/tasks?session_id=s").json["tasks"][0]
        assert final["status"] == "stopped"
        assert final["result"]["tool_results"][0]["data"]["active_design_ref"] == {
            "task_id": "SAVED"
        }
        assert isolated_container.session_registry.get("s").current_state["component_workspaces"][
            "compressor"
        ]["active_design_ref"] == {"task_id": "SAVED"}
        assert (
            workflow.checkpointer.get_tuple({"configurable": {"thread_id": task["task_id"]}})
            is None
        )
        assert contexts[0].execution_id == contexts[1].execution_id == task["task_id"]
        ids = [
            design_task_id_for_execution(c.execution_id, tool_call_id=c.metadata["tool_call_id"])
            for c in contexts
        ]
        assert ids[0] != ids[1]
    finally:
        finish.set()
        services.background_tasks.close()
        workflow.close()


def test_direct_native_turn_uses_latest_memory_not_display_checkpoint(isolated_container, tmp_path):
    workflow, registry, models = setup_graph(tmp_path, {"chief": [turn_report()]})
    memory = isolated_container.session_registry.get("s")
    memory.current_state.update(
        component_id="chief",
        native_checkpointing=True,
        workspace_component_id="turbine",
        component_workspaces={
            "compressor": {"active_design_ref": {"task_id": "LATEST"}},
            "turbine": {"component_state": {"marker": "LATEST_TURBINE"}},
        },
    )
    isolated_container.session_registry.save("s")
    isolated_container.session_repository.save_checkpoint(
        "s",
        {
            "component_id": "chief",
            "component_workspaces": {
                "compressor": {"active_design_ref": {"task_id": "OLD"}},
                "turbine": {"component_state": {"marker": "OLD_TURBINE"}},
            },
        },
        "terminal",
    )
    app, services = application(isolated_container, workflow, registry)
    try:
        restored = app.test_client().post("/api/sessions/s/restore")
        assert restored.json["component_id"] == "turbine"
        assert restored.json["component_state"]["marker"] == "LATEST_TURBINE"
        response = app.test_client().post(
            "/api/chat",
            json={
                "session_id": "s",
                "message": "inspect current",
                "component_id": "compressor",
            },
        )
        assert response.status_code == 200
        prompt = models["chief"].seen[0][0].content
        assert "LATEST" in prompt and "OLD" not in prompt
        assert memory.current_state["component_workspaces"]["compressor"]["active_design_ref"] == {
            "task_id": "LATEST"
        }
    finally:
        services.background_tasks.close()
        workflow.close()


@pytest.mark.parametrize("copied_targets", [{}, {"IsEff2": 0.74, "MassOut": 0.88, "PressRatio": 4.66}])
def test_native_overall_reference_fills_omitted_required_targets(tmp_path, copied_targets):
    from engine_agent.engineering.compressor.design.tool import BladeDesignInput
    from test_native_graph import run

    selected = {"overall_run_id": "r_1111111111111111", "candidate_id": "chosen"}
    target = {"IsEff2": 0.8123456789, "MassOut": 0.7654321098, "PressRatio": 2.123456789}
    seen = []
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_chief_design", {"goal": "overall"}),
                call(
                    "delegate_compressor", {"goal": "design from selected", "input_refs": selected}
                ),
                turn_report(),
            ],
            "chief.design": [call("overall_design_tool"), report()],
            "compressor": [call("delegate_compressor_design", {"goal": "design"}), report()],
            "compressor.design": [call("blade_design_tool", copied_targets), report()],
        },
    )
    registry.register(
        ToolSpec(
            "overall_design_tool",
            "performance",
            "design",
            Params,
            lambda p, c: TaskResult(
                TaskStatus.SUCCESS,
                data={
                    "run_id": selected["overall_run_id"],
                    "candidates": [
                        {
                            "candidate_id": "chosen",
                            "target_bridge": {"compressor": target},
                        }
                    ],
                },
            ),
            "overall",
        )
    )
    registry.register(
        ToolSpec(
            "blade_design_tool",
            "compressor",
            "design",
            BladeDesignInput,
            lambda p, c: seen.append((p, c.metadata["input_refs"]))
            or TaskResult(TaskStatus.SUCCESS),
            "design",
        )
    )
    try:
        assert run(workflow, registry)["workflow_status"] == "completed"
        assert len(seen) == 1
        assert {key: getattr(seen[0][0], key) for key in target} == target
        assert seen[0][1]["candidate_id"] == "chosen"
    finally:
        workflow.close()


def test_cancel_after_tool_returns_preserves_its_fact(tmp_path):
    from engine_agent.orchestration.adapters.langgraph.native_graph import NativeWorkflowCancelled
    from test_native_graph import run
    import pytest

    def handler(payload, context):
        context.cancellation_token.cancel()
        return TaskResult(TaskStatus.SUCCESS, data={"active_design_ref": {"task_id": "COMPLETED"}})

    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "geometry"})],
            "compressor": [call("delegate_compressor_geometry", {"goal": "geometry"})],
            "compressor.geometry": [call("compressor_geometry_tool")],
        },
        handler,
    )
    try:
        with pytest.raises(NativeWorkflowCancelled) as caught:
            run(workflow, registry)
        assert caught.value.recovery_state["tool_results"][0]["data"]["active_design_ref"] == {
            "task_id": "COMPLETED"
        }
        # 图恢复位置在业务结果提交前保留，由入口提交成功后清理。
        assert workflow.checkpointer.get_tuple({"configurable": {"thread_id": "s_test"}})
    finally:
        workflow.close()


def test_direct_cancel_commits_stopped_result_before_clearing_graph(isolated_container, tmp_path):
    def handler(payload, context):
        context.cancellation_token.cancel()
        return TaskResult(TaskStatus.SUCCESS, data={"active_design_ref": {"task_id": "SAVED"}})

    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "geometry"})],
            "compressor": [call("delegate_compressor_geometry", {"goal": "geometry"})],
            "compressor.geometry": [call("compressor_geometry_tool")],
        },
        handler,
    )
    app, services = application(isolated_container, workflow, registry)
    try:
        response = app.test_client().post(
            "/api/chat", json={"session_id": "s", "message": "geometry"}
        )
        assert response.status_code == 200
        assert response.json["workflow_status"] == "stopped"
        assert (
            isolated_container.session_repository.get_turn(response.json["turn_id"])["status"]
            == "stopped"
        )
        assert isolated_container.session_registry.get("s").current_state["component_workspaces"][
            "compressor"
        ]["active_design_ref"] == {"task_id": "SAVED"}
        assert workflow.checkpointer.get_tuple({"configurable": {"thread_id": "s"}}) is None
    finally:
        services.background_tasks.close()
        workflow.close()


def test_native_source_adapter_fills_params_and_keeps_raw_input(tmp_path):
    import json
    from engine_agent.engineering.compressor.evaluation.tool import BladePerformanceEvaluationInput
    from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
    from engine_agent.tooling.contracts import ExecutionContext
    from test_native_graph import state

    source = {"design_task_id": "source", "scheme_index": 1, "design_version": 2}
    original = [float(i) / 10 for i in range(22)]
    for raw in (False, True):
        captured = []
        workflow, registry, _ = setup_graph(
            tmp_path / str(raw),
            {
                "chief": [call("delegate_compressor", {"goal": "evaluate"}), turn_report()],
                "compressor": [
                    call("delegate_compressor_evaluation", {"goal": "evaluate"}),
                    report(),
                ],
                "compressor.evaluation": [call("blade_performance_evaluation_tool"), report()],
            },
        )
        registry.register(
            ToolSpec(
                "blade_performance_evaluation_tool",
                "compressor",
                "evaluation",
                BladePerformanceEvaluationInput,
                lambda p, c: captured.append((p.params_22d, c.metadata["input_refs"]))
                or TaskResult(TaskStatus.SUCCESS),
                "evaluate",
            )
        )

        def binder(*, spec, payload, input_refs):
            assert input_refs["compressor"] == source
            return {"params_22d": payload.get("params_22d", [[9.0] * 22])}

        request = state("params_22d=" + json.dumps(original) if raw else "evaluate latest")
        request["component_workspaces"] = {"compressor": {"active_design_ref": source}}
        try:
            with bind_tool_execution(
                registry,
                ExecutionContext(
                    "s_test",
                    "e_test",
                    "t_test",
                    metadata={
                        "component_operations": {"compressor": {"bind_tool_inputs": binder}},
                    },
                ),
            ):
                workflow.run_turn(request)
            assert captured[0][0] == ([original] if raw else [[9.0] * 22])
        finally:
            workflow.close()


def test_latest_design_after_optimization_is_canonical_not_tool_order(tmp_path):
    from engine_agent.web.services.native_state import merge_native_result
    from engine_agent.engineering.compressor.evaluation.tool import BladePerformanceEvaluationInput
    from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
    from engine_agent.tooling.contracts import ExecutionContext
    from test_native_graph import state

    current = {"component_id": "chief", "component_workspaces": {}}
    for tool, design, version in (
        ("blade_design_tool", "A", 1),
        ("blade_optimization_tool", "A", 2),
        ("blade_design_tool", "B", 1),
    ):
        result = fact(tool, None, key=f"{design}-{version}")
        result["data"] = {
            "design_ref": {"design_task_id": design, "scheme_index": 1, "design_version": version}
        }
        merge_native_result(current, {"tool_results": [result]})
    source = current["component_workspaces"]["compressor"]["active_design_ref"]
    assert source["design_task_id"] == "B"
    captured = []
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "current"}), turn_report()],
            "compressor": [call("delegate_compressor_evaluation", {"goal": "current"}), report()],
            "compressor.evaluation": [call("blade_performance_evaluation_tool"), report()],
        },
    )
    registry.register(
        ToolSpec(
            "blade_performance_evaluation_tool",
            "compressor",
            "evaluation",
            BladePerformanceEvaluationInput,
            lambda p, c: TaskResult(TaskStatus.SUCCESS),
            "evaluate",
        )
    )

    def binder(*, spec, payload, input_refs):
        captured.append(input_refs["compressor"])
        return {"params_22d": [[0.0] * 22]}

    try:
        with bind_tool_execution(
            registry,
            ExecutionContext(
                "s_test",
                "e_test",
                "t_test",
                metadata={
                    "component_operations": {"compressor": {"bind_tool_inputs": binder}},
                },
            ),
        ):
            workflow.run_turn(
                {
                    **state("evaluate current"),
                    "component_workspaces": current["component_workspaces"],
                }
            )
        assert captured == [source]
    finally:
        workflow.close()


def test_nullable_native_source_is_resolved_before_domain_validation(tmp_path):
    from engine_agent.engineering.turbine.adapters.inbound.tool_specs import TurbineParamsInput
    from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space
    from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
    from engine_agent.tooling.contracts import ExecutionContext
    from test_native_graph import state

    space = load_parameter_space()
    parameters = ((space.lower_array() + space.upper_array()) / 2).tolist()

    for available in (True, False):
        called = []
        workflow, registry, _ = setup_graph(
            tmp_path / str(available),
            {
                "chief": [
                    call(
                        "delegate_turbine",
                        {"goal": "evaluate", "input_refs": {"source_run_id": "r_1111111111111111"}},
                    ),
                    turn_report(),
                ],
                "turbine": [call("delegate_turbine_evaluation", {"goal": "evaluate"}), report()],
                "turbine.evaluation": [
                    call(
                        "turbine_performance_evaluation_tool",
                        {"params_66d": None} if available else {},
                    ),
                    report(),
                ],
            },
        )
        registry.register(
            ToolSpec(
                "turbine_performance_evaluation_tool",
                "turbine",
                "evaluation",
                TurbineParamsInput,
                lambda p, c: called.append(p.params_66d) or TaskResult(TaskStatus.SUCCESS),
                "evaluate",
            )
        )
        metadata = (
            {
                "component_operations": {
                    "turbine": {"bind_tool_inputs": lambda **kw: {"params_66d": parameters}}
                }
            }
            if available
            else {}
        )
        try:
            with bind_tool_execution(
                registry, ExecutionContext("s_test", "e_test", "t_test", metadata=metadata)
            ):
                result = workflow.run_turn(state("evaluate"))
            if available:
                assert called == [parameters]
                assert result["workflow_status"] == "completed"
            else:
                assert not called
                assert result["workflow_status"] == "failed"
                assert "params_66d" in result["error_message"]
        finally:
            workflow.close()
