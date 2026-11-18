from __future__ import annotations

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import threading

import pytest
from langchain_core.messages import AIMessage

from engine_agent.agents.session import ConversationMemory, get_memory, validate_session_id
from engine_agent.agents.shared.callbacks import get_task_result_callback
from engine_agent.bootstrap import create_application_container
from engine_agent.platform import Settings
from engine_agent.platform.session_trash import SessionTrashError, SessionTrashManager
from engine_agent.web.app import create_app
from engine_agent.web.blueprints.sessions import _compressor_artifact_solution_state
from engine_agent.web.services import WebServices
from engine_agent.web.services.progress import ProgressBroker


def test_compressor_solution_index_recovers_optimized_versions_from_artifacts() -> None:
    task_id = "task_20260901_120000_compressor"
    artifacts = [
        {
            "design_task_id": task_id,
            "scheme_index": scheme,
            "design_version": version,
            "kind": "design_version",
        }
        for scheme, version in ((1, 1), (1, 2), (2, 1))
    ]

    rebuilt = _compressor_artifact_solution_state(
        artifacts,
        {
            "component_state": {
                "design_task_id": task_id,
                "selected_scheme_index": 1,
                "design_version": 2,
                "overall_design_requirements": {
                    "MassOut": 0.88,
                    "PressRatio": 4.66,
                    "IsEff2": 0.74,
                },
            }
        },
    )

    assert rebuilt["design_tasks"][task_id]["scheme_count"] == 2
    assert [
        item["version"] for item in rebuilt["scheme_versions"][f"{task_id}::1"]["versions"]
    ] == [1, 2]
    assert rebuilt["scheme_versions"][f"{task_id}::1"]["versions"][1]["selected"] is True


def test_current_solutions_reads_compressor_workspace_from_live_session_state(
    tmp_path, monkeypatch
) -> None:
    from engine_agent.web.blueprints import sessions as sessions_blueprint

    services = WebServices.from_container(_container(tmp_path))
    session_id = "live-compressor-workspace"
    task_id = "task_20260901_120001_compressor"
    services.container.session_registry.save(session_id)
    services.state.get_or_create_state(session_id)["state"] = {
        "component_id": "performance",
        "component_workspaces": {
            "compressor": {
                "design_tasks": {
                    task_id: {
                        "task_id": task_id,
                        "timestamp": "2026-09-01T12:00:01",
                        "targets": {"MassOut": 0.88},
                        "scheme_count": 1,
                    }
                },
                "scheme_versions": {
                    f"{task_id}::1": {
                        "current_version": 2,
                        "versions": [
                            {"version": 1, "source": "design"},
                            {"version": 2, "source": "optimization"},
                        ],
                    }
                },
            }
        },
    }
    monkeypatch.setattr(
        sessions_blueprint,
        "_read_design_version_params",
        lambda *_args, **_kwargs: [float(index) for index in range(22)],
    )
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()

    payload = client.get(f"/api/solutions/current_session?session_id={session_id}").get_json()

    assert payload["status"] == "success"
    assert payload["total_tasks"] == 1
    assert payload["total_base_schemes"] == 1
    assert payload["total_versions"] == 2


def _container(tmp_path):
    return create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )


def _seed_monitor_replay(
    container,
    session_id="monitor-replay",
    *,
    with_out=True,
    kind="cfd",
):
    turn_id = f"turn-{session_id}"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id=f"exec-{session_id}",
        design_task_id="task_20260727_160000",
        scheme_index=2,
        design_version=3,
        kind=kind,
        metadata=(
            {
                "component_id": "turbine",
                "analysis_type": "cfd",
                "target_task": "turbine_cfd",
            }
            if kind == "turbine_simulation"
            else None
        ),
    )
    history_dir = run.result_path(container.runtime_paths, "monitor-history")
    history_dir.mkdir(parents=True)
    out_artifact = None
    if with_out:
        output = history_dir / "design.out"
        output.write_text(
            "OUTER LOOP ITERATION = 1 CPU SECONDS = 1.0\n"
            "| Equation | Rate | RMS Res | Max Res |\n"
            "| U-Mom | 0.0 | 1.0E-5 | 2.0E-5 |\n"
            "+--------------------------------------+\n"
            "OUTER LOOP ITERATION = 2\n",
            encoding="utf-8",
        )
        out_artifact = container.run_manager.register_existing(
            output,
            session_id=session_id,
            turn_id=turn_id,
            execution_id=f"exec-{session_id}",
            run_context=run,
            role="log",
            kind="cfd_file",
            retention="successful_result",
            status="ready",
        )
    assessment = history_dir / "convergence.json"
    assessment.write_text(
        json.dumps(
            {
                "status": "converged",
                "converged": True,
                "record_count": 1,
                "final_iteration": 1,
            }
        ),
        encoding="utf-8",
    )
    container.run_manager.register_existing(
        assessment,
        session_id=session_id,
        turn_id=turn_id,
        execution_id=f"exec-{session_id}",
        run_context=run,
        role="log",
        kind="convergence",
        retention="successful_result",
        status="ready",
    )
    performance = history_dir / "design_performance_history.csv"
    performance.write_text(
        'Iteration,"USER POINT,Mass Flow [kg s^-1]"\n1,14.9\n2,15.0\n',
        encoding="utf-8",
    )
    container.run_manager.register_existing(
        performance,
        session_id=session_id,
        turn_id=turn_id,
        execution_id=f"exec-{session_id}",
        run_context=run,
        role="result",
        kind="performance_monitor",
        retention="successful_result",
        status="ready",
        metadata={"performance_artifact": "csv"},
    )
    performance_png = history_dir / "design_performance_history.png"
    performance_png.write_bytes(b"png")
    container.run_manager.register_existing(
        performance_png,
        session_id=session_id,
        turn_id=turn_id,
        execution_id=f"exec-{session_id}",
        run_context=run,
        role="result",
        kind="performance_monitor",
        retention="successful_result",
        status="ready",
        metadata={"performance_artifact": "png"},
    )
    container.run_manager.transition(run.run_id, "succeeded", stage="terminal")
    return run, out_artifact


def _seed_multi_case_monitor_replay(container, session_id="monitor-multi"):
    turn_id = f"turn-{session_id}"
    execution_id = f"exec-{session_id}"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id=execution_id,
        design_task_id="task_20260727_161000",
        scheme_index=2,
        design_version=3,
        kind="characteristic",
    )
    history_dir = run.result_path(container.runtime_paths, "monitor-history")
    history_dir.mkdir(parents=True)
    expected: dict[str, dict[str, object]] = {}
    for index, (case_id, converged) in enumerate(
        (("point-case-a", True), ("point-case-b", False)),
        start=1,
    ):
        metadata = {
            "monitor_id": "cfx-multi-test",
            "monitor_case_id": case_id,
        }
        output = history_dir / f"point_{index}.out"
        output.write_text(
            f"OUTER LOOP ITERATION = {index} CPU SECONDS = 1.0\n"
            "| Equation | Rate | RMS Res | Max Res |\n"
            f"| U-Mom | 0.0 | {index}.0E-5 | {index}.0E-4 |\n"
            "+--------------------------------------+\n"
            "CFD Solver finished\n",
            encoding="utf-8",
        )
        container.run_manager.register_existing(
            output,
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            run_context=run,
            role="log",
            kind="characteristic_file",
            retention="successful_result",
            status="ready",
            metadata=metadata,
        )
        references: dict[str, str] = {}
        for artifact_kind in ("json", "csv", "png"):
            path = history_dir / f"{case_id}_convergence.{artifact_kind}"
            if artifact_kind == "json":
                path.write_text(
                    json.dumps(
                        {
                            "status": "converged" if converged else "not_converged",
                            "converged": converged,
                            "record_count": index,
                            "final_iteration": index,
                        }
                    ),
                    encoding="utf-8",
                )
            elif artifact_kind == "csv":
                path.write_text("iteration,rms\n", encoding="utf-8")
            else:
                path.write_bytes(b"png")
            record = container.run_manager.register_existing(
                path,
                session_id=session_id,
                turn_id=turn_id,
                execution_id=execution_id,
                run_context=run,
                role="log",
                kind="convergence",
                retention="successful_result",
                status="ready",
                metadata={
                    **metadata,
                    "convergence_artifact": artifact_kind,
                },
            )
            references[artifact_kind] = f"/api/artifacts/{record.artifact_id}"
        expected[case_id] = {
            "converged": converged,
            "final_iteration": index,
            "references": references,
        }
    container.run_manager.transition(run.run_id, "succeeded", stage="terminal")
    return run, expected


