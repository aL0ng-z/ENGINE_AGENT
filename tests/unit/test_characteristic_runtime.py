from __future__ import annotations

import json
from pathlib import Path
import shutil
import threading

import pytest

from engine_agent.engineering.compressor.characteristic import step_windows
from engine_agent.engineering.compressor.characteristic.step import SearchOutcome


def _point(pressure: int) -> dict:
    return {
        "BackPressure": pressure,
        "MassFlow": 2.0,
        "PressureRatio": 1.5,
        "Efficiency": 0.85,
    }


def _empty_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        step_windows,
        "search_stall_point",
        lambda *_args, **_kwargs: SearchOutcome((), "max_pressure"),
    )
    monkeypatch.setattr(
        step_windows,
        "search_choke_point",
        lambda *_args, **_kwargs: SearchOutcome((), "min_pressure"),
    )


def _write_solved_point(request) -> dict:
    token = step_windows.format_pressure_for_filename(request.pressure)
    work_dir = Path(request.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / f"{request.case_id}_{token}.res").write_bytes(b"res")
    (work_dir / f"performance_{token}.txt").write_text(
        "MassFlow\tEfficiency\tPressureRatio\n2.0\t0.85\t1.5\n",
        encoding="utf-8",
    )
    return _point(request.pressure)


@pytest.mark.unit
def test_multi_speed_lines_are_serial_and_reuse_previous_line_result(
    monkeypatch,
    tmp_path,
):
    _empty_searches(monkeypatch)
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    requests = []

    def solve(_self, request):
        requests.append(request)
        return _write_solved_point(request)

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve,
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9, 0.8],
        generate_plots=False,
    )

    assert result["status"] == "success"
    assert [request.angular_velocity for request in requests] == [19872.0, 17664.0]
    assert Path(requests[1].initial_result_file) == (
        tmp_path / "current" / "speed_0_9" / "7_6000.res"
    )


@pytest.mark.unit
def test_one_speed_runs_stall_and_choke_searches_concurrently(monkeypatch, tmp_path):
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        lambda _self, request: _write_solved_point(request),
    )
    barrier = threading.Barrier(2, timeout=2)
    observed: list[tuple[str, str]] = []

    def search(direction: str):
        def run(*_args, **_kwargs):
            observed.append((direction, threading.current_thread().name))
            barrier.wait()
            return SearchOutcome((), f"{direction}_done")

        return run

    monkeypatch.setattr(step_windows, "search_stall_point", search("stall"))
    monkeypatch.setattr(step_windows, "search_choke_point", search("choke"))
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9],
        generate_plots=False,
    )

    assert result["success"] is True
    assert {item[0] for item in observed} == {"stall", "choke"}
    assert {item[1] for item in observed} == {"StallSearch", "ChokeSearch"}


@pytest.mark.unit
def test_initial_failure_recovers_seed_at_lower_back_pressure(monkeypatch, tmp_path):
    _empty_searches(monkeypatch)
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    pressures: list[int] = []

    def solve(_self, request):
        pressures.append(request.pressure)
        if request.pressure == 6000:
            return {"error": "not converged"}
        return _write_solved_point(request)

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve,
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        pressure_step=1000,
        max_iterations=3,
        min_choke_pressure=0,
        speed_fractions=[0.9],
        generate_plots=False,
    )

    assert pressures == [6000, 5000]
    assert result["speed_results"][0.9]["initial_seed_pressure"] == 5000
    assert result["speed_results"][0.9]["failed_points"][0]["back_pressure"] == 6000


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source_cfd", "case_name"),
    [
        ({"outlet_pressure": 6000}, "mismatched"),
        ({"outlet_pressure": 6000.5}, "fractional"),
        ({}, "unknown"),
        (None, "missing"),
    ],
)
def test_design_speed_solves_requested_pressure_when_source_pressure_does_not_match(
    monkeypatch,
    tmp_path,
    source_cfd,
    case_name,
):
    _empty_searches(monkeypatch)
    initial = tmp_path / f"{case_name}.res"
    initial.write_bytes(b"source")
    requests = []

    monkeypatch.setattr(
        step_windows,
        "run_cfx_post_only",
        lambda *_args, **_kwargs: pytest.fail(
            "unmatched or unknown source pressure must not be relabelled by post-only"
        ),
    )

    def solve(_self, request):
        requests.append(request)
        return _write_solved_point(request)

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve,
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=8000,
        base_dir=str(tmp_path / case_name),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[1.0],
        generate_plots=False,
        source_cfd=source_cfd,
    )

    assert [request.pressure for request in requests] == [8000]
    assert Path(requests[0].initial_result_file) == initial
    assert result["speed_results"][1.0]["initial_seed_pressure"] == 8000
    assert result["speed_results"][1.0]["data"][0]["BackPressure"] == 8000


