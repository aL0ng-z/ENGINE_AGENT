"""WP100 baseline-locked three-dimensional blade construction."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np

from engine_agent.engineering.turbine.data.schemas import BladeSection, GeomTurboProject
from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D
from engine_agent.engineering.turbine.profile_reverse_parameterization.blade_reader import (
    read_geomturbo_project,
)

from .contracts import Blade3DSection, Blade3DSectionsData
from .output_paths import validate_3d_output_path
from .profile_input import load_points_2d
from .section_io import write_blade_sections_dat, write_sections_json


def build_locked_blade_row(
    source_project: GeomTurboProject,
    cascade_idx: int,
    profiles: Sequence[Points2D],
) -> Blade3DSectionsData:
    """Map one 2D profile per source section onto its original radial surfaces."""

    try:
        cascade = source_project.cascades[cascade_idx]
    except IndexError as exc:
        raise ValueError(f"cascade {cascade_idx} does not exist") from exc
    if len(profiles) != len(cascade.sections):
        raise ValueError(
            f"cascade {cascade_idx} requires {len(cascade.sections)} 2D profiles; "
            f"received {len(profiles)}"
        )

    representative_radii = [_representative_radius(s) for s in cascade.sections]
    radial_positions = _normalize_section_radii(representative_radii)
    sections = [
        _map_section(profile, source, radial_position)
        for profile, source, radial_position in zip(
            profiles, cascade.sections, radial_positions, strict=True
        )
    ]
    return Blade3DSectionsData(Blade3DSections=sections)


def build_locked_blade_row_from_files(
    source_geomturbo: str | Path,
    project_root: str | Path,
    cascade_idx: int,
) -> Blade3DSectionsData:
    """Build a locked row from current project files and save JSON and DAT outputs."""

    source_project = read_geomturbo_project(source_geomturbo)
    root = validate_3d_output_path(project_root)
    try:
        section_count = len(source_project.cascades[cascade_idx].sections)
    except IndexError as exc:
        raise ValueError(f"cascade {cascade_idx} does not exist") from exc
    profiles = _load_row_profiles(root, cascade_idx, section_count)
    data = build_locked_blade_row(source_project, cascade_idx, profiles)
    _write_row(data, root, cascade_idx)
    return data


def build_locked_wp100_from_files(
    source_geomturbo: str | Path,
    project_root: str | Path,
) -> dict[int, Blade3DSectionsData]:
    """Validate and generate both three-section WP100 rows as one operation."""

    source_project = read_geomturbo_project(source_geomturbo)
    if len(source_project.cascades) != 2 or any(
        len(cascade.sections) != 3 for cascade in source_project.cascades
    ):
        raise ValueError("WP100 locked build requires two rows with three sections each")
    root = validate_3d_output_path(project_root)
    profiles_by_row = {
        cascade_idx: _load_row_profiles(root, cascade_idx, 3)
        for cascade_idx in range(2)
    }
    results = {
        cascade_idx: build_locked_blade_row(
            source_project, cascade_idx, profiles_by_row[cascade_idx]
        )
        for cascade_idx in range(2)
    }
    for cascade_idx, data in results.items():
        _write_row(data, root, cascade_idx)
    return results


def _map_section(
    profile: Points2D,
    source: BladeSection,
    radial_position: float,
) -> Blade3DSection:
    source_suction = np.asarray(source.suction_points, dtype=float)
    source_pressure = np.asarray(source.pressure_points, dtype=float)
    _validate_source_side(source_suction, "source suction")
    _validate_source_side(source_pressure, "source pressure")
    if not np.allclose(source_suction[0], source_pressure[0], rtol=0.0, atol=1e-10):
        raise ValueError(f"source section {source.section_idx} has split leading edges")
    profile_suction = np.asarray(profile.suction_points, dtype=float)
    profile_pressure = np.asarray(profile.pressure_points, dtype=float)
    _normalized_projected_arc(profile_suction, "suction", require_strict=False)
    _normalized_projected_arc(profile_pressure, "pressure", require_strict=False)
    if not np.allclose(
        profile_suction[0], profile_pressure[0], rtol=0.0, atol=1e-8
    ):
        raise ValueError("2D suction and pressure sides must share a leading edge")
    if not np.allclose(
        profile_suction[-1], profile_pressure[-1], rtol=0.0, atol=1e-8
    ):
        raise ValueError("2D suction and pressure sides must share a trailing edge")
    source_chord = source_suction[-1, :2] - source_suction[0, :2]
    profile_chord = profile_suction[-1] - profile_suction[0]
    if float(np.dot(source_chord, profile_chord)) <= 0.0:
        raise ValueError("2D sides must run from leading-edge to trailing-edge")
    stacking_point = source_suction[0]
    return Blade3DSection(
        radial_position=radial_position,
        twist_angle=0.0,
        stacking_point=stacking_point.tolist(),
        scale_factor=1.0,
        suction_side=_map_side(
            profile.suction_points, source_suction, stacking_point[:2], "suction"
        ),
        pressure_side=_map_side(
            profile.pressure_points, source_pressure, stacking_point[:2], "pressure"
        ),
    )


def _map_side(
    profile_points,
    source_points: np.ndarray,
    stacking_xy: np.ndarray,
    side_name: str,
) -> np.ndarray:
    profile = np.asarray(profile_points, dtype=float)
    if profile.ndim != 2 or profile.shape[0] < 2 or profile.shape[1] != 2:
        raise ValueError(f"{side_name} side must contain at least two Nx2 points")
    if not np.isfinite(profile).all():
        raise ValueError(f"{side_name} side contains non-finite coordinates")
    profile_parameter = _normalized_projected_arc(
        profile, side_name, require_strict=False
    )
    source_parameter = _normalized_projected_arc(
        source_points[:, :2], side_name, require_strict=True
    )
    radial = np.interp(profile_parameter, source_parameter, source_points[:, 2])
    absolute_xy = profile - profile[0] + stacking_xy
    return np.column_stack((absolute_xy, radial))


def _normalized_projected_arc(
    points: np.ndarray,
    side_name: str,
    *,
    require_strict: bool = True,
) -> np.ndarray:
    segment_lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
    total = float(segment_lengths.sum())
    if not np.isfinite(total) or total <= 0.0:
        raise ValueError(f"{side_name} side must have non-zero projected arc length")
    if require_strict and np.any(segment_lengths <= 0.0):
        raise ValueError(f"{side_name} side must have strictly increasing projected arc")
    return np.concatenate(([0.0], np.cumsum(segment_lengths))) / total


def _validate_source_side(points: np.ndarray, label: str) -> None:
    if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 3:
        raise ValueError(f"{label} side must contain at least two Nx3 points")
    if not np.isfinite(points).all():
        raise ValueError(f"{label} side contains non-finite coordinates")


def _representative_radius(section: BladeSection) -> float:
    points = np.vstack((section.suction_points, section.pressure_points))
    return float(np.asarray(points, dtype=float)[:, 2].mean())


def _normalize_section_radii(radii: Sequence[float]) -> list[float]:
    low = min(radii)
    span = max(radii) - low
    if span <= 0.0:
        raise ValueError("source sections must span a non-zero radial range")
    return [(radius - low) / span for radius in radii]


def _load_row_profiles(
    root: Path, cascade_idx: int, section_count: int
) -> list[Points2D]:
    return [
        load_points_2d(
            root
            / "turbine_blade_2D"
            / f"cascade_{cascade_idx}"
            / f"section_{section_idx}"
        )
        for section_idx in range(section_count)
    ]


def _write_row(data: Blade3DSectionsData, root: Path, cascade_idx: int) -> None:
    output_dir = root / "turbine_3D" / f"cascade_{cascade_idx}"
    write_sections_json(data, output_dir / "Blade3DSectionsData.json")
    write_blade_sections_dat(data, output_dir / "blade_sections.dat")
