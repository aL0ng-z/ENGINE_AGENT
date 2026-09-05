"""Independent staged orchestration for CAD, outer flow and mechanics outputs."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Literal

from .cad import generate_blade_step, generate_flow_domain_step
from .contracts import Blade3DFilepath, Blade3DSectionsData, DesignInput3D
from .mechanics import root_centrifugal_stress_mpa
from .output_paths import validate_3d_output_path
from .outer_flow import generate_annular_boundaries, write_annular_boundaries_dat


@dataclass(frozen=True)
class EngineeringOutputRequest:
    sections: Blade3DSectionsData
    design: DesignInput3D
    output_dir: Path
    rpm: float
    root_to_tip_area_ratio: float
    generate_flow_step: bool = False


@dataclass(frozen=True)
class EngineeringOutputResult:
    status: Literal["success", "failed"]
    manifest_path: Path
    root_stress_mpa: float | None
    blade_step_path: Path | None = None
    properties_path: Path | None = None
    outer_data_path: Path | None = None
    flow_step_path: Path | None = None


def run_engineering_outputs(request: EngineeringOutputRequest) -> EngineeringOutputResult:
    """Run independent engineering stages and always write a diagnostic manifest."""

    output = validate_3d_output_path(request.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    stages = {
        "blade_step": "not_started",
        "properties": "not_started",
        "outer_boundary": "not_started",
        "flow_step": "not_started" if request.generate_flow_step else "skipped",
        "mechanics": "not_started",
    }
    errors = {}
    output_hashes = {}
    blade_step_path = None
    properties_path = None
    outer_data_path = None
    flow_step_path = None
    root_stress = None
    blade_details = None
    flow_details = None

    try:
        blade_step_path = output / "blade.step"
        cad_result = generate_blade_step(
            request.sections,
            blade_step_path,
            blade_num=request.design.blade_num,
            density_kg_m3=request.design.rho,
        )
        stages["blade_step"] = "success"
        properties_path = output / "Blade3DProperties.json"
        _atomic_write_text(
            properties_path, cad_result.properties.model_dump_json(indent=2) + "\n"
        )
        stages["properties"] = "success"
        blade_details = {
            "loft_mode": cad_result.loft_mode,
            "solid_count": cad_result.solid_count,
            "removed_duplicate_points": cad_result.removed_duplicate_points,
            "smooth_failure": cad_result.smooth_failure,
        }
        output_hashes[blade_step_path.name] = _sha256(blade_step_path)
        output_hashes[properties_path.name] = _sha256(properties_path)
    except Exception as exc:
        stages["blade_step"] = "failed"
        stages["properties"] = "failed"
        errors["blade_step"] = f"{type(exc).__name__}: {exc}"
        blade_step_path = None
        properties_path = None

    boundaries = None
    try:
        boundaries = generate_annular_boundaries(
            request.sections,
            blade_num=int(round(request.design.blade_num)),
            inlet_extension_factor=request.design.inlet_extension_factor,
            outlet_extension_factor=request.design.outlet_extension_factor,
        )
        outer_data_path = write_annular_boundaries_dat(
            boundaries, output / "flow_boundary_data_annular.dat"
        )
        stages["outer_boundary"] = "success"
        output_hashes[outer_data_path.name] = _sha256(outer_data_path)
    except Exception as exc:
        stages["outer_boundary"] = "failed"
        errors["outer_boundary"] = f"{type(exc).__name__}: {exc}"
        outer_data_path = None

    if request.generate_flow_step:
        if boundaries is None:
            stages["flow_step"] = "failed"
            errors["flow_step"] = "outer boundary generation failed"
        else:
            try:
                flow_step_path = output / "outer_flow_domain.step"
                flow_result = generate_flow_domain_step(boundaries, flow_step_path)
                stages["flow_step"] = "success"
                flow_details = {
                    "loft_mode": flow_result.loft_mode,
                    "solid_count": flow_result.solid_count,
                    "smooth_failure": flow_result.smooth_failure,
                }
                output_hashes[flow_step_path.name] = _sha256(flow_step_path)
            except Exception as exc:
                stages["flow_step"] = "failed"
                errors["flow_step"] = f"{type(exc).__name__}: {exc}"
                flow_step_path = None

    try:
        root_stress = root_centrifugal_stress_mpa(
            rpm=request.rpm,
            density_kg_m3=request.design.rho,
            mean_diameter_m=2.0 * request.design.mean_radius,
            blade_height_m=request.design.blade_height,
            root_to_tip_area_ratio=request.root_to_tip_area_ratio,
        )
        stages["mechanics"] = "success"
    except Exception as exc:
        stages["mechanics"] = "failed"
        errors["mechanics"] = f"{type(exc).__name__}: {exc}"

    filepath_path = output / "Blade3DPointsFilepath.json"
    filepath = _existing_filepath(filepath_path)
    filepath.stp_filepath = blade_step_path.name if blade_step_path else None
    filepath.properties_filepath = properties_path.name if properties_path else None
    filepath.outer_data_filepath = outer_data_path.name if outer_data_path else None
    _atomic_write_text(
        filepath_path,
        filepath.model_dump_json(indent=2, exclude_none=True) + "\n",
    )
    output_hashes[filepath_path.name] = _sha256(filepath_path)

    failed = any(value == "failed" for value in stages.values())
    manifest_path = output / "engineering_manifest.json"
    manifest = {
        "schema_version": "engineering_outputs_manifest_v1",
        "status": "failed" if failed else "success",
        "stages": stages,
        "errors": errors,
        "blade_step": blade_details,
        "flow_step": flow_details,
        "mechanics": {
            "rpm": request.rpm,
            "density_kg_m3": request.design.rho,
            "mean_diameter_m": 2.0 * request.design.mean_radius,
            "blade_height_m": request.design.blade_height,
            "root_to_tip_area_ratio": request.root_to_tip_area_ratio,
            "root_stress_mpa": root_stress,
        },
        "output_sha256": output_hashes,
    }
    _atomic_write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return EngineeringOutputResult(
        status=manifest["status"],
        manifest_path=manifest_path,
        root_stress_mpa=root_stress,
        blade_step_path=blade_step_path,
        properties_path=properties_path,
        outer_data_path=outer_data_path,
        flow_step_path=flow_step_path,
    )


def _existing_filepath(path: Path) -> Blade3DFilepath:
    if not path.is_file():
        return Blade3DFilepath()
    return Blade3DFilepath.model_validate_json(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(content)
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
