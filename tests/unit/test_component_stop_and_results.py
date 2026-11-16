"""跨部件停止与燃烧室性能有效性通过正式工具和 Web 入口保持一致。"""

import json
from types import SimpleNamespace

import pytest

from engine_agent.tooling.contracts import TaskResult, TaskStatus
from engine_agent.web.factory import create_app
from engine_agent.web.services import WebServices
from engine_agent.web.services.simulation_runs import _stop_projection


def _run(container, kind, session_id="stop-owner"):
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, "turn-stop", status="running")
    return container.run_manager.start(
        session_id=session_id,
        turn_id="turn-stop",
        execution_id="exec-stop",
        design_task_id="design-stop",
        scheme_index=2,
        design_version=1,
        kind=kind,
    )


@pytest.mark.parametrize(
    "kind,component,tool",
    [
        ("cfd", "compressor", "cfd_solve_stop_tool"),
        ("characteristic", "compressor", "cfd_solve_stop_tool"),
        ("turbine_simulation", "turbine", "turbine_solve_stop_tool"),
        ("turbine_characteristic", "turbine", "turbine_solve_stop_tool"),
        ("combustion_simulation", "combustion", "combustion_solve_stop_tool"),
    ],
)
def test_stop_api_dispatches_exact_component_tool(
    isolated_container, monkeypatch, request, kind, component, tool
):
    container = isolated_container
    run = _run(container, kind)
    services = WebServices.from_container(container)
    services.state.active_job_session_id = "stop-owner"
    def finish_mock_job():
        services.state.active_job_session_id = None
        services.close()
    request.addfinalizer(finish_mock_job)
    calls = []

    def invoke(actual_component, actual_tool, payload, context):
        calls.append((actual_component, actual_tool, payload, context.session_id))
        return TaskResult(
            TaskStatus.RUNNING,
            message="部件停止请求已接受。",
            data={
                "matched_stop_handles": 1,
                "matched_run_ids": [run.run_id],
                "stop_state": "graceful_stopping",
                "stop_confirm_timeout_seconds": 75 if component == "compressor" else None,
            },
        )

    monkeypatch.setattr(container.tool_registry, "invoke", invoke)
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
    response = client.post(
        "/api/simulation/stop",
        json={
            "session_id": "stop-owner",
            "run_id": run.run_id,
            "scheme_index": 2,
        },
    )
    assert response.status_code == 202
    expected = {"run_id": run.run_id}
    if component == "compressor":
        expected["scheme_index"] = 2
    assert calls == [(component, tool, expected, "stop-owner")]
    if component != "compressor":
        assert response.json["stop_confirm_timeout_seconds"] is None
        assert response.json["message"] == "部件停止请求已接受。"
        assert "强制" not in response.json["message"]


@pytest.mark.parametrize("case", ["foreign", "wrong_kind", "missing", "owned"])
def test_combustion_stop_checks_owner_before_touching_runtime(isolated_container, case):
    from engine_agent.engineering.combustion.adapters.outbound.process import FluentProcessScope

    container = isolated_container
    run = _run(container, "cfd" if case == "wrong_kind" else "combustion_simulation")
    run_id = "r_0000000000000000" if case == "missing" else run.run_id
    scope = FluentProcessScope(container.component_runtime("combustion"), run_id, lambda: None)
    try:
        result = container.invoke_registered_tool(
            "combustion",
            "combustion_solve_stop_tool",
            {"run_id": run_id},
            context=container.execution_context(
                session_id="other-session" if case == "foreign" else "stop-owner",
                execution_id="stop-request",
            ),
        )
        assert scope._stopped.is_set() is (case == "owned")
        assert result.status is (TaskStatus.STOPPED if case == "owned" else TaskStatus.ERROR)
        if case == "owned":
            assert result.data["matched_stop_handles"] == 1
            event = container.session_repository.list_run_events(run_id)[-1]
            projection = _stop_projection(event)
            assert projection["status"] == "confirmed"
            assert projection["stop_confirm_timeout_seconds"] is None
    finally:
        scope.close()


