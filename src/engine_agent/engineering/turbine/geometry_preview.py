"""Build browser and static previews for a complete two-row turbine assembly."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from engine_agent.engineering.compressor.matplotlib_policy import matplotlib_serialized
from engine_agent.engineering.turbomachinery_geometry import (
    project_geomturbo_profile_to_mt,
)
from engine_agent.engineering.turbine.profile_reverse_parameterization.blade_reader import (
    read_geomturbo_project,
)


SCHEMA_VERSION = "turbine-assembly-v1"
DIAGNOSTIC_SCHEMA_VERSION = "turbine-section-meridional-v1"
_ROW_COLORS = ("#4C78A8", "#F58518", "#54A24B", "#E45756")


def _resample(points: np.ndarray, count: int) -> np.ndarray:
    if len(points) == count:
        return points
    distance = np.concatenate(
        ([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1)))
    )
    if distance[-1] <= 0.0:
        return np.repeat(points[:1], count, axis=0)
    sample = np.linspace(0.0, distance[-1], count)
    return np.column_stack(
        [np.interp(sample, distance, points[:, axis]) for axis in range(3)]
    )


def _browser_coordinates(points: Sequence[Sequence[float]]) -> np.ndarray:
    """Map internal [axial, tangential, radial] metres to browser XYZ millimetres."""

    internal = np.asarray(points, dtype=float)
    return internal[:, [2, 1, 0]] * 1000.0


def _blade_mesh(
    suction: Sequence[np.ndarray],
    pressure: Sequence[np.ndarray],
    *,
    max_points: int = 120,
) -> tuple[list[list[float]], list[list[int]]]:
    if len(suction) < 2 or len(pressure) < 2:
        raise ValueError("a turbine row requires at least two span sections")
    count = min(max_points, *(len(section) for section in (*suction, *pressure)))
    vertices: list[list[float]] = []
    triangles: list[list[int]] = []
    for sections in (suction, pressure):
        base = len(vertices)
        normalized = [_resample(section, count) for section in sections]
        vertices.extend(np.vstack(normalized).tolist())
        for span in range(len(normalized) - 1):
            for chord in range(count - 1):
                a = base + span * count + chord
                b = a + 1
                c = base + (span + 1) * count + chord
                d = c + 1
                triangles.extend(([a, b, c], [b, d, c]))
    return vertices, triangles


def _revolved_mesh(
    axial_radial: Sequence[Sequence[float]],
    *,
    theta_count: int = 96,
) -> tuple[list[list[float]], list[list[int]]]:
    zr = np.asarray(axial_radial, dtype=float) * 1000.0
    theta = np.linspace(0.0, 2.0 * math.pi, theta_count, endpoint=False)
    vertices = [
        [float(radius * math.cos(angle)), float(radius * math.sin(angle)), float(axial)]
        for axial, radius in zr
        for angle in theta
    ]
    triangles: list[list[int]] = []
    for axial_index in range(len(zr) - 1):
        for angular in range(theta_count):
            next_angular = (angular + 1) % theta_count
            a = axial_index * theta_count + angular
            b = axial_index * theta_count + next_angular
            c = (axial_index + 1) * theta_count + angular
            d = (axial_index + 1) * theta_count + next_angular
            triangles.extend(([a, b, c], [b, d, c]))
    return vertices, triangles


def _instance_matrices(count: int) -> list[list[float]]:
    result: list[list[float]] = []
    for index in range(count):
        angle = 2.0 * math.pi * index / count
        cosine, sine = math.cos(angle), math.sin(angle)
        result.append(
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
    return result


def _bounds(components: Sequence[Mapping[str, Any]]) -> dict[str, list[float]]:
    points: list[np.ndarray] = []
    for component in components:
        vertices = np.asarray(component["mesh"]["vertices"], dtype=float)
        for index in range(int(component["periodicity"])):
            angle = 2.0 * math.pi * index / int(component["periodicity"])
            cosine, sine = math.cos(angle), math.sin(angle)
            rotated = vertices.copy()
            rotated[:, 0] = cosine * vertices[:, 0] - sine * vertices[:, 1]
            rotated[:, 1] = sine * vertices[:, 0] + cosine * vertices[:, 1]
            points.append(rotated)
    array = np.vstack(points)
    return {"min": array.min(axis=0).tolist(), "max": array.max(axis=0).tolist()}


def _displayed_section_indices(section_count: int) -> list[tuple[int, str]]:
    if section_count < 1:
        return []
    if section_count == 1:
        return [(0, "截面")]
    if section_count == 2:
        return [(0, "叶根"), (1, "叶尖")]
    return [(0, "叶根"), (section_count // 2, "叶中"), (section_count - 1, "叶尖")]


def _section_profile_coordinates(
    suction: Sequence[Sequence[float]], pressure: Sequence[Sequence[float]]
) -> np.ndarray:
    """Return one closed turbine section in millimetre ``m-t`` coordinates."""

    suction_array = np.asarray(suction, dtype=float)
    pressure_array = np.asarray(pressure, dtype=float)
    if suction_array.ndim != 2 or suction_array.shape[1] != 3 or len(suction_array) < 2:
        raise ValueError("turbine suction section must contain at least two XYZ points")
    if pressure_array.ndim != 2 or pressure_array.shape[1] != 3 or len(pressure_array) < 2:
        raise ValueError("turbine pressure section must contain at least two XYZ points")
    # Turbine internal order is [axial, tangential, radial] metres.  Convert to
    # the common geomTurbo order [tangential, radial, axial] millimetres before
    # applying exactly the same projection used by the compressor.
    suction_geomturbo = suction_array[:, [1, 2, 0]] * 1000.0
    pressure_geomturbo = pressure_array[:, [1, 2, 0]] * 1000.0
    closed_profile = np.vstack(
        (np.flip(suction_geomturbo, axis=0), pressure_geomturbo[1:, :])
    )
    return project_geomturbo_profile_to_mt(
        closed_profile,
        reference_endpoint="maximum_axial",
    )


def _convex_hull(points: np.ndarray) -> np.ndarray:
    unique = sorted({(float(point[0]), float(point[1])) for point in points})
    if len(unique) <= 2:
        return np.asarray(unique, dtype=float)

    def cross(
        origin: tuple[float, float],
        a: tuple[float, float],
        b: tuple[float, float],
    ) -> float:
        return (a[0] - origin[0]) * (b[1] - origin[1]) - (
            a[1] - origin[1]
        ) * (b[0] - origin[0])

    lower: list[tuple[float, float]] = []
    for point in unique:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], point) <= 0.0:
            lower.pop()
        lower.append(point)
    upper: list[tuple[float, float]] = []
    for point in reversed(unique):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], point) <= 0.0:
            upper.pop()
        upper.append(point)
    return np.asarray(lower[:-1] + upper[:-1], dtype=float)


def build_turbine_geometry_diagnostics(
    geomturbo_path: str | Path,
) -> dict[str, Any]:
    """Build real stator/rotor section and meridional diagnostic data."""

    project = read_geomturbo_project(geomturbo_path, calculate_source_sha256=False)
    if len(project.cascades) < 2:
        raise ValueError("the complete turbine geometry must contain stator and rotor rows")
    rows: list[dict[str, Any]] = []
    for index, cascade in enumerate(project.cascades):
        if not cascade.sections:
            raise ValueError(f"turbine row {index + 1} has no blade sections")
        sections: list[dict[str, Any]] = []
        for section_index, label in _displayed_section_indices(len(cascade.sections)):
            section = cascade.sections[section_index]
            if not section.suction_points or not section.pressure_points:
                raise ValueError(
                    f"turbine row {index + 1} section {section_index} is incomplete"
                )
            profile_2d = _section_profile_coordinates(
                section.suction_points, section.pressure_points
            )
            suction_count = len(section.suction_points)
            sections.append(
                {
                    "source_index": section_index,
                    "span_fraction": (
                        section_index / (len(cascade.sections) - 1)
                        if len(cascade.sections) > 1
                        else 0.0
                    ),
                    "label": label,
                    "profile": profile_2d.tolist(),
                    "suction": profile_2d[:suction_count].tolist(),
                    "pressure": profile_2d[suction_count - 1 :].tolist(),
                }
            )
        all_points = np.vstack(
            [
                np.asarray(points, dtype=float)
                for section in cascade.sections
                for points in (section.suction_points, section.pressure_points)
                if points
            ]
        )
        meridional_points = all_points[:, [0, 2]] * 1000.0
        role = "stator" if index % 2 == 0 else "rotor"
        rows.append(
            {
                "id": f"row_{index + 1}",
                "label": f"第 {index + 1} 排（{'静子' if role == 'stator' else '转子'}）",
                "name": cascade.name,
                "role": role,
                "source_section_count": len(cascade.sections),
                "sections": sections,
                "meridional_envelope": _convex_hull(meridional_points).tolist(),
            }
        )
    flowpath: dict[str, list[list[float]]] = {}
    for name in ("hub", "shroud"):
        curve = project.channel_curves.get(name)
        if curve is None or len(curve.points) < 2:
            raise ValueError(f"complete turbine geometry is missing the {name} channel")
        flowpath[name] = (np.asarray(curve.points, dtype=float) * 1000.0).tolist()
    return {
        "schema_version": DIAGNOSTIC_SCHEMA_VERSION,
        "assembly": "axial-turbine-section-meridional",
        "units": "mm",
        "section_policy": "source-sections-only-no-interpolation",
        "section_projection": {
            "type": "reference-geomturbo-mt",
            "coordinates": ["m=projected-meridional-arc", "t=r*theta"],
            "display": "closed-suction-pressure-profile-in-millimetres",
        },
        "rows": rows,
        "meridional": {
            "coordinate_system": {"horizontal": "axial", "vertical": "radius"},
            "hub": flowpath["hub"],
            "shroud": flowpath["shroud"],
        },
    }


def build_turbine_assembly(geomturbo_path: str | Path) -> dict[str, Any]:
    """Parse the final geomTurbo into two base blade meshes plus hub/shroud."""

    project = read_geomturbo_project(geomturbo_path, calculate_source_sha256=False)
    if len(project.cascades) < 2:
        raise ValueError("the complete turbine geometry must contain stator and rotor rows")
    components: list[dict[str, Any]] = []
    row_ids: list[str] = []
    for index, cascade in enumerate(project.cascades):
        periodicity = int(cascade.periodicity or cascade.blade_count or 0)
        if periodicity < 1:
            raise ValueError(f"turbine row {index + 1} has no valid blade count")
        suction = [
            _browser_coordinates(section.suction_points) for section in cascade.sections
        ]
        pressure = [
            _browser_coordinates(section.pressure_points) for section in cascade.sections
        ]
        vertices, triangles = _blade_mesh(suction, pressure)
        row_id = f"row_{index + 1}"
        row_ids.append(row_id)
        role = "stator" if index % 2 == 0 else "rotor"
        components.append(
            {
                "id": row_id,
                "label": f"第 {index + 1} 排（{'静子' if role == 'stator' else '转子'}）",
                "kind": "blade-row",
                "row": cascade.name,
                "role": role,
                "periodicity": periodicity,
                "default_visible": True,
                "material": {
                    "color": _ROW_COLORS[index % len(_ROW_COLORS)],
                    "opacity": 0.94,
                    "wireframe": False,
                },
                "mesh": {"vertices": vertices, "indices": triangles},
                "instances": _instance_matrices(periodicity),
            }
        )
    for name, label, color, opacity in (
        ("hub", "轮毂流道", "#6B7280", 0.84),
        ("shroud", "机匣流道", "#374151", 0.16),
    ):
        curve = project.channel_curves.get(name)
        if curve is None or len(curve.points) < 2:
            raise ValueError(f"complete turbine geometry is missing the {name} channel")
        vertices, triangles = _revolved_mesh(curve.points)
        components.append(
            {
                "id": name,
                "label": label,
                "kind": "flowpath",
                "row": None,
                "periodicity": 1,
                "default_visible": True,
                "material": {
                    "color": color,
                    "opacity": opacity,
                    "wireframe": False,
                },
                "mesh": {"vertices": vertices, "indices": triangles},
                "instances": _instance_matrices(1),
            }
        )
    bounds = _bounds(components)
    center = [
        (minimum + maximum) / 2.0
        for minimum, maximum in zip(bounds["min"], bounds["max"], strict=True)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "assembly": "axial-turbine-full-annulus",
        "scope": "all-blade-rows+hub+shroud",
        "units": "mm",
        "coordinate_system": {"rotation_axis": "Z", "handedness": "right"},
        "bounds": bounds,
        "center": center,
        "components": components,
        "component_order": [*row_ids, "hub", "shroud"],
        "default_view": {
            "mode": "isometric",
            "camera_direction": [1.0, -1.0, 0.72],
            "shroud_transparent": True,
        },
    }


def iter_instanced_triangles(component: Mapping[str, Any]) -> Iterable[np.ndarray]:
    vertices = np.asarray(component["mesh"]["vertices"], dtype=float)
    triangles = np.asarray(component["mesh"]["indices"], dtype=int)
    for index in range(int(component["periodicity"])):
        angle = 2.0 * math.pi * index / int(component["periodicity"])
        cosine, sine = math.cos(angle), math.sin(angle)
        rotated = vertices.copy()
        rotated[:, 0] = cosine * vertices[:, 0] - sine * vertices[:, 1]
        rotated[:, 1] = sine * vertices[:, 0] + cosine * vertices[:, 1]
        for triangle in triangles:
            yield rotated[triangle]


@matplotlib_serialized
def render_turbine_diagnostics(
    geomturbo_path: str | Path,
    image_path: str | Path,
) -> dict[str, Any]:
    """Write one combined real-section and meridional-plane PNG."""

    import matplotlib.pyplot as plt

    diagnostics = build_turbine_geometry_diagnostics(geomturbo_path)
    image = Path(image_path)
    image.parent.mkdir(parents=True, exist_ok=True)
    colors = ("#2563EB", "#16A34A", "#DC2626")
    with plt.rc_context(
        {
            "font.sans-serif": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
            "axes.unicode_minus": False,
        }
    ):
        figure = plt.figure(figsize=(15, 10), facecolor="white")
        grid = figure.add_gridspec(2, 2, height_ratios=(1.0, 1.08))
        section_axes = (
            figure.add_subplot(grid[0, 0]),
            figure.add_subplot(grid[0, 1]),
        )
        meridional_axis = figure.add_subplot(grid[1, :])
        for axis, row in zip(section_axes, diagnostics["rows"][:2], strict=True):
            for color, section in zip(colors, row["sections"], strict=False):
                profile = np.asarray(section["profile"], dtype=float)
                axis.plot(
                    profile[:, 0],
                    profile[:, 1],
                    color=color,
                    linewidth=1.8,
                    label=section["label"],
                )
            axis.set_title(
                f"{row['label']}（源截面 {row['source_section_count']} 个）",
                fontsize=13,
            )
            axis.set_xlabel("子午弧长 m / mm")
            axis.set_ylabel("周向弧长 t=r·θ / mm")
            axis.set_aspect("equal", adjustable="datalim")
            axis.grid(True, alpha=0.22)
            axis.legend(loc="best", fontsize=9)
            axis.text(
                0.02,
                0.02,
                "闭合真实叶型：参考流线 m–t 展开",
                transform=axis.transAxes,
                fontsize=8,
                color="#4B5563",
            )

        meridional = diagnostics["meridional"]
        hub = np.asarray(meridional["hub"], dtype=float)
        shroud = np.asarray(meridional["shroud"], dtype=float)
        meridional_axis.plot(
            hub[:, 0], hub[:, 1], color="#111827", linewidth=2.2, label="轮毂"
        )
        meridional_axis.plot(
            shroud[:, 0],
            shroud[:, 1],
            color="#6B7280",
            linewidth=2.2,
            label="机匣",
        )
        for index, row in enumerate(diagnostics["rows"]):
            envelope = np.asarray(row["meridional_envelope"], dtype=float)
            if len(envelope) < 3:
                continue
            color = _ROW_COLORS[index % len(_ROW_COLORS)]
            closed = np.vstack((envelope, envelope[0]))
            meridional_axis.fill(
                envelope[:, 0],
                envelope[:, 1],
                color=color,
                alpha=0.22,
                label=row["label"],
            )
            meridional_axis.plot(
                closed[:, 0], closed[:, 1], color=color, linewidth=1.0
            )
        meridional_axis.set_title("完整两排涡轮子午面", fontsize=13)
        meridional_axis.set_xlabel("轴向 / mm")
        meridional_axis.set_ylabel("半径 / mm")
        meridional_axis.set_aspect("equal", adjustable="datalim")
        meridional_axis.grid(True, alpha=0.22)
        meridional_axis.legend(loc="best", fontsize=9, ncol=2)
        figure.suptitle(
            "涡轮二维叶型 m–t 截面与子午面（仅使用真实源截面）",
            fontsize=17,
            y=0.99,
        )
        figure.tight_layout(rect=(0.0, 0.0, 1.0, 0.965))
        try:
            figure.savefig(image, dpi=150, bbox_inches="tight")
        finally:
            plt.close(figure)
    return {
        "schema_version": DIAGNOSTIC_SCHEMA_VERSION,
        "image_path": str(image),
        "section_counts": {
            row["id"]: row["source_section_count"] for row in diagnostics["rows"]
        },
        "displayed_sections": {
            row["id"]: [section["label"] for section in row["sections"]]
            for row in diagnostics["rows"]
        },
    }


@matplotlib_serialized
def render_turbine_preview(
    geomturbo_path: str | Path,
    image_path: str | Path,
    json_path: str | Path,
) -> dict[str, Any]:
    """Write a full-annulus isometric PNG and instanced browser scene JSON."""

    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    assembly = build_turbine_assembly(geomturbo_path)
    image = Path(image_path)
    scene = Path(json_path)
    image.parent.mkdir(parents=True, exist_ok=True)
    scene.parent.mkdir(parents=True, exist_ok=True)
    figure = plt.figure(figsize=(12, 9), facecolor="white")
    axes = figure.add_subplot(111, projection="3d")
    for component in sorted(
        assembly["components"], key=lambda item: 0 if item["kind"] == "flowpath" else 1
    ):
        opacity = 0.07 if component["id"] == "shroud" else component["material"]["opacity"]
        axes.add_collection3d(
            Poly3DCollection(
                list(iter_instanced_triangles(component)),
                facecolor=component["material"]["color"],
                edgecolor="none",
                linewidth=0.05,
                alpha=opacity,
            )
        )
    lower = np.asarray(assembly["bounds"]["min"], dtype=float)
    upper = np.asarray(assembly["bounds"]["max"], dtype=float)
    center = (lower + upper) / 2.0
    radius = max(float(np.max(upper - lower)) / 2.0, 1.0)
    axes.set_xlim(center[0] - radius, center[0] + radius)
    axes.set_ylim(center[1] - radius, center[1] + radius)
    axes.set_zlim(center[2] - radius, center[2] + radius)
    axes.set_box_aspect((1, 1, 1))
    axes.view_init(elev=26, azim=-48)
    axes.set_axis_off()
    axes.set_title("Complete Turbine — Full Annulus", fontsize=16, pad=14)
    figure.tight_layout()
    figure.savefig(image, dpi=150, bbox_inches="tight")
    plt.close(figure)
    scene.write_text(
        json.dumps(assembly, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "components": assembly["component_order"],
        "instance_counts": {
            item["id"]: item["periodicity"] for item in assembly["components"]
        },
        "image_path": str(image),
        "json_path": str(scene),
    }


__all__ = [
    "DIAGNOSTIC_SCHEMA_VERSION",
    "SCHEMA_VERSION",
    "build_turbine_geometry_diagnostics",
    "build_turbine_assembly",
    "iter_instanced_triangles",
    "render_turbine_diagnostics",
    "render_turbine_preview",
]
