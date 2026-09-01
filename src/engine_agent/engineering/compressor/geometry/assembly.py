"""Parse and render a complete full-annulus centrifugal compressor assembly."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from engine_agent.engineering.turbomachinery_geometry import (
    project_geomturbo_profile_to_mt,
)

ASSEMBLY_SCHEMA_VERSION = "centrifugal-assembly-v1"
DIAGNOSTIC_SCHEMA_VERSION = "centrifugal-section-meridional-v1"
COMPONENT_ORDER = (
    "imp_main",
    "imp_spl",
    "diff_rad",
    "diff_ax",
    "hub",
    "shroud",
)
COMPONENT_LABELS = {
    "imp_main": "叶轮主叶片",
    "imp_spl": "叶轮分流叶片",
    "diff_rad": "径向扩压器",
    "diff_ax": "轴向扩压器",
    "hub": "轮毂",
    "shroud": "机匣",
}
COMPONENT_COLORS = {
    "imp_main": "#4C78A8",
    "imp_spl": "#72B7B2",
    "diff_rad": "#F58518",
    "diff_ax": "#E45756",
    "hub": "#6B7280",
    "shroud": "#374151",
}


def _block(lines: Sequence[str], start: int, begin_name: str) -> tuple[list[str], int]:
    depth = 0
    for index in range(start, len(lines)):
        stripped = lines[index].strip().lower()
        if stripped.startswith("ni_begin"):
            depth += 1
        elif stripped.startswith("ni_end"):
            depth -= 1
            if depth == 0:
                return list(lines[start : index + 1]), index + 1
    raise ValueError(f"unterminated geomTurbo block {begin_name} at line {start + 1}")


def _named_blocks(lines: Sequence[str], begin_name: str) -> list[list[str]]:
    marker = f"ni_begin {begin_name}".lower()
    result: list[list[str]] = []
    index = 0
    while index < len(lines):
        if lines[index].strip().lower() == marker:
            current, index = _block(lines, index, begin_name)
            result.append(current)
        else:
            index += 1
    return result


def _first_value(block: Sequence[str], keyword: str) -> str:
    pattern = keyword.lower()
    for line in block:
        parts = line.strip().split(None, 1)
        if parts and parts[0].lower() == pattern and len(parts) == 2:
            return parts[1].strip()
    raise ValueError(f"geomTurbo block has no {keyword}")


def read_centrifugal_row_periodicities(path: str | Path) -> dict[str, int]:
    """Read blade-row periodicities without constructing the assembly meshes."""

    source = Path(path)
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    periodicities: dict[str, int] = {}
    for row_block in _named_blocks(lines, "nirow"):
        row_name = _first_value(row_block, "NAME").split()[0].lower()
        periodicity = int(_first_value(row_block, "PERIODICITY").split()[0])
        if periodicity < 1:
            raise ValueError(f"geomTurbo row {row_name} has invalid periodicity {periodicity}")
        periodicities[row_name] = periodicity
    return periodicities


def _next_integer(lines: Sequence[str], start: int) -> tuple[int, int]:
    for index in range(start, len(lines)):
        token = lines[index].strip()
        if not token or token.startswith("#"):
            continue
        try:
            return int(token.split()[0]), index + 1
        except ValueError:
            continue
    raise ValueError("expected integer in geomTurbo geometry block")


def _surface_sections(block: Sequence[str], surface_name: str) -> list[np.ndarray]:
    marker_index = next(
        (index for index, line in enumerate(block) if line.strip().lower() == surface_name),
        None,
    )
    if marker_index is None:
        raise ValueError(f"blade geometry has no embedded {surface_name} surface")
    sectional = next(
        (
            index
            for index in range(marker_index + 1, len(block))
            if block[index].strip().lower() == "sectional"
        ),
        None,
    )
    if sectional is None:
        raise ValueError(f"{surface_name} is not SECTIONAL geometry")
    section_count, cursor = _next_integer(block, sectional + 1)
    sections: list[np.ndarray] = []
    for _ in range(section_count):
        xyz = next(
            (
                index
                for index in range(cursor, len(block))
                if block[index].strip().upper() == "XYZ"
            ),
            None,
        )
        if xyz is None:
            raise ValueError(f"{surface_name} section has no XYZ data")
        point_count, cursor = _next_integer(block, xyz + 1)
        points: list[list[float]] = []
        while cursor < len(block) and len(points) < point_count:
            tokens = block[cursor].strip().split()
            cursor += 1
            if len(tokens) < 3:
                continue
            try:
                points.append([float(tokens[0]), float(tokens[1]), float(tokens[2])])
            except ValueError as exc:
                raise ValueError(f"invalid XYZ row in {surface_name}") from exc
        if len(points) != point_count:
            raise ValueError(
                f"{surface_name} section expected {point_count} points, got {len(points)}"
            )
        sections.append(np.asarray(points, dtype=float))
    return sections


def _resample_section(points: np.ndarray, count: int) -> np.ndarray:
    if len(points) == count:
        return points
    distances = np.concatenate(
        ([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1)))
    )
    if distances[-1] <= 0:
        return np.repeat(points[:1], count, axis=0)
    sample = np.linspace(0.0, distances[-1], count)
    return np.column_stack(
        [np.interp(sample, distances, points[:, axis]) for axis in range(3)]
    )


def _displayed_section_indices(section_count: int) -> list[tuple[int, str]]:
    """Select the two real sections in the current root/tip parameterization."""

    if section_count < 1:
        return []
    if section_count == 1:
        return [(0, "截面")]
    return [(0, "叶根"), (section_count - 1, "叶尖")]


def _closed_blade_profile(suction: np.ndarray, pressure: np.ndarray) -> np.ndarray:
    """Join one geomTurbo section in the same order as the reference plotter."""

    suction_array = np.asarray(suction, dtype=float)
    pressure_array = np.asarray(pressure, dtype=float)
    if suction_array.ndim != 2 or suction_array.shape[1] != 3 or len(suction_array) < 2:
        raise ValueError("suction section must contain at least two XYZ points")
    if pressure_array.ndim != 2 or pressure_array.shape[1] != 3 or len(pressure_array) < 2:
        raise ValueError("pressure section must contain at least two XYZ points")
    return np.vstack((np.flip(suction_array, axis=0), pressure_array[1:, :]))


def _section_profile_coordinates(
    suction: np.ndarray,
    pressure: np.ndarray,
    *,
    radial: bool,
) -> np.ndarray:
    profile = _closed_blade_profile(suction, pressure)
    if radial:
        return profile[:, [1, 0]]
    return project_geomturbo_profile_to_mt(profile)


def _section_plane_coordinates(
    suction: np.ndarray,
    pressure: np.ndarray,
    *,
    radial: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Compatibility view of the reference profile as suction/pressure lines."""

    profile = _section_profile_coordinates(suction, pressure, radial=radial)
    suction_count = len(suction)
    return profile[:suction_count], profile[suction_count - 1 :]


