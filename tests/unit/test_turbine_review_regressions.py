"""涡轮结构来源、重算与当前工况停止的正式入口回归。"""

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from engine_agent.engineering.component_runtime import begin_component_run, publish_component_run
from engine_agent.engineering.turbine.run_control import TurbineRunControl
from engine_agent.tooling.contracts import CancellationToken, ExecutionCancelled, TaskStatus


def context(container, session="owner", execution="request"):
    container.session_registry.save(session)
    container.session_repository.begin_turn(session, execution, status="running")
    return container.execution_context(session_id=session, execution_id=execution)


def source_run(container, *, valid=True, published=True, point_status="success", rotation_speed=None):
    run = begin_component_run(context(container), component_id="turbine", kind="simulation")
    for name in (
        "geometry/blade.geomTurbo",
        "cfd/solve/design_point/design.res",
        "cfd/characteristic/cases/offdesign/other.res",
    ):
        path = run.bundle_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("source", encoding="utf-8")
    if published:
        publish_component_run(
            run,
            result_name="turbine_simulation",
            domain_status="stopped" if point_status == "stopped" else "success",
            include_all_files=True,
            result_metadata={
                "cfd_design_point": {
                    "condition": {"rotation_speed_rpm": rotation_speed},
                    "execution_status": point_status,
                    "performance": {
                        "massflow": 0.86,
                        "ExpRatio": 2.07,
                        "isEff": 0.87 if valid else 5,
                    },
                    "accepted": False,
                    "convergence": {"passed": False},
                    "target_assessment": {"passed": False},
                }
            },
        )
    return run


@pytest.mark.parametrize("case", ["foreign", "running", "invalid", "missing"])
def test_structural_rejects_source_before_allocation(isolated_container, monkeypatch, case):
    c = isolated_container
    run = source_run(c, valid=case != "invalid", published=case != "running")
    calls = []
    monkeypatch.setattr(
        c.component_runtime("turbine").engineering_io, "structural", lambda *a, **k: calls.append(a)
    )
    result = c.invoke_registered_tool(
        "turbine",
        "turbine_structural_simulation_tool",
        {"run_id": "r_0000000000000000" if case == "missing" else run.run_id},
        context=context(c, "foreign" if case == "foreign" else "owner", "structure"),
    )
    assert result.status is TaskStatus.ERROR
    assert not calls
    assert not c.session_repository.list_runs(kind="turbine_structural")


def test_structural_repeats_with_new_attempt_and_accepts_unconverged_valid_source(
    isolated_container, monkeypatch
):
    c = isolated_container
    source = source_run(c, point_status="stopped")
    adapter = c.component_runtime("turbine").engineering_io
    inputs = []
    fail = [False]

    def structural(root, bundle, rpm, **kwargs):
        inputs.append((adapter.resolve_cfd_result(root), rpm))
        if fail[0]:
            raise RuntimeError("injected structure failure")
        target = bundle / "structural/results/stress.txt"
        target.parent.mkdir(parents=True)
        target.write_text("stress", encoding="utf-8")
        return {"stress": {"maximum": 1}}

    monkeypatch.setattr(adapter, "structural", structural)
    results = []
    for index in range(4):
        fail[0] = index == 2
        results.append(
            c.invoke_registered_tool(
                "turbine",
                "turbine_structural_simulation_tool",
                {"run_id": source.run_id, "rotation_speed_rpm": 60000 + index},
                context=context(c, execution=f"structure-{index}"),
            )
        )
    assert [item.status for item in results] == [
        TaskStatus.SUCCESS,
        TaskStatus.SUCCESS,
        TaskStatus.ERROR,
        TaskStatus.SUCCESS,
    ], [item.message for item in results]
    records = [c.session_repository.get_run(item.data["run_id"]) for item in results]
    assert [item["attempt"] for item in records] == [1, 2, 3, 4]
    assert records[1]["parent_run_id"] == records[0]["run_id"]
    assert records[3]["parent_run_id"] == records[2]["run_id"]
    assert all(item["metadata"]["source_cfd_run_id"] == source.run_id for item in records)
    assert all("design_point" in str(item[0]) for item in inputs)
    assert results[0].data["source_convergence"]["passed"] is False
    assert c.session_repository.list_artifacts(run_id=records[0]["run_id"])


