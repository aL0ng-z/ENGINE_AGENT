"""Small shared helpers for parametric 2D blade geometry."""

import math
from typing import Dict, List, Optional, Tuple

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.parametric.constants import (
    BETA_MAX,
    BETA_MIN,
    LIBRARY_SHAPE_CONTROL_COUNT,
)
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D


def is_free_edge_mode(design: DesignInput2D) -> bool:
    return bool(getattr(design, "free_edge_mode", False))


def _design_curve_order(design: DesignInput2D, legacy_key: str, generic_key: str, default: int = 4) -> int:
    value = getattr(design, legacy_key, None)
    if value is None:
        value = getattr(design, generic_key, None)
    return max(3, min(8, int(_finite_float(value, default) or default)))


def _sync_control_counts_from_points(design: DesignInput2D) -> DesignInput2D:
    mapping = {
        "r12_cp": "leading_edge_control_count",
        "r25_cp": "r25_control_count",
        "r53_cp": "r53_control_count",
        "r41_cp": "r41_control_count",
        "r34_cp": "trailing_edge_control_count",
    }
    for cp_key, count_key in mapping.items():
        if cp_key in {"r12_cp", "r34_cp"} and not is_free_edge_mode(design):
            continue
        points = getattr(design, cp_key, None)
        if points and len(points) >= 4:
            setattr(design, count_key, len(points))
    leading = getattr(design, "leading_edge_control_count", None)
    trailing = getattr(design, "trailing_edge_control_count", None)
    if leading:
        design.leading_edge_order = leading
    if trailing:
        design.trailing_edge_order = trailing
    if getattr(design, "r25_control_count", None):
        design.suction_pre_throat_order = design.r25_control_count
    if getattr(design, "r53_control_count", None):
        design.suction_post_throat_order = design.r53_control_count
    if getattr(design, "r41_control_count", None):
        design.pressure_side_order = design.r41_control_count
    return design


def _control_polygon_length(points: np.ndarray) -> float:
    if points is None or len(points) < 2:
        return 0.0
    return float(np.sum(np.linalg.norm(np.diff(points, axis=0), axis=1)))


def _control_points_array(points: object) -> Optional[np.ndarray]:
    if not points:
        return None
    try:
        arr = np.asarray(points, dtype=float)
    except Exception:
        return None
    if arr.ndim != 2 or arr.shape[1] != 2 or len(arr) < 2 or not np.all(np.isfinite(arr)):
        return None
    return arr.copy()


def _control_point(point: object) -> Optional[np.ndarray]:
    if point is None:
        return None
    try:
        arr = np.asarray(point, dtype=float)
    except Exception:
        return None
    if arr.shape != (2,) or not np.all(np.isfinite(arr)):
        return None
    return arr.copy()


def _normalize_with_fallback(vector: np.ndarray, fallback: np.ndarray) -> np.ndarray:
    vec = np.asarray(vector, dtype=float)
    norm = float(np.linalg.norm(vec))
    if norm > 1e-12:
        return vec / norm
    fb = np.asarray(fallback, dtype=float)
    fb_norm = float(np.linalg.norm(fb))
    if fb_norm > 1e-12:
        return fb / fb_norm
    return np.array([1.0, 0.0], dtype=float)


def _normalize(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    if norm <= 1e-12:
        return np.array([1.0, 0.0])
    return np.asarray(vector, dtype=float) / norm


def _bounded_beta(value) -> float:
    result = _finite_float(value, 0.35)
    return float(np.clip(result, BETA_MIN, BETA_MAX))


def _finite_float(value, default):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _design_data_for_rebuild(design: DesignInput2D) -> Dict[str, object]:
    data = design.model_dump()
    for key in ("key_point_1", "key_point_2", "key_point_3", "key_point_4", "key_point_5", "key_point_5_shape"):
        if data.get(key) is None:
            data.pop(key, None)
    return data


def _to_tuple_list(points: np.ndarray) -> List[Tuple[float, float]]:
    return [(float(x), float(y)) for x, y in points]


def _point_or_none(value) -> Optional[np.ndarray]:
    if value is None:
        return None
    arr = np.asarray(value, dtype=float)
    if arr.shape != (2,) or not np.all(np.isfinite(arr)):
        return None
    return arr


def _arc_length_parameter(points: np.ndarray) -> np.ndarray:
    if len(points) <= 1:
        return np.zeros(len(points))
    ds = np.linalg.norm(np.diff(points, axis=0), axis=1)
    s = np.concatenate([[0.0], np.cumsum(ds)])
    if s[-1] <= 1e-12:
        return np.linspace(0.0, 1.0, len(points))
    return s / s[-1]


def _drop_near_duplicate_points(points: np.ndarray, tol: float = 1e-10) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if len(pts) <= 1:
        return pts
    keep = [0]
    for idx in range(1, len(pts)):
        if float(np.linalg.norm(pts[idx] - pts[keep[-1]])) > tol:
            keep.append(idx)
    return pts[keep]


def _unique_by_parameter(t: np.ndarray, points: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    keep = [0]
    for idx in range(1, len(t)):
        if float(t[idx] - t[keep[-1]]) > 1e-10:
            keep.append(idx)
    t_unique = np.asarray(t[keep], dtype=float)
    pts_unique = np.asarray(points[keep], dtype=float)
    if t_unique[-1] != 1.0:
        t_unique[-1] = 1.0
    if t_unique[0] != 0.0:
        t_unique[0] = 0.0
    return t_unique, pts_unique


def _polyline_length(points: np.ndarray) -> float:
    pts = np.asarray(points, dtype=float)
    if len(pts) < 2:
        return 0.0
    return float(np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1)))


