"""Interpolation of source geomTurbo radial templates and stacking anchors."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from engine_agent.engineering.turbine.data.schemas import BladeCascade, BladeSection
from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D

from .contracts import StackingModeType


@dataclass(frozen=True)
class SourceSectionMapping:
    suction_radial: np.ndarray
    pressure_radial: np.ndarray
    source_anchor: np.ndarray
    anchor_radial: float


def source_section_positions(cascade: BladeCascade) -> np.ndarray:
    if len(cascade.sections) < 2:
        raise ValueError("source cascade requires at least two sections")
    radii = np.asarray([_representative_radius(section) for section in cascade.sections])
    if not np.isfinite(radii).all() or np.any(np.diff(radii) <= 0.0):
        raise ValueError("source section radii must be finite and strictly increasing")
    return (radii - radii[0]) / (radii[-1] - radii[0])


def interpolate_source_section(
    cascade: BladeCascade,
    h: float,
    profile: Points2D,
    stacking_mode: StackingModeType,
) -> SourceSectionMapping:
    positions = source_section_positions(cascade)
    height = float(h)
    if not np.isfinite(height) or height < positions[0] - 1e-12 or height > positions[-1] + 1e-12:
        raise ValueError(f"source surface cannot extrapolate at h={height}")
    upper = int(np.searchsorted(positions, height, side="left"))
    if upper == 0:
        lower = upper = 0
        fraction = 0.0
    elif upper == len(positions):
        lower = upper = len(positions) - 1
        fraction = 0.0
    elif abs(positions[upper] - height) <= 1e-12:
        lower = upper
        fraction = 0.0
    else:
        lower = upper - 1
        fraction = (height - positions[lower]) / (positions[upper] - positions[lower])

    suction_parameter = _normalized_arc(
        profile.suction_points, "profile suction", require_strict=False
    )
    pressure_parameter = _normalized_arc(
        profile.pressure_points, "profile pressure", require_strict=False
    )
    low_section = cascade.sections[lower]
    high_section = cascade.sections[upper]
    low_suction = _evaluate_radial(low_section.suction_points, suction_parameter, "source suction")
    low_pressure = _evaluate_radial(
        low_section.pressure_points, pressure_parameter, "source pressure"
    )
    low_anchor = _source_anchor(low_section, stacking_mode)
    if lower == upper:
        return SourceSectionMapping(
            low_suction, low_pressure, low_anchor, float(low_anchor[2])
        )

    high_suction = _evaluate_radial(
        high_section.suction_points, suction_parameter, "source suction"
    )
    high_pressure = _evaluate_radial(
        high_section.pressure_points, pressure_parameter, "source pressure"
    )
    high_anchor = _source_anchor(high_section, stacking_mode)
    def blend(left, right):
        return (1.0 - fraction) * left + fraction * right
    anchor = blend(low_anchor, high_anchor)
    return SourceSectionMapping(
        suction_radial=blend(low_suction, high_suction),
        pressure_radial=blend(low_pressure, high_pressure),
        source_anchor=anchor,
        anchor_radial=float(anchor[2]),
    )


def _normalized_arc(points, name: str, *, require_strict: bool = True) -> np.ndarray:
    array = np.asarray(points, dtype=float)
    if array.ndim != 2 or array.shape[0] < 2 or array.shape[1] < 2:
        raise ValueError(f"{name} must contain at least two points")
    projected = array[:, :2]
    lengths = np.linalg.norm(np.diff(projected, axis=0), axis=1)
    if not np.isfinite(projected).all() or (
        require_strict and np.any(lengths <= 0.0)
    ):
        raise ValueError(f"{name} projected arc must be finite and strictly increasing")
    if float(lengths.sum()) <= 0.0:
        raise ValueError(f"{name} projected arc must have non-zero length")
    cumulative = np.concatenate(([0.0], np.cumsum(lengths)))
    return cumulative / cumulative[-1]


def _evaluate_radial(source_points, parameter: np.ndarray, name: str) -> np.ndarray:
    source = np.asarray(source_points, dtype=float)
    if source.ndim != 2 or source.shape[1] != 3 or not np.isfinite(source).all():
        raise ValueError(f"{name} must be a finite Nx3 array")
    source_parameter = _normalized_arc(source, name)
    return np.interp(parameter, source_parameter, source[:, 2])


def _representative_radius(section: BladeSection) -> float:
    points = np.vstack((section.suction_points, section.pressure_points))
    return float(np.asarray(points, dtype=float)[:, 2].mean())


def _source_anchor(section: BladeSection, mode: StackingModeType) -> np.ndarray:
    suction = np.asarray(section.suction_points, dtype=float)
    pressure = np.asarray(section.pressure_points, dtype=float)
    if mode == StackingModeType.leading_edge:
        return 0.5 * (suction[0] + pressure[0])
    if mode == StackingModeType.trailing_edge:
        return 0.5 * (suction[-1] + pressure[-1])
    xy = _polygon_centroid(suction[:, :2], pressure[:, :2])
    return np.array([xy[0], xy[1], np.vstack((suction, pressure))[:, 2].mean()])


def _polygon_centroid(suction: np.ndarray, pressure: np.ndarray) -> np.ndarray:
    polygon = np.vstack((suction, pressure[::-1]))
    x = polygon[:, 0]
    y = polygon[:, 1]
    cross = x * np.roll(y, -1) - np.roll(x, -1) * y
    area = 0.5 * cross.sum()
    if abs(area) <= 1e-15:
        return polygon.mean(axis=0)
    return np.array(
        [
            np.sum((x + np.roll(x, -1)) * cross) / (6.0 * area),
            np.sum((y + np.roll(y, -1)) * cross) / (6.0 * area),
        ]
    )
