"""Continuity constraints for parametric 2D blade segments."""

from typing import Dict, List, Optional, Tuple

import numpy as np
from geomdl import utilities
from scipy.interpolate import BSpline

from engine_agent.engineering.turbine.parameterization_profile_design.parametric.common import (
    _control_points_array,
    _control_polygon_length,
    _normalize_with_fallback,
    _sync_control_counts_from_points,
    _to_tuple_list,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.keypoints import _curve_shape_point
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D


def enforce_parametric_continuity(
    design: DesignInput2D,
    enforce_g1: bool = True,
    enforce_g2: bool = False,
    lock_parametric_edges: bool = False,
    edited_segment_name: Optional[str] = None,
    edited_point_index: Optional[int] = None,
) -> DesignInput2D:
    curves = {
        "r12": _control_points_array(getattr(design, "r12_cp", None)),
        "r25": _control_points_array(getattr(design, "r25_cp", None)),
        "r53": _control_points_array(getattr(design, "r53_cp", None)),
        "r41": _control_points_array(getattr(design, "r41_cp", None)),
        "r34": _control_points_array(getattr(design, "r34_cp", None)),
    }
    if curves["r12"] is None or curves["r34"] is None:
        return design

    _set_curve_endpoint(curves["r12"], 0, getattr(design, "key_point_1", None))
    _set_curve_endpoint(curves["r12"], -1, getattr(design, "key_point_2", None))
    _set_curve_endpoint(curves["r34"], 0, getattr(design, "key_point_3", None))
    _set_curve_endpoint(curves["r34"], -1, getattr(design, "key_point_4", None))
    point5_shape = _curve_shape_point(design)
    _set_curve_endpoint(curves["r25"], 0, getattr(design, "key_point_2", None))
    _set_curve_endpoint(curves["r25"], -1, point5_shape)
    _set_curve_endpoint(curves["r53"], 0, point5_shape)
    _set_curve_endpoint(curves["r53"], -1, getattr(design, "key_point_3", None))
    _set_curve_endpoint(curves["r41"], 0, getattr(design, "key_point_4", None))
    _set_curve_endpoint(curves["r41"], -1, getattr(design, "key_point_1", None))
    sequence = ["r12", "r25", "r53", "r34", "r41"]

    if enforce_g1 or enforce_g2:
        for idx, name in enumerate(sequence):
            next_name = sequence[(idx + 1) % len(sequence)]
            if lock_parametric_edges:
                _enforce_join_g1_with_locked_edges(
                    name,
                    curves.get(name),
                    next_name,
                    curves.get(next_name),
                    edited_segment_name=edited_segment_name,
                    edited_point_index=edited_point_index,
                )
            else:
                _enforce_join_g1(
                    name,
                    curves.get(name),
                    next_name,
                    curves.get(next_name),
                    edited_segment_name=edited_segment_name,
                    edited_point_index=edited_point_index,
                )

    if enforce_g2:
        _enforce_suction_p5_g2(design, curves)

    shape_refs = [(curves.get("r25"), -1), (curves.get("r53"), 0)]
    shape_points = []
    for curve, index in shape_refs:
        if curve is not None and len(curve):
            shape_points.append(curve[index])
    if shape_points:
        shape_point = np.mean(np.vstack(shape_points), axis=0)
        design.key_point_5_shape = tuple(float(v) for v in shape_point)
        for curve, index in shape_refs:
            if curve is not None and len(curve):
                curve[index] = shape_point

    for name, points in curves.items():
        if points is not None:
            setattr(design, f"{name}_cp", _to_tuple_list(points))
    _sync_control_counts_from_points(design)
    return design


def _set_curve_endpoint(points: Optional[np.ndarray], index: int, value: object) -> None:
    if points is None or value is None:
        return
    try:
        point = np.asarray(value, dtype=float)
    except Exception:
        return
    if point.shape == (2,) and np.all(np.isfinite(point)):
        points[index] = point


def _enforce_join_g1(
    prev_name: str,
    prev: Optional[np.ndarray],
    next_name: str,
    nxt: Optional[np.ndarray],
    edited_segment_name: Optional[str] = None,
    edited_point_index: Optional[int] = None,
) -> None:
    if prev is None or nxt is None or len(prev) < 3 or len(nxt) < 3:
        return
    join = prev[-1].copy()
    nxt[0] = join

    vin = join - prev[-2]
    vout = nxt[1] - join
    len_in = float(np.linalg.norm(vin))
    len_out = float(np.linalg.norm(vout))
    span_prev = _control_polygon_length(prev)
    span_next = _control_polygon_length(nxt)
    span_ref = max(min(span_prev, span_next), 1e-12)
    if len_in <= 1e-12 and len_out <= 1e-12:
        direction = _normalize_with_fallback(nxt[-1] - prev[0], np.array([1.0, 0.0]))
    else:
        direction = _normalize_with_fallback(
            (vin / len_in if len_in > 1e-12 else 0.0) + (vout / len_out if len_out > 1e-12 else 0.0),
            vin if len_in > 1e-12 else vout,
        )
    min_len = 0.02 * span_ref
    automatic_max_len = 0.45 * span_ref
    manual_max_len = 2.0 * span_ref
    edited_prev_handle = (
        edited_segment_name == prev_name
        and edited_point_index == len(prev) - 2
    )
    edited_next_handle = (
        edited_segment_name == next_name
        and edited_point_index == 1
    )
    if (
        not edited_prev_handle
        and not edited_next_handle
        and _join_handles_are_g1(prev, nxt)
    ):
        return
    if edited_prev_handle and len_out > 1e-12:
        direction = _normalize_with_fallback(vout, direction)
        len_in = float(np.clip(len_in, min_len, manual_max_len)) if len_in > 1e-12 else min_len
        prev[-2] = join - len_in * direction
    elif edited_next_handle and len_in > 1e-12:
        direction = _normalize_with_fallback(vin, direction)
        len_out = float(np.clip(len_out, min_len, manual_max_len)) if len_out > 1e-12 else min_len
        nxt[1] = join + len_out * direction
    else:
        len_in = float(np.clip(len_in, min_len, automatic_max_len)) if len_in > 1e-12 else min_len
        len_out = float(np.clip(len_out, min_len, automatic_max_len)) if len_out > 1e-12 else min_len
        prev[-2] = join - len_in * direction
        nxt[1] = join + len_out * direction


def _join_handles_are_g1(
    prev: np.ndarray,
    nxt: np.ndarray,
    *,
    tolerance: float = 1e-10,
) -> bool:
    """Return whether non-degenerate handles already have the same direction."""

    join = prev[-1]
    vin = join - prev[-2]
    vout = nxt[1] - join
    len_in = float(np.linalg.norm(vin))
    len_out = float(np.linalg.norm(vout))
    if len_in <= 1e-12 or len_out <= 1e-12:
        return False
    normalized_cross = abs(float(vin[0] * vout[1] - vin[1] * vout[0])) / (
        len_in * len_out
    )
    return normalized_cross <= tolerance and float(np.dot(vin, vout)) > 0.0


def _enforce_join_g1_with_locked_edges(
    prev_name: str,
    prev: Optional[np.ndarray],
    next_name: str,
    nxt: Optional[np.ndarray],
    edited_segment_name: Optional[str] = None,
    edited_point_index: Optional[int] = None,
) -> None:
    edge_names = {"r12", "r34"}
    prev_locked = prev_name in edge_names
    next_locked = next_name in edge_names
    if prev is None or nxt is None or len(prev) < 3 or len(nxt) < 3:
        return
    nxt[0] = prev[-1]
    edited_prev_handle = (
        edited_segment_name == prev_name
        and edited_point_index == len(prev) - 2
    )
    edited_next_handle = (
        edited_segment_name == next_name
        and edited_point_index == 1
    )
    if (
        not edited_prev_handle
        and not edited_next_handle
        and _join_handles_are_g1(prev, nxt)
    ):
        return
    if prev_locked and next_locked:
        _enforce_join_g1(
            prev_name,
            prev,
            next_name,
            nxt,
            edited_segment_name=edited_segment_name,
            edited_point_index=edited_point_index,
        )
    elif prev_locked:
        _match_next_to_locked_prev_g1(prev, nxt)
    elif next_locked:
        _match_prev_to_locked_next_g1(prev, nxt)
    else:
        _enforce_join_g1(
            prev_name,
            prev,
            next_name,
            nxt,
            edited_segment_name=edited_segment_name,
            edited_point_index=edited_point_index,
        )


def _handle_length_for_locked_join(points: np.ndarray, join: np.ndarray, start_side: bool) -> float:
    if points is None or len(points) < 3:
        return 0.0
    if start_side:
        handle_len = float(np.linalg.norm(points[1] - join))
    else:
        handle_len = float(np.linalg.norm(join - points[-2]))
    span = max(_control_polygon_length(points), 1e-12)
    if handle_len <= 1e-12:
        handle_len = 0.18 * span
    return float(np.clip(handle_len, 0.02 * span, 0.45 * span))


def _match_next_to_locked_prev_g1(prev: np.ndarray, nxt: np.ndarray) -> None:
    join = prev[-1].copy()
    nxt[0] = join
    direction = _normalize_with_fallback(join - prev[-2], nxt[1] - join)
    handle_len = _handle_length_for_locked_join(nxt, join, start_side=True)
    nxt[1] = join + handle_len * direction


def _match_prev_to_locked_next_g1(prev: np.ndarray, nxt: np.ndarray) -> None:
    join = prev[-1].copy()
    nxt[0] = join
    direction = _normalize_with_fallback(nxt[1] - join, join - prev[-2])
    handle_len = _handle_length_for_locked_join(prev, join, start_side=False)
    prev[-2] = join - handle_len * direction


def _enforce_suction_p5_g2(design: DesignInput2D, curves: Dict[str, Optional[np.ndarray]]) -> None:
    prev_name, next_name = "r25", "r53"
    prev = curves.get(prev_name)
    nxt = curves.get(next_name)
    if prev is None or nxt is None or len(prev) < 4 or len(nxt) < 4:
        return
    method = str(getattr(design, "body_curve_method", "bezier") or "bezier").lower()
    if method not in {"bezier", "nurbs"}:
        method = "bezier"
    prev_knots = _body_curve_knots(design, prev_name, len(prev)) if method == "nurbs" else None
    next_knots = _body_curve_knots(design, next_name, len(nxt)) if method == "nurbs" else None
    left_d1, left_d2 = _endpoint_derivatives(prev, method, prev_knots, side="end")
    right_d1, right_d2 = _endpoint_derivatives(nxt, method, next_knots, side="start")
    left_curvature = _signed_curvature(left_d1, left_d2)
    right_curvature = _signed_curvature(right_d1, right_d2)
    if left_curvature is None or right_curvature is None:
        return
    target = 0.5 * (left_curvature + right_curvature)
    _match_endpoint_curvature(prev, method, prev_knots, side="end", target_curvature=target)
    _match_endpoint_curvature(nxt, method, next_knots, side="start", target_curvature=target)


def _body_curve_knots(design: DesignInput2D, name: str, control_count: int) -> List[float]:
    vectors = getattr(design, "body_curve_knot_vectors", None) or {}
    candidate = vectors.get(name)
    if candidate and len(candidate) == control_count + 4:
        return [float(value) for value in candidate]
    return _body_default_knots(control_count)


def _body_default_knots(control_count: int) -> List[float]:
    return list(utilities.generate_knot_vector(3, control_count))


def _endpoint_derivatives(
    points: np.ndarray,
    method: str,
    knots: Optional[List[float]],
    *,
    side: str,
) -> Tuple[np.ndarray, np.ndarray]:
    if method == "nurbs":
        return _bspline_endpoint_derivatives(points, knots or _body_default_knots(len(points)), side=side)
    degree = len(points) - 1
    if side == "end":
        return (
            degree * (points[-1] - points[-2]),
            degree * (degree - 1) * (points[-1] - 2.0 * points[-2] + points[-3]),
        )
    return (
        degree * (points[1] - points[0]),
        degree * (degree - 1) * (points[2] - 2.0 * points[1] + points[0]),
    )


def _bspline_endpoint_derivatives(
    points: np.ndarray,
    knots: List[float],
    *,
    side: str,
) -> Tuple[np.ndarray, np.ndarray]:
    degree = 3
    u = float(knots[degree] if side == "start" else knots[-degree - 1])
    first = []
    second = []
    identity = np.eye(len(points))
    for index in range(len(points)):
        basis = BSpline(knots, identity[index], degree)
        first.append(float(basis.derivative(1)(u)))
        second.append(float(basis.derivative(2)(u)))
    return np.asarray(first) @ points, np.asarray(second) @ points


def _signed_curvature(d1: np.ndarray, d2: np.ndarray) -> Optional[float]:
    speed = float(np.linalg.norm(d1))
    if speed <= 1e-12:
        return None
    return float((d1[0] * d2[1] - d1[1] * d2[0]) / speed**3)


def _match_endpoint_curvature(
    points: np.ndarray,
    method: str,
    knots: Optional[List[float]],
    *,
    side: str,
    target_curvature: float,
) -> None:
    d1, d2 = _endpoint_derivatives(points, method, knots, side=side)
    speed = float(np.linalg.norm(d1))
    if speed <= 1e-12:
        return
    tangent = d1 / speed
    normal = np.array([-tangent[1], tangent[0]])
    target_normal_second = float(target_curvature) * speed**2
    current_normal_second = float(np.dot(d2, normal))
    coefficient = _second_derivative_control_coefficient(
        len(points),
        method,
        knots,
        side=side,
    )
    if abs(coefficient) <= 1e-12:
        return
    control_index = -3 if side == "end" else 2
    points[control_index] += ((target_normal_second - current_normal_second) / coefficient) * normal


def _second_derivative_control_coefficient(
    control_count: int,
    method: str,
    knots: Optional[List[float]],
    *,
    side: str,
) -> float:
    if method != "nurbs":
        degree = control_count - 1
        return float(degree * (degree - 1))
    knot_vector = knots or _body_default_knots(control_count)
    degree = 3
    u = float(knot_vector[degree] if side == "start" else knot_vector[-degree - 1])
    index = control_count - 3 if side == "end" else 2
    basis = BSpline(knot_vector, np.eye(control_count)[index], degree)
    return float(basis.derivative(2)(u))


def _segment_start_tangent(points: Optional[np.ndarray]) -> Optional[np.ndarray]:
    if points is None or len(points) < 2:
        return None
    return points[1] - points[0]


def _segment_end_tangent(points: Optional[np.ndarray]) -> Optional[np.ndarray]:
    if points is None or len(points) < 2:
        return None
    return points[-1] - points[-2]


def _set_edge_start_handle(edge: np.ndarray, tangent: Optional[np.ndarray], fallback: np.ndarray) -> None:
    if len(edge) < 4:
        return
    handle_len = float(np.linalg.norm(edge[1] - edge[0]))
    if handle_len <= 1e-12:
        handle_len = float(np.linalg.norm(fallback))
    direction = _normalize_with_fallback(tangent if tangent is not None else fallback, fallback)
    edge[1] = edge[0] + handle_len * direction


def _set_edge_end_handle(edge: np.ndarray, tangent: Optional[np.ndarray], fallback: np.ndarray) -> None:
    if len(edge) < 4:
        return
    handle_len = float(np.linalg.norm(edge[-1] - edge[-2]))
    if handle_len <= 1e-12:
        handle_len = float(np.linalg.norm(fallback))
    direction = _normalize_with_fallback(tangent if tangent is not None else fallback, fallback)
    edge[-2] = edge[-1] - handle_len * direction