def test_native_structure_uses_design_point_and_rejects_only_characteristic(
    isolated_container, monkeypatch, tmp_path
):
    from engine_agent.engineering.turbine.adapters.outbound import engineering_io

    adapter = isolated_container.component_runtime("turbine").engineering_io
    for name in (
        "geometry/blade.geomTurbo",
        "cfd/solve/design_point/design.res",
        "cfd/characteristic/cases/offdesign/other.res",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("source", encoding="utf-8")
    calls = []

    def solver(args):
        calls.append(args)
        raise RuntimeError("recorded")

    monkeypatch.setattr(engineering_io.structural_service, "main", solver)
    with pytest.raises(RuntimeError, match="recorded"):
        adapter.structural(
            tmp_path, tmp_path / "output", None, on_start=lambda: None, on_complete=lambda: None
        )
    assert "design_point" in calls[0][calls[0].index("--res") + 1]
    (tmp_path / "cfd/solve/design_point/design.res").unlink()
    with pytest.raises(RuntimeError):
        adapter.resolve_cfd_result(tmp_path)


@pytest.mark.parametrize("returncode", [0, 1])
def test_stop_targets_registered_characteristic_and_retains_failure(
    isolated_container, monkeypatch, tmp_path, returncode
):
    from engine_agent.engineering.turbine import run_control

    c = isolated_container
    run = begin_component_run(context(c), component_id="turbine", kind="characteristic")
    runtime = c.component_runtime("turbine")
    control = TurbineRunControl("fake-cfx-stop", 2)
    active = run.bundle_dir / "cfd/characteristic/cases/offdesign/case.dir"
    active.mkdir(parents=True)
    (run.bundle_dir / "cfd/solve/design_point/old.dir").mkdir(parents=True)
    control.activate("offdesign", active)
    runtime.run_controls[run.run_id] = control
    calls = []
    monkeypatch.setattr(
        run_control.subprocess,
        "run",
        lambda args, **kw: calls.append(args) or NS(returncode=returncode),
    )
    result = c.invoke_registered_tool(
        "turbine",
        "turbine_solve_stop_tool",
        {"run_id": run.run_id},
        context=context(c, execution="stop"),
    )
    assert calls[0][-1] == str(active)
    assert len(calls) == 1
    assert result.status is (TaskStatus.RUNNING if returncode == 0 else TaskStatus.ERROR)
    assert control.requested.is_set()
    with pytest.raises(ExecutionCancelled):
        control.activate("next", tmp_path / "next.dir")
    control.deliver_stop()
    assert len(calls) == 1  # 停止失败不自动强杀或重复发送。
    if returncode:
        control.request_stop()
        assert len(calls) == 2  # 用户再次请求时可以重发正常停止命令。


def test_stop_before_directory_exists_is_delivered_when_ready(monkeypatch, tmp_path):
    from engine_agent.engineering.turbine import run_control

    control = TurbineRunControl("fake-cfx-stop", 2)
    directory = tmp_path / "solver.dir"
    control.activate("point", directory)
    calls = []
    monkeypatch.setattr(
        run_control.subprocess, "run", lambda args, **kw: calls.append(args) or NS(returncode=0)
    )
    assert control.request_stop()["stop_state"] == "stop_requested"
    assert not calls
    directory.mkdir()
    control.deliver_stop()
    assert calls[0][-1] == str(directory)


def test_solver_wait_polls_pending_stop_without_forcing_exit(monkeypatch, tmp_path):
    from engine_agent.engineering.turbine import runner, run_control
    import subprocess

    executable = tmp_path / "solver.exe"
    executable.write_text("placeholder", encoding="utf-8")
    directory = tmp_path / "solver.dir"
    control = TurbineRunControl("stop.exe", 2)
    control.activate("point", directory)
    calls = []

    class Process:
        count = 0

        def wait(self, timeout):
            self.count += 1
            if self.count == 1:
                control.request_stop()
                directory.mkdir()
                raise subprocess.TimeoutExpired("solver", timeout)
            return 0

    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: Process())
    monkeypatch.setattr(
        run_control.subprocess, "run", lambda args, **kw: calls.append(args) or NS(returncode=0)
    )
    result = runner.run_external_process(
        executable,
        [],
        working_directory=tmp_path,
        stdout_path=tmp_path / "out.log",
        stderr_path=tmp_path / "err.log",
        timeout_seconds=5,
        on_poll=control.deliver_stop,
        start_lock=control.lock,
        check_start=control.check_start,
    )
    assert result.returncode == 0 and not result.timed_out
    assert calls == [["stop.exe", "-directory", str(directory)]]


