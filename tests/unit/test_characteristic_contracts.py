from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from engine_agent.engineering.compressor.characteristic import service as characteristic_service
from engine_agent.engineering.compressor.characteristic.contracts import (
    CharacteristicExecutionPlan,
    CharacteristicParameters,
    CharacteristicValidationError,
)
from engine_agent.engineering.compressor.characteristic.service import (
    _ExecutionStopEvent,
    _find_resume_cache_dirs,
    _outlet_pressure_from_payload,
    _published_cfd_identity,
    _write_characteristic_input_manifest,
)
from engine_agent.engineering.compressor.characteristic.step import (
    find_converged_seed,
    search_choke_curve,
    search_stall_curve,
)
from engine_agent.engineering.compressor.cfd.control import SimulationController
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.tooling import CancellationToken, RunContext


@pytest.mark.unit
def test_line_defaults_to_one_design_speed_and_builds_immutable_plan():
    parameters = CharacteristicParameters.from_inputs()
    plan = CharacteristicExecutionPlan.build(parameters)

    assert parameters.mode == "line"
    assert parameters.speed_fractions == (1.0,)
    assert parameters.initial_back_pressure == 6000
    assert plan.to_dict()["planned_speeds"] == [1.0]
    assert plan.to_dict()["max_case_budget"] > 0
    assert plan.to_dict()["max_point_budget"] == plan.to_dict()["max_case_budget"]
    assert plan.to_dict()["strategy"] == {
        "speed_lines": "serial",
        "directions_per_speed": "parallel",
        "back_pressure_points": "adaptive",
        "initial_field": "previous_speed_converged_result",
        "seed_recovery": "decrease_back_pressure",
    }
    with pytest.raises(FrozenInstanceError):
        parameters.initial_back_pressure = 7000  # type: ignore[misc]


@pytest.mark.unit
def test_characteristic_stop_scope_is_fresh_after_cancelled_retry():
    controller = SimulationController()

    first_token = CancellationToken()
    with controller.event_scope("session-retry", 2) as first_event:
        first_stop = _ExecutionStopEvent(first_event, first_token)
        assert first_stop.is_set() is False
        assert controller.request_stop("session-retry", 2) == 1
        assert first_stop.is_set() is True
        assert first_token.is_cancelled is False

    second_token = CancellationToken()
    with controller.event_scope("session-retry", 2) as second_event:
        second_stop = _ExecutionStopEvent(second_event, second_token)
        assert second_event is not first_event
        assert second_stop.is_set() is False

    assert controller.request_stop("session-retry", 2) == 0


@pytest.mark.unit
def test_characteristic_stop_wrapper_records_exact_run_directory():
    controller = SimulationController()
    token = CancellationToken()
    with controller.run_scope(
        session_id="session-directory",
        run_id="r_characteristic_directory",
        scheme_index=2,
        analysis_type="characteristic",
    ) as handle:
        stop = _ExecutionStopEvent(controller, handle, token)
        stop.set_directory("characteristic-point.dir")

        assert controller.directory(run_id=handle.run_id) == "characteristic-point.dir"


@pytest.mark.unit
def test_directory_registration_preserves_requests_and_scopes_unregister_independently():
    controller = SimulationController()
    cfd_event = controller.event("session-concurrent", 3)

    with controller.event_scope("session-concurrent", 3) as characteristic_event:
        assert controller.request_stop("session-concurrent", 3) == 2
        assert cfd_event.is_set() is True
        assert characteristic_event.is_set() is True

        controller.register_directory("session-concurrent", 3, "solver.dir")
        assert cfd_event.is_set() is True
        assert characteristic_event.is_set() is True

        characteristic_event.clear()
        controller.unregister("session-concurrent", 3)
        assert controller.request_stop("session-concurrent", 3) == 1
        assert characteristic_event.is_set() is True

    assert controller.request_stop("session-concurrent", 3) == 0


@pytest.mark.unit
def test_map_deduplicates_finite_positive_speeds_in_user_order():
    parameters = CharacteristicParameters.from_inputs(
        mode="map",
        speed_fractions="0.9, 1.0, 0.9, 0.8",
    )

    assert parameters.speed_fractions == (0.9, 1.0, 0.8)
    assert [
        line["speed_fraction"]
        for line in CharacteristicExecutionPlan.build(parameters).to_dict()["lines"]
    ] == [0.9, 1.0, 0.8]
    assert CharacteristicParameters.from_inputs(speed_fractions="1.0,0.9").mode == "map"