def _is_radial_blade(
    row_name: str,
    suction_sections: Sequence[np.ndarray],
    pressure_sections: Sequence[np.ndarray],
) -> bool:
    points = np.vstack((*suction_sections, *pressure_sections))
    axial_range = float(np.ptp(points[:, 2]))
    radial_range = float(np.ptp(points[:, 1]))
    return "radial" in row_name.casefold() or (
        radial_range > 0.0 and axial_range < 0.3 * radial_range
    )


def _meridional_blade_envelope(
    suction_sections: Sequence[np.ndarray],
    pressure_sections: Sequence[np.ndarray],
) -> np.ndarray:
    """Build the root/tip-bounded meridional polygon used by the reference plotter."""

    profiles: list[np.ndarray] = []
    for section_index in (0, len(suction_sections) - 1):
        profile = _closed_blade_profile(
            suction_sections[section_index], pressure_sections[section_index]
        )
        profiles.append(
            np.column_stack((profile[:, 2], np.hypot(profile[:, 0], profile[:, 1])))
        )
    hub_profile, shroud_profile = profiles
    hub_middle = len(hub_profile) // 2
    shroud_middle = len(shroud_profile) // 2
    axial = [hub_profile[0, 0], shroud_profile[0, 0]]
    radius = [hub_profile[0, 1], shroud_profile[0, 1]]
    axial.extend(reversed(shroud_profile[shroud_middle:, 0].tolist()))
    radius.extend(reversed(shroud_profile[shroud_middle:, 1].tolist()))
    axial.append(float(hub_profile[hub_middle, 0]))
    radius.append(float(hub_profile[hub_middle, 1]))
    axial.extend(reversed(hub_profile[:hub_middle, 0].tolist()))
    radius.extend(reversed(hub_profile[:hub_middle, 1].tolist()))
    return np.column_stack((axial, radius))