@pytest.mark.parametrize("cancel_kind", ["simulation_stop", "task_cancel"])
def test_pipeline_does_not_start_next_condition(
    isolated_container, monkeypatch, tmp_path, cancel_kind
):
    from engine_agent.engineering.turbine import full_pipeline as pipeline
    from engine_agent.engineering.turbine.runtime import (
        _pipeline_settings,
        _design_settings,
        _optimization_settings,
    )

    runtime = isolated_container.component_runtime("turbine")
    control = TurbineRunControl("unused", 1)
    token = CancellationToken()
    monkeypatch.setattr(
        pipeline, "_copy_existing_geometry", lambda *a: NS(downstream_case_ids=("blade",))
    )
    monkeypatch.setattr(pipeline, "load_resource_bundle", lambda **k: NS(cfx_template=tmp_path))
    monkeypatch.setattr(
        pipeline,
        "run_mesh_stage",
        lambda *a, **k: NS(
            manifest=NS(cases=[NS(case_id="blade", status="completed")]),
            manifest_path=tmp_path / "mesh.json",
        ),
    )
    monkeypatch.setattr(
        pipeline,
        "read_turbine_design_boundary_conditions",
        lambda *a: {
            "rotation_speed_rpm": 61000,
            "outlet_static_pressure_pa": 100000,
            "inlet_total_temperature_k": 1000,
            "inlet_total_pressure_pa": 210000,
        },
    )
    monkeypatch.setattr(pipeline, "read_project_env", lambda: {})
    monkeypatch.setattr(
        pipeline,
        "start_dashboard_lifecycle",
        lambda *a, **k: NS(client=None, open_browser_once=lambda: None, close=lambda: None),
    )

    class Monitor:
        def __init__(self, *a, **k):
            pass

        def __getattr__(self, name):
            return lambda *a, **k: {}

    monkeypatch.setattr(pipeline, "PipelineMonitor", Monitor)
    monkeypatch.setattr(
        pipeline,
        "_prepare_cfx_pairs",
        lambda root, geom, conditions, *a: NS(
            manifest_path=root / "pre.json",
            manifest=NS(
                conditions=[
                    NS(
                        pair_id=c.pair_id,
                        case_id=geom,
                        condition_id=c.condition_id,
                        status="completed",
                        definition_path=f"{c.condition_id}.def",
                    )
                    for c in conditions
                ]
            ),
        ),
    )
    calls = []

    def solve(root, condition, *args, **kwargs):
        calls.append(condition.condition_id)
        if cancel_kind == "simulation_stop":
            control.request_stop()
        else:
            token.cancel()
            assert not control.requested.is_set()
        return NS(), NS(status="completed", result_path="retained.res")

    monkeypatch.setattr(pipeline, "_solve_condition", solve)
    rows = []
    monkeypatch.setattr(
        pipeline,
        "publish_turbine_condition_results",
        lambda root, data: rows.extend(data)
        or NS(
            condition_status_path=root / "status.csv",
            accepted_count=0,
            condition_count=len(data),
            characteristic=NS(csv_path=None, png_path=None),
        ),
    )
    result = pipeline.run_turbine_pipeline(
        case_id="test",
        target_mass_flow=0.86,
        target_expansion_ratio=2.07,
        target_efficiency=0.87,
        run_optimization=False,
        geometry_source=tmp_path,
        run_cfd_design_point=False,
        pipeline_settings=_pipeline_settings(runtime, tmp_path / "runs"),
        design_settings=_design_settings(runtime, seed=1),
        optimization_settings=_optimization_settings(
            runtime, seed=1, algorithm="pso", population_size=4, generations=1
        ),
        check_cancelled=token.raise_if_cancelled,
        run_control=control,
    )
    assert result.status == "stopped", result.message
    assert len(calls) == 1
    assert len(rows) >= 2
    assert all(c.execution_status == "stopped" for c in result.conditions)