@pytest.mark.unit
@pytest.mark.parametrize(
    "overrides",
    [
        {"mode": "line", "speed_fractions": [1.0, 0.9]},
        {"mode": "map", "speed_fractions": None},
        {"mode": "map", "speed_fractions": [1.0]},
        {"speed_fractions": ""},
        {"speed_fractions": [True]},
        {"speed_fractions": [0.0]},
        {"speed_fractions": [math.nan]},
        {"speed_fractions": [math.inf]},
        {"initial_back_pressure": -10000},
        {"initial_back_pressure": 20000},
        {"pressure_step": 0},
        {"max_iterations": 0},
        {"binary_search_tolerance": 0},
        {"design_speed_rpm": math.inf},
    ],
)
def test_invalid_characteristic_parameters_fail_explicitly(overrides):
    with pytest.raises(CharacteristicValidationError):
        CharacteristicParameters.from_inputs(**overrides)


@pytest.mark.unit
def test_input_fingerprint_is_stable_and_includes_source_and_solver_identity():
    parameters = CharacteristicParameters.from_inputs()
    solver_config = {
        "ccl_sha256": "a" * 64,
        "partition": 16,
        "solve_timeout_seconds": None,
        "post_timeout_seconds": 600,
    }
    first = parameters.fingerprint(
        source_cfd={"run_id": "run-a", "design_version": 2},
        solver_config=solver_config,
    )
    reordered = parameters.fingerprint(
        source_cfd={"design_version": 2, "run_id": "run-a"},
        solver_config=dict(reversed(tuple(solver_config.items()))),
    )
    changed_source = parameters.fingerprint(
        source_cfd={"run_id": "run-b", "design_version": 2},
        solver_config=solver_config,
    )
    changed_ccl = parameters.fingerprint(
        source_cfd={"run_id": "run-a", "design_version": 2},
        solver_config={**solver_config, "ccl_sha256": "b" * 64},
    )
    changed_partition = parameters.fingerprint(
        source_cfd={"run_id": "run-a", "design_version": 2},
        solver_config={**solver_config, "partition": 32},
    )

    assert first == reordered
    assert first != changed_source
    assert first != changed_ccl
    assert first != changed_partition


@pytest.mark.unit
def test_published_result_wrapper_recovers_cfd_outlet_pressure():
    payload = {
        "schema": "engine-agent-run-result",
        "result": {
            "status": "success",
            "data": {"config": {"outlet_pressure": 7350.0}},
        },
    }

    assert _outlet_pressure_from_payload(payload) == 7350


@pytest.mark.unit
def test_published_result_preserves_fractional_outlet_pressure_as_incompatible():
    payload = {
        "schema": "engine-agent-run-result",
        "result": {
            "status": "success",
            "data": {"config": {"outlet_pressure": 6000.5}},
        },
    }

    assert _outlet_pressure_from_payload(payload) == 6000.5


@pytest.mark.unit
def test_published_cfd_identity_contains_run_version_and_wrapped_conditions(tmp_path):
    root = tmp_path / "published-cfd"
    root.mkdir()
    definition = root / "scheme2_v4_6000.def"
    result_file = root / "scheme2_v4_6000.res"
    definition.write_bytes(b"def")
    result_file.write_bytes(b"res")
    result_json = tmp_path / "result.json"
    result_json.write_text(
        '{"result":{"data":{"config":{"outlet_pressure":6000.5}}}}',
        encoding="utf-8",
    )
    artifacts = [
        {
            "artifact_id": "artifact-cfd",
            "role": "result",
            "status": "ready",
            "sha256": "a" * 64,
            "size_bytes": 123,
            "_path": root,
        },
        {
            "artifact_id": "artifact-result-json",
            "role": "result",
            "status": "ready",
            "relative_path": "runs/result.json",
            "_path": result_json,
        },
    ]

    class Repository:
        def list_runs(self, **_kwargs):
            return [
                {
                    "run_id": "run-cfd",
                    "status": "succeeded",
                    "scheme_index": 2,
                    "design_version": 4,
                    "attempt": 1,
                }
            ]

        def list_artifacts(self, **_kwargs):
            return artifacts

    manager = SimpleNamespace(
        repository=Repository(),
        verify_artifact_record=lambda artifact: Path(artifact["_path"]),
    )
    context = SimpleNamespace(
        session_id="session-1",
        metadata={"run_manager": manager},
    )
    identity = _published_cfd_identity(
        context=context,
        published_root=str(root),
        task_id="task_20260724_120000",
        scheme_index=2,
        version=4,
        definition_file=str(definition),
        result_file=str(result_file),
    )

    assert identity["run_id"] == "run-cfd"
    assert identity["artifact_id"] == "artifact-cfd"
    assert identity["design_version"] == 4
    assert identity["outlet_pressure"] == 6000.5
    assert identity["outlet_pressure_compatible"] is False
    assert "must be an integer" in identity["outlet_pressure_error"]