def test_factory_registers_six_real_blueprints_and_injected_extensions(tmp_path):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    application = create_app({"TESTING": True}, services=services, initialize=False)

    assert application.extensions["engine_agent.container"] is container
    assert application.extensions["engine_agent.web_services"] is services
    endpoint_owners = {
        rule.endpoint.split(".", 1)[0]
        for rule in application.url_map.iter_rules()
        if rule.endpoint != "static"
    }
    assert endpoint_owners == {
        "engine_agent_artifacts",
        "engine_agent_chat",
        "engine_agent_config",
        "engine_agent_progress",
        "engine_agent_sessions",
        "engine_agent_simulation",
    }
    # 验证新增配置入口的归属和读写方法，不以路由总数代替公开接口合同。
    runtime_routes = [
        rule for rule in application.url_map.iter_rules() if rule.rule == "/api/config/runtime"
    ]
    assert len(runtime_routes) == 1
    assert runtime_routes[0].endpoint == "engine_agent_config.runtime_settings"
    assert runtime_routes[0].methods - {"HEAD", "OPTIONS"} == {"GET", "PATCH"}
    assert "/api/progress/<session_id>/snapshot" in {
        rule.rule for rule in application.url_map.iter_rules()
    }


def test_monitor_activation_replays_verified_artifacts_and_projection_uses_live_hub(
    tmp_path,
    monkeypatch,
):
    from engine_agent.engineering.compressor.cfd.monitoring import MonitorGroupKey
    from engine_agent.web import cfd_monitor_launcher

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    run, _artifact = _seed_monitor_replay(container)
    stopped = threading.Event()

    def fake_launch(_base_dir, **kwargs):
        kwargs["ready_callback"](
            {
                "host": "127.0.0.1",
                "port": 55101,
                "url": "http://127.0.0.1:55101",
            }
        )
        kwargs["stop_event"].wait(timeout=5)
        stopped.set()

    monkeypatch.setattr(
        cfd_monitor_launcher,
        "launch_packaged_cfd_monitor",
        fake_launch,
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()
    activation_url = f"/api/sessions/monitor-replay/simulation-runs/{run.run_id}/monitor/activate"

    before = client.get("/api/sessions/monitor-replay/simulation-runs").get_json()
    projected = next(item for item in before["simulation_runs"] if item["run_id"] == run.run_id)
    assert projected["monitor"] == {
        "activate_url": activation_url,
        "port": None,
        "replay_available": True,
        "solve_status": None,
        "status": "replay_available",
        "url": "",
    }

    first = client.post(activation_url)
    assert first.status_code == 200
    payload = first.get_json()
    assert payload["status"] == "success"
    assert payload["monitor_id"].startswith("cfx-")
    assert payload["web_monitor_url"] == "http://127.0.0.1:55101"
    assert payload["web_monitor_port"] == 55101
    assert payload["replayed"] is True

    key = MonitorGroupKey(
        "monitor-replay",
        "task_20260727_160000",
        2,
        3,
    )
    monitor = container.component_runtime("compressor").monitor_launcher.find(key)
    snapshot = monitor.snapshot()
    assert snapshot["selected_case"]["current_iteration"] == 1
    assert snapshot["selected_case"]["pending_iteration"] == 2
    assert snapshot["selected_case"]["assessment"]["converged"] is True
    assert snapshot["selected_case"]["artifacts"]["json"].startswith("/api/artifacts/")
    performance = snapshot["selected_case"]["performance"]
    assert performance["status"] == "complete"
    assert performance["row_count"] == 2
    assert performance["series"][0]["latest"] == pytest.approx(15.0)
    assert performance["artifacts"]["csv"].startswith("/api/artifacts/")
    assert str(tmp_path) not in str(performance)

    live = client.get("/api/sessions/monitor-replay/simulation-runs").get_json()
    projected = next(item for item in live["simulation_runs"] if item["run_id"] == run.run_id)
    assert projected["monitor"]["status"] == "ready"
    assert projected["monitor"]["url"] == "http://127.0.0.1:55101"
    assert projected["monitor"]["port"] == 55101
    assert client.post(activation_url).get_json()["replayed"] is False

    container.close()
    assert stopped.wait(timeout=2)


def test_turbine_simulation_run_exposes_recoverable_convergence_monitor(tmp_path):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    run, _artifact = _seed_monitor_replay(
        container,
        session_id="turbine-monitor-replay",
        kind="turbine_simulation",
    )
    payload = (
        create_app({"TESTING": True}, services=services, initialize=False)
        .test_client()
        .get("/api/sessions/turbine-monitor-replay/simulation-runs")
        .get_json()
    )

    projected = next(item for item in payload["simulation_runs"] if item["run_id"] == run.run_id)
    assert projected["component_id"] == "turbine"
    assert projected["target_task"] == "turbine_cfd"
    assert projected["monitor"]["status"] == "replay_available"
    assert projected["monitor"]["replay_available"] is True


def test_monitor_activation_binds_multi_case_artifacts_by_monitor_case_id(
    tmp_path,
    monkeypatch,
):
    from engine_agent.engineering.compressor.cfd.monitoring import MonitorGroupKey
    from engine_agent.web import cfd_monitor_launcher

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    run, expected = _seed_multi_case_monitor_replay(container)

    def fake_launch(_base_dir, **kwargs):
        kwargs["ready_callback"](
            {
                "host": "127.0.0.1",
                "port": 55103,
                "url": "http://127.0.0.1:55103",
            }
        )
        kwargs["stop_event"].wait(timeout=5)

    monkeypatch.setattr(
        cfd_monitor_launcher,
        "launch_packaged_cfd_monitor",
        fake_launch,
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()
    activation_url = f"/api/sessions/monitor-multi/simulation-runs/{run.run_id}/monitor/activate"

    assert client.post(activation_url).status_code == 200
    key = MonitorGroupKey(
        "monitor-multi",
        "task_20260727_161000",
        2,
        3,
    )
    monitor = container.component_runtime("compressor").monitor_launcher.find(key)
    cases = monitor.cases()
    assert len(cases) == 2
    by_iteration = {
        int(case.assessment["final_iteration"]): case
        for case in cases
        if case.assessment is not None
    }
    for expected_case in expected.values():
        replayed = by_iteration[int(expected_case["final_iteration"])]
        assert replayed.assessment["converged"] is expected_case["converged"]
        assert replayed.artifact_references == expected_case["references"]

    assert (
        by_iteration[1].artifact_references["json"] != by_iteration[2].artifact_references["json"]
    )
    container.close()


def test_monitor_activation_enforces_session_artifact_and_startup_boundaries(
    tmp_path,
    monkeypatch,
):
    from engine_agent.web import cfd_monitor_launcher

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    run, artifact = _seed_monitor_replay(container, "monitor-boundary")
    no_output, _ = _seed_monitor_replay(
        container,
        "monitor-no-output",
        with_out=False,
    )
    container.session_registry.save("other-session")
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    cross_session = client.post(
        f"/api/sessions/other-session/simulation-runs/{run.run_id}/monitor/activate"
    )
    missing_output = client.post(
        f"/api/sessions/monitor-no-output/simulation-runs/{no_output.run_id}/monitor/activate"
    )
    assert cross_session.status_code == 404
    assert missing_output.status_code == 409

    def failed_launch(_base_dir, **_kwargs):
        raise OSError("bind failed")

    monkeypatch.setattr(
        cfd_monitor_launcher,
        "launch_packaged_cfd_monitor",
        failed_launch,
    )
    activation_url = f"/api/sessions/monitor-boundary/simulation-runs/{run.run_id}/monitor/activate"
    assert client.post(activation_url).status_code == 503

    container.session_repository.save_artifact(
        artifact_id=artifact.artifact_id,
        status="trashed",
    )
    assert client.post(activation_url).status_code == 404


def test_archived_monitor_artifacts_remain_replayable_but_trash_closes_dashboard(
    tmp_path,
    monkeypatch,
):
    from engine_agent.engineering.compressor.cfd.monitoring import MonitorGroupKey
    from engine_agent.web import cfd_monitor_launcher

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    run, _artifact = _seed_monitor_replay(container, "monitor-lifecycle")

    def fake_launch(_base_dir, **kwargs):
        kwargs["ready_callback"](
            {
                "host": "127.0.0.1",
                "port": 55102,
                "url": "http://127.0.0.1:55102",
            }
        )
        kwargs["stop_event"].wait(timeout=5)

    monkeypatch.setattr(
        cfd_monitor_launcher,
        "launch_packaged_cfd_monitor",
        fake_launch,
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()
    activation_url = (
        f"/api/sessions/monitor-lifecycle/simulation-runs/{run.run_id}/monitor/activate"
    )

    assert container.session_repository.archive_session("monitor-lifecycle") is True
    assert client.post(activation_url).status_code == 200
    key = MonitorGroupKey(
        "monitor-lifecycle",
        "task_20260727_160000",
        2,
        3,
    )
    hub = container.component_runtime("compressor").monitor_launcher
    assert hub.find(key) is not None

    response = client.delete(
        "/api/sessions/monitor-lifecycle",
        json={"confirm": "monitor-lifecycle"},
    )
    assert response.status_code == 200
    assert hub.find(key) is None
    assert client.post(activation_url).status_code == 404


def test_factories_have_isolated_web_state_and_progress_brokers(tmp_path):
    container = _container(tmp_path)
    first = create_app(container=container, initialize=False)
    second = create_app(container=container, initialize=False)
    first_services = first.extensions["engine_agent.web_services"]
    second_services = second.extensions["engine_agent.web_services"]

    first_services.state.sessions["session-one"] = {"state": {}}
    first_services.progress.publish("session-one", {"type": "progress"})

    assert first_services is not second_services
    assert second_services.state.sessions == {}
    assert second_services.progress.backlogs == {}


@pytest.mark.parametrize("kind", ["cfd", "characteristic"])
def test_main_stop_api_accepts_only_when_a_running_solver_handle_matches(
    tmp_path,
    monkeypatch,
    request,
    kind,
):
    from engine_agent.web.blueprints import simulation as simulation_blueprint

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = f"stop-{kind}"
    turn_id = f"turn-stop-{kind}"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id=f"exec-stop-{kind}",
        design_task_id="task_20260726_120000",
        scheme_index=2,
        design_version=1,
        kind=kind,
    )
    services.state.active_job_session_id = session_id
    def finish_mock_job():
        services.state.active_job_session_id = None
        services.close()
    request.addfinalizer(finish_mock_job)
    stop_requests = []

    def request_stop(**kwargs):
        stop_requests.append(kwargs)
        return {
            "matched_stop_handles": 1,
            "matched_run_ids": [run.run_id],
            "stop_state": "stop_requested",
            "stop_confirm_timeout_seconds": 75.0,
        }

    monkeypatch.setattr(
        simulation_blueprint,
        "request_solve_stop",
        request_stop,
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    response = client.post(
        "/api/simulation/stop",
        json={"session_id": session_id, "scheme_index": 2, "run_id": run.run_id},
    )

    assert response.status_code == 202
    assert stop_requests == [
        {
            "scheme_index": 2,
            "run_id": run.run_id,
        }
    ]
    assert response.get_json() == {
        "status": "accepted",
        "message": "正在安全停止 CFX；若 75 秒内未退出，将自动强制终止。",
        "scheme_index": 2,
        "run_id": run.run_id,
        "matched_stop_handles": 1,
        "matched_run_ids": [run.run_id],
        "stop_state": "stop_requested",
        "stop_confirm_timeout_seconds": 75.0,
    }


def test_main_stop_api_consults_live_controller_when_persisted_run_is_interrupted(
    tmp_path,
    monkeypatch,
):
    from engine_agent.web.blueprints import simulation as simulation_blueprint

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "stop-interrupted-row"
    turn_id = "turn-stop-interrupted-row"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-stop-interrupted-row",
        design_task_id="task_20260831_120000",
        scheme_index=3,
        design_version=2,
        kind="cfd",
    )
    container.run_manager.transition(
        run.run_id,
        "interrupted",
        error="application_restart",
    )
    services.state.active_job_session_id = session_id
    stop_requests = []

    def request_stop(**kwargs):
        stop_requests.append(kwargs)
        return {
            "matched_stop_handles": 1,
            "matched_run_ids": [run.run_id],
            "stop_state": "stop_requested",
            "stop_confirm_timeout_seconds": 60.0,
        }

    monkeypatch.setattr(simulation_blueprint, "request_solve_stop", request_stop)
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    response = client.post(
        "/api/simulation/stop",
        json={"session_id": session_id, "scheme_index": 3, "run_id": run.run_id},
    )

    assert response.status_code == 202
    assert stop_requests == [{"scheme_index": 3, "run_id": run.run_id}]
    assert response.get_json()["matched_run_ids"] == [run.run_id]


def test_main_stop_api_signals_real_live_controller_for_interrupted_row(tmp_path):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "stop-live-interrupted-row"
    turn_id = "turn-stop-live-interrupted-row"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-stop-live-interrupted-row",
        design_task_id="task_20260831_120001",
        scheme_index=3,
        design_version=2,
        kind="cfd",
    )
    controller = container.component_runtime("compressor").simulation_controller
    handle = controller.register(
        session_id=session_id,
        run_id=run.run_id,
        scheme_index=3,
        analysis_type="cfd",
    )
    container.run_manager.transition(
        run.run_id,
        "interrupted",
        error="application_restart",
    )
    services.state.active_job_session_id = session_id
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    try:
        response = client.post(
            "/api/simulation/stop",
            json={
                "session_id": session_id,
                "scheme_index": 3,
                "run_id": run.run_id,
            },
        )
    finally:
        controller.unregister_run(run.run_id)

    assert response.status_code == 202
    assert handle.stop_event.is_set() is True
    assert handle.stop_state == "stop_requested"
    assert response.get_json()["matched_run_ids"] == [run.run_id]


def test_main_stop_api_reports_idle_without_a_matched_handle(tmp_path, monkeypatch):
    from engine_agent.web.blueprints import simulation as simulation_blueprint

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "stop-idle"
    services.state.active_job_session_id = session_id
    monkeypatch.setattr(
        simulation_blueprint,
        "request_solve_stop",
        lambda **_kwargs: 0,
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    response = client.post(
        "/api/simulation/stop",
        json={"session_id": session_id, "scheme_index": 2},
    )

    assert response.status_code == 409
    assert response.get_json() == {
        "status": "idle",
        "message": "当前没有匹配的活动 CFX 求解",
        "scheme_index": 2,
        "run_id": None,
        "matched_stop_handles": 0,
        "matched_run_ids": [],
        "stop_state": "idle",
        "stop_confirm_timeout_seconds": 60.0,
    }


def test_main_stop_api_rejects_removed_force_even_for_exact_run(tmp_path, monkeypatch, request):
    from engine_agent.web.blueprints import simulation as simulation_blueprint

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "stop-force"
    turn_id = "turn-stop-force"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-stop-force",
        design_task_id="task_20260727_120000",
        scheme_index=2,
        design_version=1,
        kind="cfd",
    )
    services.state.active_job_session_id = session_id
    def finish_mock_job():
        services.state.active_job_session_id = None
        services.close()
    request.addfinalizer(finish_mock_job)
    received = []

    def request_stop(**kwargs):
        received.append(kwargs)
        pytest.fail("removed force request must not reach stop tool")

    monkeypatch.setattr(simulation_blueprint, "request_solve_stop", request_stop)
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    response = client.post(
        "/api/simulation/stop",
        json={
            "session_id": session_id,
            "scheme_index": 2,
            "run_id": run.run_id,
            "force": True,
        },
    )

    assert response.status_code == 400
    assert received == []
    assert "force 参数已移除" in response.get_json()["message"]


@pytest.mark.parametrize(
    "payload",
    [
        ["not", "an", "object"],
        {"session_id": "stop-invalid", "scheme_index": True},
        {"session_id": "stop-invalid", "scheme_index": "2"},
        {"session_id": "stop-invalid", "scheme_index": 0},
        {"session_id": "stop-invalid", "scheme_index": 2, "force": "true"},
        {"session_id": "stop-invalid", "scheme_index": 2, "force": True},
    ],
)
def test_main_stop_api_rejects_invalid_exact_run_controls(
    tmp_path,
    monkeypatch,
    payload,
):
    from engine_agent.web.blueprints import simulation as simulation_blueprint

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    services.state.active_job_session_id = "stop-invalid"
    monkeypatch.setattr(
        simulation_blueprint,
        "request_solve_stop",
        lambda **_kwargs: pytest.fail("invalid request must not reach stop tool"),
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    response = client.post("/api/simulation/stop", json=payload)

    assert response.status_code == 400


def test_main_stop_api_reports_idle_for_no_active_job_and_structural_run(
    tmp_path,
    monkeypatch,
):
    from engine_agent.web.blueprints import simulation as simulation_blueprint

    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "stop-structural"
    turn_id = "turn-stop-structural"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    structural = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-stop-structural",
        design_task_id="task_20260726_120100",
        scheme_index=3,
        design_version=1,
        kind="structural",
    )
    monkeypatch.setattr(
        simulation_blueprint,
        "request_solve_stop",
        lambda **_kwargs: pytest.fail("structural run must not invoke the CFX stop tool"),
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    no_active = client.post(
        "/api/simulation/stop",
        json={"session_id": session_id, "scheme_index": 3},
    )
    assert no_active.status_code == 409
    assert no_active.get_json() == {
        "status": "idle",
        "message": "当前会话没有可停止的活动工程任务",
        "matched_stop_handles": 0,
    }

    services.state.active_job_session_id = session_id
    structural_response = client.post(
        "/api/simulation/stop",
        json={
            "session_id": session_id,
            "scheme_index": 3,
            "run_id": structural.run_id,
        },
    )
    assert structural_response.status_code == 409
    assert structural_response.get_json()["status"] == "idle"
    assert structural_response.get_json()["matched_stop_handles"] == 0


def test_artifact_download_requires_usable_verified_manifest(tmp_path):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    source = (
        container.runtime_paths.designs_dir
        / "d_0123456789abcdef"
        / "scheme_0001"
        / "v0001"
        / "report.txt"
    )
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("trusted", encoding="utf-8")
    artifact = container.artifact_store.register_existing(
        source,
        session_id="verified-artifact",
        execution_id="verified-execution",
        role="result",
        kind="report",
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    response = client.get(artifact.download_url)
    try:
        assert response.status_code == 200
        assert response.get_data(as_text=True) == "trusted"
    finally:
        response.close()

    container.session_repository.save_artifact(
        artifact_id=artifact.artifact_id,
        status="pending",
    )
    assert client.get(artifact.download_url).status_code == 404
    container.session_repository.save_artifact(
        artifact_id=artifact.artifact_id,
        status="ready",
    )
    source.write_text("forged!", encoding="utf-8")
    assert client.get(artifact.download_url).status_code == 404


def test_session_gallery_and_visualization_history_hide_staged_and_tampered(tmp_path):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "artifact-listing"
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session_id, ConversationMemory(), expected_revision=0)

    def register(name: str, *, directory: bool, status: str, kind: str | None = None):
        path = container.runtime_paths.designs_dir / f"d_{name * 16}" / "scheme_0001" / "v0001"
        if directory:
            path.mkdir(parents=True)
            (path / "surface.vtu").write_text(name, encoding="utf-8")
            target = path
        else:
            path.mkdir(parents=True)
            target = path / f"{name}.png"
            target.write_bytes(name.encode("ascii"))
        return container.run_manager.register_existing(
            target,
            session_id=session_id,
            turn_id=None,
            execution_id=f"exec_{name}",
            run_context=None,
            role="result",
            kind=kind or ("cfd" if directory else "image"),
            retention="successful_result",
            status=status,
        )

    ready_dir = register("1", directory=True, status="ready")
    legacy_dir = register("7", directory=True, status="ready", kind="turbine_structural_results")
    register("2", directory=True, status="staged")
    tampered_dir = register("3", directory=True, status="ready")
    (container.runtime_paths.data_dir / tampered_dir.relative_path / "surface.vtu").write_text(
        "forged", encoding="utf-8"
    )
    ready_image = register("4", directory=False, status="ready")
    register("5", directory=False, status="staged")
    tampered_image = register("6", directory=False, status="ready")
    (container.runtime_paths.data_dir / tampered_image.relative_path).write_bytes(b"forged")

    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
    history = client.get(f"/api/visualization/history?session_id={session_id}").get_json()
    restored = client.post(f"/api/sessions/{session_id}/restore").get_json()

    expected = {ready_dir.artifact_id: "cfd", legacy_dir.artifact_id: "structural"}
    assert {item["artifact_id"]: item["type"] for item in history["history"]} == expected
    assert {
        item["artifact_id"]: item["viz_type"] for item in restored["interactive_visualizations"]
    } == expected
    assert [item["artifact_id"] for item in restored["gallery_images"]] == [ready_image.artifact_id]


@pytest.mark.parametrize("kind", ["turbine_structural_results", "structural", "cfd"])
def test_managed_viewer_restores_and_activates_legacy_and_current_artifacts(tmp_path, kind):
    session_id = "viewer-restore"
    cfd = kind == "cfd"
    component = "compressor" if cfd else "turbine"
    analysis = "cfd" if cfd else "structural"
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    producer = create_application_container(settings, recover_runtime=False)
    try:
        producer.session_registry.save(session_id)
        run = producer.run_manager.start(
            session_id=session_id, turn_id=None, execution_id="viewer-restore",
            kind="cfd" if cfd else "turbine_structural", metadata={"component_id": component},
            design_task_id="task-viewer", scheme_index=1, design_version=1,
        )
        directory = run.result_path(producer.runtime_paths, "presentation")
        directory.mkdir(parents=True)
        (directory / ("design_flow.csv" if cfd else "tecplot.plt")).write_bytes(b"dataset")
        artifact = producer.run_manager.register_existing(
            directory, session_id=session_id, turn_id=None, execution_id="viewer-restore",
            run_context=run, role="result", kind=kind, retention="successful_result", status="ready",
        )
        producer.run_manager.transition(run.run_id, "succeeded", stage="terminal")
        producer.session_repository.add_run_event(
            run.run_id, "presentation_ready", session_id=session_id, stage="presentation",
            status="ready", detail={"artifact_id": "a_0000000000000001", "viewer_status": "ready"},
        )
    finally:
        producer.close()

    attempts = []

    def launch(**kwargs):
        attempts.append(kwargs["artifact_id"])
        return len(attempts) == 2

    reopened = create_application_container(settings, viewer_launcher=launch, recover_runtime=False)
    services = WebServices.from_container(reopened)
    try:
        client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
        restored = client.post(f"/api/sessions/{session_id}/restore?component_id={component}").json
        card = restored["simulation_runs"][0]
        assert card["analysis_type"] == analysis
        assert card["presentation"]["artifact_id"] == artifact.artifact_id
        assert card["presentation"]["status"] == "ready"
        assert attempts == []

        url = f"/api/visualization/{artifact.artifact_id}/activate"
        forbidden = client.post(url, json={"session_id": "other"})
        assert forbidden.status_code == 404
        failed = client.post(url, json={"session_id": session_id})
        assert failed.status_code == 503 and failed.json["presentation"]["retryable"] is True
        assert failed.json["presentation"]["visualization_url"] == ""
        unavailable = client.get(f"/api/sessions/{session_id}/simulation-runs").json["simulation_runs"][0]
        assert unavailable["presentation"]["status"] == "unavailable"
        assert unavailable["presentation"]["artifact_id"] == artifact.artifact_id

        opened = client.post(url, json={"session_id": session_id})
        assert opened.status_code == 200
        assert opened.json["presentation"]["viz_type"] == analysis
        assert opened.json["presentation"]["visualization_url"] == card["presentation"]["visualization_url"]
        assert attempts == [artifact.artifact_id, artifact.artifact_id]
    finally:
        services.close()


@pytest.mark.parametrize(
    ("kind", "analysis_type", "image_name", "expected_label"),
    [
        (
            "turbine_simulation",
            "cfd",
            "design_point_performance_history.png",
            "CFD 结果图",
        ),
        (
            "turbine_characteristic",
            "characteristic",
            "turbine_characteristic_100.png",
            "特性图",
        ),
    ],
)
def test_simulation_run_projection_exposes_static_result_image(
    tmp_path,
    kind,
    analysis_type,
    image_name,
    expected_label,
):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = f"turbine-{analysis_type}-result-view"
    turn_id = f"turn-turbine-{analysis_type}-result-view"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id=f"exec-turbine-{analysis_type}-result-view",
        design_task_id=f"task_20260902_120000_{analysis_type}_result_view",
        scheme_index=1,
        design_version=1,
        kind=kind,
        metadata={
            "component_id": "turbine",
            "analysis_type": analysis_type,
        },
    )
    image = run.result_path(container.runtime_paths, image_name)
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(b"png")
    artifact = container.run_manager.register_existing(
        image,
        session_id=session_id,
        turn_id=turn_id,
        execution_id=f"exec-turbine-{analysis_type}-result-view",
        run_context=run,
        role="result",
        kind=f"{kind}_file",
        retention="successful_result",
        status="ready",
    )
    container.run_manager.transition(run.run_id, "succeeded", stage="terminal")

    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()
    payload = client.get(f"/api/sessions/{session_id}/simulation-runs").get_json()
    projected = next(item for item in payload["simulation_runs"] if item["run_id"] == run.run_id)

    assert projected["result_view"] == {
        "artifact_id": artifact.artifact_id,
        "url": f"/api/artifacts/{artifact.artifact_id}",
        "label": expected_label,
    }


def test_simulation_run_projection_recovers_component_structural_result_directory(
    tmp_path,
):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "turbine-structural-projection"
    turn_id = "turn-turbine-structural"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-turbine-structural",
        design_task_id="task_20260831_230000_turbine_structural",
        scheme_index=1,
        design_version=1,
        kind="turbine_structural",
        metadata={"component_id": "turbine"},
    )
    result_dir = run.result_path(container.runtime_paths, "structural-results")
    result_dir.mkdir(parents=True)
    (result_dir / "tecplot.plt").write_bytes(b"plot")
    artifact = container.run_manager.register_existing(
        result_dir,
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-turbine-structural",
        run_context=run,
        role="result",
        kind="turbine_structural_results",
        retention="successful_result",
        status="ready",
    )
    container.run_manager.transition(run.run_id, "succeeded", stage="terminal")

    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()
    payload = client.get(f"/api/sessions/{session_id}/simulation-runs").get_json()
    projected = next(item for item in payload["simulation_runs"] if item["run_id"] == run.run_id)

    assert projected["component_id"] == "turbine"
    assert projected["analysis_type"] == "structural"
    assert projected["presentation"]["status"] == "ready"
    assert projected["presentation"]["artifact_id"] == artifact.artifact_id


