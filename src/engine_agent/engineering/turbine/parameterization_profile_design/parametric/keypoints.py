"""Parametric key-point and local-frame construction."""

import math
from typing import Dict, List, Optional, Tuple

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.parametric.common import (
    _arc_length_parameter,
    _bounded_beta,
    _finite_float,
    _fit_bspline_control_points,
    _normalize,
    _normalize_with_fallback,
    _open_uniform_knots,
    _point_or_none,
    _resample_polyline,
    _sample_bezier_like,
    _to_tuple_list,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.constants import PARAMETRIC_LIBRARY_CONTROL_COUNT
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.edge_conics import build_edge_conic
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D, resolve_design_wedge_fields


def _oriented_trailing_edge_angles(
    stagger: float,
    theta_out: float,
    wedge_out_suction: float,
    wedge_out_pressure: float,
    unguided_turning: float = 0.0,
) -> Tuple[float, float, float]:
    """Return P3, P4 and P5 angles from unsigned wedge and turning magnitudes."""

    orientation = 1.0 if stagger >= 0.0 else -1.0
    beta3 = theta_out + orientation * wedge_out_suction
    beta4 = theta_out - orientation * wedge_out_pressure
    beta5 = beta3 - orientation * unguided_turning
    return beta3, beta4, beta5


def key_point_tangent_angles(design: DesignInput2D) -> Dict[str, float]:
    """Return the physical P1-P5 tangent-line angles in radians."""

    design = resolve_design_wedge_fields(design)
    return _key_point_tangent_angles_from_values(
        math.radians(_finite_float(design.stagger, 0.0)),
        math.radians(_finite_float(design.theta_in, 0.0)),
        math.radians(_finite_float(design.theta_out, 0.0)),
        math.radians(_finite_float(design.wedge_in_suction, design.wedge_in or 2.0)),
        math.radians(_finite_float(design.wedge_in_pressure, design.wedge_in or 2.0)),
        math.radians(_finite_float(design.wedge_out_suction, 4.5)),
        math.radians(_finite_float(design.wedge_out_pressure, 4.5)),
        math.radians(_finite_float(design.unguided_turning, 5.0)),
    )


def _key_point_tangent_angles_from_values(
    stagger: float,
    theta_in: float,
    theta_out: float,
    wedge_in_suction: float,
    wedge_in_pressure: float,
    wedge_out_suction: float,
    wedge_out_pressure: float,
    unguided_turning: float,
) -> Dict[str, float]:
    orientation = 1.0 if stagger >= 0.0 else -1.0
    beta3, beta4, beta5 = _oriented_trailing_edge_angles(
        stagger,
        theta_out,
        wedge_out_suction,
        wedge_out_pressure,
        unguided_turning,
    )
    return {
        "P1": theta_in + orientation * wedge_in_pressure,
        "P2": theta_in - orientation * wedge_in_suction,
        "P3": beta3,
        "P4": beta4,
        "P5": beta5,
    }


def parametric_segment_tangent_directions(
    design: DesignInput2D,
) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """Return curve-oriented start/end tangent directions for all five segments."""

    angles = key_point_tangent_angles(design)
    tangent = {
        name: np.array([math.cos(angle), math.sin(angle)], dtype=float)
        for name, angle in angles.items()
    }
    return {
        "r12": (-tangent["P1"], tangent["P2"]),
        "r25": (tangent["P2"], tangent["P5"]),
        "r53": (tangent["P5"], tangent["P3"]),
        "r34": (tangent["P3"], -tangent["P4"]),
        "r41": (-tangent["P4"], -tangent["P1"]),
    }


def enforce_parametric_key_point_tangency(design: DesignInput2D) -> DesignInput2D:
    """Project every endpoint handle onto its parameter-defined tangent line."""

    directions = parametric_segment_tangent_directions(design)
    for segment_name, (start_direction, end_direction) in directions.items():
        field = f"{segment_name}_cp"
        values = getattr(design, field, None)
        if not values:
            continue
        points = np.asarray(values, dtype=float)
        if points.ndim != 2 or points.shape[1] != 2 or len(points) < 4:
            continue
        start_length = float(np.linalg.norm(points[1] - points[0]))
        end_length = float(np.linalg.norm(points[-1] - points[-2]))
        if start_length > 1e-12:
            points[1] = points[0] + start_length * start_direction
        if end_length > 1e-12:
            points[-2] = points[-1] - end_length * end_direction
        setattr(design, field, _to_tuple_list(points))
    return design


def _baseline_edge_cp_with_count(default_cp: np.ndarray, control_count: int) -> np.ndarray:
    count = max(3, int(control_count or len(default_cp)))
    default_arr = np.asarray(default_cp, dtype=float)
    if len(default_arr) == count:
        return default_arr.copy()
    if len(default_arr) < 2:
        return np.repeat(default_arr[:1], count, axis=0)

    p0 = default_arr[0]
    p3 = default_arr[-1]
    if count <= 3:
        return _resample_polyline(_sample_bezier_like(default_arr, max(24, count * 8)), count)

    target = _sample_bezier_like(default_arr, max(60, count * 16))
    start_tangent = default_arr[1] - default_arr[0]
    end_tangent = default_arr[-1] - default_arr[-2]
    try:
        return _fit_bspline_control_points(
            target,
            p0,
            p3,
            start_tangent,
            end_tangent,
            count,
            3,
        )
    except Exception:
        points = _resample_polyline(target, count)
        points[0] = p0
        points[-1] = p3
        return points


def _baseline_segment_cp_with_count(
    p0: np.ndarray,
    p3: np.ndarray,
    start_dir: np.ndarray,
    end_dir: np.ndarray,
    beta0: float,
    beta1: float,
    control_count: int,
) -> np.ndarray:
    count = max(3, int(control_count or PARAMETRIC_LIBRARY_CONTROL_COUNT))
    default_cp = np.asarray(_segment_cp(p0, p3, start_dir, end_dir, beta0, beta1), dtype=float)
    if count == 4:
        return default_cp
    if count < 4:
        points = _resample_polyline(_sample_bezier_like(default_cp, max(40, count * 12)), count)
        points[0] = p0
        points[-1] = p3
        return points

    p0 = np.asarray(p0, dtype=float)
    p3 = np.asarray(p3, dtype=float)
    axis = p3 - p0
    span = float(np.linalg.norm(axis))
    if span <= 1e-12:
        return np.repeat(p0.reshape(1, 2), count, axis=0)

    start_unit = _normalize_with_fallback(start_dir, axis)
    end_unit = _normalize_with_fallback(end_dir, axis)
    fixed_indices = [0, 1, count - 2, count - 1]
    fixed_points = np.zeros((count, 2), dtype=float)
    fixed_points[0] = p0
    fixed_points[1] = p0 + _bounded_beta(beta0) * span * start_unit
    fixed_points[-2] = p3 + _bounded_beta(beta1) * span * end_unit
    fixed_points[-1] = p3

    try:
        from scipy.interpolate import BSpline

        degree = min(3, count - 1)
        sample_count = max(80, count * 16)
        target = _sample_bezier_like(default_cp, sample_count)
        t = np.linspace(0.0, 1.0, sample_count)
        knots = _open_uniform_knots(count, degree)
        basis = []
        for idx in range(count):
            coeff = np.zeros(count, dtype=float)
            coeff[idx] = 1.0
            basis.append(BSpline(knots, coeff, degree)(t))
        basis_matrix = np.column_stack(basis)
        fixed_matrix = basis_matrix[:, fixed_indices]
        free_indices = [idx for idx in range(count) if idx not in fixed_indices]
        rhs = target - fixed_matrix @ fixed_points[fixed_indices]
        solved, *_ = np.linalg.lstsq(basis_matrix[:, free_indices], rhs, rcond=None)
        points = fixed_points.copy()
        for local_idx, global_idx in enumerate(free_indices):
            points[global_idx] = solved[local_idx]
    except Exception:
        points = _resample_polyline(_sample_bezier_like(default_cp, max(40, count * 8)), count)
        points[1] = fixed_points[1]
        points[-2] = fixed_points[-2]

    points[0] = p0
    points[-1] = p3
    return points


def _shape_key_point_from_throat(start: np.ndarray, end: np.ndarray, throat_point: np.ndarray) -> np.ndarray:
    axis = np.asarray(end, dtype=float) - np.asarray(start, dtype=float)
    span = float(np.linalg.norm(axis))
    if span <= 1e-12:
        return np.asarray(throat_point, dtype=float)
    tangent = axis / span
    normal = np.array([-tangent[1], tangent[0]], dtype=float)
    rel = np.asarray(throat_point, dtype=float) - np.asarray(start, dtype=float)
    u = float(np.dot(rel, tangent) / span)
    v = float(np.dot(rel, normal) / span)
    u = float(np.clip(u, 0.30, 0.75))
    v = float(np.clip(v, -0.35, 0.35))
    return np.asarray(start, dtype=float) + u * span * tangent + v * span * normal


def _curve_shape_point(design: DesignInput2D) -> Optional[np.ndarray]:
    point = _point_or_none(getattr(design, "key_point_5_shape", None))
    if point is not None:
        return point
    return _point_or_none(getattr(design, "key_point_5", None))


def _calculate_key_points(design: DesignInput2D) -> Dict[str, np.ndarray]:
    design = resolve_design_wedge_fields(design)
    chord = _finite_float(design.chord, 0.0)
    open_val = _finite_float(design.open, 0.0)
    stagger = math.radians(_finite_float(design.stagger, 0.0))
    radius_in = _finite_float(design.radius_in, max(chord * 0.03, 1e-9))
    radius_out = _finite_float(design.radius_out, max(chord * 0.01, 1e-9))
    pitch = _finite_float(design.pitch, 0.0)

    axial_chord = chord * math.cos(stagger)
    tangential_chord = chord * math.sin(stagger)

    angles = key_point_tangent_angles(design)
    a1, a2, a3, a4, a5 = (
        angles["P1"],
        angles["P2"],
        angles["P3"],
        angles["P4"],
        angles["P5"],
    )

    trailing_center = np.array([axial_chord - radius_out, tangential_chord])

    if stagger >= 0:
        x5 = axial_chord - radius_out - (open_val + radius_out) * math.sin(a5)
        y5 = tangential_chord - (pitch - (open_val + radius_out) * math.cos(a5))
    else:
        x5 = axial_chord - radius_out + (open_val + radius_out) * math.sin(a5)
        y5 = tangential_chord + (pitch - (open_val + radius_out) * math.cos(a5))

    if stagger >= 0:
        point1 = radius_in * np.array(
            [1.0 - math.sin(a1), math.cos(a1)], dtype=float
        )
        point2 = radius_in * np.array(
            [1.0 + math.sin(a2), -math.cos(a2)], dtype=float
        )
        point3 = trailing_center + radius_out * np.array(
            [math.sin(a3), -math.cos(a3)]
        )
        point4 = trailing_center + radius_out * np.array(
            [-math.sin(a4), math.cos(a4)]
        )
    else:
        point1 = radius_in * np.array(
            [1.0 + math.sin(a1), -math.cos(a1)], dtype=float
        )
        point2 = radius_in * np.array(
            [1.0 - math.sin(a2), math.cos(a2)], dtype=float
        )
        point3 = trailing_center + radius_out * np.array(
            [-math.sin(a3), math.cos(a3)]
        )
        point4 = trailing_center + radius_out * np.array(
            [math.sin(a4), -math.cos(a4)]
        )
    point5 = np.array([x5, y5], dtype=float)
    shape_override = _point_or_none(getattr(design, "key_point_5_shape", None))
    if shape_override is not None:
        point5_shape = shape_override
    else:
        point5_shape = _shape_key_point_from_throat(point2, point3, point5)

    return {
        "key_point_1": point1,
        "key_point_2": point2,
        "key_point_3": point3,
        "key_point_4": point4,
        "key_point_5": point5,
        "key_point_5_shape": point5_shape,
    }


def _edge_arc_cp(
    p0: np.ndarray,
    p3: np.ndarray,
    radius: Optional[float],
    wedge_deg: Optional[float],
    control_count: Optional[int],
    endpoint_tangents: Optional[Tuple[np.ndarray, np.ndarray]] = None,
    quadratic_weight: Optional[float] = None,
    shape: str = "circular",
    fullness: float = 1.0,
) -> List[Tuple[float, float]]:
    try:
        count = int(control_count or 4)
    except (TypeError, ValueError):
        count = 4
    count = max(4, min(8, count))
    wedge = math.radians(_finite_float(wedge_deg, 2.0))
    radius_val = _finite_float(radius, np.linalg.norm(p3 - p0) / 2.0)
    del quadratic_weight
    result = build_edge_conic(
        p0,
        p3,
        radius=radius_val,
        wedge=wedge,
        shape=shape,
        fullness=fullness,
        endpoint_tangents=endpoint_tangents,
    )
    base = result.control_points
    if count == 4:
        return _to_tuple_list(base)
    return _to_tuple_list(_baseline_edge_cp_with_count(base, count))


def _model_frame(design: DesignInput2D, kp: Dict[str, np.ndarray]) -> Dict[str, object]:
    edge_negative = _finite_float(design.stagger, 0.0) < 0.0
    r12_start, r12_end = (
        (kp["key_point_2"], kp["key_point_1"])
        if edge_negative
        else (kp["key_point_1"], kp["key_point_2"])
    )
    r12_cp = _edge_arc_cp(
        r12_start,
        r12_end,
        design.radius_in,
        design.wedge_in,
        4,
        shape=design.leading_edge_shape,
        fullness=design.leading_edge_fullness,
    )
    if edge_negative:
        r12_cp = list(reversed(r12_cp))
    angles = key_point_tangent_angles(design)
    beta3, beta4, beta5 = angles["P3"], angles["P4"], angles["P5"]
    wedge_out_mean = math.radians(
        0.5
        * (
            _finite_float(design.wedge_out_suction, 4.5)
            + _finite_float(design.wedge_out_pressure, 4.5)
        )
    )
    r34_cp = _edge_arc_cp(
        kp["key_point_3"],
        kp["key_point_4"],
        design.radius_out,
        0.5 * (
            _finite_float(design.wedge_out_suction, 4.5)
            + _finite_float(design.wedge_out_pressure, 4.5)
        ),
        4,
        endpoint_tangents=(
            np.array([math.cos(beta3), math.sin(beta3)], dtype=float),
            -np.array([math.cos(beta4), math.sin(beta4)], dtype=float),
        ),
        quadratic_weight=math.sin(wedge_out_mean),
        shape=design.trailing_edge_shape,
        fullness=design.trailing_edge_fullness,
    )
    r12 = np.asarray(r12_cp, dtype=float)
    r34 = np.asarray(r34_cp, dtype=float)

    if len(r12) >= 4:
        t1 = kp["key_point_1"] - r12[1]
        t2 = kp["key_point_2"] - r12[-2]
    else:
        t1 = kp["key_point_1"] - r12[1]
        t2 = kp["key_point_2"] - r12[1]

    if len(r34) >= 4:
        t3 = kp["key_point_3"] - r34[1]
        t4 = kp["key_point_4"] - r34[-2]
    else:
        t3 = kp["key_point_3"] - r34[1]
        t4 = kp["key_point_4"] - r34[1]

    t5 = -np.array([math.cos(beta5), math.sin(beta5)], dtype=float)

    return {
        "r12_cp": r12_cp,
        "r34_cp": r34_cp,
        "T1": _normalize(t1),
        "T2": _normalize(t2),
        "T3": _normalize(t3),
        "T4": _normalize(t4),
        "T5": _normalize(t5),
    }


def _fit_beta_pair(
    points: np.ndarray,
    p0: np.ndarray,
    p3: np.ndarray,
    start_dir: np.ndarray,
    end_dir: np.ndarray,
    defaults: Tuple[Optional[float], Optional[float]],
) -> Tuple[float, float]:
    pts = np.asarray(points, dtype=float)
    if len(pts) < 3:
        return _bounded_beta(defaults[0]), _bounded_beta(defaults[1])

    if np.linalg.norm(pts[0] - p0) + np.linalg.norm(pts[-1] - p3) > np.linalg.norm(pts[0] - p3) + np.linalg.norm(pts[-1] - p0):
        pts = pts[::-1]

    d = float(np.linalg.norm(p3 - p0))
    if d <= 1e-12:
        return _bounded_beta(defaults[0]), _bounded_beta(defaults[1])

    t = _arc_length_parameter(pts)
    b0 = (1 - t) ** 3
    b1 = 3 * (1 - t) ** 2 * t
    b2 = 3 * (1 - t) * t ** 2
    b3 = t ** 3
    base = (b0 + b1)[:, None] * p0 + (b2 + b3)[:, None] * p3
    col0 = b1[:, None] * d * start_dir
    col1 = b2[:, None] * d * end_dir
    matrix = np.column_stack([col0.reshape(-1), col1.reshape(-1)])
    target = (pts - base).reshape(-1)

    try:
        result, *_ = np.linalg.lstsq(matrix, target, rcond=None)
        beta0 = _bounded_beta(result[0])
        beta1 = _bounded_beta(result[1])
    except Exception:
        beta0 = _bounded_beta(defaults[0])
        beta1 = _bounded_beta(defaults[1])
    return beta0, beta1


def _segment_cp(
    p0: np.ndarray,
    p3: np.ndarray,
    start_dir: np.ndarray,
    end_dir: np.ndarray,
    beta0: float,
    beta1: float,
) -> List[Tuple[float, float]]:
    d = float(np.linalg.norm(p3 - p0))
    p1 = p0 + beta0 * d * start_dir
    p2 = p3 + beta1 * d * end_dir
    return _to_tuple_list(np.vstack([p0, p1, p2, p3]))
