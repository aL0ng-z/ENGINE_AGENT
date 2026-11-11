from __future__ import annotations

from engine_agent.bootstrap import create_application_container
from engine_agent.platform import Settings
from engine_agent.web.app import create_app
from engine_agent.web.blueprints.chat import _initial_state
from engine_agent.web.services import WebServices


def _services(tmp_path) -> WebServices:
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    return WebServices.from_container(container)


def test_second_chat_turn_continues_checkpoint_revision_chain(tmp_path) -> None:
    services = _services(tmp_path)

    class CheckpointingWorkflow:
        def run_turn(self, state, **_kwargs):
            # Several bootstrap tests reload ``tool_execution``. Resolve the
            # active module at invocation time so this regression remains
            # isolated from collection order and stale ContextVar objects.
            from importlib import import_module

            execution = import_module("engine_agent.agents.tool_execution").current_tool_execution()
            assert execution is not None
            checkpoint = execution.context.metadata["checkpoint_callback"]
            checkpoint("planned", state, {"tool": "test/probe", "status": "planned"})
            checkpoint(
                "before_tool",
                state,
                {"tool": "test/probe", "status": "running"},
            )
            checkpoint(
                "after_tool",
                state,
                {"tool": "test/probe", "status": "success"},
            )
            message = f"done: {state['user_input']}"
            return {
                **state,
                "final_result": message,
                "waiting_for_user": False,
                "error_message": None,
            }

    services.runtime_config.workflow = CheckpointingWorkflow()
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()

    first = client.post(
        "/api/chat",
        json={"session_id": "revision-chain", "message": "first", "language": "en"},
    )
    second = client.post(
        "/api/chat",
        json={"session_id": "revision-chain", "message": "second", "language": "en"},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    checkpoint = services.container.session_repository.get_checkpoint("revision-chain")
    assert checkpoint["stage"] == "terminal"
    # Each turn writes accepted + planned + before_tool + after_tool + terminal.
    assert checkpoint["revision"] == 10
    assert checkpoint["state"]["user_input"] == "second"


def test_terminal_checkpoint_with_stale_waiting_flag_does_not_resume(tmp_path) -> None:
    services = _services(tmp_path)
    repository = services.container.session_repository
    repository.save_checkpoint(
        "terminal-waiting",
        {
            "session_id": "terminal-waiting",
            "turn_id": "turn-old",
            "execution_id": "execution-old",
            "waiting_for_user": True,
            "user_question": "stale question",
            "pending_agent": "design_expert",
            "pending_interaction": {"kind": "expert_followup"},
            "messages": [],
            "task_results": {},
        },
        "terminal",
    )
    observed = {}

    class CaptureWorkflow:
        def run_turn(self, state, **_kwargs):
            observed.update(state)
            return {
                **state,
                "final_result": "new turn",
                "waiting_for_user": False,
                "error_message": None,
            }

    services.runtime_config.workflow = CaptureWorkflow()
    response = (
        create_app({"TESTING": True}, services=services, initialize=False)
        .test_client()
        .post(
            "/api/chat",
            json={
                "session_id": "terminal-waiting",
                "message": "start something new",
                "language": "en",
            },
        )
    )

    assert response.status_code == 200
    assert observed["waiting_for_user"] is False
    assert observed.get("pending_agent") is None
    assert observed.get("pending_interaction") is None
    assert not observed.get("_is_followup_response", False)


def test_new_turn_task_results_do_not_alias_previous_state() -> None:
    previous = {"task_results": {"evaluate": {"scores": [0.91]}}}

    state = _initial_state(
        "new request",
        "en",
        previous,
        session_id="alias-check",
        turn_id="turn-new",
        execution_id="execution-new",
    )
    state["task_results"]["evaluate"]["scores"].append(0.93)

    assert previous["task_results"]["evaluate"]["scores"] == [0.91]


def test_failed_node_restores_cache_checkpoint_and_registry_from_same_boundary(
    tmp_path,
    monkeypatch,
) -> None:
    from dataclasses import replace
    from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
    from engine_agent.tooling.contracts import TaskResult, TaskStatus
    from test_native_graph import ScriptedModel, call, report

    services = _services(tmp_path)
    original = services.container.registry.get("compressor", "compressor_geometry_tool")
    monkeypatch.setitem(
        services.container.registry._tools, original.key,
        replace(original, handler=lambda payload, context: TaskResult(
            TaskStatus.SUCCESS, data={"recovery_marker": {"phase": "stable"}}
        )),
    )
    scripts = {
        "chief": [call("delegate_compressor", {"goal": "geometry"}),
                  RuntimeError("failure after stable tool")],
        "compressor": [call("delegate_compressor_geometry", {"goal": "geometry"}), report()],
        "compressor.geometry": [call("compressor_geometry_tool", {"params_22d": [1.0] * 22}), report()],
    }
    models = {identity: ScriptedModel(responses=responses) for identity, responses in scripts.items()}
    workflow = NativeAgentWorkflow(
        settings=services.container.settings,
        checkpoint_path=services.container.runtime_paths.graph_state_db,
        model_factory=lambda identity, mode: models.get(identity, ScriptedModel(responses=[report()])),
    )
    services.runtime_config.workflow = workflow
    response = (
        create_app({"TESTING": True}, services=services, initialize=False)
        .test_client()
        .post(
            "/api/chat",
            json={
                "session_id": "failed-recovery",
                "message": "trigger failure",
                "language": "en",
            },
        )
    )

    assert response.status_code == 500
    workflow.close()
    cached_state = services.state.sessions["failed-recovery"]["state"]
    checkpoint = services.container.session_repository.get_checkpoint("failed-recovery")
    assert cached_state["component_state"]["recovery_marker"] == {"phase": "stable"}
    assert checkpoint["stage"] == "terminal"
    assert checkpoint["state"]["component_state"] == cached_state["component_state"]
    assert checkpoint["state"]["turn_id"] == cached_state["turn_id"]

    registry_history = services.container.session_registry.get(
        "failed-recovery"
    ).conversation_history
    persisted_history = services.container.session_repository.load("failed-recovery")[
        "conversation_history"
    ]
    assert persisted_history == registry_history
    assert [item["content"] for item in registry_history if item["role"] == "user"] == [
        "trigger failure"
    ]
    registry_state = services.container.session_registry.get("failed-recovery").current_state
    assert registry_state["component_state"] == cached_state["component_state"]
    assert services.container.session_repository.load("failed-recovery")["current_state"][
        "component_state"
    ] == cached_state["component_state"]


def test_terminal_checkpoint_failure_still_marks_turn_failed(tmp_path) -> None:
    services = _services(tmp_path)

    class OversizedWorkflow:
        def run_turn(self, state, **_kwargs):
            return {
                **state,
                "component_state": {"oversized_terminal_payload": "x" * (9 * 1024 * 1024)},
                "final_result": "done",
                "waiting_for_user": False,
                "error_message": None,
            }

    services.runtime_config.workflow = OversizedWorkflow()
    response = (
        create_app({"TESTING": True}, services=services, initialize=False)
        .test_client()
        .post(
            "/api/chat",
            json={
                "session_id": "oversized-terminal",
                "message": "trigger oversized terminal checkpoint",
                "language": "en",
            },
        )
    )

    assert response.status_code == 500
    turn = services.container.session_repository.get_turn(
        response.get_json()["turn_id"]
    )
    assert turn["status"] == "failed"