def test_simulation_run_projection_keeps_cfd_monitor_and_structural_viewer_independent(
    tmp_path,
):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "parallel-simulation-runs"
    turn_id = "turn-parallel-simulation"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    common = {
        "session_id": session_id,
        "turn_id": turn_id,
        "execution_id": "exec-parallel",
        "design_task_id": "task_20260723_150835",
        "scheme_index": 4,
        "design_version": 2,
    }
    cfd = container.run_manager.start(kind="cfd", **common)
    structural = container.run_manager.start(kind="structural", **common)
    container.session_repository.add_run_event(
        cfd.run_id,
        "monitor_started",
        session_id=session_id,
        stage="monitor",
        status="running",
        detail={
            "run_id": cfd.run_id,
            "analysis_type": "cfd",
            "scheme_index": 4,
            "version": 2,
            "web_monitor_port": 5103,
            "web_monitor_url": "http://127.0.0.1:5103",
        },
    )
    structural_dir = structural.result_path(
        container.runtime_paths,
        "presentation",
    )
    structural_dir.mkdir(parents=True)
    (structural_dir / "tecplot.plt").write_bytes(b"plot")
    artifact = container.run_manager.register_existing(
        structural_dir,
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-parallel",
        run_context=structural,
        role="result",
        kind="structural",
        retention="successful_result",
        status="ready",
    )
    container.run_manager.transition(structural.run_id, "succeeded", stage="terminal")
    container.session_repository.add_run_event(
        structural.run_id,
        "presentation_ready",
        session_id=session_id,
        stage="presentation",
        status="ready",
        detail={
            "run_id": structural.run_id,
            "analysis_type": "structural",
            "artifact_id": artifact.artifact_id,
            "viewer_status": "ready",
            "retryable": False,
        },
    )

    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()
    memory_before_projection = container.session_registry.get(session_id).snapshot()
    checkpoint_before_projection = container.session_repository.get_checkpoint(session_id)
    payload = client.get(f"/api/sessions/{session_id}/simulation-runs").get_json()
    runs = {item["run_id"]: item for item in payload["simulation_runs"]}
    assert container.session_registry.get(session_id).snapshot() == memory_before_projection
    assert container.session_repository.get_checkpoint(session_id) == checkpoint_before_projection

    assert runs[cfd.run_id]["monitor"] == {
        "activate_url": "",
        "port": None,
        "replay_available": False,
        "solve_status": None,
        "status": "stopped",
        "url": "",
    }
    assert runs[cfd.run_id]["performance"] == {}
    assert runs[cfd.run_id]["presentation"]["status"] == "pending"
    assert runs[structural.run_id]["computation"]["status"] == "completed"
    assert runs[structural.run_id]["performance"] == {}
    assert runs[structural.run_id]["presentation"]["status"] == "ready"
    assert runs[structural.run_id]["presentation"]["artifact_id"] == artifact.artifact_id

    cfd_dir = cfd.result_path(container.runtime_paths, "presentation")
    cfd_dir.mkdir(parents=True)
    performance_file = cfd_dir / "performance.txt"
    performance_file.write_text(
        "IsEff2\tMassOut\tPressRatio\n" "0.7608 [-]\t0.856 [kg/s]\t4.675 [-]\n",
        encoding="utf-8",
    )
    cfd_artifact = container.run_manager.register_existing(
        cfd_dir,
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-parallel",
        run_context=cfd,
        role="result",
        kind="cfd",
        retention="successful_result",
        status="ready",
    )
    container.run_manager.register_existing(
        performance_file,
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-parallel",
        run_context=cfd,
        role="result",
        kind="cfd_file",
        retention="successful_result",
        status="ready",
    )
    container.run_manager.transition(cfd.run_id, "succeeded", stage="terminal")
    container.session_repository.add_run_event(
        cfd.run_id,
        "monitor_stopped",
        session_id=session_id,
        stage="monitor",
        status="success",
        detail={"run_id": cfd.run_id, "solve_status": "success"},
    )
    container.session_repository.add_run_event(
        cfd.run_id,
        "presentation_ready",
        session_id=session_id,
        stage="presentation",
        status="ready",
        detail={
            "run_id": cfd.run_id,
            "analysis_type": "cfd",
            "artifact_id": cfd_artifact.artifact_id,
            "viewer_status": "ready",
            "retryable": False,
        },
    )
    replayed = {
        item["run_id"]: item
        for item in client.get(f"/api/sessions/{session_id}/simulation-runs").get_json()[
            "simulation_runs"
        ]
    }
    assert replayed[cfd.run_id]["monitor"]["status"] == "stopped"
    assert replayed[cfd.run_id]["performance"] == {
        "IsEff2": 0.7608,
        "MassOut": 0.856,
        "PressRatio": 4.675,
    }
    assert replayed[cfd.run_id]["presentation"]["artifact_id"] == cfd_artifact.artifact_id
    assert replayed[structural.run_id]["performance"] == {}
    assert replayed[structural.run_id]["presentation"]["artifact_id"] == artifact.artifact_id
    assert {
        replayed[cfd.run_id]["presentation"]["status"],
        replayed[structural.run_id]["presentation"]["status"],
    } == {"ready"}

    for run_id, analysis_type, artifact_id in (
        (cfd.run_id, "cfd", cfd_artifact.artifact_id),
        (structural.run_id, "structural", artifact.artifact_id),
    ):
        container.session_repository.add_run_event(
            run_id,
            "presentation_unavailable",
            session_id=session_id,
            stage="presentation",
            status="unavailable",
            detail={
                "run_id": run_id,
                "analysis_type": analysis_type,
                "artifact_id": artifact_id,
                "viewer_status": "unavailable",
                "retryable": True,
            },
        )
    unavailable = {
        item["run_id"]: item
        for item in client.get(f"/api/sessions/{session_id}/simulation-runs").get_json()[
            "simulation_runs"
        ]
    }
    assert all(
        unavailable[run_id]["presentation"]["status"] == "unavailable"
        and unavailable[run_id]["presentation"]["retryable"] is True
        for run_id in (cfd.run_id, structural.run_id)
    )