@pytest.mark.parametrize("component", ["turbine", "combustion"])
@pytest.mark.parametrize(
    "domain,expected",
    [("partial", TaskStatus.PARTIAL), ("error", TaskStatus.ERROR), ("stopped", TaskStatus.STOPPED)],
)
def test_status_uses_domain_state(isolated_container, component, domain, expected):
    c = isolated_container
    run = begin_component_run(context(c), component_id=component, kind="simulation")
    (run.bundle_dir / "diagnostic.txt").write_text("retained", encoding="utf-8")
    publish_component_run(run, result_name=f"{component}_simulation", domain_status=domain)
    result = c.invoke_registered_tool(
        component,
        f"{component}_status_check_tool",
        {"run_id": run.run_id},
        context=context(c, execution="status"),
    )
    assert result.status is expected
    assert result.data["status"] == domain


def test_stopped_pipeline_publishes_diagnostics_and_releases_control(
    isolated_container, monkeypatch
):
    from engine_agent.engineering.turbine.application import simulate

    c = isolated_container
    runtime = c.component_runtime("turbine")

    def pipeline(**kwargs):
        kwargs["run_control"].request_stop()
        return NS(
            status="stopped",
            success=False,
            warnings=[],
            cfd_design_point=None,
            predicted_performance={},
            selected_params_66d=[],
            message="stopped",
        )

    monkeypatch.setattr(simulate, "run_turbine_pipeline", pipeline)
    result = c.invoke_registered_tool("turbine", "turbine_simulation_tool", {}, context=context(c))
    assert result.status is TaskStatus.STOPPED
    record = c.session_repository.get_run(result.data["run_id"])
    assert record["metadata"]["domain_status"] == "stopped"
    assert c.session_repository.list_artifacts(run_id=record["run_id"])
    assert any(
        event["event_type"] == "stop_confirmed"
        for event in c.session_repository.list_run_events(record["run_id"])
    )
    assert not runtime.run_controls


@pytest.mark.parametrize("cancel_after_publication", [False, True])
def test_cancel_reference_characteristic_preserves_correct_run_state(
    isolated_container, cancel_after_publication
):
    container = isolated_container
    initial_context = context(container)
    token = CancellationToken()
    run_ids = []
    cancel_stage = "characteristic_progress" if cancel_after_publication else "simulation_start"

    class Progress:
        def emit(self, event):
            if event["stage"] == cancel_stage and (
                not cancel_after_publication or event.get("event") == "completed"
            ):
                run_ids.append(event["run_id"])
                token.cancel()

    execution = container.execution_context(
        session_id=initial_context.session_id,
        execution_id=initial_context.execution_id,
        cancellation_token=token,
        progress_sink=Progress(),
    )
    with pytest.raises(ExecutionCancelled) as caught:
        container.invoke_registered_tool(
            "turbine", "turbine_characteristic_line_tool",
            {"reference_map_only": True}, context=execution,
        )

    (run_id,) = run_ids
    run = container.session_repository.get_run(run_id)
    assert run["status"] == ("succeeded" if cancel_after_publication else "cancelled")
    assert not container.component_runtime("turbine").run_controls
    if cancel_after_publication:
        completed = caught.value.completed_result
        assert completed.data["run_id"] == run_id
        assert completed.data["eligible_for_acceptance"] is False
        assert completed.artifacts["characteristic_plot"]
    else:
        assert container.session_repository.list_artifacts(run_id=run_id) == []
        status = container.invoke_registered_tool(
            "turbine", "turbine_status_check_tool", {"run_id": run_id},
            context=context(container, execution="status"),
        )
        assert status.status is TaskStatus.STOPPED
        assert status.data["active"] is False


