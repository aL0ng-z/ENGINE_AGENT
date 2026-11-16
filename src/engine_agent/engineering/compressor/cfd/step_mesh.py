"""Rerunnable NUMECA mesh and CFX-Pre step for the centrifugal compressor."""

from __future__ import annotations

import platform
import shutil
from pathlib import Path
from typing import Any

from engine_agent.platform.process import CommandSpec

from ..context import current_compressor_runtime
from ..geometry.status import is_geomturbo_based_on_cfx_seed
from ..paths import current_cfd_paths as CFDPaths
from ..paths import current_versioned_paths as VersionedPaths
from .adapter import CfxRunner, cfx_pre_error_detail
from .centrifugal import (
    read_centrifugal_ccl_config,
    render_autogrid_script,
    render_centrifugal_ccl,
    render_cfx_pre_session,
)
from .step_support import _report_progress, step_scope
from .solver_settings import apply_cfx_solver_settings, resolve_iteration_limits


def _case_directories(
    task_timestamp: str,
    scheme_index: int,
    task_id: str | None,
    version: int | None,
) -> tuple[Path, Path]:
    if task_id is not None and version is not None:
        mesh = Path(
            VersionedPaths.get_versioned_cfd_mesh_dir(task_id, scheme_index, version)
        )
        solve = Path(
            VersionedPaths.get_versioned_cfd_solve_dir(task_id, scheme_index, version)
        )
    else:
        CFDPaths.ensure_dirs(task_timestamp, scheme_index)
        mesh = Path(CFDPaths.get_mesh_dir(task_timestamp))
        solve = Path(CFDPaths.get_solve_dir(task_timestamp))
    mesh.mkdir(parents=True, exist_ok=True)
    solve.mkdir(parents=True, exist_ok=True)
    return mesh.resolve(), solve.resolve()