def test_simulation_run_projection_restores_partial_and_independent_stop_state(
    tmp_path,
):
    container = _container(tmp_path)
    services = WebServices.from_container(container)
    session_id = "partial-stop-projection"
    turn_id = "turn-partial-stop"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    run = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-partial-stop",
        design_task_id="task_20260727_120000",
        scheme_index=2,
        design_version=1,
        kind="cfd",
    )
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    def projected_run():
        payload = client.get(f"/api/sessions/{session_id}/simulation-runs").get_json()
        return next(item for item in payload["simulation_runs"] if item["run_id"] == run.run_id)

    container.session_repository.add_run_event(
        run.run_id,
        "stop_requested",
        session_id=session_id,
        stage="stop",
        status="stop_requested",
        detail={
            "stop_state": "stop_requested",
        },
    )
    requested = projected_run()["stop"]
    assert {key: value for key, value in requested.items() if key != "updated_at"} == {
        "status": "stopping",
        "state": "stop_requested",
        "event_type": "stop_requested",
        "mode": None,
        "usable": None,
        "result_file_valid": None,
        "stop_confirm_timeout_seconds": 60.0,
        "message": "",
    }
    assert requested["updated_at"]

    container.session_repository.add_run_event(
        run.run_id,
        "stop_signal_sent",
        session_id=session_id,
        stage="stop",
        status="graceful_stopping",
        detail={
            "stop_state": "graceful_stopping",
        },
    )
    stopping = projected_run()["stop"]
    assert stopping["status"] == "stopping"
    assert stopping["state"] == "graceful_stopping"

    container.session_repository.add_run_event(
        run.run_id,
        "stop_failed",
        session_id=session_id,
        stage="stop",
        status="graceful_stopping",
        detail={
            "stop_state": "graceful_stopping",
            "error": "cfx5stop 返回非零状态 2",
        },
    )
    assert projected_run()["stop"]["status"] == "stopping"
    assert projected_run()["stop"]["message"] == "cfx5stop 返回非零状态 2"

    container.run_manager.transition(run.run_id, "succeeded", stage="terminal")
    persisted = container.session_repository.get_run(run.run_id)
    container.session_repository.update_run(
        run.run_id,
        metadata={**(persisted["metadata"] or {}), "domain_status": "partial"},
    )
    container.session_repository.add_run_event(
        run.run_id,
        "stop_confirmed",
        session_id=session_id,
        stage="stop",
        status="partial_usable",
        detail={
            "stop_state": "partial_usable",
            "stop_mode": "graceful",
            "usable": True,
            "result_file_valid": True,
            "stop_confirm_timeout_seconds": 75.0,
            "message": "CFX 已安全停止，结果有效",
        },
    )

    restored = projected_run()
    assert restored["computation"]["status"] == "partial"
    assert restored["stop"]["status"] == "confirmed"
    assert restored["stop"]["state"] == "partial_usable"
    assert restored["stop"]["mode"] == "graceful"
    assert restored["stop"]["usable"] is True
    assert restored["stop"]["result_file_valid"] is True
    assert restored["stop"]["stop_confirm_timeout_seconds"] == 75.0