@pytest.mark.unit
@pytest.mark.parametrize(
    ("max_iterations", "tolerance", "expected_status", "expected_reason"),
    [
        (3, 250, "success", "boundary_converged"),
        (2, 100, "partial", "max_iterations"),
    ],
)
def test_stall_failure_bracket_line_status_depends_on_bisection_completion(
    monkeypatch,
    tmp_path,
    max_iterations,
    tolerance,
    expected_status,
    expected_reason,
):
    initial = tmp_path / f"source-{max_iterations}.res"
    initial.write_bytes(b"source")
    monkeypatch.setattr(
        step_windows,
        "search_choke_point",
        lambda *_args, **_kwargs: SearchOutcome((), "min_pressure"),
    )

    def solve(_self, request):
        if request.pressure > 6000:
            return {"error": "not converged"}
        return _write_solved_point(request)

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve,
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / f"bisection-{max_iterations}"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        pressure_step=1000,
        max_iterations=max_iterations,
        binary_search_tolerance=tolerance,
        speed_fractions=[0.9],
        generate_plots=False,
    )

    line = result["speed_results"][0.9]
    assert line["status"] == expected_status
    assert line["stop_reasons"]["stall"] == expected_reason
    assert line["success"] is (expected_status == "success")
    assert line["usable"] is True


@pytest.mark.unit
def test_matching_published_cache_is_reused_across_run_directories(monkeypatch, tmp_path):
    _empty_searches(monkeypatch)
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    fingerprint = "a" * 64
    prior_root = tmp_path / "prior"
    prior_line = prior_root / "speed_0_9"
    prior_line.mkdir(parents=True)
    (prior_line / "7_6000.res").write_bytes(b"res")
    (prior_line / "performance_6000.txt").write_text(
        "MassFlow\tEfficiency\tPressureRatio\n2.0\t0.85\t1.5\n",
        encoding="utf-8",
    )
    (prior_line / "point_6000.json").write_text(
        json.dumps(
            step_windows._point_cache_descriptor(
                fingerprint=fingerprint,
                speed_fraction=0.9,
                rpm=19872.0,
                pressure=6000,
            )
        ),
        encoding="utf-8",
    )

    def forbidden(*_args, **_kwargs):
        pytest.fail("matching published cache must skip the CFX adapter")

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        forbidden,
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9],
        generate_plots=False,
        cache_fingerprint=fingerprint,
        resume_cache_dirs=[str(prior_root)],
    )

    assert result["cache_hits"] == 1
    assert result["actual_points"] == 1
    assert result["speed_results"][0.9]["cache_hits"] == 1
    current_line = tmp_path / "current" / "speed_0_9"
    assert (current_line / "7_6000.res").read_bytes() == b"res"
    assert (current_line / "performance_6000.txt").is_file()
    assert (current_line / "point_6000.json").is_file()

    shutil.rmtree(prior_root)
    resumed = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9],
        generate_plots=False,
        cache_fingerprint=fingerprint,
        resume_cache_dirs=[str(prior_root)],
    )

    assert resumed["cache_hits"] == 1
    assert resumed["actual_points"] == 1

    solved: list[int] = []

    def solve_changed(_self, request):
        solved.append(request.pressure)
        return _write_solved_point(request)

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve_changed,
    )
    changed = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "changed"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9],
        generate_plots=False,
        cache_fingerprint="b" * 64,
        resume_cache_dirs=[str(prior_root)],
    )

    assert solved == [6000]
    assert changed["cache_hits"] == 0


