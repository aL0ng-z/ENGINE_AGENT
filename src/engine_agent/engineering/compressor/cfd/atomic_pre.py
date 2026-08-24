"""Atomic NUMECA/CFX-Pre file and solver operations."""

from __future__ import annotations

import os
from pathlib import Path

from engine_agent.engineering.compressor.cfd.adapter import CfxRunner, cfx_pre_error_detail
from engine_agent.engineering.compressor.cfd.atomic_numeca import render_autogrid_script
from engine_agent.engineering.compressor.cfd.solver_settings import (
    inject_cfx_pre_solver_settings,
)
from engine_agent.engineering.compressor.context import current_compressor_runtime


class CfxPreExecutionError(RuntimeError):
    """Raised when one CFX-Pre command does not produce a valid definition."""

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
    """Write one NUMECA AutoGrid script."""

    runtime = current_compressor_runtime()
    configured_project = project_file or runtime.settings.environment_value(
        "ENGINE_AGENT_NUMECA_PROJECT"
    )
    if not configured_project:
        raise ValueError("project_file is required (or set ENGINE_AGENT_NUMECA_PROJECT)")
    configured_geometry = geometry_file or runtime.paths.find_existing(
        "geometry", f"folder_{case_id}", f"{case_id}.geomTurbo"
    )
    if configured_geometry is None:
        raise FileNotFoundError(
            f"No geometry found for case {case_id}; pass geometry_file explicitly"
        )
    script_content = render_autogrid_script(
        configured_project,
        configured_geometry,
        mesh_output_path,
    )
    os.makedirs(os.path.dirname(script_path), exist_ok=True)
    with open(script_path, "w") as stream:
        stream.write(script_content)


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
    """Render one CFX-Pre command file from the legacy template."""

    with open(template_file, "r", encoding="utf-8") as stream:
        content = stream.read()
    content = content.replace(
        "gtmImport filename=E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/1.cgns",
        f"gtmImport filename={mesh_file.as_posix()}",
    )
    content = content.replace(
        "Relative Pressure = 6000 [Pa]",
        f"Relative Pressure = {outlet_pressure} [Pa]",
    )
    content = content.replace(
        "E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/0_4000.def",
        def_file.as_posix(),
    )
    content = inject_cfx_pre_solver_settings(
        content,
        definition_file=def_file.as_posix(),
        max_iterations=max_iterations,
        turbulence_model=turbulence_model,
    )
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w", encoding="utf-8") as stream:
        stream.write(content)


def run_cfx_pre(
    pre_file: Path,
    cfx_exe: str,
    error_log: str,
    case_id: int,
    expected_def_file: Path | None = None,
) -> bool:
    """Run one CFX-Pre command or raise with its concrete failure detail."""

    runtime = current_compressor_runtime()
    print(f"[Case {case_id}] Starting CFX-Pre")
    expected_outputs = () if expected_def_file is None else (expected_def_file,)
    result = CfxRunner(
        command_runner=runtime.command_runner,
        timeout_seconds=runtime.settings.command_timeout_seconds,
    ).run_pre(
        cfx_exe,
        pre_file,
        cwd=pre_file.parent,
        expected_outputs=expected_outputs,
    )
    reported_error = cfx_pre_error_detail(result)
    if result.succeeded and not reported_error:
        print(f"[Case {case_id}] CFX-Pre completed")
        return True

    if expected_def_file is not None:
        try:
            expected_def_file.unlink(missing_ok=True)
        except OSError as exc:
            print(f"[Case {case_id}] Could not remove invalid definition: {exc}")

    if reported_error:
        detail = reported_error
    elif result.timed_out:
        detail = "timeout"
    else:
        detail = (
            result.launch_error
            or result.stderr.strip()
            or (
                "missing output: " + ", ".join(map(str, result.missing_outputs))
                if result.missing_outputs
                else f"exit code {result.returncode}"
            )
        )
    print(f"[Case {case_id}] CFX-Pre failed: {detail}")
    with open(error_log, "a", encoding="utf-8") as stream:
        stream.write(f"Case {case_id} CFX-Pre failed: {detail}\n")
    raise CfxPreExecutionError(case_id, detail)


__all__ = [
    "CfxPreExecutionError",
    "create_cfx_pre_file",
    "create_numeca_script",
    "run_cfx_pre",
]