def _private_case_name(scheme_index: int, version: int | None) -> str:
    suffix = f"_v{version}" if version is not None else ""
    return f"centrifugal_scheme{scheme_index}{suffix}"


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _run_mesh_preprocessing(
    geomturbo_path: str,
    scheme_index: int,
    task_timestamp: str,
    outlet_pressure: float = 1.8010919,
    task_id: str | None = None,
    version: int | None = None,
    max_iterations: int | None = None,
) -> dict[str, Any]:
    """Build a private TRB/geometry/CGNS/DEF/CCL bundle for one design."""

    runtime = current_compressor_runtime()
    settings = runtime.settings
    resolved_min_iterations, resolved_max_iterations = resolve_iteration_limits(
        settings, max_iterations
    )
    version_text = f" v{version}" if version is not None else ""
    _report_progress(
        "simulation_step", 25, f"开始离心压气机网格前处理（方案{scheme_index}{version_text}）..."
    )
    result: dict[str, Any] = {
        "status": "error",
        "cgns_path": None,
        "def_path": None,
        "ccl_path": None,
        "initial_file": None,
        "trb_path": None,
        "message": "",
        "failed_stage": None,
        "mesh_generated": False,
        "definition_generated": False,
        "dry_run": bool(settings.cfd_dry_run),
        "domains": ["impeller", "diff_rad", "diff_ax"],
        "minimum_iterations": resolved_min_iterations,
        "maximum_iterations": resolved_max_iterations,
        "config": {
            "outlet_pressure": float(outlet_pressure),
            "min_iterations": resolved_min_iterations,
            "max_iterations": resolved_max_iterations,
        },
    }
    active_stage = "prepare"
    try:
        geometry_source = Path(geomturbo_path).expanduser().resolve()
        if not geometry_source.is_file():
            raise FileNotFoundError(f"geomTurbo does not exist: {geometry_source}")
        if not is_geomturbo_based_on_cfx_seed(geometry_source):
            raise ValueError("geomTurbo is not the complete 11/11/23/65 centrifugal assembly")

        mesh_dir, solve_dir = _case_directories(
            task_timestamp, scheme_index, task_id, version
        )
        case_name = _private_case_name(scheme_index, version)
        asset_dir = Path(runtime.paths.cfx_seed_dir).resolve()
        trb_seed = asset_dir / "WP100_Comp_170W.trb"
        def_seed = asset_dir / "WP100_Comp_base.def"
        ccl_seed = asset_dir / "centrifugal_template.ccl"
        initial_seed = asset_dir / "initial.res"
        missing = [
            path for path in (trb_seed, def_seed, ccl_seed, initial_seed) if not path.is_file()
        ]
        if missing:
            raise FileNotFoundError("missing centrifugal CFD assets: " + ", ".join(map(str, missing)))

        private_trb = mesh_dir / f"{case_name}.trb"
        private_geometry = mesh_dir / f"{case_name}.geomTurbo"
        mesh_base = mesh_dir / case_name
        cgns_file = mesh_base.with_suffix(".cgns")
        autogrid_script = mesh_dir / f"{case_name}_autogrid.py"
        private_base_def = solve_dir / f"{case_name}_base.def"
        output_def = solve_dir / f"{case_name}.def"
        pre_file = solve_dir / f"{case_name}.pre"
        ccl_file = solve_dir / f"{case_name}.ccl"

        shutil.copy2(trb_seed, private_trb)
        shutil.copy2(geometry_source, private_geometry)
        shutil.copy2(def_seed, private_base_def)
        _write_text(autogrid_script, render_autogrid_script(private_trb, mesh_base))
        _write_text(
            ccl_file,
            apply_cfx_solver_settings(render_centrifugal_ccl(
                ccl_seed,
                outlet_pressure_atm=float(outlet_pressure),
                rotation_speed_rpm=settings.compressor_rotation_speed_rpm,
                inlet_total_pressure_atm=settings.cfx_inlet_total_pressure_atm,
                inlet_total_temperature_k=settings.cfx_inlet_total_temperature_k,
                minimum_iterations=resolved_min_iterations,
                maximum_iterations=resolved_max_iterations,
            ), min_iterations=resolved_min_iterations, max_iterations=resolved_max_iterations,
                turbulence_model=settings.cfx_turbulence_model),
        )
        _write_text(pre_file, render_cfx_pre_session(private_base_def, cgns_file, output_def))
        result["config"] = read_centrifugal_ccl_config(ccl_file)

        result.update(
            cgns_path=str(cgns_file),
            def_path=str(output_def),
            ccl_path=str(ccl_file),
            initial_file=str(initial_seed),
            trb_path=str(private_trb),
            autogrid_script=str(autogrid_script),
            pre_file=str(pre_file),
        )

        if settings.cfd_dry_run:
            _write_text(cgns_file, "ENGINE_AGENT_CENTRIFUGAL_CFD_DRY_RUN\n")
            _write_text(output_def, "ENGINE_AGENT_CENTRIFUGAL_CFD_DRY_RUN\n")
            result.update(status="success", message="离心压气机网格与 CFX-Pre dry-run 完成")
            _report_progress("simulation_step", 50, result["message"])
            return result

        if platform.system() != "Windows":
            raise RuntimeError("NUMECA/CFX production execution is supported only on Windows")
        if not settings.numeca_executable:
            raise ValueError("ENGINE_AGENT_NUMECA_EXE is not configured")
        active_stage = "numeca_mesh"
        numeca_result = runtime.command_runner.run(
            CommandSpec(
                [
                    settings.numeca_executable,
                    "igg",
                    "-autogrid5",
                    "-batch",
                    "-script",
                    str(autogrid_script),
                ],
                cwd=mesh_dir,
                timeout=settings.geometry_timeout_seconds,
                capture_output=True,
                encoding="utf-8",
                expected_outputs=(cgns_file,),
            )
        )
        result["mesh_generated"] = cgns_file.is_file() and cgns_file.stat().st_size > 0
        if not numeca_result.succeeded:
            detail = numeca_result.stderr.strip() or numeca_result.launch_error or "NUMECA failed"
            raise RuntimeError(detail)
        active_stage = "cfx_pre"
        if not settings.cfx_pre_executable:
            raise ValueError("ENGINE_AGENT_CFX_PRE_EXE is not configured")
        pre_result = CfxRunner(
            command_runner=runtime.command_runner,
            timeout_seconds=settings.geometry_timeout_seconds,
        ).run_pre(
            settings.cfx_pre_executable,
            pre_file,
            cwd=solve_dir,
            expected_outputs=(output_def,),
        )
        result["definition_generated"] = output_def.is_file() and output_def.stat().st_size > 0
        pre_error = cfx_pre_error_detail(pre_result)
        if not pre_result.succeeded or pre_error:
            raise RuntimeError(pre_error or pre_result.stderr.strip() or "CFX-Pre failed")
        result.update(status="success", message="离心压气机网格与 CFX-Pre 完成")
        _report_progress("simulation_step", 50, result["message"])
    except Exception as exc:
        label = {
            "prepare": "离心压气机前处理准备失败",
            "numeca_mesh": "NUMECA 网格生成失败",
            "cfx_pre": "网格已生成，CFX-Pre 前处理失败" if result["mesh_generated"] else "CFX-Pre 前处理失败",
        }[active_stage]
        result.update(status="error", failed_stage=active_stage, message=f"{label}: {exc}")
        _report_progress("simulation_error", 0, result["message"])
    return result


def run_mesh_preprocessing(
    geomturbo_path: str,
    scheme_index: int,
    task_timestamp: str,
    outlet_pressure: float = 1.8010919,
    task_id: str | None = None,
    version: int | None = None,
    max_iterations: int | None = None,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    with step_scope(runtime, context):
        return _run_mesh_preprocessing(
            geomturbo_path,
            scheme_index,
            task_timestamp,
            outlet_pressure,
            task_id=task_id,
            version=version,
            max_iterations=max_iterations,
        )


__all__ = ["run_mesh_preprocessing"]
