from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import matplotlib
from matplotlib.figure import Figure
import pytest

from engine_agent.engineering.compressor.characteristic import artifacts
from engine_agent.engineering.compressor.characteristic import service
from engine_agent.engineering.compressor.characteristic import stage
from engine_agent.engineering.compressor.characteristic import step_windows
from engine_agent.engineering.compressor.component import build_compressor_runtime
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.tooling import ExecutionContext, RunContext

SAMPLE_DATA = [
    {
        "BackPressure": 5000,
        "MassFlow": 2.2,
        "PressureRatio": 1.42,
        "Efficiency": 0.84,
    },
    {
        "BackPressure": 6000,
        "MassFlow": 2.0,
        "PressureRatio": 1.50,
        "Efficiency": 0.86,
    },
]


def _stub_characteristic_search(monkeypatch: pytest.MonkeyPatch) -> None:
    def post_only(_result_file, pressure, *_args, **_kwargs):
        return {
            "BackPressure": pressure,
            "MassFlow": 2.0,
            "PressureRatio": 1.5,
            "Efficiency": 0.86,
        }

    monkeypatch.setattr(step_windows, "run_cfx_post_only", post_only)
    monkeypatch.setattr(
        step_windows,
        "run_cfx_characteristic_solve_post",
        lambda _case_id, pressure, *_args, **_kwargs: {
            "BackPressure": pressure,
            "MassFlow": 2.0,
            "PressureRatio": 1.5,
            "Efficiency": 0.86,
        },
    )
    monkeypatch.setattr(
        step_windows.WindowsCFXCharacteristicAdapter,
        "solve_point",
        lambda _self, request: {
            "BackPressure": request.pressure,
            "MassFlow": 2.0,
            "PressureRatio": 1.5,
            "Efficiency": 0.86,
        },
    )
    monkeypatch.setattr(step_windows, "search_stall_point", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(step_windows, "search_choke_point", lambda *_args, **_kwargs: [])


def _run_step(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    speed_fractions: list[float],
    generate_plots: bool,
) -> dict:
    _stub_characteristic_search(monkeypatch)
    initial_result = tmp_path / "initial.res"
    initial_result.write_bytes(b"result")
    return step_windows.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir=str(tmp_path),
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path=str(initial_result),
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        speed_fractions=speed_fractions,
        generate_plots=generate_plots,
    )


@pytest.mark.unit
def test_artifact_plots_use_agg_and_generate_png_only(monkeypatch, tmp_path):
    monkeypatch.setitem(artifacts.plt.rcParams, "savefig.dpi", 72)

    single = Path(artifacts.plot_characteristics(SAMPLE_DATA, 7, str(tmp_path)))
    combined = Path(
        artifacts.plot_multi_speed_characteristics(
            {1.0: SAMPLE_DATA, 0.9: SAMPLE_DATA},
            7,
            str(tmp_path),
        )
    )

    assert "agg" in matplotlib.get_backend().lower()
    assert single.suffix == combined.suffix == ".png"
    assert single.is_file() and combined.is_file()
    assert list(tmp_path.rglob("*.pdf")) == []


@pytest.mark.unit
def test_artifact_plot_closes_figure_when_save_fails(monkeypatch, tmp_path):
    before = set(artifacts.plt.get_fignums())

    def fail_save(_figure, *_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Figure, "savefig", fail_save)
    with pytest.raises(OSError, match="disk full"):
        artifacts.plot_characteristics(SAMPLE_DATA, 7, str(tmp_path))

    assert set(artifacts.plt.get_fignums()) == before


@pytest.mark.unit
def test_generate_plots_false_skips_all_plotting_but_keeps_csv_and_txt(monkeypatch, tmp_path):
    def forbidden(*_args, **_kwargs):
        pytest.fail("generate_plots=False must not call a plotting function")

    monkeypatch.setattr(step_windows, "plot_characteristics", forbidden)
    monkeypatch.setattr(step_windows, "plot_multi_speed_characteristics", forbidden)

    result = _run_step(
        monkeypatch,
        tmp_path,
        speed_fractions=[1.0, 0.9],
        generate_plots=False,
    )

    assert result["success"] is True
    assert result["plot_warnings"] == []
    assert result["multi_speed_plot"] is None
    assert Path(result["multi_speed_csv"]).is_file()
    for speed_result in result["speed_results"].values():
        assert speed_result["plot_file"] is None
        assert Path(speed_result["csv_file"]).is_file()
        assert Path(speed_result["txt_file"]).is_file()
    assert list(tmp_path.rglob("*.png")) == []
    assert list(tmp_path.rglob("*.pdf")) == []