@pytest.mark.unit
def test_resolve_published_cfd_source_identity_uses_bound_verified_result(
    monkeypatch,
    tmp_path,
):
    published = tmp_path / "published"
    published.mkdir()
    definition = published / "scheme2_v4_7350.def"
    result_file = published / "scheme2_v4_7350.res"
    definition.write_bytes(b"def")
    result_file.write_bytes(b"res")
    context = SimpleNamespace(session_id="session-1", metadata={})
    captured: dict[str, Any] = {}

    monkeypatch.setattr(
        characteristic_service,
        "current_engineering_context",
        lambda *, required=False: context,
    )
    monkeypatch.setattr(
        characteristic_service,
        "VersionedPaths",
        SimpleNamespace(find_successful_cfd_result=lambda *args: (str(published), args[-1])),
    )

    def identity(**kwargs):
        captured.update(kwargs)
        return {"run_id": "run-cfd", "outlet_pressure": 7350}

    monkeypatch.setattr(characteristic_service, "_published_cfd_identity", identity)

    resolved = characteristic_service.resolve_published_cfd_source_identity(
        "task_20260724_120000",
        2,
        4,
    )

    assert resolved == {"run_id": "run-cfd", "outlet_pressure": 7350}
    assert Path(captured["published_root"]) == published
    assert Path(captured["definition_file"]) == definition
    assert Path(captured["result_file"]) == result_file
    assert captured["context"] is context


@pytest.mark.unit
def test_published_cfd_source_skips_newer_post_only_run_for_older_solve_pair(
    monkeypatch,
    tmp_path,
):
    task_id = "task_20260724_120000"
    newer_post = tmp_path / "newer-post-only"
    newer_post.mkdir()
    (newer_post / "performance.txt").write_text("post", encoding="utf-8")
    older_solve = tmp_path / "older-solve"
    older_solve.mkdir()
    definition = older_solve / "scheme2_v4_6000.def"
    result_file = older_solve / "scheme2_v4_6000.res"
    definition.write_bytes(b"def")
    result_file.write_bytes(b"res")
    artifacts = {
        "run-newer": [
            {
                "artifact_id": "artifact-post",
                "role": "result",
                "status": "ready",
                "is_directory": True,
                "_path": newer_post,
            }
        ],
        "run-older": [
            {
                "artifact_id": "artifact-solve",
                "role": "result",
                "status": "ready",
                "is_directory": True,
                "sha256": "b" * 64,
                "size_bytes": 6,
                "_path": older_solve,
            }
        ],
    }

    class Repository:
        def list_runs(self, **_kwargs):
            return [
                {
                    "run_id": "run-newer",
                    "status": "succeeded",
                    "scheme_index": 2,
                    "design_version": 4,
                    "attempt": 2,
                    "finished_at": "2026-07-24T12:02:00+00:00",
                },
                {
                    "run_id": "run-older",
                    "status": "succeeded",
                    "scheme_index": 2,
                    "design_version": 4,
                    "attempt": 1,
                    "finished_at": "2026-07-24T12:01:00+00:00",
                },
            ]

        def list_artifacts(self, *, run_id):
            return artifacts[run_id]

    repository = Repository()
    manager = SimpleNamespace(
        repository=repository,
        verify_artifact_record=lambda artifact: Path(artifact["_path"]),
    )
    context = SimpleNamespace(
        session_id="session-1",
        metadata={"run_manager": manager},
    )
    monkeypatch.setattr(
        characteristic_service,
        "current_engineering_context",
        lambda *, required=False: context,
    )
    monkeypatch.setattr(
        characteristic_service,
        "VersionedPaths",
        SimpleNamespace(
            find_successful_cfd_result=lambda *_args: pytest.fail(
                "verified source selection must scan run candidates directly"
            )
        ),
    )

    resolved = characteristic_service.resolve_published_cfd_source_identity(
        task_id,
        2,
        4,
    )

    assert resolved is not None
    assert resolved["run_id"] == "run-older"
    assert resolved["artifact_id"] == "artifact-solve"
    assert resolved["definition_file"] == definition.name
    assert resolved["result_file"] == result_file.name