@pytest.mark.unit
def test_nonfinite_published_cache_is_rejected_before_materialization(
    monkeypatch,
    tmp_path,
):
    _empty_searches(monkeypatch)
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    fingerprint = "c" * 64
    prior_line = tmp_path / "bad-prior" / "speed_0_9"
    prior_line.mkdir(parents=True)
    (prior_line / "7_6000.res").write_bytes(b"bad-cache-res")
    (prior_line / "performance_6000.txt").write_text(
        "MassFlow\tEfficiency\tPressureRatio\nNaN\t0.85\t1.5\n",
        encoding="utf-8",
    )
    (prior_line / "point_6000.json").write_text(
        json.dumps(
            step_windows._point_cache_descriptor(
                fingerprint=fingerprint,
                speed_fraction=0.9,
                rpm=19872.0,
                pressure=6000,
            )
        ),
        encoding="utf-8",
    )
    current_line = tmp_path / "current" / "speed_0_9"
    solved: list[int] = []

    def solve(_self, request):
        assert not (current_line / "7_6000.res").exists()
        assert not (current_line / "performance_6000.txt").exists()
        assert not (current_line / "point_6000.json").exists()
        solved.append(request.pressure)
        return _write_solved_point(request)

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve,
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9],
        generate_plots=False,
        cache_fingerprint=fingerprint,
        resume_cache_dirs=[str(tmp_path / "bad-prior")],
    )

    assert solved == [6000]
    assert result["cache_hits"] == 0
    assert result["actual_points"] == 1
    assert (current_line / "point_6000.json").is_file()


@pytest.mark.unit
def test_incomplete_adapter_result_is_failed_and_never_cached(monkeypatch, tmp_path):
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")

    def solve(_self, request):
        token = step_windows.format_pressure_for_filename(request.pressure)
        work_dir = Path(request.work_dir)
        (work_dir / f"{request.case_id}_{token}.res").write_bytes(b"res")
        (work_dir / f"performance_{token}.txt").write_text(
            "MassFlow\tEfficiency\tPressureRatio\n2.0\t0.85\t1.5\n",
            encoding="utf-8",
        )
        return {
            "BackPressure": request.pressure,
            "MassFlow": 2.0,
        }

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve,
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9],
        generate_plots=False,
        cache_fingerprint="d" * 64,
    )

    line = result["speed_results"][0.9]
    assert line["status"] == "failed"
    assert line["actual_points"] == 0
    assert "Efficiency" in line["failed_points"][0]["error"]
    assert "PressureRatio" in line["failed_points"][0]["error"]
    assert not (tmp_path / "current" / "speed_0_9" / "point_6000.json").exists()


@pytest.mark.unit
def test_one_successful_line_does_not_generate_combined_outputs(monkeypatch, tmp_path):
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    monkeypatch.setattr(
        step_windows,
        "run_cfx_post_only",
        lambda *_args, **_kwargs: _point(6000),
    )
    _empty_searches(monkeypatch)

    def solve(_self, _request):
        return {"error": "not converged"}

    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        solve,
    )
    monkeypatch.setattr(
        step_windows,
        "save_multi_speed_csv",
        lambda *_args, **_kwargs: pytest.fail("only one successful line"),
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[1.0, 0.9],
        generate_plots=False,
        source_cfd={"outlet_pressure": 6000},
    )

    assert result["status"] == "partial"
    assert result["successful_lines"] == 1
    assert result["failed_lines"] == 1
    assert result["multi_speed_csv"] is None
    assert result["multi_speed_plot"] is None