@pytest.mark.unit
def test_plot_failures_accumulate_warnings_without_losing_calculation(monkeypatch, tmp_path):
    def fail_single(*_args, **_kwargs):
        raise RuntimeError("single plot failed")

    def fail_combined(*_args, **_kwargs):
        raise RuntimeError("combined plot failed")

    monkeypatch.setattr(step_windows, "plot_characteristics", fail_single)
    monkeypatch.setattr(step_windows, "plot_multi_speed_characteristics", fail_combined)

    result = _run_step(
        monkeypatch,
        tmp_path,
        speed_fractions=[1.0, 0.9],
        generate_plots=True,
    )

    assert result["success"] is True
    assert len(result["plot_warnings"]) == 3
    assert sum("single plot failed" in warning for warning in result["plot_warnings"]) == 2
    assert any("combined plot failed" in warning for warning in result["plot_warnings"])
    assert result["multi_speed_plot"] is None
    assert Path(result["multi_speed_csv"]).is_file()
    assert all(item["plot_file"] is None for item in result["speed_results"].values())
    assert all(Path(item["csv_file"]).is_file() for item in result["speed_results"].values())
    assert list(tmp_path.rglob("*.pdf")) == []


@pytest.mark.unit
def test_one_off_design_speed_is_single_speed_mode(monkeypatch, tmp_path):
    def single_plot(_data, case_id, base_dir):
        output = Path(base_dir) / f"characteristic_line_{case_id}.png"
        output.write_bytes(b"png")
        return str(output)

    def forbidden(*_args, **_kwargs):
        pytest.fail("one requested speed must not generate merged outputs")

    monkeypatch.setattr(step_windows, "plot_characteristics", single_plot)
    monkeypatch.setattr(step_windows, "plot_multi_speed_characteristics", forbidden)
    monkeypatch.setattr(step_windows, "save_multi_speed_csv", forbidden)

    result = _run_step(
        monkeypatch,
        tmp_path,
        speed_fractions=[0.9],
        generate_plots=True,
    )

    assert result["success"] is True
    assert result["multi_speed_plot"] is None
    assert result["multi_speed_csv"] is None
    assert Path(result["speed_results"][0.9]["plot_file"]).suffix == ".png"


@pytest.mark.unit
def test_stage_forwards_generate_plots_to_formal_step(monkeypatch):
    captured = {}

    def fake_step(**kwargs):
        captured.update(kwargs)
        return {"success": True}

    monkeypatch.setattr(step_windows, "calculate_full_characteristic_line", fake_step)
    result = stage.calculate_full_characteristic_line(
        case_id=7,
        initial_pressure=6000,
        base_dir="work",
        ccl_template_path="template.ccl",
        def_file_path="case.def",
        initial_res_path="initial.res",
        solver_exe="cfx5solve",
        cfx_post_exe="cfx5post",
        generate_plots=False,
    )

    assert result == {"success": True}
    assert captured["generate_plots"] is False