@pytest.mark.unit
def test_managed_input_manifest_persists_snapshot_plan_and_source(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime_paths = RuntimePaths.from_settings(settings)
    run_context = RunContext(
        run_id="r_0000000000000042",
        design_task_id="task_20260724_120000",
        scheme_index=2,
        design_version=4,
        attempt=1,
    )
    context = SimpleNamespace(
        execution=SimpleNamespace(run_context=run_context),
        metadata={"run_manager": SimpleNamespace(runtime_paths=runtime_paths)},
    )
    parameters = CharacteristicParameters.from_inputs(
        mode="map",
        speed_fractions=[1.0, 0.9],
    )
    plan = CharacteristicExecutionPlan.build(parameters).to_dict()
    source = {"run_id": "run-cfd", "design_version": 4}
    solver_config = {
        "ccl_sha256": "c" * 64,
        "partition": 16,
        "solve_timeout_seconds": None,
        "post_timeout_seconds": 600,
    }
    fingerprint = parameters.fingerprint(
        source_cfd=source,
        solver_config=solver_config,
    )

    assert _write_characteristic_input_manifest(
        context=context,
        parameters=parameters,
        execution_plan=plan,
        source_cfd=source,
        input_fingerprint=fingerprint,
        solver_config=solver_config,
    )
    manifest_path = run_context.input_path(runtime_paths, "manifest.json")
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert payload["parameters"] == parameters.to_dict()
    assert payload["execution_plan"]["max_case_budget"] == plan["max_case_budget"]
    assert payload["source_cfd"]["run_id"] == "run-cfd"
    assert payload["solver_config"] == solver_config
    assert payload["input_fingerprint"] == fingerprint


@pytest.mark.unit
def test_resume_cache_lookup_requires_verified_matching_fingerprint(tmp_path):
    prior = tmp_path / "published-characteristic"
    prior.mkdir()
    (prior / "characteristic_manifest.json").write_text(
        '{"input_fingerprint":"same"}',
        encoding="utf-8",
    )
    artifact = {
        "artifact_id": "artifact-prior",
        "role": "result",
        "status": "ready",
        "is_directory": True,
        "_path": prior,
    }

    class Repository:
        def list_runs(self, **_kwargs):
            return [
                {
                    "run_id": "run-prior",
                    "status": "succeeded",
                    "scheme_index": 2,
                    "design_version": 4,
                    "attempt": 1,
                }
            ]

        def list_artifacts(self, **_kwargs):
            return [artifact]

    manager = SimpleNamespace(
        repository=Repository(),
        verify_artifact_record=lambda record: Path(record["_path"]),
    )
    context = SimpleNamespace(
        session_id="session-1",
        execution=SimpleNamespace(run_context=SimpleNamespace(run_id="run-current")),
        metadata={"run_manager": manager},
    )

    assert _find_resume_cache_dirs(
        context=context,
        task_id="task_20260724_120000",
        scheme_index=2,
        version=4,
        input_fingerprint="same",
    ) == (str(prior.resolve()),)
    assert (
        _find_resume_cache_dirs(
            context=context,
            task_id="task_20260724_120000",
            scheme_index=2,
            version=4,
            input_fingerprint="changed",
        )
        == ()
    )


@pytest.mark.unit
def test_seed_recovery_moves_lower_one_point_at_a_time():
    calls: list[int] = []
    recorded: list[int] = []

    def solve(pressure: int):
        calls.append(pressure)
        if pressure > 4000:
            return {"error": "not converged"}
        return {
            "BackPressure": pressure,
            "MassFlow": 2.0,
            "PressureRatio": 1.5,
            "Efficiency": 0.8,
        }

    outcome = find_converged_seed(
        initial_pressure=6000,
        pressure_step=1000,
        max_iterations=5,
        min_pressure=0,
        solve_point=solve,
        record_success=lambda pressure, _result: recorded.append(pressure),
    )

    assert calls == [6000, 5000, 4000]
    assert recorded == [4000]
    assert outcome.pressure == 4000
    assert outcome.reason == "converged"
    assert [item["back_pressure"] for item in outcome.failed_points] == [6000, 5000]


@pytest.mark.unit
def test_stall_search_compares_first_high_pressure_point_with_seed_ratio():
    calls: list[int] = []

    def solve(pressure: int):
        calls.append(pressure)
        return {
            "BackPressure": pressure,
            "MassFlow": 1.8,
            "PressureRatio": 1.2,
            "Efficiency": 0.7,
        }

    outcome = search_stall_curve(
        initial_pressure=6000,
        initial_result={"PressureRatio": 1.5},
        pressure_step=1000,
        max_iterations=2,
        binary_search_tolerance=1000,
        max_pressure=10000,
        pressure_ratio_drop_threshold=0.1,
        solve_point=solve,
        record_success=lambda *_args: None,
    )

    assert calls == [7000]
    assert outcome.reason == "boundary_converged"
    assert outcome.points == ()
    assert outcome.boundary_pressure == 6000


@pytest.mark.unit
def test_stall_bisection_uses_seed_ratio_when_first_coarse_point_drops():
    calls: list[int] = []
    events: list[tuple[str, dict]] = []

    def solve(pressure: int):
        calls.append(pressure)
        return {
            "BackPressure": pressure,
            "MassFlow": 1.8,
            "PressureRatio": 1.2,
            "Efficiency": 0.7,
        }

    outcome = search_stall_curve(
        initial_pressure=6000,
        initial_result={"PressureRatio": 1.5},
        pressure_step=1000,
        max_iterations=5,
        binary_search_tolerance=100,
        max_pressure=10000,
        pressure_ratio_drop_threshold=0.1,
        solve_point=solve,
        record_success=lambda *_args: None,
        report=lambda event, details: events.append((event, details)),
    )

    bisection_started = next(
        details for event, details in events if event == "stall_bisection_started"
    )
    assert bisection_started["reference_pressure_ratio"] == 1.5
    assert calls == [7000, 6500, 6250, 6125, 6062]
    assert outcome.reason == "boundary_converged"
    assert outcome.points == ()
    assert outcome.boundary_pressure == 6000


@pytest.mark.unit
def test_stall_solve_failure_bracket_converges_with_terminal_reason():
    calls: list[int] = []

    def solve(pressure: int):
        calls.append(pressure)
        return {"error": "not converged"}

    outcome = search_stall_curve(
        initial_pressure=6000,
        initial_result={"PressureRatio": 1.5},
        pressure_step=1000,
        max_iterations=3,
        binary_search_tolerance=250,
        max_pressure=10000,
        pressure_ratio_drop_threshold=0.1,
        solve_point=solve,
        record_success=lambda *_args: None,
    )

    assert calls == [7000, 6500, 6250]
    assert outcome.reason == "boundary_converged"
    assert outcome.boundary_pressure == 6000


@pytest.mark.unit
def test_stall_bisection_reports_incomplete_when_attempt_budget_is_exhausted():
    calls: list[int] = []

    def solve(pressure: int):
        calls.append(pressure)
        return {"error": "not converged"}

    outcome = search_stall_curve(
        initial_pressure=6000,
        initial_result={"PressureRatio": 1.5},
        pressure_step=1000,
        max_iterations=2,
        binary_search_tolerance=100,
        max_pressure=10000,
        pressure_ratio_drop_threshold=0.1,
        solve_point=solve,
        record_success=lambda *_args: None,
    )

    assert calls == [7000, 6500]
    assert outcome.reason == "max_iterations"
    assert outcome.boundary_pressure == 6000


@pytest.mark.unit
def test_search_error_with_stopped_flag_preserves_cancellation_reason():
    stopped = lambda _pressure: {"error": "cancelled", "stopped": True}

    stall = search_stall_curve(
        initial_pressure=6000,
        initial_result={"PressureRatio": 1.5},
        pressure_step=1000,
        max_iterations=3,
        binary_search_tolerance=100,
        max_pressure=10000,
        pressure_ratio_drop_threshold=0.1,
        solve_point=stopped,
        record_success=lambda *_args: None,
    )
    choke = search_choke_curve(
        initial_pressure=6000,
        initial_result={
            "MassFlow": 2.0,
            "PressureRatio": 1.5,
            "Efficiency": 0.8,
        },
        pressure_step=1000,
        max_iterations=3,
        flow_threshold=0.02,
        check_points=3,
        min_pressure=0,
        solve_point=stopped,
        record_success=lambda *_args: None,
    )

    assert stall.reason == "stopped"
    assert choke.reason == "stopped"