def test_progress_broker_preserves_backlog_broadcast_and_subscription_bound(tmp_path):
    broker = ProgressBroker(
        max_events=3,
        max_subscribers=2,
        validate_session=validate_session_id,
    )
    for index in range(5):
        broker.publish("session-one", {"type": "progress", "index": index})
    first = broker.subscribe("session-one")
    second = broker.subscribe("session-one")
    assert [first.get_nowait() for _ in range(3)] == [second.get_nowait() for _ in range(3)]
    with pytest.raises(RuntimeError, match="订阅数"):
        broker.subscribe("session-one")

    broker.publish("session-one", {"type": "complete", "message": "done"})
    assert first.get_nowait() == second.get_nowait()
    broker.remove("session-one", first)
    assert len(broker.queues["session-one"]) == 1
    broker.remove("session-one")
    assert "session-one" not in broker.queues
    assert "session-one" not in broker.backlogs


def test_progress_broker_isolates_chat_turn_backlogs():
    broker = ProgressBroker(validate_session=validate_session_id)
    session_id = "session-turns"
    old_turn = "turn-old"
    new_turn = "turn-new"

    broker.publish(
        session_id,
        {"type": "complete", "stage": "all_complete", "message": "old"},
        turn_id=old_turn,
    )
    new_subscriber = broker.subscribe(session_id, turn_id=new_turn)
    with pytest.raises(queue.Empty):
        new_subscriber.get_nowait()

    broker.publish(
        session_id,
        {"type": "progress", "stage": "simulation_solve_start"},
        turn_id=new_turn,
    )
    assert "simulation_solve_start" in new_subscriber.get_nowait()

    old_reconnect = broker.subscribe(session_id, turn_id=old_turn)
    assert '"message": "old"' in old_reconnect.get_nowait()
    broker.remove(session_id, old_reconnect, turn_id=old_turn)
    broker.discard_inactive_turns(session_id, keep_turn_id=new_turn)
    assert (session_id, old_turn) not in broker.backlogs
    broker.remove(session_id)
    assert not broker.queues
    assert not broker.backlogs


