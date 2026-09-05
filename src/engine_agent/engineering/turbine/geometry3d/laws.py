"""Deterministic height-law evaluation for advanced 3D design."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from scipy.interpolate import make_interp_spline

from .contracts import DesignInput3D


def evaluate_scalar_law(
    control_points: Sequence[Sequence[float]],
    h: float,
    *,
    degree: int,
    name: str,
) -> float:
    points = np.asarray(control_points, dtype=float)
    if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 2:
        raise ValueError(f"{name} control points must be an Nx2 array")
    if not np.isfinite(points).all() or not np.isfinite(float(h)):
        raise ValueError(f"{name} law values must be finite")
    heights = points[:, 0]
    if np.any(np.diff(heights) <= 0.0):
        raise ValueError(f"{name} heights must be strictly increasing")
    h_value = float(h)
    if h_value < heights[0] - 1e-12 or h_value > heights[-1] + 1e-12:
        raise ValueError(f"{name} law cannot extrapolate at h={h_value}")
    order = min(max(int(degree), 1), len(points) - 1)
    value = float(make_interp_spline(heights, points[:, 1], k=order)(h_value))
    if name == "scale" and value <= 0.0:
        raise ValueError("scale law must evaluate to a positive value")
    return value


def evaluate_stacking_law(
    design: DesignInput3D,
    h: float,
    source_anchor,
) -> np.ndarray:
    anchor = np.asarray(source_anchor, dtype=float)
    if anchor.shape != (3,) or not np.isfinite(anchor).all():
        raise ValueError("source stacking anchor must contain three finite coordinates")
    if design.stacking_curve_mode == "direct":
        control = np.asarray(design.stacking_curve_control_points, dtype=float)
        if control.ndim != 2 or control.shape[1] != 3:
            raise ValueError("direct stacking control points must be Nx3")
        axial = evaluate_scalar_law(
            control[:, [2, 0]], h, degree=design.stacking_curve_degree, name="stacking axial"
        )
        tangential = evaluate_scalar_law(
            control[:, [2, 1]],
            h,
            degree=design.stacking_curve_degree,
            name="stacking tangential",
        )
        if design.coordinate_source == "geomturbo_absolute":
            return np.array([axial, tangential, anchor[2]])
        return np.array([anchor[0] + axial, anchor[1] + tangential, anchor[2]])

    degree = design.stacking_component_curve_degree
    origin = np.asarray(design.stacking_component_origin, dtype=float)
    sweep = evaluate_scalar_law(
        design.sweep_curve_control_points, h, degree=degree, name="sweep"
    )
    lean = evaluate_scalar_law(
        design.lean_curve_control_points, h, degree=degree, name="lean"
    )
    bow = evaluate_scalar_law(
        design.bow_curve_control_points, h, degree=degree, name="bow"
    )
    return np.array(
        [anchor[0] + origin[0] + sweep, anchor[1] + origin[1] + lean + bow, anchor[2]]
    )