def _sections_mesh(
    suction: Sequence[np.ndarray], pressure: Sequence[np.ndarray], *, max_points: int = 180
) -> tuple[list[list[float]], list[list[int]]]:
    if len(suction) < 2 or len(pressure) < 2:
        raise ValueError("blade surface requires at least two span sections")
    count = min(max_points, *(len(section) for section in (*suction, *pressure)))
    vertices: list[list[float]] = []
    indices: list[list[int]] = []
    for sections in (suction, pressure):
        base = len(vertices)
        normalized = [_resample_section(section, count) for section in sections]
        vertices.extend(np.vstack(normalized).tolist())
        for span in range(len(normalized) - 1):
            for chord in range(count - 1):
                a = base + span * count + chord
                b = a + 1
                c = base + (span + 1) * count + chord
                d = c + 1
                indices.extend(([a, b, c], [b, d, c]))
    return vertices, indices


def _parse_basic_curve(block: Sequence[str]) -> tuple[str, np.ndarray]:
    name = _first_value(block, "NAME").split()[0].lower()
    zr_index = next(
        (index for index, line in enumerate(block) if line.strip().upper() == "ZR"), None
    )
    if zr_index is None:
        raise ValueError(f"basic curve {name} has no ZR data")
    count, cursor = _next_integer(block, zr_index + 1)
    points: list[list[float]] = []
    while cursor < len(block) and len(points) < count:
        tokens = block[cursor].strip().split()
        cursor += 1
        if len(tokens) < 2:
            continue
        try:
            points.append([float(tokens[0]), float(tokens[1])])
        except ValueError as exc:
            raise ValueError(f"invalid ZR row in {name}") from exc
    if len(points) != count:
        raise ValueError(f"basic curve {name} expected {count} points, got {len(points)}")
    return name, np.asarray(points, dtype=float)


def _revolved_mesh(zr: np.ndarray, *, theta_count: int = 96) -> tuple[list[list[float]], list[list[int]]]:
    theta = np.linspace(0.0, 2 * math.pi, theta_count, endpoint=False)
    vertices = [
        [float(radius * math.cos(angle)), float(radius * math.sin(angle)), float(z)]
        for z, radius in zr
        for angle in theta
    ]
    indices: list[list[int]] = []
    for axial in range(len(zr) - 1):
        for angular in range(theta_count):
            next_angular = (angular + 1) % theta_count
            a = axial * theta_count + angular
            b = axial * theta_count + next_angular
            c = (axial + 1) * theta_count + angular
            d = (axial + 1) * theta_count + next_angular
            indices.extend(([a, b, c], [b, d, c]))
    return vertices, indices


def _instance_matrices(periodicity: int) -> list[list[float]]:
    matrices = []
    for index in range(periodicity):
        angle = 2 * math.pi * index / periodicity
        cosine, sine = math.cos(angle), math.sin(angle)
        matrices.append(
            [
                cosine,
                -sine,
                0.0,
                0.0,
                sine,
                cosine,
                0.0,
                0.0,
                0.0,
                0.0,
                1.0,
                0.0,
                0.0,
                0.0,
                0.0,
                1.0,
            ]
        )
    return matrices


def _bounds(components: Sequence[dict[str, Any]]) -> dict[str, list[float]]:
    points: list[list[float]] = []
    for component in components:
        vertices = np.asarray(component["mesh"]["vertices"], dtype=float)
        periodicity = int(component["periodicity"])
        if periodicity == 1:
            points.extend(vertices.tolist())
            continue
        for index in range(periodicity):
            angle = 2 * math.pi * index / periodicity
            cosine, sine = math.cos(angle), math.sin(angle)
            rotated = vertices.copy()
            rotated[:, 0] = cosine * vertices[:, 0] - sine * vertices[:, 1]
            rotated[:, 1] = sine * vertices[:, 0] + cosine * vertices[:, 1]
            points.extend(rotated.tolist())
    array = np.asarray(points, dtype=float)
    return {"min": array.min(axis=0).tolist(), "max": array.max(axis=0).tolist()}


