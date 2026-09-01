"""Exact leading/trailing-edge splitting for parametric blade profiles."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from geomdl import NURBS, utilities


EDGE_SAMPLE_COUNT = 101
EDGE_SAMPLES_PER_HALF = EDGE_SAMPLE_COUNT // 2 + 1


@dataclass(frozen=True)
class SplitEdgePoints:
    """Two ordered edge portions sharing one exact split point."""

    before: np.ndarray
    after: np.ndarray
    parameter: float


def split_edge_at_parameter(
    control_points: np.ndarray,
    weights: np.ndarray,
    *,
    degree: int,
    knot_vector: np.ndarray | None = None,
    split_parameter: float = 0.5,
    samples_per_half: int = EDGE_SAMPLES_PER_HALF,
) -> SplitEdgePoints:
    """Evaluate both sides of a rational edge at one explicit parameter.

    The split is a fixed point-order convention, independent of axial/chord
    extrema.  Both sides use the same number of samples and share the evaluated
    split point.
    """

    points = np.asarray(control_points, dtype=float)
    rational_weights = np.asarray(weights, dtype=float)
    curve_degree = int(degree)
    half_count = int(samples_per_half)
    parameter = float(split_parameter)
    if points.ndim != 2 or points.shape[1] != 2:
        raise ValueError("edge control points must be an Nx2 array")
    if len(points) < curve_degree + 1:
        raise ValueError("edge control-point count is incompatible with degree")
    if rational_weights.shape != (len(points),):
        raise ValueError("edge weights must contain one value per control point")
    if half_count < 2:
        raise ValueError("samples_per_half must be at least 2")
    if not np.isfinite(parameter) or not 0.0 < parameter < 1.0:
        raise ValueError("split_parameter must be strictly between 0 and 1")

    curve = NURBS.Curve()
    curve.degree = curve_degree
    curve.ctrlpts = points.tolist()
    curve.weights = rational_weights.tolist()
    curve.knotvector = (
        np.asarray(knot_vector, dtype=float).tolist()
        if knot_vector is not None
        else utilities.generate_knot_vector(curve_degree, len(points))
    )
    before_parameters = np.linspace(0.0, parameter, half_count)
    after_parameters = np.linspace(parameter, 1.0, half_count)
    before = np.asarray(curve.evaluate_list(before_parameters.tolist()), dtype=float)
    after = np.asarray(curve.evaluate_list(after_parameters.tolist()), dtype=float)
    after[0] = before[-1]
    return SplitEdgePoints(before=before, after=after, parameter=parameter)


def circular_edge_centerline_parameter(
    start_wedge_radians: float,
    end_wedge_radians: float,
) -> float:
    """Return the exact rational-circle parameter at the centerline ray."""

    start_wedge = float(start_wedge_radians)
    end_wedge = float(end_wedge_radians)
    for name, wedge in (("start", start_wedge), ("end", end_wedge)):
        if not np.isfinite(wedge) or not 0.0 < wedge < 0.5 * np.pi:
            raise ValueError(f"{name} wedge must be strictly between 0 and pi/2")
    start_half_angle = 0.5 * (0.5 * np.pi - start_wedge)
    end_half_angle = 0.5 * (0.5 * np.pi - end_wedge)
    start_term = float(np.sin(start_half_angle))
    end_term = float(np.sin(end_half_angle))
    return start_term / (start_term + end_term)


def split_circular_edge_at_centerline(
    control_points: np.ndarray,
    weights: np.ndarray,
    *,
    degree: int,
    center: np.ndarray,
    radius: float,
    centerline_angle_radians: float,
    outward_sign: float,
    start_wedge_radians: float,
    end_wedge_radians: float,
    knot_vector: np.ndarray | None = None,
    samples_per_half: int = EDGE_SAMPLES_PER_HALF,
) -> SplitEdgePoints:
    """Split an exact circular edge at its centerline-ray intersection."""

    split_parameter = circular_edge_centerline_parameter(
        start_wedge_radians,
        end_wedge_radians,
    )
    split = split_edge_at_parameter(
        control_points,
        weights,
        degree=degree,
        knot_vector=knot_vector,
        split_parameter=split_parameter,
        samples_per_half=samples_per_half,
    )
    center_point = np.asarray(center, dtype=float)
    radius_value = float(radius)
    angle = float(centerline_angle_radians)
    sign = float(outward_sign)
    if center_point.shape != (2,) or not np.all(np.isfinite(center_point)):
        raise ValueError("circular edge center must contain two finite coordinates")
    if not np.isfinite(radius_value) or radius_value <= 0.0:
        raise ValueError("circular edge radius must be positive and finite")
    if sign not in {-1.0, 1.0}:
        raise ValueError("outward_sign must be -1 or 1")
    expected = center_point + sign * radius_value * np.asarray(
        [np.cos(angle), np.sin(angle)], dtype=float
    )
    tolerance = max(1e-11, radius_value * 1e-8)
    if float(np.linalg.norm(split.before[-1] - expected)) > tolerance:
        raise ValueError(
            "circular edge does not pass through its centerline-ray intersection"
        )
    split.after[0] = expected
    split.before[-1] = expected
    return split