@pytest.mark.parametrize("returncode", [0, 1])
def test_turbine_stop_reports_command_acceptance_not_process_exit(
    isolated_container, monkeypatch, tmp_path, returncode
):
    from engine_agent.engineering.turbine import run_control

    container = isolated_container
    run = _run(container, "turbine_simulation")
    (tmp_path / "cfd/solve/design/solver.dir").mkdir(parents=True)
    control = run_control.TurbineRunControl("test-stop", 2)
    control.activate("design", tmp_path / "cfd/solve/design/solver.dir")
    container.component_runtime("turbine").run_controls[run.run_id] = control
    monkeypatch.setattr(
        run_control.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=returncode)
    )
    result = container.invoke_registered_tool(
        "turbine",
        "turbine_solve_stop_tool",
        {"run_id": run.run_id},
        context=container.execution_context(session_id="stop-owner", execution_id="stop-request"),
    )
    assert result.status is (TaskStatus.RUNNING if returncode == 0 else TaskStatus.ERROR)
    assert result.data["stop_confirm_timeout_seconds"] is None
    event = container.session_repository.list_run_events(run.run_id)[-1]
    assert _stop_projection(event)["status"] == ("stopping" if returncode == 0 else "failed")
    if returncode == 0:
        for status in ("succeeded", "failed", "cancelled"):
            assert (
                _stop_projection(event, run={"kind": "turbine_simulation", "status": status})[
                    "status"
                ]
                == "confirmed"
            )
        assert (
            _stop_projection(event, run={"kind": "turbine_simulation", "status": "interrupted"})[
                "status"
            ]
            == "stopping"
        )


@pytest.mark.parametrize("performance_status", ["valid", "invalid", "partial", "not_reported"])
def test_combustion_handler_does_not_promote_invalid_core_files_to_usable(
    isolated_container, monkeypatch, performance_status
):
    from engine_agent.engineering.combustion.application import simulate
    from engine_agent.engineering.combustion.common import PreparedCase

    container = isolated_container
    reasons = [] if performance_status == "valid" else ["mass_imbalance_exceeds_1pct"]

    def prepare(cases, *, paths, **kwargs):
        case = cases[0]
        output = paths.simulation_outputs / case.out
        return [PreparedCase(case, "journal", output, output / "run.jou", ["unused"])]

    def run_case(prepared, **kwargs):
        output = prepared.output_dir
        (output / "postprocess").mkdir(parents=True)
        for name in ("result.cas.h5", "result.dat.h5", "result.plt"):
            (output / name).write_bytes(b"diagnostic")
        (output / "postprocess/mid_total_temperature.png").write_bytes(b"diagnostic-image")
        performance = {"performance_status": performance_status, "invalid_reasons": reasons}
        (output / "postprocess/performance.json").write_text(
            json.dumps(performance), encoding="utf-8"
        )
        return SimpleNamespace(
            succeeded=performance_status == "valid",
            status={
                "execution_status": "succeeded" if performance_status == "valid" else "failed",
                "performance_status": performance_status,
                "performance_invalid_reasons": reasons,
            },
        )

    monkeypatch.setattr(simulate, "prepare_cases", prepare)
    monkeypatch.setattr(simulate, "run_case", run_case)
    container.session_registry.save("combustion-validity")
    container.session_repository.begin_turn("combustion-validity", "simulate", status="running")
    result = container.invoke_registered_tool(
        "combustion",
        "combustion_simulation_tool",
        {"geometry_id": "scheme_01"},
        context=container.execution_context(
            session_id="combustion-validity", execution_id="simulate"
        ),
    )
    valid = performance_status == "valid"
    assert result.status is (TaskStatus.SUCCESS if valid else TaskStatus.PARTIAL)
    assert result.data["results_usable"] is valid
    assert result.data["performance_status"] == performance_status
    assert result.data["visualization_path"].startswith("/api/artifacts/")
    assert result.data["artifacts"]
    if not valid:
        assert "性能结果不可用" in result.message
        assert result.data["publish_partial"] is True
    run = container.session_repository.get_run(result.data["run_id"])
    assert run["metadata"]["domain_status"] == ("success" if valid else "partial")