def _orient_between(points: np.ndarray, start: np.ndarray, end: np.ndarray) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if len(pts) < 2:
        return np.vstack([start, end])
    forward = float(np.linalg.norm(pts[0] - start) + np.linalg.norm(pts[-1] - end))
    reverse = float(np.linalg.norm(pts[-1] - start) + np.linalg.norm(pts[0] - end))
    return pts[::-1] if reverse < forward else pts


def _resample_polyline(points: np.ndarray, count: int) -> np.ndarray:
    pts = _drop_near_duplicate_points(np.asarray(points, dtype=float))
    count = max(2, int(count))
    if len(pts) == 0:
        return np.empty((0, 2))
    if len(pts) == 1:
        return np.repeat(pts, count, axis=0)

    t = _arc_length_parameter(pts)
    target = np.linspace(0.0, 1.0, count)
    x = np.interp(target, t, pts[:, 0])
    y = np.interp(target, t, pts[:, 1])
    return np.column_stack([x, y])


def _sample_bezier_like(points: np.ndarray, count: int) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if len(pts) == 0:
        return np.empty((0, 2))
    if len(pts) == 1:
        return np.repeat(pts, count, axis=0)

    t = np.linspace(0.0, 1.0, count)
    if len(pts) == 4:
        return (
            ((1 - t) ** 3)[:, None] * pts[0]
            + (3 * (1 - t) ** 2 * t)[:, None] * pts[1]
            + (3 * (1 - t) * t ** 2)[:, None] * pts[2]
            + (t ** 3)[:, None] * pts[3]
        )
    if len(pts) == 3:
        return (
            ((1 - t) ** 2)[:, None] * pts[0]
            + (2 * (1 - t) * t)[:, None] * pts[1]
            + (t ** 2)[:, None] * pts[2]
        )
    return _resample_polyline(pts, count)


def _merge_point_parts(parts: List[np.ndarray]) -> np.ndarray:
    merged = []
    for part in parts:
        arr = np.asarray(part, dtype=float)
        if len(arr) == 0:
            continue
        if merged and float(np.linalg.norm(arr[0] - merged[-1])) <= 1e-10:
            arr = arr[1:]
        merged.extend(arr)
    if not merged:
        return np.empty((0, 2))
    return np.asarray(merged, dtype=float)


def _open_uniform_knots(control_count: int, degree: int) -> List[float]:
    degree = max(1, min(int(degree or 3), int(control_count) - 1))
    internal_count = int(control_count) - degree - 1
    internal = []
    if internal_count > 0:
        internal = [float(v) for v in np.linspace(0.0, 1.0, internal_count + 2)[1:-1]]
    return [0.0] * (degree + 1) + internal + [1.0] * (degree + 1)


def _evaluate_open_bspline(points: np.ndarray, degree: int, count: int) -> np.ndarray:
    cp = np.asarray(points, dtype=float)
    if len(cp) < 2:
        return cp
    degree = max(1, min(int(degree or 3), len(cp) - 1))
    count = max(2, int(count or 120))
    try:
        from scipy.interpolate import BSpline

        knots = _open_uniform_knots(len(cp), degree)
        t = np.linspace(0.0, 1.0, count)
        x = BSpline(knots, cp[:, 0], degree)(t)
        y = BSpline(knots, cp[:, 1], degree)(t)
        result = np.column_stack([x, y])
        result[0] = cp[0]
        result[-1] = cp[-1]
        return result
    except Exception:
        return _resample_polyline(cp, count)


def _fit_bspline_control_points(
    target_points: np.ndarray,
    start: np.ndarray,
    end: np.ndarray,
    start_tangent: np.ndarray,
    end_tangent: np.ndarray,
    control_count: int,
    degree: int,
) -> np.ndarray:
    control_count = max(degree + 2, int(control_count or LIBRARY_SHAPE_CONTROL_COUNT))
    target = _orient_between(np.asarray(target_points, dtype=float), start, end)
    target = _resample_polyline(target, max(60, control_count * 12))
    target[0] = start
    target[-1] = end
    t = _arc_length_parameter(target)
    knots = _open_uniform_knots(control_count, degree)

    try:
        from scipy.interpolate import make_lsq_spline

        weights = np.ones(len(t), dtype=float)
        weights[0] = 100.0
        weights[-1] = 100.0
        spl_x = make_lsq_spline(t, target[:, 0], knots, degree, w=weights)
        spl_y = make_lsq_spline(t, target[:, 1], knots, degree, w=weights)
        cp = np.column_stack([spl_x.c, spl_y.c])
    except Exception:
        cp = _resample_polyline(target, control_count)

    cp = np.asarray(cp, dtype=float)
    cp[0] = start
    cp[-1] = end
    tangent_scale = max(_polyline_length(target) / max(control_count - 1, 1), float(np.linalg.norm(end - start)) * 0.08)
    cp[1] = start + _normalize_with_fallback(start_tangent, end - start) * tangent_scale
    cp[-2] = end - _normalize_with_fallback(end_tangent, end - start) * tangent_scale
    return cp


def _clean_points(points: np.ndarray) -> np.ndarray:
    arr = np.asarray(points, dtype=float)
    arr = arr[np.all(np.isfinite(arr), axis=1)]
    if len(arr) < 2:
        return arr
    _, unique_idx = np.unique(np.round(arr, 12), axis=0, return_index=True)
    return arr[np.sort(unique_idx)]
