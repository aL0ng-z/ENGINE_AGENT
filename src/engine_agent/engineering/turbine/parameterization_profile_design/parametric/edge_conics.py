"""Exact rational conic construction for parametric blade edges."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np


EdgeShape = Literal["circular", "elliptic"]


@dataclass(frozen=True)
class EdgeConicResult:
    """Cubic rational NURBS representation and derived parent-conic metrics."""

    control_points: np.ndarray
    weights: np.ndarray
    degree: int
    effective_weight: float
    conic_type: Literal["circle", "ellipse"]
    axis_ratio: float


def build_edge_conic(
    start: np.ndarray,
    end: np.ndarray,
    *,
    radius: float,
    wedge: float,
    shape: EdgeShape = "circular",
    fullness: float = 1.0,
    endpoint_tangents: tuple[np.ndarray, np.ndarray] | None = None,
) -> EdgeConicResult:
    """Build an exact conic arc and elevate its rational quadratic to cubic."""

    p0 = _point(start, "start")
    p2 = _point(end, "end")
    chord = p2 - p0
    chord_length = float(np.linalg.norm(chord))
    if chord_length <= 1e-12:
        raise ValueError("edge conic endpoints must not coincide")

    radius_value = float(radius)
    wedge_value = float(wedge)
    fullness_value = float(fullness)
    if not np.isfinite(radius_value) or radius_value <= 0.0:
        raise ValueError("edge conic radius must be positive and finite")
    if not np.isfinite(wedge_value) or abs(np.tan(wedge_value)) <= 1e-12:
        raise ValueError("edge conic wedge must define finite endpoint tangents")
    if shape not in {"circular", "elliptic"}:
        raise ValueError(f"unknown edge shape: {shape}")
    if not np.isfinite(fullness_value) or fullness_value <= 0.0:
        raise ValueError("edge conic fullness must be positive and finite")

    circle_weight = float(np.sin(wedge_value))
    effective_weight = circle_weight if shape == "circular" else fullness_value * circle_weight
    if not 0.0 < effective_weight < 1.0:
        raise ValueError(
            "edge conic effective weight must be between 0 and 1; "
            f"got {effective_weight:.8g}"
        )

    if endpoint_tangents is None:
        normal = np.array([-chord[1], chord[0]], dtype=float) / chord_length
        middle = (
            (p0 + p2) / 2.0
            - radius_value * np.cos(wedge_value) / np.tan(wedge_value) * normal
        )
    else:
        start_tangent = _direction(endpoint_tangents[0], "start tangent")
        end_tangent = _direction(endpoint_tangents[1], "end tangent")
        directions = np.column_stack((start_tangent, end_tangent))
        if abs(float(np.linalg.det(directions))) <= 1e-12:
            raise ValueError("edge conic endpoint tangents must intersect")
        distances = np.linalg.solve(directions, chord)
        middle = p0 + float(distances[0]) * start_tangent

    control1 = (p0 + 2.0 * effective_weight * middle) / (1.0 + 2.0 * effective_weight)
    control2 = (2.0 * effective_weight * middle + p2) / (2.0 * effective_weight + 1.0)
    elevated_weight = (1.0 + 2.0 * effective_weight) / 3.0
    control_points = np.vstack((p0, control1, control2, p2))
    weights = np.array([1.0, elevated_weight, elevated_weight, 1.0], dtype=float)
    axis_ratio = _parent_ellipse_axis_ratio(p0, middle, p2, effective_weight)
    conic_type = "circle" if np.isclose(axis_ratio, 1.0, atol=1e-9) else "ellipse"
    return EdgeConicResult(
        control_points=control_points,
        weights=weights,
        degree=3,
        effective_weight=effective_weight,
        conic_type=conic_type,
        axis_ratio=axis_ratio,
    )


def _parent_ellipse_axis_ratio(
    p0: np.ndarray,
    p1: np.ndarray,
    p2: np.ndarray,
    weight: float,
) -> float:
    barycentric_frame = np.array(
        [
            [p0[0], p1[0], p2[0]],
            [p0[1], p1[1], p2[1]],
            [1.0, 1.0, 1.0],
        ],
        dtype=float,
    )
    if abs(float(np.linalg.det(barycentric_frame))) <= 1e-14:
        raise ValueError("edge conic control triangle is degenerate")
    barycentric_conic = np.array(
        [
            [0.0, 0.0, -2.0 * weight * weight],
            [0.0, 1.0, 0.0],
            [-2.0 * weight * weight, 0.0, 0.0],
        ],
        dtype=float,
    )
    inverse = np.linalg.inv(barycentric_frame)
    conic = inverse.T @ barycentric_conic @ inverse
    quadratic = conic[:2, :2]
    linear = conic[:2, 2]
    center = -np.linalg.solve(quadratic, linear)
    center_h = np.array([center[0], center[1], 1.0], dtype=float)
    centered_constant = float(center_h @ conic @ center_h)
    eigenvalues = np.linalg.eigvalsh(quadratic)
    axes_squared = -centered_constant / eigenvalues
    if np.any(axes_squared <= 0.0) or not np.all(np.isfinite(axes_squared)):
        raise ValueError("edge conic is not an ellipse")
    semi_axes = np.sqrt(axes_squared)
    return float(np.max(semi_axes) / np.min(semi_axes))


def _point(value: np.ndarray, name: str) -> np.ndarray:
    point = np.asarray(value, dtype=float)
    if point.shape != (2,) or not np.all(np.isfinite(point)):
        raise ValueError(f"edge conic {name} must contain two finite coordinates")
    return point


def _direction(value: np.ndarray, name: str) -> np.ndarray:
    direction = _point(value, name)
    if float(np.linalg.norm(direction)) <= 1e-12:
        raise ValueError(f"edge conic {name} must be non-zero")
    return direction
