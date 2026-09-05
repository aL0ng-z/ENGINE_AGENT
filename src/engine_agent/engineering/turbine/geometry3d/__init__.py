"""Lazy public API for turbine three-dimensional geometry tools."""

from __future__ import annotations

from importlib import import_module
from typing import Any


_EXPORTS = {
    "TipGapSpec": "engine_agent.engineering.turbine.data.schemas",
    "TipGapValues": "engine_agent.engineering.turbine.data.schemas",
    **{
        name: "engine_agent.engineering.turbine.geometry3d.contracts"
        for name in (
            "Blade3DFilepath",
            "Blade3DProperties",
            "Blade3DSection",
            "Blade3DSectionsData",
            "DesignInput3D",
            "SectionModeType",
            "StackingModeType",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.project_io"
        for name in (
            "Blade2DProject",
            "discover_blade_2d_project",
            "resolve_channel_geometry",
            "save_blade_3d_design",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.project_session"
        for name in (
            "Blade3DProjectSession",
            "Cascade3DFormDraft",
            "Cascade3DSessionState",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.section_io"
        for name in (
            "load_sections_json",
            "read_blade_sections_dat",
            "write_blade_sections_dat",
            "write_sections_json",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.locked_builder"
        for name in (
            "build_locked_blade_row",
            "build_locked_blade_row_from_files",
            "build_locked_wp100_from_files",
        )
    },
    "load_points_2d": "engine_agent.engineering.turbine.geometry3d.profile_input",
    **{
        name: "engine_agent.engineering.turbine.geometry3d.geomturbo_writer"
        for name in (
            "GeomTurboBaseline",
            "TipGapResolution",
            "WriterMode",
            "prepare_geomturbo_baseline",
            "resolve_tip_gaps",
            "write_geomturbo",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.geomturbo_compat"
        for name in (
            "TurbineBlade3DUnit",
            "generate_cascade_geomturbo",
            "generate_geomturbo",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.batch"
        for name in (
            "Blade2DCaseSection",
            "GeometryCaseRequest",
            "GeometryCaseResult",
            "run_geometry_cases",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.advanced_contracts"
        for name in ("Advanced3DRequest", "Blade3DBuildRequest", "Locked3DRequest")
    },
    "evaluate_scalar_law": "engine_agent.engineering.turbine.geometry3d.laws",
    "evaluate_stacking_law": "engine_agent.engineering.turbine.geometry3d.laws",
    **{
        name: "engine_agent.engineering.turbine.geometry3d.source_surfaces"
        for name in (
            "SourceSectionMapping",
            "interpolate_source_section",
            "source_section_positions",
        )
    },
    "build_advanced_blade_row": "engine_agent.engineering.turbine.geometry3d.advanced_builder",
    "build_blade_row": "engine_agent.engineering.turbine.geometry3d.advanced_builder",
    "build_radial_blade_row": "engine_agent.engineering.turbine.geometry3d.radial_builder",
    "build_channel_blade_row": "engine_agent.engineering.turbine.geometry3d.channel_builder",
    "channel_radius": "engine_agent.engineering.turbine.geometry3d.channel_builder",
    **{
        name: "engine_agent.engineering.turbine.geometry3d.cad"
        for name in (
            "CadBuildResult",
            "FlowCadBuildResult",
            "StepInspection",
            "generate_blade_step",
            "generate_flow_domain_step",
            "inspect_step_file",
        )
    },
    **{
        name: "engine_agent.engineering.turbine.geometry3d.engineering"
        for name in (
            "EngineeringOutputRequest",
            "EngineeringOutputResult",
            "run_engineering_outputs",
        )
    },
    "root_centrifugal_stress_mpa": "engine_agent.engineering.turbine.geometry3d.mechanics",
    **{
        name: "engine_agent.engineering.turbine.geometry3d.outer_flow"
        for name in (
            "AnnularBoundarySection",
            "generate_annular_boundaries",
            "read_annular_boundaries_dat",
            "write_annular_boundaries_dat",
        )
    },
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(name)
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
