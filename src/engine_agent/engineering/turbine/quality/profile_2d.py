"""Mandatory first-stage quality gates for final two-dimensional profiles."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from shapely.geometry import LinearRing, LineString, Polygon
from shapely.validation import explain_validity

from engine_agent.engineering.turbine.parameterization_profile_design.curve_methods import (
    evaluate_body_curve_parameters,
)
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D, Points2D

from .contracts import (
    ProfileQuality2DReport,
    ProfileQuality2DSettings,
    QualityCheck2D,
)
from .thickness import extract_inscribed_circle_thickness


def evaluate_profile_quality_2d(
    design: DesignInput2D,
    points: Points2D,
    settings: ProfileQuality2DSettings | None = None,
    *,
    cascade_index: int | None = None,
    section_index: int | None = None,
) -> ProfileQuality2DReport:
    """Evaluate mandatory geometry gates and record-only thickness diagnostics."""

    active = settings or ProfileQuality2DSettings()
    axial_chord = float(design.axial_chord)
    scale = axial_chord if math.isfinite(axial_chord) and axial_chord > 0.0 else 1.0
    length_tolerance = max(1e-12, active.relative_length_tolerance * scale)
    area_tolerance = max(1e-18, active.relative_area_tolerance * scale**2)
    suction = np.asarray(points.suction_points, dtype=float)
    pressure = np.asarray(points.pressure_points, dtype=float)

    checks: list[QualityCheck2D] = []
    finite = (
        suction.ndim == 2
        and pressure.ndim == 2
        and suction.shape[1:] == (2,)
        and pressure.shape[1:] == (2,)
        and len(suction) >= 2
        and len(pressure) >= 2
        and np.all(np.isfinite(suction))
        and np.all(np.isfinite(pressure))
        and _all_finite(design.model_dump(mode="python"))
    )
    checks.append(
        _check(
            "coordinates_non_finite",
            finite,
            None,
            None,
            "all profile and design coordinates are finite"
            if finite
            else "profile or design data contains non-finite coordinates",
        )
    )

    leading_gap = trailing_gap = math.inf
    if finite:
        leading_gap = float(np.linalg.norm(suction[0] - pressure[0]))
        trailing_gap = float(np.linalg.norm(suction[-1] - pressure[-1]))
    closure_gap = max(leading_gap, trailing_gap)
    closed = finite and closure_gap <= length_tolerance
    checks.append(
        _check(
            "profile_not_closed",
            closed,
            closure_gap if math.isfinite(closure_gap) else None,
            "m",
            "profile endpoints close within tolerance"
            if closed
            else "suction and pressure endpoints do not form a closed profile",
        )
    )

    ring: LinearRing | None = None
    polygon: Polygon | None = None
    if closed:
        coordinates = np.vstack((suction, pressure[-2:0:-1]))
        try:
            ring = LinearRing(coordinates)
            polygon = Polygon(ring)
        except Exception:
            ring = None
            polygon = None
    simple = bool(
        ring is not None
        and polygon is not None
        and ring.is_simple
        and polygon.is_valid
    )
    validity = explain_validity(polygon) if polygon is not None else "invalid ring"
    checks.append(
        _check(
            "profile_self_intersection",
            simple,
            None,
            None,
            "profile polygon is simple and valid"
            if simple
            else f"profile polygon is invalid: {validity}",
        )
    )

    area = float(polygon.area) if polygon is not None and simple else 0.0
    area_ok = simple and math.isfinite(area) and area > area_tolerance
    checks.append(
        _check(
            "profile_area_nonpositive",
            area_ok,
            area,
            "m^2",
            "profile area is positive"
            if area_ok
            else "profile area is degenerate or non-positive",
        )
    )

    clearance = _main_side_clearance(design) if finite else 0.0
    clearance_ok = math.isfinite(clearance) and clearance > length_tolerance
    checks.append(
        _check(
            "main_side_clearance_nonpositive",
            clearance_ok,
            clearance if math.isfinite(clearance) else None,
            "m",
            "main suction and pressure surfaces remain separated"
            if clearance_ok
            else "main suction and pressure surfaces intersect or touch",
        )
    )

    throat = design.throat_actual
    throat_value = float(throat) if throat is not None else math.nan
    throat_ok = math.isfinite(throat_value) and throat_value > length_tolerance
    checks.append(
        _check(
            "throat_nonpositive",
            throat_ok,
            throat_value if math.isfinite(throat_value) else None,
            "m",
            "actual throat width is positive"
            if throat_ok
            else "actual throat width is missing, non-finite, or non-positive",
        )
    )

    throat_error = design.throat_error_pct
    if throat_error is not None and not math.isfinite(float(throat_error)):
        throat_error = None
    thickness = extract_inscribed_circle_thickness(design, active)
    trailing_edge_thickness = _point_distance(
        design.key_point_3,
        design.key_point_4,
    )
    minimum_thickness = thickness.minimum_thickness
    thickness_ratio = (
        float(minimum_thickness) / trailing_edge_thickness
        if minimum_thickness is not None
        and math.isfinite(float(minimum_thickness))
        and float(minimum_thickness) > 0.0
        and math.isfinite(trailing_edge_thickness)
        and trailing_edge_thickness > length_tolerance
        else None
    )
    thickness_ratio_ok = (
        thickness_ratio is not None
        and thickness_ratio >= active.minimum_thickness_to_trailing_edge_ratio
    )
    checks.append(
        _check(
            "minimum_thickness_below_trailing_edge_limit",
            thickness_ratio_ok,
            thickness_ratio,
            "1",
            (
                "minimum body thickness satisfies the trailing-edge ratio limit"
                if thickness_ratio_ok
                else (
                    "minimum body thickness is unavailable or below the "
                    "trailing-edge ratio limit"
                )
            ),
        )
    )
    return ProfileQuality2DReport(
        status="passed" if all(item.passed for item in checks) else "failed",
        cascade_index=cascade_index,
        section_index=section_index,
        length_tolerance=length_tolerance,
        area_tolerance=area_tolerance,
        checks=tuple(checks),
        throat_error_pct=float(throat_error) if throat_error is not None else None,
        thickness=thickness,
    )


def _point_distance(
    first: tuple[float, float] | None,
    second: tuple[float, float] | None,
) -> float:
    if first is None or second is None:
        return math.nan
    first_point = np.asarray(first, dtype=float)
    second_point = np.asarray(second, dtype=float)
    if (
        first_point.shape != (2,)
        or second_point.shape != (2,)
        or not np.all(np.isfinite(first_point))
        or not np.all(np.isfinite(second_point))
    ):
        return math.nan
    return float(np.linalg.norm(first_point - second_point))


def _main_side_clearance(design: DesignInput2D) -> float:
    method = str(design.body_curve_method)
    knots = dict(design.body_curve_knot_vectors or {})
    values = np.linspace(0.0, 1.0, 501)
    suction_parts = [
        evaluate_body_curve_parameters(
            controls,
            method,
            values,
            knot_vector=knots.get(name),
        )
        for name, controls in (("r25", design.r25_cp), ("r53", design.r53_cp))
    ]
    suction = np.vstack((suction_parts[0], suction_parts[1][1:]))
    pressure = evaluate_body_curve_parameters(
        design.r41_cp,
        method,
        values,
        knot_vector=knots.get("r41"),
    )[::-1]
    return float(LineString(suction).distance(LineString(pressure)))


def _all_finite(value: Any) -> bool:
    if isinstance(value, dict):
        return all(_all_finite(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return all(_all_finite(item) for item in value)
    if isinstance(value, float):
        return math.isfinite(value)
    return True


def _check(
    rule_key: str,
    passed: bool,
    value: float | None,
    unit: str | None,
    message: str,
) -> QualityCheck2D:
    return QualityCheck2D(
        rule_key=rule_key,
        passed=bool(passed),
        value=value,
        unit=unit,
        message=message,
    )
