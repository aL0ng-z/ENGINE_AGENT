"""Explicit one-dimensional radial-stacking to three-dimensional mapping."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from engine_agent.engineering.turbine.data.channel_geometry import ChannelGeometryV2, ChannelStation
from engine_agent.engineering.turbine.design1d.radial_contracts import RadialStackingResult
from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D

from .contracts import Blade3DSection, Blade3DSectionsData


_GEOMETRY_TOLERANCE_M = 1e-9
_AXIAL_CHORD_RTOL = 2e-3
_RADIAL_REFERENCE_TOLERANCE_M = 1e-6


def build_radial_blade_row(
    channel_geometry: ChannelGeometryV2,
    radial_stacking: RadialStackingResult,
    profiles: Sequence[Points2D],
) -> Blade3DSectionsData:
    """Place authored 2D sections on the one-dimensional row region.

    The function only translates each profile to its designed leading-edge
    station and assigns its radial coordinate. It does not rotate, scale, or
    recompute the radial-stacking result.
    """

    if radial_stacking.algorithm_version != "fixed_axial_generalized_v2":
        raise ValueError(
            "radial 3D mapping requires fixed_axial_generalized_v2 input"
        )
    if len(profiles) != len(radial_stacking.sections):
        raise ValueError(
            f"cascade {radial_stacking.cascade_idx} requires "
            f"{len(radial_stacking.sections)} 2D profiles; "
            f"received {len(profiles)}"
        )
    region = next(
        (
            item
            for item in channel_geometry.cascade_regions
            if item.cascade_idx == radial_stacking.cascade_idx
        ),
        None,
    )
    if region is None:
        raise ValueError(
            f"channel has no cascade region {radial_stacking.cascade_idx}"
        )
    stations = {
        station.station_id: station for station in channel_geometry.stations
    }
    leading = stations[region.leading_station_id]
    trailing = stations[region.trailing_station_id]

    sections = [
        _map_profile(
            profile,
            radial_section,
            channel_geometry=channel_geometry,
            leading=leading,
            trailing=trailing,
        )
        for profile, radial_section in zip(
            profiles,
            radial_stacking.sections,
            strict=True,
        )
    ]
    return Blade3DSectionsData(Blade3DSections=sections)


def _map_profile(
    profile: Points2D,
    radial_section,
    *,
    channel_geometry: ChannelGeometryV2,
    leading: ChannelStation,
    trailing: ChannelStation,
) -> Blade3DSection:
    suction = _validated_side(profile.suction_points, "suction")
    pressure = _validated_side(profile.pressure_points, "pressure")
    if not np.allclose(
        suction[0],
        pressure[0],
        rtol=0.0,
        atol=_GEOMETRY_TOLERANCE_M,
    ):
        raise ValueError("2D suction and pressure sides must share a leading edge")
    if not np.allclose(
        suction[-1],
        pressure[-1],
        rtol=0.0,
        atol=_GEOMETRY_TOLERANCE_M,
    ):
        raise ValueError("2D suction and pressure sides must share a trailing edge")

    height = float(radial_section.h_percent)
    leading_x, leading_radius = _station_point_at_height(leading, height)
    trailing_x, trailing_radius = _station_point_at_height(trailing, height)
    designed_axial_chord = trailing_x - leading_x
    if not np.isclose(
        designed_axial_chord,
        radial_section.axial_chord,
        rtol=0.0,
        atol=_GEOMETRY_TOLERANCE_M,
    ):
        raise ValueError(
            "channel row width differs from radial axial chord: "
            f"{designed_axial_chord} != {radial_section.axial_chord}"
        )

    combined = np.vstack((suction, pressure))
    profile_axial_span = float(np.ptp(combined[:, 0]))
    if not np.isclose(
        profile_axial_span,
        radial_section.axial_chord,
        rtol=_AXIAL_CHORD_RTOL,
        atol=_GEOMETRY_TOLERANCE_M,
    ):
        raise ValueError(
            "2D profile axial span differs from radial axial chord: "
            f"{profile_axial_span} != {radial_section.axial_chord}"
        )
    if not np.isclose(
        0.5 * (leading_radius + trailing_radius),
        radial_section.radius,
        rtol=0.0,
        atol=_RADIAL_REFERENCE_TOLERANCE_M,
    ):
        raise ValueError(
            "channel mean section radius differs from radial result: "
            f"{0.5 * (leading_radius + trailing_radius)} "
            f"!= {radial_section.radius}"
        )

    x_offset = leading_x - float(np.min(combined[:, 0]))
    leading_center_y = 0.5 * (suction[0, 1] + pressure[0, 1])
    translation = np.array([x_offset, -leading_center_y])
    suction_xy = suction + translation
    pressure_xy = pressure + translation
    suction_radius = _channel_radius(
        channel_geometry,
        suction_xy[:, 0],
        height,
    )
    pressure_radius = _channel_radius(
        channel_geometry,
        pressure_xy[:, 0],
        height,
    )
    suction_3d = np.column_stack(
        (suction_xy, suction_radius)
    )
    pressure_3d = np.column_stack(
        (pressure_xy, pressure_radius)
    )
    return Blade3DSection(
        radial_position=height,
        twist_angle=0.0,
        stacking_point=[leading_x, 0.0, leading_radius],
        scale_factor=1.0,
        suction_side=suction_3d,
        pressure_side=pressure_3d,
    )


def _station_point_at_height(
    station: ChannelStation,
    height: float,
) -> tuple[float, float]:
    if not 0.0 <= height <= 1.0:
        raise ValueError("radial section height must be in [0, 1]")
    hub_x, hub_r = station.hub_point
    shroud_x, shroud_r = station.shroud_point
    return (
        float(hub_x + height * (shroud_x - hub_x)),
        float(hub_r + height * (shroud_r - hub_r)),
    )


def _channel_radius(
    channel: ChannelGeometryV2,
    axial: np.ndarray,
    height: float,
) -> np.ndarray:
    hub = np.asarray(channel.hub_points, dtype=float)
    shroud = np.asarray(channel.shroud_points, dtype=float)
    if (
        float(np.min(axial)) < hub[0, 0] - _GEOMETRY_TOLERANCE_M
        or float(np.max(axial)) > hub[-1, 0] + _GEOMETRY_TOLERANCE_M
        or float(np.min(axial)) < shroud[0, 0] - _GEOMETRY_TOLERANCE_M
        or float(np.max(axial)) > shroud[-1, 0] + _GEOMETRY_TOLERANCE_M
    ):
        raise ValueError("2D profile lies outside the channel axial domain")
    hub_radius = np.interp(axial, hub[:, 0], hub[:, 1])
    shroud_radius = np.interp(axial, shroud[:, 0], shroud[:, 1])
    return hub_radius + height * (shroud_radius - hub_radius)


def _validated_side(values, name: str) -> np.ndarray:
    points = np.asarray(values, dtype=float)
    if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 2:
        raise ValueError(f"{name} side must contain at least two Nx2 points")
    if not np.isfinite(points).all():
        raise ValueError(f"{name} side contains non-finite coordinates")
    return points
