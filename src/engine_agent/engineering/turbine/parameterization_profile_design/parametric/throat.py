"""Actual throat estimation and locked_actual adjustment."""

import math
from typing import Dict, Optional

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.parametric.common import (
    _control_points_array,
    _finite_float,
    _normalize_with_fallback,
    _point_or_none,
    _to_tuple_list,
    is_free_edge_mode,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.continuity import enforce_parametric_continuity
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.constants import (
    GEOMETRY_MODE_LIBRARY_SHAPE,
    GEOMETRY_MODE_PARAMETRIC,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.sampling import _sample_design_body_curve
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D


def _estimate_throat_width(design: DesignInput2D) -> Optional[float]:
    stagger = math.radians(_finite_float(design.stagger, 0.0))
    pitch = _finite_float(design.pitch, 0.0)
    if not pitch:
        return None

    start = _point_or_none(design.key_point_4)
    suction = np.vstack([
        _sample_design_body_curve(design, "r25", 80),
        _sample_design_body_curve(design, "r53", 80),
    ])
    offset = np.array([0.0, pitch if stagger >= 0 else -pitch])

    if start is None or len(suction) == 0:
        return None
    shifted = suction + offset
    return float(np.min(np.linalg.norm(shifted - start, axis=1)))


def enforce_parametric_throat_constraint(
    design: DesignInput2D,
    target_open: Optional[float] = None,
    max_iterations: int = 20,
) -> DesignInput2D:
    """Move local suction controls so measured throat approaches the target without changing open."""
    if getattr(design, "geometry_mode", GEOMETRY_MODE_PARAMETRIC) == GEOMETRY_MODE_LIBRARY_SHAPE:
        return design
    target = _finite_float(target_open, None)
    if target is None:
        target = _finite_float(getattr(design, "throat_target", None), None)
    if target is None:
        target = _finite_float(getattr(design, "open", None), None)
    if target is None or target <= 0:
        return design

    tolerance = max(abs(target) * 2e-3, 1e-8)
    for _ in range(max(1, int(max_iterations or 1))):
        details = _estimate_parametric_throat_details(design)
        if not details:
            break
        width = details["width"]
        error = float(target) - float(width)
        if abs(error) <= tolerance:
            break
        start = np.asarray(details["start"], dtype=float)
        end = np.asarray(details["end"], dtype=float)
        direction = _normalize_with_fallback(end - start, np.array([0.0, 1.0]))
        delta = 0.65 * error * direction
        moved = _move_throat_control_points(design, details["segment"], details["u"], delta)
        if not moved:
            break
        _sync_shape_join_from_parametric_curves(design)
        enforce_parametric_continuity(
            design,
            enforce_g1=bool(getattr(design, "enforce_g1_continuity", True)) or bool(getattr(design, "enforce_g2_continuity", False)),
            enforce_g2=bool(getattr(design, "enforce_g2_continuity", False)),
            lock_parametric_edges=not is_free_edge_mode(design),
        )

    actual = _estimate_throat_width(design)
    if actual is not None:
        design.throat_actual = float(actual)
        design.throat_error_pct = (float(actual) - float(target)) / float(target) * 100.0
    return design


def _estimate_parametric_throat_details(design: DesignInput2D, count: int = 100) -> Optional[Dict[str, object]]:
    stagger = math.radians(_finite_float(design.stagger, 0.0))
    pitch = _finite_float(design.pitch, 0.0)
    if not pitch:
        return None

    start = _point_or_none(design.key_point_4)
    curves = [("r25", design.r25_cp), ("r53", design.r53_cp)]
    offset = np.array([0.0, pitch if stagger >= 0 else -pitch])
    if start is None:
        return None

    best = None
    for name, curve in curves:
        if not curve:
            continue
        samples = _sample_design_body_curve(design, name, count)
        if len(samples) == 0:
            continue
        shifted = samples + offset
        distances = np.linalg.norm(shifted - start, axis=1)
        if len(distances) == 0 or not np.all(np.isfinite(distances)):
            continue
        idx = int(np.argmin(distances))
        width = float(distances[idx])
        if best is None or width < best["width"]:
            denom = max(len(samples) - 1, 1)
            best = {
                "width": width,
                "start": start,
                "end": shifted[idx],
                "segment": name,
                "u": float(idx / denom),
            }
    return best


def _move_throat_control_points(design: DesignInput2D, segment_name: str, u: float, delta: np.ndarray) -> bool:
    key = f"{segment_name}_cp"
    points = _control_points_array(getattr(design, key, None))
    if points is None or len(points) < 4:
        return False

    n = len(points)
    positions = np.linspace(0.0, 1.0, n)
    sigma = 0.28
    weights = np.exp(-((positions - float(np.clip(u, 0.0, 1.0))) ** 2) / (2.0 * sigma * sigma))
    fixed_indices = set()
    if segment_name == "r25":
        fixed_indices.add(0)
    if segment_name == "r53":
        fixed_indices.add(n - 1)
    for idx in fixed_indices:
        weights[idx] = 0.0
    max_weight = float(np.max(weights)) if len(weights) else 0.0
    if max_weight <= 1e-12:
        return False
    weights = weights / max_weight
    points = points + weights[:, None] * np.asarray(delta, dtype=float)
    setattr(design, key, _to_tuple_list(points))
    return True


def _sync_shape_join_from_parametric_curves(design: DesignInput2D) -> None:
    refs = [("r25_cp", -1), ("r53_cp", 0)]
    points = []
    arrays: Dict[str, np.ndarray] = {}
    for key, index in refs:
        arr = _control_points_array(getattr(design, key, None))
        if arr is not None and len(arr):
            arrays[key] = arr
            points.append(arr[index])
    if not points:
        return
    shape = np.mean(np.vstack(points), axis=0)
    design.key_point_5_shape = tuple(float(v) for v in shape)
    for key, index in refs:
        arr = arrays.get(key)
        if arr is None:
            continue
        arr[index] = shape
        setattr(design, key, _to_tuple_list(arr))
