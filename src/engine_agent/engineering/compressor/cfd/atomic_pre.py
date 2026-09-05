"""Compatibility entry points for centrifugal NUMECA and CFX-Pre jobs."""

from __future__ import annotations

import os
from pathlib import Path

from .adapter import CfxRunner, cfx_pre_error_detail
from .atomic_numeca import render_autogrid_script
from .centrifugal import render_cfx_pre_session
from ..context import current_compressor_runtime


class CfxPreExecutionError(RuntimeError):
    def __init__(self, case_id: int, detail: str) -> None:
        self.case_id = case_id
        self.detail = detail
        super().__init__(f"Case {case_id} CFX-Pre failed: {detail}")


def create_numeca_script(
    case_id: int,
    script_path: str,
    mesh_output_path: str,
    *,
    project_file: str | os.PathLike[str] | None = None,
    geometry_file: str | os.PathLike[str] | None = None,
) -> None:
    runtime = current_compressor_runtime()
    project = project_file or runtime.settings.environment_value("ENGINE_AGENT_NUMECA_PROJECT")
    geometry = geometry_file or runtime.paths.find_existing(
        "geometry", f"folder_{case_id}", f"{case_id}.geomTurbo"
    )
    if not project or not geometry:
        raise ValueError("a private same-name TRB and geomTurbo pair is required")
    target = Path(script_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        render_autogrid_script(project, geometry, mesh_output_path), encoding="utf-8"
    )


def create_cfx_pre_file(
    template_file: Path,
    output_file: Path,
    mesh_file: Path,
    def_file: Path,
    outlet_pressure: float,
    *,
    max_iterations: int,
    turbulence_model: str,
) -> None:
    """Write a mesh-replacement PRE session; physics comes from private CCL."""

    del outlet_pressure, max_iterations, turbulence_model
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text(
        render_cfx_pre_session(template_file, mesh_file, def_file), encoding="utf-8"
    )


def run_cfx_pre(
    pre_file: Path,
    cfx_exe: str,
    error_log: str,
    case_id: int,
    expected_def_file: Path | None = None,
) -> bool:
    runtime = current_compressor_runtime()
    result = CfxRunner(
        command_runner=runtime.command_runner,
        timeout_seconds=runtime.settings.geometry_timeout_seconds,
    ).run_pre(
        cfx_exe,
        pre_file,
        cwd=pre_file.parent,
        expected_outputs=(() if expected_def_file is None else (expected_def_file,)),
    )
    detail = cfx_pre_error_detail(result)
    if result.succeeded and not detail:
        return True
    if expected_def_file is not None:
        try:
            Path(expected_def_file).unlink()
        except FileNotFoundError:
            pass
    message = detail or result.stderr.strip() or result.launch_error or "CFX-Pre failed"
    Path(error_log).parent.mkdir(parents=True, exist_ok=True)
    with Path(error_log).open("a", encoding="utf-8") as stream:
        stream.write(f"Case {case_id} CFX-Pre failed: {message}\n")
    raise CfxPreExecutionError(case_id, message)


__all__ = [
    "CfxPreExecutionError",
    "create_cfx_pre_file",
    "create_numeca_script",
    "run_cfx_pre",
]
