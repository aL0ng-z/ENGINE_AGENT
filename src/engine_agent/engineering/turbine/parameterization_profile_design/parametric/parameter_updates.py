"""Parameter update helpers shared by 2D UI, scripts, and batch workflows."""

from __future__ import annotations

import logging
import math
from typing import Any

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.blade_2d_unit import TurbineBlade2DUnit
from engine_agent.engineering.turbine.parameterization_profile_design.curve_methods import convert_body_curve
from engine_agent.engineering.turbine.parameterization_profile_design.editor import (
    clear_generated_parametric_geometry,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.continuity import (
    enforce_parametric_continuity,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.keypoints import (
    enforce_parametric_key_point_tangency,
    parametric_segment_tangent_directions,
)
from engine_agent.engineering.turbine.parameterization_profile_design.schems import (
    DesignInput2D,
    calculate_open_from_throat_pitch_ratio,
    calculate_throat_pitch_ratio,
    resolve_dependent_blade_dimensions,
)


BODY_ORDER_FIELDS = {
    "suction_pre_throat_order": "r25_control_count",
    "suction_post_throat_order": "r53_control_count",
    "pressure_side_order": "r41_control_count",
}

logger = logging.getLogger(__name__)

GEOMETRY_REBUILD_FIELDS = {
    "chord",
    "pitch",
    "open",
    "throat_pitch_ratio",
    "throat_input_mode",
    "stagger",
    "theta_in",
    "theta_out",
    "radius_in",
    "radius_out",
    "wedge_in_suction",
    "wedge_in_pressure",
    "wedge_out_suction",
    "wedge_out_pressure",
    "unguided_turning",
    "leading_edge_shape",
    "trailing_edge_shape",
    "leading_edge_fullness",
    "trailing_edge_fullness",
    "beta_25",
    "beta_52",
    "beta_53",
    "beta_35",
    "beta_41",
    "beta_14",
    "pressure_mid_chord_fraction",
    "pressure_mid_normal_fraction",
}
EDGE_PRESET_FIELDS = {
    "leading_edge_shape",
    "trailing_edge_shape",
    "leading_edge_fullness",
    "trailing_edge_fullness",
}

BODY_STRUCTURE_FIELDS = {
    "body_curve_method",
    "suction_pre_throat_order",
    "suction_post_throat_order",
    "pressure_side_order",
    "r25_control_count",
    "r53_control_count",
    "r41_control_count",
}

DEPENDENT_DIMENSION_FIELDS = {
    "chord",
    "axial_chord",
    "stagger",
    "pitch",
    "radius",
    "blade_count",
}


def active_body_count_fields(stagger: float | None) -> dict[str, str]:
    del stagger
    return BODY_ORDER_FIELDS


def active_body_curve_fields(stagger: float | None) -> tuple[str, str, str]:
    del stagger
    return ("r25_cp", "r53_cp", "r41_cp")


def bounded_control_count(value: object, default: int = 4) -> int:
    try:
        count = int(value if value is not None else default)
    except (TypeError, ValueError):
        count = int(default)
    return max(4, min(8, count))


def body_count_updates(
    stagger: float | None,
    suction_pre: int,
    suction_post: int,
    pressure: int,
) -> dict[str, int | float | None]:
    updates: dict[str, int | float | None] = {
        "suction_pre_throat_order": bounded_control_count(suction_pre),
        "suction_post_throat_order": bounded_control_count(suction_post),
        "pressure_side_order": bounded_control_count(pressure),
        "r25_control_count": None,
        "r53_control_count": None,
        "r41_control_count": None,
        "r23_control_count": None,
        "r45_control_count": None,
        "r51_control_count": None,
    }
    active = active_body_count_fields(stagger)
    updates[active["suction_pre_throat_order"]] = updates["suction_pre_throat_order"]
    updates[active["suction_post_throat_order"]] = updates["suction_post_throat_order"]
    updates[active["pressure_side_order"]] = updates["pressure_side_order"]
    if updates["pressure_side_order"] == 4:
        updates["pressure_mid_chord_fraction"] = 0.0
        updates["pressure_mid_normal_fraction"] = 0.0
    return updates


def prepare_parameter_candidate(
    design: DesignInput2D,
    updates: dict[str, Any],
) -> DesignInput2D:
    """Prepare a parameter candidate using the current 2D rebuild rules."""

    normalized_updates = _normalize_parameter_updates(design, updates)
    if _requires_geometry_regeneration(design, normalized_updates):
        candidate = design.model_copy(update=normalized_updates)
        return clear_generated_parametric_geometry(candidate)

    source_method = design.body_curve_method
    target_method = normalized_updates.get("body_curve_method", source_method)
    if target_method != source_method:
        source_knots = dict(design.body_curve_knot_vectors or {})
        converted_knots: dict[str, list[float]] = {}
        for field in active_body_curve_fields(design.stagger):
            controls = getattr(design, field, None)
            if not controls:
                continue
            segment_name = field.removesuffix("_cp")
            converted = convert_body_curve(
                controls,
                source_method,
                target_method,
                delta=design.delta,
                knot_vector=source_knots.get(segment_name),
            )
            normalized_updates[field] = [
                tuple(point) for point in converted.control_points.tolist()
            ]
            if target_method == "nurbs":
                converted_knots[segment_name] = converted.knot_vector
        normalized_updates["body_curve_knot_vectors"] = converted_knots or None

    return design.model_copy(update=normalized_updates)


def apply_parameter_updates_preserving_shape(
    unit: TurbineBlade2DUnit,
    design: DesignInput2D,
    updates: dict[str, Any],
    *,
    preserve_shape: bool = False,
) -> DesignInput2D:
    """Apply parameter updates and optionally transfer manual shape residuals."""

    normalized_updates = _normalize_parameter_updates(design, updates)
    if preserve_shape and _structure_changes(design, normalized_updates):
        logger.warning(
            "Preserve edited shape skipped because curve method or control count changed"
        )
        candidate = design.model_copy(update=normalized_updates)
        return unit.input_param(clear_generated_parametric_geometry(candidate))
    should_rebuild = _requires_geometry_regeneration(design, normalized_updates)
    descriptors: dict[str, Any] = {}
    if preserve_shape and should_rebuild:
        old_baseline = unit.input_param(clear_generated_parametric_geometry(design))
        try:
            target_free_edge_mode = bool(
                normalized_updates.get("free_edge_mode", design.free_edge_mode)
            )
            descriptors = _capture_shape_residuals(
                design,
                old_baseline,
                include_free_edge_residuals=(
                    bool(design.free_edge_mode) and target_free_edge_mode
                ),
            )
        except ValueError as exc:
            logger.warning("Preserve edited shape skipped: %s", exc)
    candidate = prepare_parameter_candidate(design, normalized_updates)
    regenerated = unit.input_param(candidate)
    if not descriptors:
        return regenerated
    try:
        preserved = _apply_shape_residuals(regenerated, descriptors)
        return _refresh_existing_design(unit, preserved)
    except (TypeError, ValueError, FloatingPointError) as exc:
        logger.warning("Preserve edited shape fell back to parameter baseline: %s", exc)
        return regenerated


def _normalize_parameter_updates(
    design: DesignInput2D,
    updates: dict[str, Any],
) -> dict[str, Any]:
    normalized_updates = dict(updates)
    if DEPENDENT_DIMENSION_FIELDS.intersection(normalized_updates):
        dimension_values = {
            "chord": design.chord,
            "axial_chord": design.axial_chord,
            "stagger": design.stagger,
            "pitch": design.pitch,
            "radius": design.radius,
            "blade_count": design.blade_count,
        }
        for field in DEPENDENT_DIMENSION_FIELDS:
            if field in normalized_updates:
                dimension_values[field] = normalized_updates[field]
        chord_source = None
        if "chord" in normalized_updates and "axial_chord" not in normalized_updates:
            chord_source = "chord"
        elif "axial_chord" in normalized_updates and "chord" not in normalized_updates:
            chord_source = "axial_chord"
        resolved_dimensions = resolve_dependent_blade_dimensions(
            dimension_values,
            chord_source=chord_source,
        )
        for field in ("chord", "axial_chord", "pitch"):
            normalized_updates[field] = resolved_dimensions[field]
        for field in ("radius", "blade_count"):
            if field in normalized_updates:
                normalized_updates[field] = resolved_dimensions[field]

    pitch = float(normalized_updates.get("pitch", design.pitch))
    throat_mode = normalized_updates.get(
        "throat_input_mode", design.throat_input_mode
    )
    has_open = "open" in normalized_updates
    has_ratio = "throat_pitch_ratio" in normalized_updates
    if has_open and has_ratio:
        open_value = float(normalized_updates["open"])
        ratio = float(normalized_updates["throat_pitch_ratio"])
        expected = calculate_throat_pitch_ratio(open_value, pitch)
        if not math.isclose(ratio, expected, rel_tol=1e-9, abs_tol=1e-12):
            raise ValueError("open and throat_pitch_ratio updates are inconsistent")
    elif has_open:
        open_value = float(normalized_updates["open"])
        ratio = calculate_throat_pitch_ratio(open_value, pitch)
        normalized_updates["throat_pitch_ratio"] = ratio
    elif has_ratio:
        ratio = float(normalized_updates["throat_pitch_ratio"])
        open_value = calculate_open_from_throat_pitch_ratio(ratio, pitch)
        normalized_updates["open"] = open_value
    elif "pitch" in normalized_updates:
        if throat_mode == "throat_pitch_ratio":
            ratio = float(design.throat_pitch_ratio)
            normalized_updates["open"] = calculate_open_from_throat_pitch_ratio(
                ratio, pitch
            )
        else:
            open_value = float(design.open)
            normalized_updates["throat_pitch_ratio"] = (
                calculate_throat_pitch_ratio(open_value, pitch)
            )
    if has_open or has_ratio:
        normalized_updates["throat_input_mode"] = throat_mode
    active_counts = active_body_count_fields(
        normalized_updates.get("stagger", design.stagger)
    )
    for generic_field, legacy_field in active_counts.items():
        if generic_field in normalized_updates and legacy_field not in normalized_updates:
            normalized_updates[legacy_field] = normalized_updates[generic_field]
    if int(normalized_updates.get("pressure_side_order", design.pressure_side_order)) == 4:
        normalized_updates["pressure_mid_chord_fraction"] = 0.0
        normalized_updates["pressure_mid_normal_fraction"] = 0.0
    return normalized_updates


def _values_differ(left: object, right: object) -> bool:
    if left is None and right is None:
        return False
    try:
        left_float = float(left)
        right_float = float(right)
    except (TypeError, ValueError):
        return left != right
    if not (math.isfinite(left_float) and math.isfinite(right_float)):
        return left_float != right_float
    return not math.isclose(left_float, right_float, rel_tol=0.0, abs_tol=1e-12)


def _requires_geometry_regeneration(
    design: DesignInput2D,
    updates: dict[str, Any],
) -> bool:
    target_free_edge_mode = bool(updates.get("free_edge_mode", design.free_edge_mode))
    for field in GEOMETRY_REBUILD_FIELDS:
        if target_free_edge_mode and field in EDGE_PRESET_FIELDS:
            continue
        if field in updates and _values_differ(getattr(design, field, None), updates[field]):
            return True
    return False


def _structure_changes(
    design: DesignInput2D,
    updates: dict[str, Any],
) -> bool:
    return any(
        field in updates
        and _values_differ(getattr(design, field, None), updates[field])
        for field in BODY_STRUCTURE_FIELDS
    )


def _capture_shape_residuals(
    edited: DesignInput2D,
    baseline: DesignInput2D,
    *,
    include_free_edge_residuals: bool,
) -> dict[str, Any]:
    segment_names = ["r25", "r53", "r41"]
    if include_free_edge_residuals:
        segment_names.extend(("r12", "r34"))
    directions = parametric_segment_tangent_directions(baseline)
    segments: dict[str, dict[str, Any]] = {}
    for segment_name in segment_names:
        field = f"{segment_name}_cp"
        edited_points = np.asarray(getattr(edited, field, None), dtype=float)
        baseline_points = np.asarray(getattr(baseline, field, None), dtype=float)
        if (
            edited_points.ndim != 2
            or baseline_points.ndim != 2
            or edited_points.shape != baseline_points.shape
            or len(edited_points) < 4
        ):
            raise ValueError(f"{segment_name} control structure is incompatible")
        axis, normal, span = _segment_frame(baseline_points)
        start_direction, end_direction = directions[segment_name]
        descriptor: dict[str, Any] = {
            "start_handle_delta": _handle_ratio(
                edited_points, start_direction, side="start"
            )
            - _handle_ratio(baseline_points, start_direction, side="start"),
            "end_handle_delta": _handle_ratio(
                edited_points, end_direction, side="end"
            )
            - _handle_ratio(baseline_points, end_direction, side="end"),
            "middle_residuals": {},
        }
        for index in range(2, len(edited_points) - 2):
            residual = edited_points[index] - baseline_points[index]
            descriptor["middle_residuals"][index] = (
                float(np.dot(residual, axis) / span),
                float(np.dot(residual, normal) / span),
            )
        segments[segment_name] = descriptor
    result: dict[str, Any] = {"segments": segments}
    if include_free_edge_residuals:
        result["edge_weights"] = {
            "r12_weights": list(edited.r12_weights or []),
            "r34_weights": list(edited.r34_weights or []),
        }
    return result


def _apply_shape_residuals(
    design: DesignInput2D,
    descriptors: dict[str, Any],
) -> DesignInput2D:
    data = design.model_dump()
    directions = parametric_segment_tangent_directions(design)
    for segment_name, descriptor in descriptors["segments"].items():
        field = f"{segment_name}_cp"
        points = np.asarray(getattr(design, field, None), dtype=float)
        if points.ndim != 2 or len(points) < 4:
            raise ValueError(f"{segment_name} is unavailable in the new baseline")
        if any(
            index >= len(points) - 2
            for index in descriptor["middle_residuals"]
        ):
            raise ValueError(f"{segment_name} control count changed")
        axis, normal, span = _segment_frame(points)
        start_direction, end_direction = directions[segment_name]
        start_ratio = float(
            np.clip(
                _handle_ratio(points, start_direction, side="start")
                + descriptor["start_handle_delta"],
                0.02,
                2.0,
            )
        )
        end_ratio = float(
            np.clip(
                _handle_ratio(points, end_direction, side="end")
                + descriptor["end_handle_delta"],
                0.02,
                2.0,
            )
        )
        for index, (delta_s, delta_n) in descriptor["middle_residuals"].items():
            points[index] += span * (
                float(delta_s) * axis + float(delta_n) * normal
            )
        points[1] = points[0] + start_ratio * span * start_direction
        points[-2] = points[-1] - end_ratio * span * end_direction
        if not np.all(np.isfinite(points)):
            raise ValueError(f"{segment_name} produced non-finite control points")
        data[field] = [tuple(point) for point in points.tolist()]
    for field, weights in descriptors.get("edge_weights", {}).items():
        control_field = field.removesuffix("_weights") + "_cp"
        expected_count = len(data.get(control_field) or [])
        if weights and len(weights) == expected_count and all(
            math.isfinite(float(value)) and float(value) > 0.0 for value in weights
        ):
            data[field] = [float(value) for value in weights]
    preserved = DesignInput2D(**data)
    preserved = enforce_parametric_continuity(
        preserved,
        enforce_g1=bool(preserved.enforce_g1_continuity)
        or bool(preserved.enforce_g2_continuity),
        enforce_g2=bool(preserved.enforce_g2_continuity),
        lock_parametric_edges=not bool(preserved.free_edge_mode),
    )
    return enforce_parametric_key_point_tangency(preserved)


def _segment_frame(points: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    axis = np.asarray(points[-1], dtype=float) - np.asarray(points[0], dtype=float)
    span = float(np.linalg.norm(axis))
    if not math.isfinite(span) or span <= 1e-12:
        raise ValueError("curve endpoints must not coincide")
    axis /= span
    return axis, np.array([-axis[1], axis[0]], dtype=float), span


def _handle_ratio(
    points: np.ndarray,
    direction: np.ndarray,
    *,
    side: str,
) -> float:
    _, _, span = _segment_frame(points)
    if side == "start":
        handle = points[1] - points[0]
    elif side == "end":
        handle = points[-1] - points[-2]
    else:
        raise ValueError(f"unknown handle side: {side}")
    ratio = float(np.dot(handle, direction) / span)
    if not math.isfinite(ratio):
        raise ValueError("non-finite handle ratio")
    return ratio


def _refresh_existing_design(
    unit: TurbineBlade2DUnit,
    design: DesignInput2D,
) -> DesignInput2D:
    unit.update_param(design)
    throat = unit._impl.calculate_throat()
    refreshed = design.model_copy(deep=True)
    actual = float(throat["width"]) if throat else None
    refreshed.throat_actual = actual
    target = refreshed.throat_target
    refreshed.throat_error_pct = (
        (actual - target) / target * 100.0
        if actual is not None and target is not None and target > 0.0
        else None
    )
    unit.new_design_input_2D = refreshed
    return refreshed
