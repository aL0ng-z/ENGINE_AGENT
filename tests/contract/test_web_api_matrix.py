"""Executable golden matrix for public Web routes and JSON response shapes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_agent.orchestration.adapters.langgraph.native_graph import TurnResult
from engine_agent.bootstrap import create_application_container
from engine_agent.platform import Settings
from engine_agent.web.app import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_ROOT = PROJECT_ROOT / "tests" / "golden"
MATRIX = json.loads((GOLDEN_ROOT / "web_api_matrix.json").read_text(encoding="utf-8"))
ARTIFACTS = json.loads((GOLDEN_ROOT / "artifact_urls.json").read_text(encoding="utf-8"))


def _json_type(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise AssertionError(f"non-JSON value: {value!r}")


class _Workflow:
    def __init__(self, mode: str = "response") -> None:
        self.mode = mode

    def cancel(self, session_id):
        return True

    def converse(self, state, **kwargs):
        return TurnResult(status="completed", summary=("fake response"))

    def run_turn(self, state, **kwargs):
        if self.mode == "exception":
            raise RuntimeError("fake workflow failure")
        if self.mode == "question":
            return {
                **state,
                "waiting_for_user": True,
                "user_question": "Which pressure ratio?",
                "pending_agent": "design_expert",
                "intent": "design",
            }
        if self.mode == "domain_error":
            return {
                **state,
                "error_message": "fake domain rejection",
                "final_result": "request rejected",
                "waiting_for_user": False,
                "intent": "design",
            }
        return {
            **state,
            "agent_messages": [
                {
                    "content": "fake response",
                    "from": "chat_expert",
                    "timestamp": "2026-07-11T12:00:00",
                    "to": "coordinator",
                    "type": "result",
                }
            ],
            "collaboration_log": [
                {
                    "action": "answer",
                    "details": {"mode": "fake"},
                    "from": "coordinator",
                    "timestamp": "2026-07-11T12:00:00",
                    "to": "chat_expert",
                }
            ],
            "error_message": None,
            "final_result": "fake response",
            "waiting_for_user": False,
            "intent": "chat",
        }


def _raise(message: str):
    def raising(*_args, **_kwargs):
        raise RuntimeError(message)

    return raising


def _seed_directory_artifact(container, session_id: str, kind: str = "cfd") -> str:
    result = (
        container.runtime_paths.runs_dir / "r_0000000000000001" / "result" / f"{session_id}-{kind}"
    )
    result.mkdir(parents=True, exist_ok=True)
    (result / "surface.vtu").write_text("mesh", encoding="utf-8")
    record = container.artifact_store.register_existing(
        result,
        session_id=session_id,
        execution_id=f"exec-{kind}",
        role="result",
        kind=kind,
    )
    return record.artifact_id


def _seed_fixed_artifact(
    container,
    *,
    artifact_id: str,
    session_id: str,
    is_directory: bool,
) -> None:
    target = container.runtime_paths.scenes_dir / artifact_id
    if is_directory:
        target = container.runtime_paths.runs_dir / "r_0000000000000002" / "result" / artifact_id
        target.mkdir(parents=True, exist_ok=True)
        (target / "surface.vtu").write_text("mesh", encoding="utf-8")
        kind = "cfd"
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.with_suffix(".txt").write_text("artifact contract", encoding="utf-8")
        target = target.with_suffix(".txt")
        kind = "text"
    record = container.run_manager.describe_artifact(
        target,
        session_id=session_id,
        turn_id=None,
        execution_id="exec-artifact",
        run_context=None,
        role="result",
        kind=kind,
        retention="successful_result",
    ).to_record()
    record["artifact_id"] = artifact_id
    container.session_repository.save_artifact(record)


def _prepare_case(case, tmp_path, monkeypatch):
    # Runtime configuration intentionally mutates these process variables;
    # registering stable test values with monkeypatch guarantees per-case rollback.
    monkeypatch.setenv("OPENAI_API_KEY", "golden-original-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://original.example.test/v1")
    monkeypatch.setenv("OPENAI_MODEL_NAME", "golden-original-model")
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    application = create_app({"TESTING": True}, container=container, initialize=False)
    services = application.extensions["engine_agent.web_services"]
    registry = services.container.session_registry
    repository = services.container.session_repository
    services.runtime_config.workflow = _Workflow()
    services.runtime_config.initialized = True
    scenario = case["scenario"]
    request_kwargs = {}

    if scenario == "invalid_json":
        request_kwargs = {"data": "not-json", "content_type": "text/plain"}
    elif scenario == "invalid_session_json":
        request_kwargs = {"json": {"session_id": "bad!"}}
    elif scenario == "conversation_response":
        request_kwargs = {"json": {"message": "hello", "session_id": "golden-chat"}}
    elif scenario in {"background_reply", "background_cancel"}:
        registry.save("golden-task")
        repository.begin_turn("golden-task", "task-turn", status="waiting")
        repository.save_run(
            run_id="task_golden", session_id="golden-task", turn_id="task-turn",
            kind="agent_task", status="waiting",
            metadata={"goal": "test", "state": {}, "messages": []},
        )
        monkeypatch.setattr(services.background_tasks, "_enqueue", lambda *_args: None)
        request_kwargs = {"json": {"session_id": "golden-task", "message": "answer"}}
    elif scenario == "busy":
        monkeypatch.setattr(services.state, "begin_exclusive", lambda *_args: False)
        if case["route"].startswith("/api/chat"):
            request_kwargs = {"json": {"message": "hello", "session_id": "golden-chat"}}
        elif case["route"] == "/api/config":
            request_kwargs = {"json": {}}
        else:
            request_kwargs = {"json": {"session_id": "golden-session"}}
    elif scenario == "config_success":
        services.runtime_config.connection_tester = lambda *_args: None
        services.runtime_config.workflow_factory = _Workflow
        request_kwargs = {
            "json": {
                "api_key": "fake-key",
                "base_url": "https://api.example.test/v1",
                "model_name": "fake-model",
            }
        }
    elif scenario == "config_incomplete":
        request_kwargs = {"json": {"api_key": "fake-key"}}
    elif scenario == "runtime_config_success":
        request_kwargs = {"json": {"values": {"cfx_solve_partitions": 16}}}
    elif scenario == "config_error":
        services.runtime_config.connection_tester = _raise("fake upstream failure")
        request_kwargs = {
            "json": {
                "api_key": "fake-key",
                "base_url": "https://api.example.test/v1",
                "model_name": "fake-model",
            }
        }
    elif scenario.startswith("chat_"):
        mode = scenario.removeprefix("chat_")
        if mode == "unconfigured":
            services.runtime_config.workflow = None
        elif mode in {"question", "domain_error", "exception"}:
            services.runtime_config.workflow = _Workflow(mode)
        if mode == "invalid_language":
            request_kwargs = {
                "json": {
                    "language": "fr",
                    "message": "hello",
                    "session_id": "golden-chat",
                }
            }
        elif mode == "too_long":
            services.max_user_message_chars = 3
            request_kwargs = {"json": {"message": "toolong", "session_id": "golden-chat"}}
        else:
            request_kwargs = {
                "json": {
                    "language": "en",
                    "message": "hello",
                    "session_id": "golden-chat",
                }
            }
    elif scenario == "history_success":
        memory = registry.get("golden-history")
        memory.add_user_message("stored question", turn_id="turn-history")
        memory.add_assistant_message("stored response", turn_id="turn-history")
        registry.save("golden-history")
        repository.begin_turn("golden-history", "turn-history", status="waiting")
        repository.save_checkpoint(
            "golden-history",
            {
                "session_id": "golden-history",
                "turn_id": "turn-history",
                "waiting_for_user": True,
                "pending_agent": "design_expert",
            },
            "waiting",
        )
    elif scenario == "collaboration_success":
        services.state.sessions["golden-collaboration"] = {
            "state": {
                "collaboration_log": [
                    {
                        "action": "delegate",
                        "details": {"task": "design"},
                        "from": "coordinator",
                        "timestamp": "2026-07-11T12:00:00",
                        "to": "design_expert",
                    }
                ],
                "agent_messages": [
                    {
                        "content": "design the blade",
                        "from": "coordinator",
                        "timestamp": "2026-07-11T12:00:00",
                        "to": "design_expert",
                        "type": "task",
                    }
                ],
            }
        }
    elif scenario == "solutions_seeded":
        task_id = "task_20260711_120000_contract"
        memory = registry.get("golden-solutions")
        memory.current_state["design_tasks"][task_id] = {
            "scheme_count": 1,
            "targets": {"pressure_ratio": 1.5},
            "timestamp": "2026-07-11T12:00:00",
        }
        memory.current_state["scheme_versions"][f"{task_id}::1"] = {
            "current_version": 2,
            "versions": [
                {
                    "modification": {"note": "golden"},
                    "source": "optimization",
                    "algorithm": "pso",
                    "source_version": 1,
                    "selected": True,
                    "feasible": True,
                    "constraint_violation": 0.0,
                    "timestamp": "2026-07-11T12:01:00",
                    "version": 2,
                }
            ],
        }

        def read_design_version_params(
            _container,
            _context,
            _task_id,
            _scheme_index,
            _version,
            *,
            legacy_reference=None,
        ):
            assert legacy_reference is None
            return [index + 0.5 for index in range(21)]

        monkeypatch.setattr(
            "engine_agent.web.blueprints.sessions._read_design_version_params",
            read_design_version_params,
        )
    elif scenario == "registry_get_error":
        monkeypatch.setattr(registry, "get", _raise("fake registry get failure"))
    elif scenario == "sessions_seeded":
        registry.get("golden-list").add_user_message("persisted")
        registry.save("golden-list")
    elif scenario == "registry_list_error":
        monkeypatch.setattr(
            container.session_repository,
            "list_sessions",
            _raise("fake repository list failure"),
        )
    elif scenario == "empty_trash":
        request_kwargs = {"json": {"confirm": "purge_all_trashed_sessions"}}
    elif scenario == "empty_trash_confirm":
        request_kwargs = {"json": {"confirm": "wrong"}}
    elif scenario == "session_save":
        request_kwargs = {"json": {"session_id": "golden-save"}}
    elif scenario == "registry_save_error":
        monkeypatch.setattr(registry, "save", _raise("fake registry save failure"))
        request_kwargs = {"json": {"session_id": "golden-save"}}
    elif scenario == "session_restore_seeded":
        memory = registry.get("golden-restore")
        memory.add_user_message("restore me", turn_id="turn-restore")
        memory.add_assistant_message("restored", turn_id="turn-restore")
        registry.save("golden-restore")
        _seed_directory_artifact(container, "golden-restore")
    elif scenario == "registry_load_error":
        registry.save("golden-restore")
        monkeypatch.setattr(registry, "get", _raise("fake registry load failure"))
    elif scenario == "session_delete_seeded":
        registry.get("golden-delete").add_user_message("delete me")
        registry.save("golden-delete")
        request_kwargs = {"json": {"confirm": "golden-delete"}}
    elif scenario == "session_delete_confirm":
        request_kwargs = {"json": {}}
    elif scenario == "session_archive_seeded":
        registry.save("golden-archive")
    elif scenario == "session_untrash_seeded":
        from engine_agent.platform.session_trash import SessionTrashManager

        registry.save("golden-untrash")
        SessionTrashManager(
            container.runtime_paths,
            container.session_repository,
        ).trash("golden-untrash")
    elif scenario == "artifact_file_seeded":
        _seed_fixed_artifact(
            container,
            artifact_id="a_1111111111111111",
            session_id="golden-artifact",
            is_directory=False,
        )
    elif scenario == "artifact_directory_seeded":
        _seed_fixed_artifact(
            container,
            artifact_id="a_2222222222222222",
            session_id="golden-artifact",
            is_directory=True,
        )
    elif scenario == "visualization_activate_seeded":
        _seed_fixed_artifact(
            container,
            artifact_id="a_2222222222222223",
            session_id="golden-artifact",
            is_directory=True,
        )
        container.component_runtime("compressor").viewer_launcher = lambda **_kwargs: True
        request_kwargs = {"json": {"session_id": "golden-artifact"}}
    elif scenario == "simulation_runs_empty":
        request_kwargs = {}
    elif scenario == "monitor_activate_success":
        monkeypatch.setattr(
            services.monitor_activation,
            "activate",
            lambda session_id, run_id: {
                "session_id": session_id,
                "run_id": run_id,
                "monitor_id": "cfx-11111111111111111111",
                "web_monitor_url": "http://127.0.0.1:55101",
                "web_monitor_port": 55101,
                "activate_url": (
                    f"/api/sessions/{session_id}/simulation-runs/" f"{run_id}/monitor/activate"
                ),
                "replayed": True,
            },
        )
    elif scenario.startswith("simulation_"):
        from engine_agent.web.blueprints import simulation as simulation_blueprint

        request_kwargs = {"json": {"scheme_index": 2, "session_id": "golden-simulation"}}
        if scenario != "simulation_none":
            services.state.active_job_session_id = "golden-simulation"
        if scenario == "simulation_error":
            monkeypatch.setattr(
                simulation_blueprint,
                "request_solve_stop",
                _raise("fake stop failure"),
            )
        else:
            monkeypatch.setattr(
                simulation_blueprint,
                "request_solve_stop",
                lambda **_kwargs: 1,
            )
    elif scenario == "visualization_history_seeded":
        _seed_directory_artifact(container, "golden-visualization", "structural")
    elif scenario == "artifact_list_error":
        monkeypatch.setattr(
            container.session_repository,
            "list_artifacts",
            _raise("fake artifact list failure"),
        )
    elif scenario.startswith("visualization_"):
        artifact_id = (
            "not-an-artifact"
            if scenario == "visualization_bad_path"
            else _seed_directory_artifact(container, "golden-visualization")
        )
        if scenario == "visualization_add_error":
            monkeypatch.setattr(registry, "get", _raise("fake visualization failure"))
        request_kwargs = {
            "json": {
                "artifact_id": artifact_id,
                "scheme_index": 2,
                "session_id": "golden-visualization",
                "task_id": "task_20260711_120000_contract",
                "type": "cfd",
                "version": 3,
            }
        }
    elif scenario == "progress_snapshot":
        registry.save("golden-progress")
        container.session_repository.begin_turn("golden-progress", "golden-turn", status="running")
    elif scenario == "progress_terminal":
        services.progress.publish(
            "golden-progress",
            {
                "message": "done",
                "progress": 100,
                "stage": "all_complete",
                "type": "complete",
            },
        )
        request_kwargs = {"buffered": True}
    elif scenario == "progress_limit":
        services.progress.max_subscribers = 1
        services.progress.subscribe("golden-progress")
        request_kwargs = {"buffered": True}

    return application, request_kwargs


def _resolve_nested_values(payload, path: str):
    values = [payload]
    for raw_segment in path.split("."):
        expand_list = raw_segment.endswith("[]")
        segment = raw_segment[:-2] if expand_list else raw_segment
        resolved = []
        for value in values:
            assert isinstance(value, dict), (path, value)
            assert segment in value, (path, segment)
            child = value[segment]
            if expand_list:
                assert isinstance(child, list), (path, child)
                assert child, f"nested golden path is unexpectedly empty: {path}"
                resolved.extend(child)
            else:
                resolved.append(child)
        values = resolved
    assert values, path
    return values


def _assert_nested_schemas(payload, schemas) -> None:
    for schema in schemas:
        values = _resolve_nested_values(payload, schema["path"])
        for value in values:
            if "type" in schema:
                assert _json_type(value) == schema["type"]
            if "fields" in schema:
                assert isinstance(value, dict)
                assert set(value) == set(schema["fields"])
                assert {field: _json_type(value[field]) for field in schema["fields"]} == schema[
                    "fields"
                ]


@pytest.mark.parametrize("case", MATRIX["cases"], ids=lambda case: case["id"])
def test_public_web_route_scenario_golden(case, tmp_path, monkeypatch):
    application, request_kwargs = _prepare_case(case, tmp_path, monkeypatch)
    response = application.test_client().open(case["path"], method=case["method"], **request_kwargs)
    try:
        assert response.status_code == case["status"]
        assert response.mimetype == case["mimetype"]
        for name, expected in case.get("headers", {}).items():
            assert response.headers[name] == expected
        if "fields" in case:
            payload = response.get_json()
            assert isinstance(payload, dict)
            assert set(payload) == set(case["fields"])
            assert {field: _json_type(payload[field]) for field in case["fields"]} == case["fields"]
            _assert_nested_schemas(payload, case.get("nested_schemas", []))
        elif case["mimetype"] == "text/event-stream":
            assert any(
                line.startswith("data: ") for line in response.get_data(as_text=True).splitlines()
            )
    finally:
        response.close()


def test_public_route_matrix_is_complete_and_has_required_error_classes(tmp_path):
    application = create_app(
        {"TESTING": True},
        container=create_application_container(
            Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
        ),
        initialize=False,
    )
    actual_routes = {rule.rule for rule in application.url_map.iter_rules()}
    matrix_routes = {case["route"] for case in MATRIX["cases"]}
    packaged_routes = {"/static/<path:filename>"}
    assert matrix_routes | packaged_routes == actual_routes

    successful_routes = {
        case["route"] for case in MATRIX["cases"] if 200 <= case["status"] < 300
    } | packaged_routes
    assert successful_routes == actual_routes
    statuses = {case["status"] for case in MATRIX["cases"]}
    assert set(MATRIX["required_error_statuses"]) <= statuses
    statuses_by_route = {
        route: {case["status"] for case in MATRIX["cases"] if case["route"] == route}
        for route in matrix_routes
    }
    chat_statuses = {200, 400, 409, 422, 500, 503}
    assert chat_statuses <= statuses_by_route["/api/chat"]
    assert chat_statuses <= statuses_by_route["/api/chat/stream"]
    cases_by_id = {case["id"]: case for case in MATRIX["cases"]}
    assert cases_by_id["chat_stream_too_long"]["status"] == 413
    nested_success_ids = {
        "chat_response",
        "chat_stream_response",
        "collaboration_success",
        "history_success",
        "session_restore_success",
        "sessions_list_success",
        "solutions_success",
        "visualization_history_success",
    }
    assert all(cases_by_id[case_id].get("nested_schemas") for case_id in nested_success_ids)
    assert len(MATRIX["cases"]) >= 45
    assert len(ARTIFACTS["artifacts"]) == 4


def test_solution_preview_projects_version_counts_and_optimization_metadata(
    tmp_path,
    monkeypatch,
):
    case = next(item for item in MATRIX["cases"] if item["id"] == "solutions_success")
    application, request_kwargs = _prepare_case(case, tmp_path, monkeypatch)
    response = application.test_client().open(
        case["path"],
        method=case["method"],
        **request_kwargs,
    )
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["total_schemes"] == 1
    assert payload["total_base_schemes"] == 1
    assert payload["total_versions"] == 1
    version = payload["solutions"][0]["schemes"][0]["versions"][0]
    assert {
        key: version[key]
        for key in (
            "algorithm",
            "source_version",
            "selected",
            "feasible",
            "constraint_violation",
        )
    } == {
        "algorithm": "pso",
        "source_version": 1,
        "selected": True,
        "feasible": True,
        "constraint_violation": 0.0,
    }
