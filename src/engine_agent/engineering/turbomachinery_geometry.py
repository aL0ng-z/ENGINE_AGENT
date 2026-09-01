"""Shared blade-section projections for compressor and turbine geometry views."""

from __future__ import annotations

import math

import numpy as np


def curved_arc_length(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Port the reference ``xcalc_s.m`` circular-arc polyline length."""

    x_array = np.asarray(x, dtype=float).ravel()
    y_array = np.asarray(y, dtype=float).ravel()
    if len(x_array) != len(y_array):
        raise ValueError("arc-length coordinates must have equal lengths")
    count = len(x_array)
    arc = np.zeros(count, dtype=float)
    if count <= 1:
        return arc
    linear_step = np.hypot(np.diff(y_array), np.diff(x_array))
    if count == 2:
        arc[1] = linear_step[0]
        return arc

    vector_angle = np.unwrap(np.arctan2(np.diff(y_array), np.diff(x_array)))
    direction_change = np.diff(vector_angle)
    with np.errstate(divide="ignore", invalid="ignore"):
        theta_left = 2.0 * np.arctan(
            linear_step[:-1]
            * np.sin(direction_change)
            / (
                linear_step[:-1] * np.cos(direction_change)
                + linear_step[1:]
            )
        )
        theta_right = 2.0 * direction_change - theta_left
        theta = 0.5 * (
            np.concatenate(([theta_left[0]], theta_left))
            + np.concatenate((theta_right, [theta_right[-1]]))
        )
        circular_ratio = 0.5 * theta / np.sin(0.5 * theta)
    circular_ratio = np.nan_to_num(circular_ratio, nan=1.0)
    arc[1:] = np.cumsum(np.abs(linear_step * circular_ratio))
    return arc


def project_geomturbo_profile_to_mt(
    profile: np.ndarray,
    *,
    reference_endpoint: str = "maximum_radius",
) -> np.ndarray:
    """Project ``[tangential, radial, axial]`` points to ``m-t`` coordinates.

    Radial/mixed compressor rows use the supplied reference script's
    minimum-axial to maximum-radius line.  Axial turbine rows use
    minimum-axial to maximum-axial so chordwise position cannot collapse when
    radius is nearly constant.
    """

    points = np.asarray(profile, dtype=float)
    if points.ndim != 2 or points.shape[1] != 3 or len(points) < 2:
        raise ValueError("geomTurbo profile must contain at least two XYZ points")
    tangential = points[:, 0]
    radial = points[:, 1]
    axial = points[:, 2]
    radius = np.hypot(radial, tangential)
    theta = np.arctan2(tangential, np.abs(radial))

    minimum_axial_index = int(np.argmin(axial))

    def reference_slice(end_index: int) -> tuple[np.ndarray, np.ndarray]:
        if end_index < minimum_axial_index:
            return (
                np.flip(axial[end_index : minimum_axial_index + 1]),
                np.flip(radius[end_index : minimum_axial_index + 1]),
            )
        return (
            axial[minimum_axial_index : end_index + 1],
            radius[minimum_axial_index : end_index + 1],
        )

    if reference_endpoint == "maximum_radius":
        endpoint_index = int(np.argmax(radius))
    elif reference_endpoint == "maximum_axial":
        endpoint_index = int(np.argmax(axial))
    else:
        raise ValueError(f"unsupported m-t reference endpoint: {reference_endpoint}")
    reference_axial, reference_radius = reference_slice(endpoint_index)
    if len(reference_axial) < 3:
        reference_axial, reference_radius = reference_slice(int(np.argmax(axial)))
    reference_arc = curved_arc_length(reference_axial, reference_radius)

    meridional = np.zeros(len(points), dtype=float)
    if len(reference_axial) <= 2:
        meridional = np.interp(axial, reference_axial, reference_arc)
    else:
        for point_index, (point_axial, point_radius) in enumerate(
            zip(axial, radius, strict=True)
        ):
            distances = (
                (reference_axial - point_axial) ** 2
                + (reference_radius - point_radius) ** 2
            )
            nearest = int(np.argmin(distances))
            best_arc = float(reference_arc[nearest])
            best_distance = math.inf
            for segment_start in (max(0, nearest - 1), nearest):
                segment_end = segment_start + 1
                if segment_end >= len(reference_axial):
                    continue
                axial_step = reference_axial[segment_end] - reference_axial[segment_start]
                radius_step = reference_radius[segment_end] - reference_radius[segment_start]
                denominator = axial_step * axial_step + radius_step * radius_step
                if denominator < 1e-30:
                    continue
                fraction = (
                    (point_axial - reference_axial[segment_start]) * axial_step
                    + (point_radius - reference_radius[segment_start]) * radius_step
                ) / denominator
                fraction = float(np.clip(fraction, 0.0, 1.0))
                projected_axial = reference_axial[segment_start] + fraction * axial_step
                projected_radius = reference_radius[segment_start] + fraction * radius_step
                distance = math.hypot(
                    projected_axial - point_axial,
                    projected_radius - point_radius,
                )
                if distance < best_distance:
                    best_distance = distance
                    best_arc = float(
                        reference_arc[segment_start]
                        + fraction
                        * (reference_arc[segment_end] - reference_arc[segment_start])
                    )
            meridional[point_index] = best_arc
    return np.column_stack((meridional, theta * radius))


__all__ = ["curved_arc_length", "project_geomturbo_profile_to_mt"]
