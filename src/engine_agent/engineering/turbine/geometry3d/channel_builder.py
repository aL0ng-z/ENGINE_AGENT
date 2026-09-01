"""Build three-dimensional blade rows from project channel and stacking authority."""

from __future__ import annotations

import numpy as np

from engine_agent.engineering.turbine.data.channel_geometry import ChannelGeometryV2
from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D

from .contracts import (
    Blade3DSection,
    Blade3DSectionsData,
    DesignInput3D,
    SectionModeType,
    StackingModeType,
)
from .laws import evaluate_scalar_law, evaluate_stacking_law


def build_channel_blade_row(
    channel: ChannelGeometryV2,
    cascade_idx: int,
    design: DesignInput3D,
    profiles: list[Points2D],
) -> Blade3DSectionsData:
    """Build a row while deriving every radial coordinate from the project channel."""

    region = _cascade_region(channel, cascade_idx)
    station_map = {station.station_id: station for station in channel.stations}
    leading = station_map[region.leading_station_id]
    _validate_inputs(design, profiles)
    sections: list[Blade3DSection] = []
    for index, height_value in enumerate(design.section_r):
        height = float(height_value)
        profile = (
            profiles[0]
            if design.design_mode == SectionModeType.single
            else profiles[index]
        )
        anchor_x = (1.0 - height) * leading.hub_point[0] + (
            height * leading.shroud_point[0]
        )
        source_anchor = np.asarray(
            [anchor_x, 0.0, channel_radius(channel, anchor_x, height)],
            dtype=float,
        )
        stacking = evaluate_stacking_law(design, height, source_anchor)
        reference = _profile_reference(profile, design.stacking_mode)
        twist = evaluate_scalar_law(
            design.twist_curve_control_points,
            height,
            degree=design.twist_curve_degree,
            name="twist",
        )
        scale = evaluate_scalar_law(
            design.scale_curve_control_points,
            height,
            degree=design.scale_curve_degree,
            name="scale",
        )
        suction_xy = _transform_planar(
            profile.suction_points,
            reference,
            stacking[:2],
            twist,
            scale,
        )
        pressure_xy = _transform_planar(
            profile.pressure_points,
            reference,
            stacking[:2],
            twist,
            scale,
        )
        suction = _apply_channel_radius(channel, suction_xy, height)
        pressure = _apply_channel_radius(channel, pressure_xy, height)
        stacking_radius = channel_radius(channel, float(stacking[0]), height)
        sections.append(
            Blade3DSection(
                radial_position=height,
                twist_angle=twist,
                stacking_point=[
                    float(stacking[0]),
                    float(stacking[1]),
                    stacking_radius,
                ],
                scale_factor=scale,
                suction_side=suction,
                pressure_side=pressure,
            )
        )
    return Blade3DSectionsData(Blade3DSections=sections)


def channel_radius(
    channel: ChannelGeometryV2,
    axial_m: float,
    normalized_height: float,
) -> float:
    """Evaluate ``hub_r(x) + h * (shroud_r(x) - hub_r(x))``."""

    axial = float(axial_m)
    height = float(normalized_height)
    if not np.isfinite([axial, height]).all() or height < 0.0 or height > 1.0:
        raise ValueError("channel evaluation requires finite x and h in [0,1]")
    hub = np.asarray(channel.hub_points, dtype=float)
    shroud = np.asarray(channel.shroud_points, dtype=float)
    lower = max(float(hub[0, 0]), float(shroud[0, 0]))
    upper = min(float(hub[-1, 0]), float(shroud[-1, 0]))
    if axial < lower - 1e-12 or axial > upper + 1e-12:
        raise ValueError(
            f"blade axial coordinate {axial} lies outside channel [{lower}, {upper}]"
        )
    hub_r = float(np.interp(axial, hub[:, 0], hub[:, 1]))
    shroud_r = float(np.interp(axial, shroud[:, 0], shroud[:, 1]))
    return hub_r + height * (shroud_r - hub_r)


def _cascade_region(channel: ChannelGeometryV2, cascade_idx: int):
    for region in channel.cascade_regions:
        if region.cascade_idx == cascade_idx:
            return region
    raise ValueError(f"channel has no cascade region {cascade_idx}")


def _validate_inputs(design: DesignInput3D, profiles: list[Points2D]) -> None:
    heights = np.asarray(design.section_r, dtype=float)
    if (
        len(heights) < 2
        or not np.isfinite(heights).all()
        or np.any(heights < 0.0)
        or np.any(heights > 1.0)
        or np.any(np.diff(heights) <= 0.0)
    ):
        raise ValueError("section_r must be finite, strictly increasing, and in [0,1]")
    if design.design_mode == SectionModeType.single and len(profiles) != 1:
        raise ValueError("single design mode requires exactly one profile")
    if design.design_mode == SectionModeType.multi and len(profiles) != len(heights):
        raise ValueError("multi design mode requires one profile per section_r")


def _profile_reference(profile: Points2D, mode: StackingModeType) -> np.ndarray:
    suction = np.asarray(profile.suction_points, dtype=float)
    pressure = np.asarray(profile.pressure_points, dtype=float)
    if mode == StackingModeType.leading_edge:
        return 0.5 * (suction[0] + pressure[0])
    if mode == StackingModeType.trailing_edge:
        return 0.5 * (suction[-1] + pressure[-1])
    polygon = np.vstack((suction, pressure[::-1]))
    x = polygon[:, 0]
    y = polygon[:, 1]
    cross = x * np.roll(y, -1) - np.roll(x, -1) * y
    area = 0.5 * cross.sum()
    if abs(area) <= 1e-15:
        return polygon.mean(axis=0)
    return np.asarray(
        [
            np.sum((x + np.roll(x, -1)) * cross) / (6.0 * area),
            np.sum((y + np.roll(y, -1)) * cross) / (6.0 * area),
        ]
    )


def _transform_planar(
    points,
    reference: np.ndarray,
    stacking_xy: np.ndarray,
    twist_degrees: float,
    scale: float,
) -> np.ndarray:
    planar = np.asarray(points, dtype=float)
    relative = (planar - reference) * scale
    angle = np.radians(twist_degrees)
    rotation = np.asarray(
        [[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]
    )
    return relative @ rotation.T + stacking_xy


def _apply_channel_radius(
    channel: ChannelGeometryV2,
    planar: np.ndarray,
    height: float,
) -> np.ndarray:
    radial = np.asarray(
        [channel_radius(channel, axial, height) for axial in planar[:, 0]],
        dtype=float,
    )
    return np.column_stack((planar, radial))