def parse_centrifugal_diagnostics(path: str | Path) -> dict[str, Any]:
    """Read real blade sections and the complete meridional flowpath.

    The current centrifugal parameterization contains root and tip only.  Some
    downstream geomTurbo rows contain an additional internally generated span
    station; that station is not presented as a parameterized middle section.
    """

    source = Path(path)
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    rows: dict[str, dict[str, Any]] = {}
    for row_block in _named_blocks(lines, "nirow"):
        row_name = _first_value(row_block, "NAME").split()[0]
        for blade_block in _named_blocks(row_block, "niblade"):
            blade_name = _first_value(blade_block, "NAME").split()[0].lower()
            if blade_name not in COMPONENT_ORDER[:4]:
                continue
            geometry_blocks = _named_blocks(blade_block, "nibladegeometry")
            if len(geometry_blocks) != 1:
                raise ValueError(f"blade {blade_name} must contain one NIBladeGeometry")
            suction = _surface_sections(geometry_blocks[0], "suction")
            pressure = _surface_sections(geometry_blocks[0], "pressure")
            if len(suction) != len(pressure) or not suction:
                raise ValueError(
                    f"blade {blade_name} has inconsistent suction/pressure sections"
                )
            radial_projection = _is_radial_blade(row_name, suction, pressure)
            displayed_sections: list[dict[str, Any]] = []
            for section_index, label in _displayed_section_indices(len(suction)):
                profile_2d = _section_profile_coordinates(
                    suction[section_index],
                    pressure[section_index],
                    radial=radial_projection,
                )
                suction_count = len(suction[section_index])
                displayed_sections.append(
                    {
                        "source_index": section_index,
                        "span_fraction": (
                            section_index / (len(suction) - 1)
                            if len(suction) > 1
                            else 0.0
                        ),
                        "label": label,
                        "profile": profile_2d.tolist(),
                        "suction": profile_2d[:suction_count].tolist(),
                        "pressure": profile_2d[suction_count - 1 :].tolist(),
                    }
                )
            rows[blade_name] = {
                "id": blade_name,
                "label": COMPONENT_LABELS[blade_name],
                "row": row_name,
                "projection": (
                    "radial-tangential" if radial_projection else "meridional-tangential"
                ),
                "axis_labels": (
                    ["径向 y / mm", "周向 z / mm"]
                    if radial_projection
                    else ["子午弧长 m / mm", "周向弧长 t=r·θ / mm"]
                ),
                "source_section_count": len(suction),
                "sections": displayed_sections,
                "meridional_envelope": _meridional_blade_envelope(
                    suction, pressure
                ).tolist(),
            }

    flowpath: dict[str, list[list[float]]] = {}
    for curve_block in _named_blocks(lines, "basic_curve"):
        name, curve = _parse_basic_curve(curve_block)
        if name in {"hub", "shroud"}:
            flowpath[name] = curve.tolist()

    missing_rows = [name for name in COMPONENT_ORDER[:4] if name not in rows]
    missing_curves = [name for name in ("hub", "shroud") if name not in flowpath]
    if missing_rows or missing_curves:
        raise ValueError(
            "complete centrifugal geomTurbo diagnostics are missing "
            f"rows={missing_rows}, curves={missing_curves}"
        )
    return {
        "schema_version": DIAGNOSTIC_SCHEMA_VERSION,
        "assembly": "centrifugal-compressor-section-meridional",
        "units": "mm",
        "section_policy": "parameterized-root-tip-only-no-interpolation",
        "section_projection": {
            "type": "reference-geomturbo-row-dependent",
            "coordinates": {
                "radial": ["radial-y", "tangential-z"],
                "axial_or_mixed": ["m=projected-meridional-arc", "t=r*theta"],
            },
            "display": "closed-suction-pressure-profile-in-millimetres",
        },
        "rows": [rows[name] for name in COMPONENT_ORDER[:4]],
        "meridional": {
            "coordinate_system": {"horizontal": "axial_z", "vertical": "radius"},
            "hub": flowpath["hub"],
            "shroud": flowpath["shroud"],
        },
    }


