from __future__ import annotations

import platform

from pandas.errors import EmptyDataError
import pytest

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.geometry import atomic as geometry
from engine_agent.engineering.compressor.geometry import step as geometry_steps
from engine_agent.platform import CommandResult, Settings


@pytest.fixture(autouse=True)
def _windows_exe_environment(monkeypatch: pytest.MonkeyPatch, tmp_path):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="geometry-exe",
        task_id="task_20260720_130000_geometry",
    )
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    with runtime.bind(context):
        yield runtime


def _completed(spec, returncode: int = 0, stdout: str = "", stderr: str = ""):
    return CommandResult(
        argv=tuple(spec.argv),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        duration_seconds=0.0,
    )


def _patch_command(monkeypatch: pytest.MonkeyPatch, callback) -> None:
    runner = geometry.current_compressor_runtime().command_runner
    monkeypatch.setattr(runner, "run", callback)


def test_zero_exit_without_bladein_dat_reports_exe_output(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "folder_1").mkdir()
    _patch_command(
        monkeypatch,
        lambda spec: _completed(spec, stdout="NX initialization failed"),
    )

    with pytest.raises(geometry.GeometryExecutableError) as raised:
        geometry.run_exe_file_single(str(tmp_path), "folder_1")

    assert raised.value.subfolder == "folder_1"
    assert "BladeIn" in raised.value.detail
    assert "NX initialization failed" in raised.value.detail


def test_zero_exit_with_bladein_dat_succeeds(tmp_path, monkeypatch: pytest.MonkeyPatch):
    workdir = tmp_path / "folder_1"
    workdir.mkdir()
    (workdir / "1_BladeIn_SM.dat").write_text("geometry", encoding="utf-8")
    (workdir / "1.prt").write_text("part", encoding="utf-8")
    _patch_command(monkeypatch, lambda spec: _completed(spec))

    subfolder, error, warning = geometry.run_exe_file_single(str(tmp_path), "folder_1")

    assert (subfolder, error, warning) == ("folder_1", None, None)


def test_nonzero_exit_error_includes_exe_output(tmp_path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "folder_1").mkdir()
    _patch_command(
        monkeypatch,
        lambda spec: _completed(spec, returncode=3, stdout="fatal template error"),
    )

    with pytest.raises(geometry.GeometryExecutableError) as raised:
        geometry.run_exe_file_single(str(tmp_path), "folder_1")

    assert "fatal template error" in raised.value.detail


def test_non_windows_without_wine_raises_explicit_error(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    (tmp_path / "folder_1").mkdir()
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(geometry.shutil, "which", lambda _name: None)

    with pytest.raises(geometry.GeometryExecutableError, match="Wine"):
        geometry.run_exe_file_single(str(tmp_path), "folder_1")


def test_nonzero_exit_with_bladein_dat_is_warning(tmp_path, monkeypatch: pytest.MonkeyPatch):
    workdir = tmp_path / "folder_1"
    workdir.mkdir()
    (workdir / "1_BladeIn.dat").write_text("geometry", encoding="utf-8")
    _patch_command(
        monkeypatch,
        lambda spec: _completed(
            spec,
            returncode=3765269347,
            stdout="System.Runtime.InteropServices.SEHException",
        ),
    )

    _, error, warning = geometry.run_exe_file_single(str(tmp_path), "folder_1")

    assert error is None
    assert warning is not None
    assert "BladeIn DAT" in warning
    assert "PRT" in warning


def test_zero_exit_with_bladein_dat_but_no_prt_is_warning(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    workdir = tmp_path / "folder_1"
    workdir.mkdir()
    (workdir / "1_BladeIn.dat").write_text("geometry", encoding="utf-8")
    _patch_command(monkeypatch, lambda spec: _completed(spec))

    _, error, warning = geometry.run_exe_file_single(str(tmp_path), "folder_1")

    assert error is None
    assert warning is not None
    assert "PRT" in warning


def test_sequential_errors_carry_detail_and_write_report(tmp_path, monkeypatch):
    (tmp_path / "folder_1").mkdir()
    _patch_command(
        monkeypatch,
        lambda spec: _completed(spec, stdout="NX initialization failed"),
    )

    errors, warnings = geometry_steps.run_exe_sequentially(str(tmp_path), ["folder_1"])

    assert len(errors) == 1
    assert warnings == []
    assert errors[0].startswith("folder_1: ")
    assert "NX initialization failed" in errors[0]
    report = (tmp_path / "shape_errors.txt").read_text(encoding="utf-8")
    assert "NX initialization failed" in report


def test_sequential_prt_failures_write_warning_report(tmp_path, monkeypatch):
    workdir = tmp_path / "folder_1"
    workdir.mkdir()
    (workdir / "1_BladeIn.dat").write_text("geometry", encoding="utf-8")
    _patch_command(
        monkeypatch,
        lambda spec: _completed(spec, returncode=3, stdout="PRT stitching failed"),
    )

    errors, warnings = geometry_steps.run_exe_sequentially(str(tmp_path), ["folder_1"])

    assert errors == []
    assert len(warnings) == 1
    assert not (tmp_path / "shape_errors.txt").exists()
    report = (tmp_path / "shape_warnings.txt").read_text(encoding="utf-8")
    assert "PRT stitching failed" in report


def test_csv_scheme_count_propagates_parse_failure(tmp_path):
    csv_path = tmp_path / "empty.csv"
    csv_path.write_text("", encoding="utf-8")

    with pytest.raises(EmptyDataError):
        geometry.get_csv_scheme_count(str(csv_path))
