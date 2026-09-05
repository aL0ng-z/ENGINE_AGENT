"""Functional 2D editor logic migrated from the reference blade-design page."""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.parametric.continuity import (
    enforce_parametric_continuity,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.edge_geometry import (
    enforce_parametric_edge_geometry,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.keypoints import (
    enforce_parametric_key_point_tangency,
    parametric_segment_tangent_directions,
)
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D


CURVE_FIELDS = {
    "r12": "r12_cp",
    "r25": "r25_cp",
    "r53": "r53_cp",
    "r41": "r41_cp",
    "r34": "r34_cp",
    "library_suction": "library_suction_cp",
    "library_pressure": "library_pressure_cp",
}
PARAMETRIC_CURVE_FIELDS = (
    "r12_cp",
    "r25_cp",
    "r53_cp",
    "r41_cp",
    "r34_cp",
)
PARAMETRIC_KEY_FIELDS = (
    "key_point_1",
    "key_point_2",
    "key_point_3",
    "key_point_4",
    "key_point_5",
    "key_point_5_shape",
)
PARAMETRIC_DERIVED_FIELDS = (
    "throat_actual",
    "throat_error_pct",
)
PARAMETRIC_EDGE_WEIGHT_FIELDS = ("r12_weights", "r34_weights")


def _active_curve_fields(design: DesignInput2D) -> tuple[str, ...]:
    if design.geometry_mode == "library_shape":
        return ("r12_cp", "library_suction_cp", "library_pressure_cp", "r34_cp")
    return ("r12_cp", "r25_cp", "r53_cp", "r41_cp", "r34_cp")


def _as_point(value: Any) -> tuple[float, float]:
    try:
        x, y = value
        point = (float(x), float(y))
    except (TypeError, ValueError) as exc:
        raise ValueError("control point must contain two finite coordinates") from exc
    if not all(math.isfinite(coord) for coord in point):
        raise ValueError("control point coordinates must be finite")
    return point


def design_curves(design: DesignInput2D) -> dict[str, list[tuple[float, float]]]:
    """Return the active reference curve fields without decorative editor layers."""
    curves: dict[str, list[tuple[float, float]]] = {}
    for field in _active_curve_fields(design):
        points = getattr(design, field, None)
        if points:
            curves[field] = [_as_point(point) for point in points]
    return curves


def orient_point(
    point: tuple[float, float], coordinate_system: str
) -> tuple[float, float]:
    if coordinate_system == "horizontal":
        return point
    if coordinate_system == "vertical":
        return (point[1], -point[0])
    raise ValueError(f"unknown coordinate system: {coordinate_system}")


def model_point(
    point: tuple[float, float], coordinate_system: str
) -> tuple[float, float]:
    if coordinate_system == "horizontal":
        return point
    if coordinate_system == "vertical":
        return (-point[1], point[0])
    raise ValueError(f"unknown coordinate system: {coordinate_system}")


def _active_curve_sequence(design: DesignInput2D) -> tuple[str, ...]:
    if design.geometry_mode == "library_shape":
        return ()
    return ("r12", "r25", "r53", "r34", "r41")


def _curve_points(design: DesignInput2D, curve_name: str) -> list[tuple[float, float]]:
    field = CURVE_FIELDS.get(curve_name)
    if field is None:
        return []
    return [_as_point(point) for point in (getattr(design, field, None) or [])]


def _orient_vector(
    vector: tuple[float, float], coordinate_system: str
) -> tuple[float, float]:
    if coordinate_system == "horizontal":
        return vector
    if coordinate_system == "vertical":
        return (vector[1], -vector[0])
    raise ValueError(f"unknown coordinate system: {coordinate_system}")


def _line_constraint(
    origin: tuple[float, float],
    reference: tuple[float, float],
    coordinate_system: str,
) -> dict[str, Any] | None:
    dx = origin[0] - reference[0]
    dy = origin[1] - reference[1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return None
    oriented_origin = orient_point(origin, coordinate_system)
    oriented_direction = _orient_vector((dx / length, dy / length), coordinate_system)
    return {
        "type": "line",
        "origin": oriented_origin,
        "direction": oriented_direction,
    }


def control_point_drag_constraint(
    design: DesignInput2D,
    segment_name: str,
    point_index: int,
    coordinate_system: str = "horizontal",
) -> dict[str, Any] | None:
    """Return the parameter-defined tangent line for an endpoint handle."""
    if segment_name not in CURVE_FIELDS:
        raise ValueError(f"unknown curve: {segment_name}")
    if coordinate_system not in {"horizontal", "vertical"}:
        raise ValueError(f"unknown coordinate system: {coordinate_system}")
    if design.geometry_mode == "library_shape":
        return None
    points = _curve_points(design, segment_name)
    if len(points) < 4:
        return None
    directions = parametric_segment_tangent_directions(design)
    if segment_name not in directions:
        return None
    start_direction, end_direction = directions[segment_name]
    if point_index == 1:
        origin = points[0]
        reference = tuple(np.asarray(origin) - start_direction)
        return _line_constraint(origin, reference, coordinate_system)
    if point_index == len(points) - 2:
        origin = points[-1]
        reference = tuple(np.asarray(origin) - end_direction)
        return _line_constraint(origin, reference, coordinate_system)
    return None


def project_point_to_constraint(
    point: tuple[float, float],
    constraint: dict[str, Any] | None,
) -> tuple[float, float]:
    """Project a display-space point onto a constraint line when one exists."""
    display_point = _as_point(point)
    if not constraint:
        return display_point
    if constraint.get("type") != "line":
        return display_point
    origin = _as_point(constraint.get("origin"))
    direction = _as_point(constraint.get("direction"))
    denom = direction[0] * direction[0] + direction[1] * direction[1]
    if denom <= 1e-24:
        return display_point
    offset_x = display_point[0] - origin[0]
    offset_y = display_point[1] - origin[1]
    scale = (offset_x * direction[0] + offset_y * direction[1]) / denom
    return (
        origin[0] + scale * direction[0],
        origin[1] + scale * direction[1],
    )


def clear_generated_parametric_geometry(design: DesignInput2D) -> DesignInput2D:
    """Discard generated points so parameter changes rebuild the whole profile."""
    data = design.model_dump()
    for field in PARAMETRIC_CURVE_FIELDS:
        data[field] = None
    for field in PARAMETRIC_EDGE_WEIGHT_FIELDS:
        data[field] = None
    for field in PARAMETRIC_KEY_FIELDS:
        data.pop(field, None)
    for field in PARAMETRIC_DERIVED_FIELDS:
        data[field] = None
    data["body_curve_knot_vectors"] = None
    return DesignInput2D(**data)


def build_editor_state(
    design: DesignInput2D,
    active_orientation: str = "horizontal",
    revision: int = 0,
    *,
    preserve_shape_on_parameter_change: bool = False,
) -> dict[str, Any]:
    if active_orientation not in {"horizontal", "vertical"}:
        raise ValueError(f"unknown coordinate system: {active_orientation}")
    horizontal = design_curves(design)
    vertical = {
        field: [orient_point(point, "vertical") for point in points]
        for field, points in horizontal.items()
    }
    state = {
        "active_orientation": active_orientation,
        "coordinateSystem": active_orientation,
        "revision": int(revision),
        "horizontal_curves": horizontal,
        "vertical_curves": vertical,
    }
    if preserve_shape_on_parameter_change:
        state["preserve_shape_on_parameter_change"] = True
    return state


def control_point_is_editable(
    design: DesignInput2D,
    segment_name: str,
    point_index: int,
) -> bool:
    """Return whether a control point is a free editor handle."""
    if segment_name not in CURVE_FIELDS:
        raise ValueError(f"unknown curve: {segment_name}")
    points = getattr(design, CURVE_FIELDS[segment_name], None) or []
    if not points:
        raise ValueError(f"curve has no control points: {segment_name}")
    if point_index < 0 or point_index >= len(points):
        raise IndexError(f"control point index out of range: {point_index}")
    if point_index in {0, len(points) - 1}:
        return False
    if segment_name in {"r12", "r34"} and not design.free_edge_mode:
        return False
    return True


def apply_control_point_edit(
    design: DesignInput2D,
    segment_name: str,
    point_index: int,
    x: float,
    y: float,
    coordinate_system: str = "horizontal",
) -> DesignInput2D:
    """Apply one editor command and restore reference curve continuity."""
    if segment_name not in CURVE_FIELDS:
        raise ValueError(f"unknown curve: {segment_name}")
    display_point = project_point_to_constraint(
        _as_point((x, y)),
        control_point_drag_constraint(
            design,
            segment_name,
            point_index,
            coordinate_system,
        ),
    )
    new_point = model_point(display_point, coordinate_system)
    edited = design.model_copy(deep=True)
    field = CURVE_FIELDS[segment_name]
    points = list(getattr(edited, field, None) or [])
    if not points:
        raise ValueError(f"curve has no control points: {segment_name}")
    if point_index < 0 or point_index >= len(points):
        raise IndexError(f"control point index out of range: {point_index}")
    if point_index in {0, len(points) - 1}:
        raise ValueError("curve endpoints are key points and cannot be edited")
    if segment_name in {"r12", "r34"} and not edited.free_edge_mode:
        raise ValueError(f"curve is locked by edge geometry: {segment_name}")

    points[point_index] = new_point
    setattr(edited, field, points)

    if edited.geometry_mode != "library_shape":
        edited = enforce_parametric_edge_geometry(edited)
        enforce_g2 = bool(edited.enforce_g2_continuity)
        edited = enforce_parametric_continuity(
            edited,
            enforce_g1=bool(edited.enforce_g1_continuity) or enforce_g2,
            enforce_g2=enforce_g2,
            lock_parametric_edges=not bool(edited.free_edge_mode),
            edited_segment_name=segment_name,
            edited_point_index=point_index,
        )
        edited = enforce_parametric_key_point_tangency(edited)
    return edited


def save_editor_state(path: str | Path, state: dict[str, Any]) -> None:
    """Atomically save the reference EditorState2D JSON structure."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, target)
    except Exception:
        Path(temporary).unlink(missing_ok=True)
        raise
