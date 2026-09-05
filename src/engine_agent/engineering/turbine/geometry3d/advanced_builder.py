"""Pure advanced-unlocked blade-row construction."""

from __future__ import annotations

import numpy as np

from engine_agent.engineering.turbine.data.channel_geometry import ChannelGeometryV2
from engine_agent.engineering.turbine.data.schemas import GeomTurboProject
from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D

from .advanced_contracts import Advanced3DRequest, Blade3DBuildRequest, Locked3DRequest
from .contracts import Blade3DSection, Blade3DSectionsData, SectionModeType, StackingModeType
from .channel_builder import build_channel_blade_row
from .laws import evaluate_scalar_law, evaluate_stacking_law
from .locked_builder import build_locked_blade_row
from .source_surfaces import interpolate_source_section


def build_blade_row(
    project: GeomTurboProject | ChannelGeometryV2 | None,
    request: Blade3DBuildRequest,
) -> Blade3DSectionsData:
    if isinstance(project, ChannelGeometryV2):
        design = (
            request.design
            if isinstance(request, Advanced3DRequest)
            else request.design
        )
        if design is None:
            raise ValueError("project-locked generation requires DesignInput3D")
        return build_channel_blade_row(
            project,
            request.cascade_idx,
            design,
            request.profiles,
        )
    if isinstance(request, Locked3DRequest):
        if project is None:
            raise ValueError("baseline_locked generation requires a geomTurbo source")
        return build_locked_blade_row(project, request.cascade_idx, request.profiles)
    return build_advanced_blade_row(project, request)


def build_advanced_blade_row(
    project: GeomTurboProject | None,
    request: Advanced3DRequest,
) -> Blade3DSectionsData:
    cascade = None
    if request.surface_mode == "source_surface":
        if project is None:
            raise ValueError("source_surface generation requires a geomTurbo source")
        try:
            cascade = project.cascades[request.cascade_idx]
        except IndexError as exc:
            raise ValueError(f"cascade {request.cascade_idx} does not exist") from exc
    design = request.design.model_copy(deep=True)
    profiles = [profile.model_copy(deep=True) for profile in request.profiles]
    sections: list[Blade3DSection] = []
    for index, height in enumerate(design.section_r):
        profile = profiles[0] if design.design_mode == SectionModeType.single else profiles[index]
        if cascade is None:
            radius = (
                design.mean_radius
                - design.blade_height / 2.0
                + height * design.blade_height
            )
            source_anchor = np.array([0.0, 0.0, radius])
            suction_radial = np.full(len(profile.suction_points), radius)
            pressure_radial = np.full(len(profile.pressure_points), radius)
            anchor_radial = radius
        else:
            mapping = interpolate_source_section(
                cascade, height, profile, design.stacking_mode
            )
            source_anchor = mapping.source_anchor
            suction_radial = mapping.suction_radial
            pressure_radial = mapping.pressure_radial
            anchor_radial = mapping.anchor_radial
        reference = _profile_reference(profile, design.stacking_mode)
        stacking = evaluate_stacking_law(design, height, source_anchor)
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
        suction = _transform_side(
            profile.suction_points,
            suction_radial,
            reference,
            stacking[:2],
            twist,
            scale,
        )
        pressure = _transform_side(
            profile.pressure_points,
            pressure_radial,
            reference,
            stacking[:2],
            twist,
            scale,
        )
        sections.append(
            Blade3DSection(
                radial_position=height,
                twist_angle=twist,
                stacking_point=[stacking[0], stacking[1], anchor_radial],
                scale_factor=scale,
                suction_side=suction,
                pressure_side=pressure,
            )
        )
    return Blade3DSectionsData(Blade3DSections=sections)


def _profile_reference(profile: Points2D, mode: StackingModeType) -> np.ndarray:
    suction = np.asarray(profile.suction_points, dtype=float)
    pressure = np.asarray(profile.pressure_points, dtype=float)
    if mode == StackingModeType.leading_edge:
        return 0.5 * (suction[0] + pressure[0])
    if mode == StackingModeType.trailing_edge:
        return 0.5 * (suction[-1] + pressure[-1])
    return _polygon_centroid(suction, pressure)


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


def _transform_side(
    points,
    radial,
    reference: np.ndarray,
    stacking_xy: np.ndarray,
    twist_degrees: float,
    scale: float,
) -> np.ndarray:
    planar = np.asarray(points, dtype=float)
    relative = (planar - reference) * scale
    angle = np.radians(twist_degrees)
    rotation = np.array(
        [[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]
    )
    transformed = relative @ rotation.T + stacking_xy
    return np.column_stack((transformed, np.asarray(radial, dtype=float)))
