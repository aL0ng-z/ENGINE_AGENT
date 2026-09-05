from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.contracts import (
    BLADE_22D_BASELINE,
    BLADE_22D_PARAM_NAMES,
)
from engine_agent.engineering.compressor.geometry import atomic as geometry
from engine_agent.engineering.compressor.geometry import step as geometry_steps
from engine_agent.platform import CommandResult, Settings


def _section_template() -> dict:
    return {
        "angle_in_metal": 0.0,
        "angle_out_metal": 0.0,
        "stack_offset_y": 0.0,
        "thickness": {
            "max_thickness": 0.0,
            "max_thick_pos": 0.0,
            "rcir_LE": 0.0,
            "rcir_TE": 0.0,
        },
        "camber": {
            "angle_in_metal": 0.0,
            "angle_out_metal": 0.0,
            "coefficient": [0.0, 0.0, 0.0, 0.0, 0.0],
        },
    }


def _prepare_geometry_assets(runtime) -> Path:
    assets = Path(runtime.paths.geometry_asset_dir)
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "blade3d_cen.exe").write_bytes(b"test executable")
    (assets / "design_para2d_span.json").write_text(
        json.dumps([_section_template(), _section_template()]), encoding="utf-8"
    )
    return assets


@pytest.fixture
def bound_runtime(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="geometry-exe",
        task_id="task_20260825_130000_geometry",
    )
    _prepare_geometry_assets(runtime)
    with runtime.bind(context):
        yield runtime


def _completed(
    spec,
    returncode: int | None = 0,
    stdout: str = "",
    stderr: str = "",
    *,
    timed_out: bool = False,
) -> CommandResult:
    return CommandResult(
        argv=tuple(spec.argv),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        duration_seconds=0.0,
        timed_out=timed_out,
    )


def _complete_geomturbo_text() -> str:
    return "\n".join(
        (
            "NAME imp_main",
            "NAME imp_spl",
            "NAME diff_rad",
            "NAME diff_ax",
            "NAME hub",
            "NAME shroud",
        )
    )


def test_blade3d_cen_command_generates_complete_geometry_bundle(
    tmp_path, bound_runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured = []

    def run(spec):
        captured.append(spec)
        case_dir = Path(spec.cwd).parent / "case"
        (case_dir / "WP100_impeller_1.geomTurbo").write_text(
            _complete_geomturbo_text(), encoding="utf-8"
        )
        return _completed(spec, stdout="generated")

    monkeypatch.setattr(bound_runtime.command_runner, "run", run)
    result = geometry_steps.generate_geometry_from_params(
        list(BLADE_22D_BASELINE), "baseline"
    )

    assert result["status"] == "success"
    assert Path(result["geomturbo_file"]).is_file()
    assert Path(result["params_json"]).is_file()
    assert Path(result["dat_file"]).is_file()
    assert len(captured) == 1
    assert Path(captured[0].argv[0]).name == "blade3d_cen.exe"
    assert captured[0].timeout == bound_runtime.settings.geometry_timeout_seconds


def test_blade3d_cen_failure_preserves_command_diagnostics(
    bound_runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        bound_runtime.command_runner,
        "run",
        lambda spec: _completed(
            spec,
            returncode=3,
            stdout="parameterization failed",
            stderr="invalid section",
        ),
    )

    result = geometry_steps.generate_geometry_from_params(
        list(BLADE_22D_BASELINE), "failed"
    )

    assert result["status"] == "error"
    assert "code 3" in result["message"]
    assert "parameterization failed" in result["message"]
    assert "invalid section" in result["message"]


def test_blade3d_cen_timeout_is_reported(
    bound_runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        bound_runtime.command_runner,
        "run",
        lambda spec: _completed(spec, returncode=None, timed_out=True),
    )

    result = geometry_steps.generate_geometry_from_params(
        list(BLADE_22D_BASELINE), "timeout"
    )

    assert result["status"] == "error"
    assert "exceeded" in result["message"]


def test_parameter_contract_contains_only_hub_and_tip_sections() -> None:
    spans = {
        int(name.removeprefix("span=").split(".", 1)[0])
        for name in BLADE_22D_PARAM_NAMES
    }

    assert spans == {0, 1}
    assert sum(name.startswith("span=0.") for name in BLADE_22D_PARAM_NAMES) == 11
    assert sum(name.startswith("span=1.") for name in BLADE_22D_PARAM_NAMES) == 11


def test_empty_parameter_csv_has_explicit_error(tmp_path) -> None:
    csv_path = tmp_path / "empty.csv"
    csv_path.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="empty"):
        geometry.get_csv_scheme_count(str(csv_path))