@pytest.mark.unit
def test_line_output_failure_is_isolated_and_later_result_remains_publishable(
    monkeypatch,
    tmp_path,
):
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    monkeypatch.setattr(
        step_windows,
        "run_cfx_post_only",
        lambda *_args, **_kwargs: _point(6000),
    )
    _empty_searches(monkeypatch)
    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        lambda _self, request: _write_solved_point(request),
    )
    real_save_csv = step_windows.save_csv

    def flaky_save_csv(data, case_id, output_dir, speed_frac=1.0):
        if speed_frac == 0.9:
            raise OSError("simulated second-line CSV failure")
        return real_save_csv(data, case_id, output_dir, speed_frac)

    monkeypatch.setattr(step_windows, "save_csv", flaky_save_csv)
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[1.0, 0.9],
        generate_plots=False,
        source_cfd={"outlet_pressure": 6000},
    )

    assert result["status"] == "partial"
    assert result["successful_lines"] == 1
    assert result["partial_lines"] == 1
    assert result["failed_lines"] == 0
    assert result["speed_results"][1.0]["csv_file"]
    partial = result["speed_results"][0.9]
    assert partial["status"] == "partial"
    assert partial["usable"] is True
    assert partial["csv_file"] is None
    assert partial["txt_file"]
    assert partial["stop_reasons"]["output"] == "artifact_write_failed"
    assert "simulated second-line CSV failure" in result["output_warnings"][0]
    assert result["multi_speed_csv"] is None


@pytest.mark.unit
def test_cancelled_map_records_every_unstarted_speed_line(monkeypatch, tmp_path):
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    monkeypatch.setattr(
        step_windows,
        "run_cfx_post_only",
        lambda *_args, **_kwargs: _point(6000),
    )
    _empty_searches(monkeypatch)
    stop_event = threading.Event()

    def progress(event, _payload):
        if event == "speed_complete":
            stop_event.set()

    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[1.0, 0.9, 0.8],
        generate_plots=False,
        progress_callback=progress,
        stop_event=stop_event,
        source_cfd={"outlet_pressure": 6000},
    )

    assert result["status"] == "partial"
    assert result["successful_lines"] == 1
    assert result["cancelled_lines"] == 2
    assert result["failed_lines"] == 0
    assert list(result["speed_results"]) == [1.0, 0.9, 0.8]
    for fraction in (0.9, 0.8):
        line = result["speed_results"][fraction]
        assert line["status"] == "cancelled"
        assert line["actual_points"] == 0
        assert line["stop_reasons"] == {"execution": "stopped_before_start"}
    manifest = json.loads(Path(result["manifest_file"]).read_text(encoding="utf-8"))
    assert [line["status"] for line in manifest["lines"]] == [
        "success",
        "cancelled",
        "cancelled",
    ]


@pytest.mark.unit
def test_cancel_after_seed_returns_resumable_partial_payload(monkeypatch, tmp_path):
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    stop_event = threading.Event()
    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        lambda _self, request: _write_solved_point(request),
    )

    def stopped_search(*_args, **_kwargs):
        stop_event.set()
        return SearchOutcome((), "stopped")

    monkeypatch.setattr(step_windows, "search_stall_point", stopped_search)
    monkeypatch.setattr(step_windows, "search_choke_point", stopped_search)
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9],
        generate_plots=False,
        stop_event=stop_event,
    )

    assert result["status"] == "partial"
    assert result["interrupted"] is True
    assert result["resume_available"] is True
    assert result["actual_points"] == 1


@pytest.mark.unit
def test_partial_line_is_usable_but_not_counted_or_merged_as_full_success(
    monkeypatch,
    tmp_path,
):
    initial = tmp_path / "source.res"
    initial.write_bytes(b"source")
    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        lambda _self, request: _write_solved_point(request),
    )
    stall_calls = 0

    def stall(*_args, **_kwargs):
        nonlocal stall_calls
        stall_calls += 1
        reason = "solve_failure" if stall_calls == 1 else "max_pressure"
        return SearchOutcome((), reason)

    monkeypatch.setattr(step_windows, "search_stall_point", stall)
    monkeypatch.setattr(
        step_windows,
        "search_choke_point",
        lambda *_args, **_kwargs: SearchOutcome((), "min_pressure"),
    )
    monkeypatch.setattr(
        step_windows,
        "save_multi_speed_csv",
        lambda *_args, **_kwargs: pytest.fail("partial lines must not be merged"),
    )
    result = step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path / "current"),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        max_iterations=1,
        speed_fractions=[0.9, 0.8],
        generate_plots=False,
    )

    assert result["status"] == "partial"
    assert result["successful_lines"] == 1
    assert result["partial_lines"] == 1
    assert result["failed_lines"] == 0
    assert result["speed_results"][0.9]["success"] is False
    assert result["speed_results"][0.9]["usable"] is True
    assert result["multi_speed_csv"] is None
