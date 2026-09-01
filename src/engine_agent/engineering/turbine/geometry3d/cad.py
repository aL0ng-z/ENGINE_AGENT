"""Isolated gmsh/OpenCASCADE STEP generation and solid inspection."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
import threading
from typing import Literal

import numpy as np

from .contracts import Blade3DProperties, Blade3DSectionsData
from .outer_flow import AnnularBoundarySection


_GMSH_LOCK = threading.Lock()


@dataclass(frozen=True)
class CadBuildResult:
    step_path: Path
    properties: Blade3DProperties
    loft_mode: Literal["smooth", "ruled"]
    solid_count: int
    removed_duplicate_points: int
    smooth_failure: str | None = None


@dataclass(frozen=True)
class StepInspection:
    solid_count: int
    total_volume_mm3: float


@dataclass(frozen=True)
class FlowCadBuildResult:
    step_path: Path
    loft_mode: Literal["smooth", "ruled"]
    solid_count: int
    smooth_failure: str | None = None


def generate_blade_step(
    data: Blade3DSectionsData,
    output_path: str | Path,
    *,
    blade_num: int,
    density_kg_m3: float,
) -> CadBuildResult:
    """Create one blade solid, preferring smooth loft and retrying ruled loft."""

    target = Path(output_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    smooth_failure = None
    try:
        properties, solid_count, removed = _run_blade_step_attempt(
            data,
            target,
            blade_num=blade_num,
            density_kg_m3=density_kg_m3,
            make_ruled=False,
        )
        mode = "smooth"
    except Exception as exc:
        smooth_failure = f"{type(exc).__name__}: {exc}"
        properties, solid_count, removed = _run_blade_step_attempt(
            data,
            target,
            blade_num=blade_num,
            density_kg_m3=density_kg_m3,
            make_ruled=True,
        )
        mode = "ruled"
    return CadBuildResult(
        target,
        properties,
        mode,
        solid_count,
        removed,
        smooth_failure,
    )


def _run_blade_step_attempt(
    data: Blade3DSectionsData,
    output_path: Path,
    *,
    blade_num: int,
    density_kg_m3: float,
    make_ruled: bool,
):
    count = int(blade_num)
    density = float(density_kg_m3)
    if count <= 0 or count != float(blade_num):
        raise ValueError("blade_num must be a positive integer")
    if not np.isfinite(density) or density <= 0.0:
        raise ValueError("density_kg_m3 must be finite and positive")
    if len(data.Blade3DSections) < 2:
        raise ValueError("blade STEP requires at least two sections")
    temporary = _temporary_step_path(output_path)
    removed_total = 0
    try:
        with _gmsh_session("turbine_blade") as gmsh:
            wires = []
            for index, section in enumerate(data.Blade3DSections, start=1):
                contour, removed = _closed_profile_mm(
                    section.suction_side, section.pressure_side, section_id=index
                )
                removed_total += removed
                point_tags = [
                    gmsh.model.occ.addPoint(*point.tolist()) for point in contour
                ]
                point_tags.append(point_tags[0])
                curve = gmsh.model.occ.addBSpline(point_tags, degree=3)
                wires.append(gmsh.model.occ.addWire([curve]))
            side_entities = gmsh.model.occ.addThruSections(
                wires, makeSolid=False, makeRuled=make_ruled
            )
            side_surfaces = [tag for dimension, tag in side_entities if dimension == 2]
            root_cap = gmsh.model.occ.addSurfaceFilling(wires[0])
            tip_cap = gmsh.model.occ.addSurfaceFilling(wires[-1])
            surface_loop = gmsh.model.occ.addSurfaceLoop(
                [*side_surfaces, root_cap, tip_cap], sewing=True
            )
            gmsh.model.occ.addVolume([surface_loop])
            gmsh.model.occ.synchronize()
            entities = gmsh.model.occ.getEntities(3)
            if len(entities) != 1:
                raise ValueError(f"blade loft produced {len(entities)} solids; expected one")
            properties = _solid_properties(gmsh, entities, count, density)
            gmsh.write(str(temporary))
        os.replace(temporary, output_path)
        return properties, 1, removed_total
    finally:
        if temporary.exists():
            temporary.unlink()


def inspect_step_file(path: str | Path) -> StepInspection:
    source = Path(path).resolve()
    with _gmsh_session("step_inspection") as gmsh:
        gmsh.model.occ.importShapes(str(source))
        gmsh.model.occ.synchronize()
        entities = gmsh.model.occ.getEntities(3)
        total = sum(abs(float(gmsh.model.occ.getMass(3, tag))) for _, tag in entities)
        return StepInspection(len(entities), total)


def generate_flow_domain_step(
    boundaries: list[AnnularBoundarySection], output_path: str | Path
) -> FlowCadBuildResult:
    """Create the periodic annular passage solid from two or more boundaries."""

    if len(boundaries) < 2:
        raise ValueError("flow-domain STEP requires at least two boundary sections")
    target = Path(output_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    smooth_failure = None
    try:
        solid_count = _run_flow_step_attempt(boundaries, target, make_ruled=False)
        mode = "smooth"
    except Exception as exc:
        smooth_failure = f"{type(exc).__name__}: {exc}"
        solid_count = _run_flow_step_attempt(boundaries, target, make_ruled=True)
        mode = "ruled"
    return FlowCadBuildResult(target, mode, solid_count, smooth_failure)


def _run_flow_step_attempt(boundaries, output_path: Path, *, make_ruled: bool):
    temporary = _temporary_step_path(output_path)
    try:
        with _gmsh_session("annular_flow_domain") as gmsh:
            wires = []
            for index, boundary in enumerate(boundaries, start=1):
                contour = _closed_boundary_contour_mm(boundary, index)
                point_tags = [
                    gmsh.model.occ.addPoint(*point.tolist()) for point in contour
                ]
                point_tags.append(point_tags[0])
                curve = gmsh.model.occ.addBSpline(point_tags, degree=3)
                wires.append(gmsh.model.occ.addWire([curve], checkClosed=True))
            side_entities = gmsh.model.occ.addThruSections(
                wires, makeSolid=False, makeRuled=make_ruled
            )
            side_surfaces = [tag for dimension, tag in side_entities if dimension == 2]
            inlet_cap = gmsh.model.occ.addSurfaceFilling(wires[0])
            outlet_cap = gmsh.model.occ.addSurfaceFilling(wires[-1])
            surface_loop = gmsh.model.occ.addSurfaceLoop(
                [*side_surfaces, inlet_cap, outlet_cap], sewing=True
            )
            gmsh.model.occ.addVolume([surface_loop])
            gmsh.model.occ.synchronize()
            entities = gmsh.model.occ.getEntities(3)
            if len(entities) != 1:
                raise ValueError(
                    f"flow-domain loft produced {len(entities)} solids; expected one"
                )
            gmsh.write(str(temporary))
        os.replace(temporary, output_path)
        return 1
    finally:
        if temporary.exists():
            temporary.unlink()


def _boundary_points_mm(points, section_id: int, name: str) -> np.ndarray:
    array = np.asarray(points, dtype=float)
    if array.ndim != 2 or array.shape[1] != 3 or len(array) < 2:
        raise ValueError(f"boundary section {section_id} {name} must be at least 2x3")
    if not np.isfinite(array).all():
        raise ValueError(f"boundary section {section_id} {name} is non-finite")
    return array * 1000.0


def _closed_boundary_contour_mm(
    boundary: AnnularBoundarySection, section_id: int
) -> np.ndarray:
    upper = _boundary_points_mm(boundary.upper_boundary, section_id, "upper")
    lower = _boundary_points_mm(boundary.lower_boundary, section_id, "lower")
    inlet = _boundary_points_mm(boundary.inlet_boundary, section_id, "inlet")
    outlet = _boundary_points_mm(boundary.outlet_boundary, section_id, "outlet")
    contour = np.vstack(
        (
            lower,
            outlet[1:],
            upper[-2::-1],
            inlet[-2:0:-1],
        )
    )
    keep = np.concatenate(
        ([True], np.linalg.norm(np.diff(contour, axis=0), axis=1) > 1e-9)
    )
    return contour[keep]


def _closed_profile_mm(suction, pressure, *, section_id: int):
    suction_array = np.asarray(suction, dtype=float)
    pressure_array = np.asarray(pressure, dtype=float)
    for name, points in (("suction", suction_array), ("pressure", pressure_array)):
        if points.ndim != 2 or points.shape[1] != 3 or len(points) < 3:
            raise ValueError(f"section {section_id} {name} must be at least 3x3")
        if not np.isfinite(points).all():
            raise ValueError(f"section {section_id} {name} contains non-finite points")
    if not np.allclose(suction_array[0], pressure_array[0], atol=1e-7, rtol=0.0):
        raise ValueError(f"section {section_id} has split leading edges")
    if not np.allclose(suction_array[-1], pressure_array[-1], atol=1e-7, rtol=0.0):
        raise ValueError(f"section {section_id} has split trailing edges")
    contour = np.vstack((suction_array, pressure_array[-2:0:-1])) * 1000.0
    keep = np.concatenate(
        ([True], np.linalg.norm(np.diff(contour, axis=0), axis=1) > 1e-9)
    )
    cleaned = contour[keep]
    if len(cleaned) < 6:
        raise ValueError(f"section {section_id} closed profile has too few unique points")
    return cleaned, int(len(contour) - len(cleaned))


def _solid_properties(gmsh, entities, blade_num, density):
    total_volume = 0.0
    weighted_centroid = np.zeros(3)
    for _, tag in entities:
        volume = abs(float(gmsh.model.occ.getMass(3, tag)))
        centroid = np.asarray(gmsh.model.occ.getCenterOfMass(3, tag), dtype=float)
        total_volume += volume
        weighted_centroid += centroid * volume
    if total_volume <= 1e-12:
        raise ValueError("blade solid volume is zero")
    centroid = weighted_centroid / total_volume
    single_mass = density * total_volume * 1e-9
    cascade_volume = total_volume * blade_num
    cascade_mass = single_mass * blade_num
    return Blade3DProperties(
        blade_num=blade_num,
        volume_mm3=cascade_volume,
        mass_kg=cascade_mass,
        centroid_radius_mm=float(np.linalg.norm(centroid[1:3])),
        density_kg_m3=density,
        single_blade_volume_mm3=total_volume,
        single_blade_mass_kg=single_mass,
        cascade_volume_mm3=cascade_volume,
        cascade_mass_kg=cascade_mass,
        centroid_x_mm=float(centroid[0]),
        centroid_y_mm=float(centroid[1]),
        centroid_z_mm=float(centroid[2]),
    )


def _temporary_step_path(target: Path) -> Path:
    with tempfile.NamedTemporaryFile(
        dir=target.parent,
        prefix=f".{target.stem}.",
        suffix=".step",
        delete=False,
    ) as temporary:
        return Path(temporary.name)


@contextmanager
def _gmsh_session(model_name: str):
    with _GMSH_LOCK:
        import gmsh

        if gmsh.isInitialized():
            raise RuntimeError("gmsh is already initialized outside the CAD service")
        try:
            gmsh.initialize(interruptible=False)
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add(model_name)
            yield gmsh
        finally:
            if gmsh.isInitialized():
                gmsh.finalize()