@pytest.mark.parametrize(
    "design_accepted,scan,expected,usable",
    [
        (False, None, TaskStatus.PARTIAL, True),
        (True, None, TaskStatus.SUCCESS, True),
        (True, [False, False], TaskStatus.PARTIAL, False),
        (True, [True, False], TaskStatus.PARTIAL, True),
        (True, [True, True], TaskStatus.SUCCESS, True),
    ],
)
def test_turbine_tool_reports_execution_and_acceptance_separately(
    isolated_container, monkeypatch, design_accepted, scan, expected, usable
):
    from engine_agent.engineering.turbine.application import simulate
    from engine_agent.engineering.turbine.full_pipeline_contracts import (
        TurbineConditionResult,
        TurbinePipelineResult,
    )
    from engine_agent.orchestration.presentation.turbine_results import turbine_summary_message
    from engine_agent.web.services import WebServices
    from engine_agent.web.services.simulation_runs import project_simulation_runs

    def condition(*, design, accepted):
        return TurbineConditionResult(
            condition=NS(is_design_point=design, model_dump=lambda **kwargs: {"is_design_point": design}),
            performance={"massflow": 0.86, "ExpRatio": 2.07, "isEff": 0.88},
            accepted=accepted,
            rejection_reason=None if accepted else "outside tolerance",
            execution_status="success",
        )

    def pipeline(**kwargs):
        root = Path(kwargs["pipeline_settings"].runs_root) / kwargs["case_id"]
        result_file = root / "cfd" / "solve" / "design_point" / "design.res"
        result_file.parent.mkdir(parents=True)
        result_file.write_bytes(b"CFX result fixture")
        design_point = condition(design=True, accepted=design_accepted)
        return TurbinePipelineResult(
            status="success",
            cfd_design_point=design_point,
            conditions=[design_point, *(
                condition(design=False, accepted=value) for value in (scan or [])
            )],
        )

    monkeypatch.setattr(simulate, "run_turbine_pipeline", pipeline)
    container = isolated_container
    action = "simulate" if scan is None else "characteristic"
    tool_name = "turbine_simulation_tool" if scan is None else "turbine_characteristic_line_tool"
    task = container.invoke_registered_tool("turbine", tool_name, {}, context=context(container))

    assert task.status is expected
    assert task.data["execution_status"] == "success"
    assert task.data["cfd_design_point"]["accepted"] is design_accepted
    assert task.data["results_usable"] is usable
    assert task.data["publish_partial"] is (expected is TaskStatus.PARTIAL)
    run_id = task.data["run_id"]
    record = container.session_repository.get_run(run_id)
    assert record["metadata"]["domain_status"] == expected.value
    services = WebServices.from_container(container)
    try:
        cards = project_simulation_runs(services, "owner")
    finally:
        services.close()
    assert cards[0]["run_id"] == run_id
    assert cards[0]["computation"]["status"] == (
        "partial" if expected is TaskStatus.PARTIAL else "completed"
    )
    summary = turbine_summary_message(action, task.data)
    if scan is not None:
        assert f"{sum(scan)}/{len(scan)}" in summary
    elif not design_accepted:
        assert "验收未通过" in summary
        assert "outside tolerance" in summary


def test_turbine_design_persists_effective_generated_and_explicit_seeds(
    isolated_container, monkeypatch
):
    from engine_agent.engineering.turbine.application import design
    from engine_agent.engineering.turbine.design.contracts import TurbineDesignResult
    from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space

    seeds = iter([511, 819])
    monkeypatch.setattr(design.secrets, "randbits", lambda _: next(seeds))
    observed = []
    space = load_parameter_space()
    parameters = ((space.upper_array() + space.lower_array()) / 2).tolist()

    def run_design(**kwargs):
        observed.append(kwargs["settings"].random_seed)
        return TurbineDesignResult(status="success", selected_params_66d=parameters)

    monkeypatch.setattr(design, "run_turbine_design_stage", run_design)
    container = isolated_container
    for index, (payload, expected_seed) in enumerate([({}, 511), ({}, 819), ({"seed": 0}, 0)]):
        task = container.invoke_registered_tool(
            "turbine", "turbine_design_tool", payload,
            context=context(container, execution=f"design-{index}"),
        )
        assert task.status is TaskStatus.SUCCESS
        assert task.data["_config"]["seed"] == expected_seed
        run_id = task.data["run_id"]
        run = container.session_repository.get_run(run_id)
        assert run["metadata"]["generation_seed"] == expected_seed
        artifact = next(
            record for record in container.session_repository.list_artifacts(run_id=run_id)
            if record["name"] == "result_source.json"
        )
        result_source = container.run_manager.verify_artifact_record(artifact)
        assert json.loads(result_source.read_text(encoding="utf-8"))["generation_seed"] == expected_seed
    assert observed == [511, 819, 0]
