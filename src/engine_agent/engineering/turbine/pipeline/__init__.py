"""Thin, stage-addressable WP100 CFD pipeline."""

from engine_agent.engineering.turbine.config import PipelineSettings
from engine_agent.engineering.turbine.context import ConditionContext, RunContext, create_run_id

from .baseline import BaselinePackage, load_baseline_package
from .cfx_pre_stage import load_operating_condition, run_cfx_pre_stage
from .contracts import (
    CFXOperatingCondition,
    DesignParameterContract,
    DesignRecord,
    DesignTable,
    GeometryStageResult,
    SectionParameterContract,
    TurbineCfdCondition,
    build_turbine_condition_matrix,
)
from .geometry_stage import run_geometry_stage
from .input_table import (
    load_design_parameter_contract,
    load_design_table,
    section_parameter_values,
)
from .mesh_stage import run_mesh_stage
from .postprocess_stage import run_postprocess_stage
from .resources import ResourceBundle, load_resource_bundle
from .solver_stage import run_solver_stage

__all__ = [
    "BaselinePackage",
    "CFXOperatingCondition",
    "ConditionContext",
    "DesignParameterContract",
    "DesignRecord",
    "DesignTable",
    "GeometryStageResult",
    "PipelineSettings",
    "ResourceBundle",
    "RunContext",
    "SectionParameterContract",
    "TurbineCfdCondition",
    "build_turbine_condition_matrix",
    "create_run_id",
    "load_baseline_package",
    "load_design_parameter_contract",
    "load_design_table",
    "load_operating_condition",
    "load_resource_bundle",
    "run_cfx_pre_stage",
    "run_geometry_stage",
    "run_mesh_stage",
    "run_postprocess_stage",
    "run_solver_stage",
    "section_parameter_values",
]