def parse_centrifugal_assembly(path: str | Path) -> dict[str, Any]:
    """Parse the six-part complete machine from one embedded geomTurbo file."""

    source = Path(path)
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    components: dict[str, dict[str, Any]] = {}
    for row_block in _named_blocks(lines, "nirow"):
        row_name = _first_value(row_block, "NAME").split()[0]
        periodicity = int(_first_value(row_block, "PERIODICITY").split()[0])
        for blade_block in _named_blocks(row_block, "niblade"):
            blade_name = _first_value(blade_block, "NAME").split()[0]
            if blade_name not in COMPONENT_ORDER:
                continue
            geometry_blocks = _named_blocks(blade_block, "nibladegeometry")
            if len(geometry_blocks) != 1:
                raise ValueError(f"blade {blade_name} must contain one NIBladeGeometry")
            vertices, indices = _sections_mesh(
                _surface_sections(geometry_blocks[0], "suction"),
                _surface_sections(geometry_blocks[0], "pressure"),
            )
            components[blade_name] = {
                "id": blade_name,
                "label": COMPONENT_LABELS[blade_name],
                "kind": "blade-row",
                "row": row_name,
                "periodicity": periodicity,
                "default_visible": True,
                "material": {
                    "color": COMPONENT_COLORS[blade_name],
                    "opacity": 0.92,
                    "wireframe": False,
                },
                "mesh": {"vertices": vertices, "indices": indices},
                "instances": _instance_matrices(periodicity),
            }
    for curve_block in _named_blocks(lines, "basic_curve"):
        name, curve = _parse_basic_curve(curve_block)
        if name not in {"hub", "shroud"}:
            continue
        vertices, indices = _revolved_mesh(curve)
        components[name] = {
            "id": name,
            "label": COMPONENT_LABELS[name],
            "kind": "flowpath",
            "row": None,
            "periodicity": 1,
            "default_visible": True,
                "material": {
                    "color": COMPONENT_COLORS[name],
                    "opacity": 0.18 if name == "shroud" else 0.85,
                    "wireframe": False,
                },
            "mesh": {"vertices": vertices, "indices": indices},
            "instances": _instance_matrices(1),
        }
    missing = [name for name in COMPONENT_ORDER if name not in components]
    if missing:
        raise ValueError(f"complete centrifugal geomTurbo is missing embedded components: {missing}")
    ordered = [components[name] for name in COMPONENT_ORDER]
    bounds = _bounds(ordered)
    center = [
        (minimum + maximum) / 2
        for minimum, maximum in zip(bounds["min"], bounds["max"], strict=True)
    ]
    return {
        "schema_version": ASSEMBLY_SCHEMA_VERSION,
        "assembly": "centrifugal-compressor-full-annulus",
        "scope": "impeller+radial-diffuser+axial-diffuser+hub+shroud",
        "volute_included": False,
        "units": "mm",
        "coordinate_system": {"rotation_axis": "Z", "handedness": "right"},
        "bounds": bounds,
        "center": center,
        "components": ordered,
        "component_order": list(COMPONENT_ORDER),
        "default_view": {
            "mode": "isometric",
            "camera_direction": [1.0, -1.0, 0.75],
            "shroud_transparent": True,
        },
    }


def iter_instanced_triangles(
    component: Mapping[str, Any], *, triangle_stride: int = 1
) -> Iterable[np.ndarray]:
    vertices = np.asarray(component["mesh"]["vertices"], dtype=float)
    indices = np.asarray(component["mesh"]["indices"], dtype=int)[::triangle_stride]
    for instance in range(int(component["periodicity"])):
        angle = 2 * math.pi * instance / int(component["periodicity"])
        cosine, sine = math.cos(angle), math.sin(angle)
        rotated = vertices.copy()
        rotated[:, 0] = cosine * vertices[:, 0] - sine * vertices[:, 1]
        rotated[:, 1] = sine * vertices[:, 0] + cosine * vertices[:, 1]
        for face in indices:
            yield rotated[face]


__all__ = [
    "ASSEMBLY_SCHEMA_VERSION",
    "COMPONENT_LABELS",
    "COMPONENT_ORDER",
    "DIAGNOSTIC_SCHEMA_VERSION",
    "iter_instanced_triangles",
    "parse_centrifugal_assembly",
    "parse_centrifugal_diagnostics",
    "read_centrifugal_row_periodicities",
]
