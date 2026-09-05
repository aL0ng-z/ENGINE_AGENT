from __future__ import annotations

from langchain_core.messages import AIMessage

from engine_agent.agents.session import get_memory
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
        def invoke(self, state):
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
                "messages": [*state["messages"], AIMessage(content=message)],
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
        def invoke(self, state):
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
    assert observed["pending_agent"] is None
    assert observed["pending_interaction"] is None
    assert observed["_is_followup_response"] is False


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
) -> None:
    services = _services(tmp_path)

    class FailingWorkflow:
        def stream(self, state, **_kwargs):
            memory = get_memory()
            memory.add_assistant_message("stable memory")
            yield {
                **state,
                "recovery_marker": {"phase": "stable"},
                "final_result": None,
            }
            memory.add_assistant_message("dirty memory")
            raise RuntimeError("failure after stable node")

    services.runtime_config.workflow = FailingWorkflow()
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
    cached_state = services.state.sessions["failed-recovery"]["state"]
    checkpoint = services.container.session_repository.get_checkpoint("failed-recovery")
    assert cached_state["recovery_marker"] == {"phase": "stable"}
    assert checkpoint["stage"] == "terminal"
    assert checkpoint["state"]["recovery_marker"] == cached_state["recovery_marker"]
    assert checkpoint["state"]["turn_id"] == cached_state["turn_id"]

    registry_history = services.container.session_registry.get(
        "failed-recovery"
    ).conversation_history
    persisted_history = services.container.session_repository.load("failed-recovery")[
        "conversation_history"
    ]
    assert [item["content"] for item in registry_history] == [
        "trigger failure",
        "stable memory",
    ]
    assert persisted_history == registry_history


def test_terminal_checkpoint_failure_still_marks_turn_failed(tmp_path) -> None:
    services = _services(tmp_path)

    class OversizedWorkflow:
        def invoke(self, state):
            return {
                **state,
                "oversized_terminal_payload": "x" * (9 * 1024 * 1024),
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