def _runtime(tmp_path: Path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    return build_compressor_runtime(settings, RuntimePaths.from_settings(settings))


@pytest.mark.unit
def test_ccl_fallback_prefers_trusted_name_then_newest_file(tmp_path):
    root = tmp_path / "published"
    root.mkdir()
    named = root / "liansuan1.ccl"
    newest = root / "newest.ccl"
    named.write_text("named", encoding="utf-8")
    newest.write_text("newest", encoding="utf-8")
    os.utime(named, (1, 1))
    os.utime(newest, (2, 2))

    assert Path(service._find_ccl_template(root)) == named

    named.unlink()
    assert Path(service._find_ccl_template(root)) == newest


@pytest.mark.unit
def test_managed_service_uses_published_cfd_manifest_and_newest_recursive_inputs(
    monkeypatch, tmp_path
):
    runtime = _runtime(tmp_path)
    task_id = "task_20260722_120000"
    published = tmp_path / "published-cfd"
    old_dir = published / "old"
    new_dir = published / "nested" / "new"
    old_dir.mkdir(parents=True)
    new_dir.mkdir(parents=True)
    old_def = old_dir / "old.def"
    old_res = old_dir / "old.res"
    new_def = new_dir / "scheme2_v4_7350.def"
    new_res = new_dir / "scheme2_v4_7350.res"
    for path in (old_def, old_res, new_def, new_res):
        path.write_bytes(b"cfd")
    os.utime(old_def, (1, 1))
    os.utime(old_res, (1, 1))
    os.utime(new_def, (2, 2))
    os.utime(new_res, (2, 2))
    (published / "fallback.ccl").write_text("fallback", encoding="utf-8")

    seed_dir = tmp_path / "trusted-seed"
    seed_dir.mkdir()
    trusted_ccl = seed_dir / "liansuan1.ccl"
    trusted_ccl.write_text("trusted", encoding="utf-8")
    characteristic_dir = tmp_path / "characteristic"
    characteristic_dir.mkdir()
    manifest_calls = []

    def local_scan_forbidden(*_args, **_kwargs):
        pytest.fail("managed characteristic service must not scan local CFD directories")

    fake_paths = SimpleNamespace(
        get_versioned_characteristic_dir=lambda *_args: str(characteristic_dir),
        find_successful_cfd_result=lambda *args: manifest_calls.append(args) or (str(published), 4),
        get_versioned_cfd_dir=local_scan_forbidden,
        get_versioned_cfd_solve_dir=local_scan_forbidden,
    )
    monkeypatch.setattr(service, "VersionedPaths", fake_paths)
    monkeypatch.setattr(
        service,
        "CFDPaths",
        SimpleNamespace(
            CFD_DEPENDENT_DIR=str(seed_dir),
            CFX_SOLVE_EXE="cfx5solve",
            CFX_POST_EXE="cfx5post",
        ),
    )

    captured = {}
    stop_states: list[bool] = []

    def fake_stage(**kwargs):
        captured.update(kwargs)
        stop_states.append(kwargs["stop_event"].is_set())
        if len(stop_states) == 1:
            assert runtime.simulation_controller.request_stop("session-1", 2) == 1
            assert kwargs["stop_event"].is_set() is True
        return {
            "success": True,
            "speed_results": {1.0: {"success": True}},
            "surge_margin": 12.5,
            "multi_speed_plot": None,
            "multi_speed_csv": "combined.csv",
            "plot_warnings": ["single plot failed"],
        }

    monkeypatch.setattr(stage, "calculate_full_characteristic_line", fake_stage)
    execution = ExecutionContext(
        session_id="session-1",
        execution_id="execution-1",
        turn_id="turn-1",
        run_context=RunContext(
            run_id="r_0000000000000001",
            design_task_id=task_id,
            scheme_index=2,
            design_version=4,
            attempt=1,
        ),
        metadata={"run_manager": object()},
    )

    with runtime.bind(execution):
        result = service.characteristic_line_tool(
            scheme_index=2,
            mode="map",
            speed_fractions="1.0,0.9",
            initial_pressure=6100,
            initial_back_pressure=6500,
            design_angular_velocity=22080,
            design_speed_rpm=24000,
            binary_search_tolerance=50,
            generate_plots=False,
        )

    assert manifest_calls == [(task_id, 2, 4)]
    assert Path(captured["def_file_path"]) == new_def
    assert Path(captured["initial_res_path"]) == new_res
    assert Path(captured["ccl_template_path"]) == trusted_ccl
    assert captured["generate_plots"] is False
    assert captured["initial_pressure"] == 6500
    assert captured["design_angular_velocity"] == 24000
    assert captured["binary_search_tolerance"] == 50
    assert captured["partition"] == runtime.settings.cfx_solve_partitions
    assert captured["execution_plan"]["planned_speeds"] == [1.0, 0.9]
    assert captured["execution_plan"]["max_case_budget"] > 0
    assert result["status"] == "success"
    assert result["characteristic_dir"] == str(characteristic_dir)
    assert result["plot_warnings"] == ["single plot failed"]
    assert "1 项绘图警告" in result["message"]

    captured.clear()
    with runtime.bind(execution):
        fallback_result = service.characteristic_line_tool(scheme_index=2)

    assert fallback_result["status"] == "success"
    assert captured["initial_pressure"] == 7350
    assert fallback_result["parameters"]["initial_back_pressure"] == 7350
    assert stop_states == [False, False]
    assert runtime.simulation_controller.request_stop("session-1", 2) == 0


@pytest.mark.unit
def test_managed_service_failure_does_not_fallback_or_expose_absolute_path(monkeypatch, tmp_path):
    runtime = _runtime(tmp_path)
    task_id = "task_20260722_130000"
    characteristic_dir = tmp_path / "empty-characteristic"

    def local_scan_forbidden(*_args, **_kwargs):
        pytest.fail("managed characteristic service must not scan its new solve directory")

    fake_paths = SimpleNamespace(
        get_versioned_characteristic_dir=lambda *_args: str(characteristic_dir),
        find_successful_cfd_result=lambda *_args: None,
        get_versioned_cfd_dir=local_scan_forbidden,
        get_versioned_cfd_solve_dir=local_scan_forbidden,
    )
    monkeypatch.setattr(service, "VersionedPaths", fake_paths)
    execution = ExecutionContext(
        session_id="session-1",
        execution_id="execution-1",
        turn_id="turn-1",
        run_context=RunContext(
            run_id="r_0000000000000002",
            design_task_id=task_id,
            scheme_index=1,
            design_version=3,
            attempt=1,
        ),
        metadata={"run_manager": object()},
    )

    with runtime.bind(execution):
        result = service.characteristic_line_tool(scheme_index=1)

    assert {
        "status",
        "scheme_index",
        "version",
        "task_id",
        "characteristic_dir",
        "speed_results",
        "surge_margin",
        "multi_speed_plot",
        "multi_speed_csv",
        "plot_warnings",
        "completed_steps",
        "message",
    }.issubset(result)
    assert result["status"] == "error"
    assert result["characteristic_dir"] is None
    assert str(tmp_path) not in repr(result)