def test_request_callback_bindings_do_not_cross_concurrent_sessions(tmp_path):
    services = WebServices.from_container(_container(tmp_path))
    barrier = threading.Barrier(2)

    def emit(session_id: str, label: str) -> None:
        with services.callbacks.bind(session_id, f"turn-{label}"):
            callback = get_task_result_callback()
            assert callback is not None
            barrier.wait(timeout=5)
            callback({"stage": "thinking", "message": label})
        assert get_task_result_callback() is None

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(emit, "session-first", "first"),
            executor.submit(emit, "session-second", "second"),
        ]
        for future in futures:
            future.result(timeout=10)

    first_events = services.progress.backlogs[("session-first", "turn-first")]
    second_events = services.progress.backlogs[("session-second", "turn-second")]
    assert any('"message": "first"' in event for event in first_events)
    assert all('"message": "second"' not in event for event in first_events)
    assert any('"message": "second"' in event for event in second_events)
    assert all('"message": "first"' not in event for event in second_events)


def test_empty_trash_api_requires_token_and_purges_only_trashed_sessions(tmp_path):
    services = WebServices.from_container(_container(tmp_path))
    registry = services.container.session_registry
    for sid in ("trash-first", "trash-second", "keep-active"):
        registry.save(sid)
    manager = SessionTrashManager(
        services.container.runtime_paths,
        services.container.session_repository,
    )
    manager.trash("trash-first")
    manager.trash("trash-second")
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    rejected = client.delete(
        "/api/sessions/trashed",
        json={"confirm": "wrong"},
    )
    assert rejected.status_code == 400
    assert rejected.get_json()["status"] == "confirmation_required"

    response = client.delete(
        "/api/sessions/trashed",
        json={"confirm": "purge_all_trashed_sessions"},
    )
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["status"] == "success"
    assert payload["purged_count"] == 2
    assert set(payload["purged_session_ids"]) == {"trash-first", "trash-second"}
    assert payload["failures"] == []
    remaining = services.container.session_repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    )
    assert [item["session_id"] for item in remaining] == ["keep-active"]

    empty = client.delete(
        "/api/sessions/trashed",
        json={"confirm": "purge_all_trashed_sessions"},
    )
    assert empty.status_code == 200
    assert empty.get_json()["purged_count"] == 0


def test_empty_trash_api_reports_partial_failure_and_keeps_failed_item(
    tmp_path,
    monkeypatch,
):
    services = WebServices.from_container(_container(tmp_path))
    registry = services.container.session_registry
    for sid in ("trash-ok", "trash-fail"):
        registry.save(sid)
    manager = SessionTrashManager(
        services.container.runtime_paths,
        services.container.session_repository,
    )
    manager.trash("trash-ok")
    manager.trash("trash-fail")
    original_purge = SessionTrashManager.purge

    def selective_purge(self, session_id):
        if session_id == "trash-fail":
            raise SessionTrashError("synthetic purge failure")
        return original_purge(self, session_id)

    monkeypatch.setattr(SessionTrashManager, "purge", selective_purge)
    client = create_app(
        {"TESTING": True},
        services=services,
        initialize=False,
    ).test_client()

    response = client.delete(
        "/api/sessions/trashed",
        json={"confirm": "purge_all_trashed_sessions"},
    )
    payload = response.get_json()

    assert response.status_code == 207
    assert payload["status"] == "partial"
    assert payload["purged_session_ids"] == ["trash-ok"]
    assert payload["failures"][0]["session_id"] == "trash-fail"
    remaining = services.container.session_repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    )
    assert [(item["session_id"], item["status"]) for item in remaining] == [
        ("trash-fail", "trashed")
    ]


def test_runtime_configuration_is_injectable_and_transactional(monkeypatch, tmp_path):
    services = WebServices.from_container(_container(tmp_path))
    tested = []
    workflow = object()
    services.runtime_config.connection_tester = lambda api_key, base_url, model_name: tested.append(
        (api_key, base_url, model_name)
    )
    services.runtime_config.workflow_factory = lambda: workflow
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_MODEL_NAME", raising=False)

    model = services.runtime_config.configure(
        {
            "api_key": "secret",
            "base_url": "https://api.example.test/v1/",
            "model_name": "model-1",
        }
    )

    assert model == "model-1"
    assert tested == [("secret", "https://api.example.test/v1", "model-1")]
    assert services.runtime_config.workflow is workflow
    assert services.runtime_config.initialized is True


def test_chat_route_uses_injected_workflow_registry_and_progress(tmp_path):
    services = WebServices.from_container(_container(tmp_path))

    class Workflow:
        def run_turn(self, state, **kwargs):
            return {
                **state,
                "messages": [*state.get("messages", []), AIMessage(content="finished")],
                "final_result": "finished",
                "waiting_for_user": False,
                "error_message": None,
            }

    class Callbacks:
        @contextmanager
        def bind(self, _session_id, _turn_id=None):
            yield

    services.runtime_config.workflow = Workflow()
    services.callbacks = Callbacks()
    application = create_app({"TESTING": True}, services=services, initialize=False)

    response = application.test_client().post(
        "/api/chat",
        json={"session_id": "injected-chat", "message": "hello", "language": "en"},
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["message"] == "finished"
    assert payload["workflow_status"] == "completed"
    assert payload["requires_user_input"] is False
    assert services.state.sessions["injected-chat"]["state"]["final_result"] == "finished"
    persisted = services.container.session_repository.load("injected-chat")
    assert persisted is not None
    assert [item["content"] for item in persisted["conversation_history"]] == [
        "hello",
        "finished",
    ]
    turn_id = payload["turn_id"]
    assert any(
        '"stage": "all_complete"' in event
        for event in services.progress.backlogs[("injected-chat", turn_id)]
    )


def test_chat_planning_mode_is_validated_persisted_and_restored(tmp_path):
    services = WebServices.from_container(_container(tmp_path))
    observed_modes: list[str] = []

    class Workflow:
        def run_turn(self, state, **kwargs):
            observed_modes.append(state["planning_mode"])
            return {
                **state,
                "messages": [*state.get("messages", []), AIMessage(content="finished")],
                "final_result": "finished",
                "waiting_for_user": False,
                "error_message": None,
            }

    class Callbacks:
        @contextmanager
        def bind(self, _session_id, _turn_id=None):
            yield

    services.runtime_config.workflow = Workflow()
    services.callbacks = Callbacks()
    application = create_app({"TESTING": True}, services=services, initialize=False)
    client = application.test_client()

    invalid = client.post(
        "/api/chat",
        json={
            "session_id": "planning-mode-session",
            "message": "hello",
            "planning_mode": "unknown",
        },
    )
    assert invalid.status_code == 400

    deep = client.post(
        "/api/chat",
        json={
            "session_id": "planning-mode-session",
            "turn_id": "planning-mode-turn-1",
            "message": "设计总体方案",
            "component_id": "performance",
            "planning_mode": "deep",
        },
    )
    assert deep.status_code == 200
    assert deep.get_json()["planning_mode"] == "deep"

    fast = client.post(
        "/api/chat",
        json={
            "session_id": "planning-mode-session",
            "turn_id": "planning-mode-turn-2",
            "message": "设计涡轮方案",
            "component_id": "turbine",
            "planning_mode": "fast",
        },
    )
    assert fast.status_code == 200
    assert fast.get_json()["planning_mode"] == "fast"
    assert observed_modes == ["deep", "fast"]

    restored = client.post("/api/sessions/planning-mode-session/restore")
    assert restored.status_code == 200
    assert restored.get_json()["planning_mode"] == "fast"
    persisted = services.container.session_repository.load("planning-mode-session")
    assert persisted["current_state"]["planning_mode"] == "fast"


def test_full_access_mode_is_validated_persisted_and_restored(tmp_path, monkeypatch):
    services = WebServices.from_container(_container(tmp_path))
    observed_modes: list[bool] = []

    class Workflow:
        def run_turn(self, state, **kwargs):
            observed_modes.append(state["full_access_mode"])
            return {
                **state,
                "full_access_mode": not state["full_access_mode"],
                "messages": [*state.get("messages", []), AIMessage(content="finished")],
                "final_result": "finished",
                "waiting_for_user": False,
                "error_message": None,
            }

        def converse(self, state, **kwargs):
            from engine_agent.orchestration.adapters.langgraph.native_graph import TurnResult

            observed_modes.append(state["full_access_mode"])
            return TurnResult(status="completed", summary="finished")

    class Callbacks:
        @contextmanager
        def bind(self, _session_id, _turn_id=None):
            yield

    services.runtime_config.workflow = Workflow()
    services.callbacks = Callbacks()
    application = create_app({"TESTING": True}, services=services, initialize=False)
    client = application.test_client()

    invalid_chat = client.post(
        "/api/chat",
        json={
            "session_id": "full-access-session",
            "message": "hello",
            "full_access_mode": "true",
        },
    )
    assert invalid_chat.status_code == 400

    invalid_save = client.post(
        "/api/sessions/save",
        json={
            "session_id": "full-access-session",
            "full_access_mode": 1,
        },
    )
    assert invalid_save.status_code == 400

    enabled = client.post(
        "/api/sessions/save",
        json={
            "session_id": "full-access-session",
            "full_access_mode": True,
        },
    )
    assert enabled.status_code == 200
    assert enabled.get_json()["full_access_mode"] is True

    session_id = "full-access-session"
    registry = services.container.session_registry
    with monkeypatch.context() as patch:
        def fail_save(_session_id):
            raise RuntimeError("disk error")

        patch.setattr(registry, "save", fail_save)
        failed = client.post(
            "/api/sessions/save", json={"session_id": session_id, "full_access_mode": False}
        )
    assert failed.status_code == 500
    assert registry.get(session_id).current_state["full_access_mode"] is True
    assert services.container.session_repository.load(session_id)["current_state"]["full_access_mode"] is True

    inherited = client.post(
        "/api/chat",
        json={
            "session_id": "full-access-session",
            "turn_id": "full-access-turn-1",
            "message": "执行压气机设计点仿真",
            "component_id": "compressor",
            "full_access_mode": False,
        },
    )
    assert inherited.status_code == 200
    assert inherited.get_json()["full_access_mode"] is True

    disabled = client.post(
        "/api/sessions/save", json={"session_id": session_id, "full_access_mode": False}
    )
    assert disabled.status_code == 200

    disabled = client.post(
        "/api/chat",
        json={
            "session_id": "full-access-session",
            "turn_id": "full-access-turn-2",
            "message": "执行涡轮设计点仿真",
            "component_id": "turbine",
            "full_access_mode": True,
        },
    )
    assert disabled.status_code == 200
    assert disabled.get_json()["full_access_mode"] is False
    interactive = client.post(
        "/api/conversation", json={"session_id": session_id, "message": "说明", "full_access_mode": True}
    )
    assert interactive.status_code == 200
    assert interactive.get_json()["full_access_mode"] is False
    assert observed_modes == [True, False, False]

    restored = client.post("/api/sessions/full-access-session/restore")
    assert restored.status_code == 200
    assert restored.get_json()["full_access_mode"] is False
    persisted = services.container.session_repository.load("full-access-session")
    assert persisted["current_state"]["full_access_mode"] is False


def test_chat_route_does_not_duplicate_messages_recorded_by_workflow(tmp_path):
    services = WebServices.from_container(_container(tmp_path))

    class Workflow:
        def run_turn(self, state, **kwargs):
            memory = get_memory()
            memory.add_user_message(state["user_input"])
            memory.add_assistant_message("finished")
            return {
                **state,
                "messages": [*state.get("messages", []), AIMessage(content="finished")],
                "final_result": "finished",
                "waiting_for_user": False,
                "error_message": None,
            }

    class Callbacks:
        @contextmanager
        def bind(self, _session_id, _turn_id=None):
            yield

    services.runtime_config.workflow = Workflow()
    services.callbacks = Callbacks()
    application = create_app({"TESTING": True}, services=services, initialize=False)

    response = application.test_client().post(
        "/api/chat",
        json={"session_id": "deduplicated-chat", "message": "hello", "language": "en"},
    )

    assert response.status_code == 200
    history = services.container.session_registry.get("deduplicated-chat").conversation_history
    assert [(message["role"], message["content"]) for message in history] == [
        ("user", "hello"),
        ("assistant", "finished"),
    ]


def test_chat_persists_repeated_agent_updates_for_restore_without_deduplication(tmp_path):
    services = WebServices.from_container(_container(tmp_path))

    class Workflow:
        def run_turn(self, state, **kwargs):
            callback = get_task_result_callback()
            assert callback is not None
            callback(
                {
                    "stage": "thinking",
                    "message": "检查执行计划",
                    "thinking_type": "plan",
                }
            )
            callback(
                {
                    "stage": "thinking",
                    "message": "检查执行计划",
                    "thinking_type": "success",
                }
            )
            return {
                **state,
                "messages": [*state.get("messages", []), AIMessage(content="finished")],
                "final_result": "finished",
                "waiting_for_user": False,
                "error_message": None,
            }

    services.runtime_config.workflow = Workflow()
    application = create_app({"TESTING": True}, services=services, initialize=False)
    client = application.test_client()
    response = client.post(
        "/api/chat",
        json={"session_id": "agent-updates", "message": "hello", "language": "en"},
    )

    assert response.status_code == 200
    turn_id = response.get_json()["turn_id"]
    persisted = services.container.session_repository.load("agent-updates")
    updates = [
        item
        for item in persisted["conversation_history"]
        if item.get("event_type") == "agent_update"
    ]
    assert [(item["content"], item["presentation_type"]) for item in updates] == [
        ("检查执行计划", "plan"),
        ("检查执行计划", "success"),
    ]
    assert {item["turn_id"] for item in updates} == {turn_id}

    restored = client.post("/api/sessions/agent-updates/restore")
    restored_updates = [
        item
        for item in restored.get_json()["conversation_history"]
        if item.get("event_type") == "agent_update"
    ]
    assert restored_updates == updates


def test_chat_rejects_duplicate_turn_id_without_mutating_memory(tmp_path):
    services = WebServices.from_container(_container(tmp_path))

    class Workflow:
        def run_turn(self, state, **kwargs):
            return {
                **state,
                "final_result": "finished",
                "waiting_for_user": False,
                "error_message": None,
            }

    services.runtime_config.workflow = Workflow()
    application = create_app({"TESTING": True}, services=services, initialize=False)
    client = application.test_client()
    request_body = {
        "session_id": "duplicate-turn",
        "turn_id": "turn_duplicate_1",
        "message": "hello",
        "language": "en",
    }

    first = client.post("/api/chat", json=request_body)
    before = services.container.session_registry.get("duplicate-turn").snapshot()
    second = client.post("/api/chat", json={**request_body, "message": "different"})

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.get_json()["turn_id"] == "turn_duplicate_1"
    assert services.container.session_registry.get("duplicate-turn").snapshot() == before
    assert services.container.session_repository.get_turn("turn_duplicate_1")["status"] == (
        "succeeded"
    )


def test_chat_persists_user_and_accepted_checkpoint_before_workflow_failure(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    services = WebServices.from_container(container)
    observed = {}

    class Workflow:
        def run_turn(self, state, **kwargs):
            persisted = container.session_repository.load(state["session_id"])
            observed["history"] = persisted["conversation_history"]
            observed["turn"] = container.session_repository.get_turn(state["turn_id"])
            observed["checkpoint"] = container.session_repository.get_checkpoint(
                state["session_id"]
            )
            raise RuntimeError("failure after durable acceptance")

    services.runtime_config.workflow = Workflow()
    response = (
        create_app({"TESTING": True}, services=services, initialize=False)
        .test_client()
        .post(
            "/api/chat",
            json={
                "session_id": "durable-failure",
                "message": "persist before the LLM",
                "language": "en",
            },
        )
    )

    assert response.status_code == 500
    turn_id = response.get_json()["turn_id"]
    assert [(item["role"], item["content"]) for item in observed["history"]] == [
        ("user", "persist before the LLM")
    ]
    assert observed["turn"]["status"] == "running"
    assert observed["checkpoint"]["stage"] == "accepted"
    assert observed["checkpoint"]["state"]["turn_id"] == turn_id

    terminal_turn = container.session_repository.get_turn(turn_id)
    terminal_checkpoint = container.session_repository.get_checkpoint("durable-failure")
    assert terminal_turn["status"] == "failed"
    assert terminal_checkpoint["stage"] == "terminal"
    assert terminal_checkpoint["state"]["user_input"] == "persist before the LLM"

    restarted = create_application_container(settings)
    restored_app = create_app({"TESTING": True}, container=restarted, initialize=False)
    restored_memory = restarted.session_registry.get("durable-failure")
    before_restore = restored_memory.snapshot()
    restored = restored_app.test_client().post("/api/sessions/durable-failure/restore")
    assert restored.status_code == 200
    assert restored.get_json()["conversation_history"][0]["content"] == ("persist before the LLM")
    # 冷启动从持久 checkpoint 恢复；只读接口不得改写它或会话内容。
    restored_checkpoint = restarted.session_repository.get_checkpoint("durable-failure")
    assert restored_checkpoint == terminal_checkpoint
    assert restored_memory.snapshot() == before_restore
    assert restarted.session_repository.get_turn(turn_id) == terminal_turn
    restored_state = restored_checkpoint["state"]
    assert restored_state["turn_id"] == turn_id
    assert restored_state["user_input"] == "persist before the LLM"


def test_waiting_checkpoint_survives_application_restart(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    services = WebServices.from_container(container)

    class WaitingWorkflow:
        def run_turn(self, state, **kwargs):
            return {
                **state,
                "intent": "design",
                "pending_agent": "design_expert",
                "user_question": "Which pressure ratio?",
                "waiting_for_user": True,
            }

    services.runtime_config.workflow = WaitingWorkflow()
    response = (
        create_app({"TESTING": True}, services=services, initialize=False)
        .test_client()
        .post(
            "/api/chat",
            json={
                "session_id": "durable-waiting",
                "message": "design a compressor",
                "language": "en",
            },
        )
    )

    assert response.status_code == 200
    turn_id = response.get_json()["turn_id"]
    assert container.session_repository.get_turn(turn_id)["status"] == "waiting"
    checkpoint = container.session_repository.get_checkpoint("durable-waiting")
    assert checkpoint["stage"] == "waiting"
    assert checkpoint["state"]["waiting_for_user"] is True
    assert checkpoint["state"]["user_question"] == "Which pressure ratio?"

    restarted = create_application_container(settings)
    restored_app = create_app({"TESTING": True}, container=restarted, initialize=False)
    restored_memory = restarted.session_registry.get("durable-waiting")
    before_restore = restored_memory.snapshot()
    restored = restored_app.test_client().post("/api/sessions/durable-waiting/restore")
    assert restored.status_code == 200
    continuation = restored.get_json()["continuation"]
    assert continuation["stage"] == "waiting"
    assert continuation["resumable"] is True
    assert continuation["pending_agent"] == "design_expert"
    assert continuation["user_question"] == "Which pressure ratio?"
    restored_checkpoint = restarted.session_repository.get_checkpoint("durable-waiting")
    assert restored_checkpoint == checkpoint
    assert restored_memory.snapshot() == before_restore
    assert restarted.session_repository.get_turn(turn_id)["status"] == "waiting"
    restored_state = restored_checkpoint["state"]
    assert restored_state["waiting_for_user"] is True
    assert restored_state["pending_agent"] == "design_expert"


def test_web_package_has_no_legacy_node_dependency():
    web_root = Path(__file__).resolve().parents[2] / "src" / "engine_agent" / "web"
    offenders = [
        path
        for path in web_root.rglob("*.py")
        if "agents.legacy_nodes" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
