"""Overall engine target-driven design component for the EngineAgent platform."""

from __future__ import annotations

import csv
from copy import deepcopy
from dataclasses import dataclass
import json
import math
from pathlib import Path
import shutil
from types import MappingProxyType
from typing import Any, Callable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.combustion.common import COMBUSTION_SECTOR_COUNT
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.run_manager import RunManager
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import (
    ComponentModule,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)
from engine_agent.tooling.registry import ToolRegistry

from .calculate_design_points import calculate_design_points
from .generate_schemes import generate_schemes
from .geometry_preview import (
    WHOLE_ENGINE_COMPOSITE_VERSION,
    WHOLE_ENGINE_SCHEMA_VERSION,
    build_whole_engine_composite_preview,
    build_whole_engine_scene_from_files,
)
from .model_adapter import CONDITION_NAMES, DESIGN_NAMES, PERFORMANCE_NAMES
from .sort_schemes import sort_schemes
from .weak_coupling import calculate_wp100_weak_coupling

COMPONENT_ID = "performance"
IMPLEMENTED = True
TOOL_NAMES = (
    "overall_design_tool",
    "overall_visualization_tool",
    "overall_weak_coupling_tool",
    "overall_pipeline_summary_tool",
)

PIPELINE_VERSION = "whole-engine-pipeline-v1"
TARGET_BRIDGE_VERSION = "overall-component-physical-v3"

# The overall-cycle model and the component generative models were trained with
# different nondimensionalisations and machine scales.  These anchors preserve
# the user's accepted component design points at the accepted overall target,
# then apply proportional changes while keeping every target inside the model's
# declared training envelope.
_OVERALL_REFERENCE = MappingProxyType(
    {
        "mass_flow": 2.108163356781006,
        "compressor_pressure_ratio": 3.144972801208496,
        "compressor_efficiency": 0.9377309679985046,
        "turbine_expansion_ratio": 1.4948799966628128,
        "turbine_efficiency": 0.9185411930084229,
    }
)
_COMPRESSOR_REFERENCE = MappingProxyType(
    {
        "IsEff2": 0.754687190055847,
        "MassOut": 0.879786372184753,
        "PressRatio": 4.68271732330322,
    }
)
_COMPRESSOR_TARGET_BOUNDS = MappingProxyType(
    {
        "IsEff2": (0.7334, 0.7698),
        "MassOut": (0.7501, 0.8857),
        "PressRatio": (4.6437, 4.6875),
    }
)
_TURBINE_REFERENCE = MappingProxyType(
    {
        "mass_flow_kg_s": 0.8628,
        "expansion_ratio": 2.073,
        "isentropic_efficiency": 0.8743,
    }
)
_TURBINE_TARGET_BOUNDS = MappingProxyType(
    {
        "mass_flow_kg_s": (0.7084, 0.9349),
        "expansion_ratio": (2.0120, 2.1460),
        "isentropic_efficiency": (0.8035, 0.8806),
    }
)
_FUEL_LOWER_HEATING_VALUE_KJ_KG = MappingProxyType({"RP3": 43080.0})


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OverallDesignInput(_StrictInput):
    altitude_m: float = Field(default=10000.0, ge=8000.0, le=12000.0)
    mach: float = Field(default=0.8, ge=0.64, le=0.96)
    fuel_type: Literal["RP3"] = "RP3"
    target_thrust_n: float = Field(
        default=413.10980797848873,
        ge=176.51290893554688,
        le=557.0430908203125,
    )
    compressor_inlet_actual_mass_flow_kg_s: float = Field(
        default=0.88,
        ge=0.4739595651626587,
        le=0.8857882022857666,
    )
    candidate_count: int = Field(default=10, ge=1, le=100)
    top_k: int = Field(default=5, ge=1, le=20)
    batch_size: int = Field(default=200, ge=1, le=10_000)
    sampling_steps: int = Field(default=200, ge=1, le=10_000)
    seed: int = Field(default=20260830, ge=0)
    device: str | None = None


class OverallVisualizationInput(_StrictInput):
    title: str = Field(default="航空发动机总体方案", min_length=1, max_length=80)
    overall_run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")
    overall_scheme_index: int = Field(ge=1)
    compressor_json_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    combustion_json_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    turbine_json_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    compressor_image_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    combustion_image_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    turbine_image_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    component_provenance: dict[str, Any]


class OverallWeakCouplingInput(_StrictInput):
    overall_run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")
    candidate_id: int = Field(ge=1)
    altitude_m: float = Field(default=10000.0, ge=0.0, le=30000.0)
    mach: float = Field(default=0.8, ge=0.0, le=3.0)
    shaft_speed_rpm: float = Field(default=61000.0, gt=0.0)
    control_steps: int = Field(default=5, ge=0, le=100)


class OverallPipelineSummaryInput(_StrictInput):
    pipeline_version: Literal["whole-engine-pipeline-v1"] = PIPELINE_VERSION
    pipeline_status: Literal["success", "partial", "failed"]
    overall_run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")
    target: dict[str, Any]
    target_bridge: dict[str, Any]
    component_runs: dict[str, list[str]]
    component_statuses: dict[str, str]
    component_performance: dict[str, dict[str, Any]]
    overall_candidates: list[dict[str, Any]] = Field(default_factory=list)
    selected_overall_design: dict[str, Any] = Field(default_factory=dict)
    component_designs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    component_evaluations: dict[str, dict[str, Any]] = Field(default_factory=dict)
    component_artifacts: dict[str, dict[str, str]] = Field(default_factory=dict)
    solver_policy: dict[str, Any]
    characteristic_executed: bool = False
    characteristic_results: dict[str, dict[str, Any]] = Field(default_factory=dict)
    weak_coupling_executed: bool = False
    weak_coupling: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PerformanceRuntime:
    settings: Settings
    runtime_paths: RuntimePaths
    image_path: Path


@dataclass(frozen=True, slots=True)
class BuiltPerformanceComponent:
    module: ComponentModule
    runtime: PerformanceRuntime
    tool_specs: tuple[ToolSpec, ...]
    operations: Mapping[str, Callable[..., Any]]


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _calibrated_target(
    raw_value: Any,
    *,
    raw_reference: float,
    component_reference: float,
    bounds: tuple[float, float],
    name: str,
) -> tuple[float, bool]:
    value = _finite_number(raw_value, name)
    mapped = value / raw_reference * component_reference
    bounded = min(max(mapped, bounds[0]), bounds[1])
    return bounded, not math.isclose(mapped, bounded, rel_tol=0.0, abs_tol=1.0e-12)


def _isa_static_temperature(altitude_m: float) -> float:
    altitude = min(max(altitude_m, 0.0), 20000.0)
    if altitude <= 11000.0:
        return 288.15 - 0.0065 * altitude
    return 216.65


def project_component_simulation_requirements(
    component_interfaces: Mapping[str, Any] | None,
    combustion_fixed_cfd: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project cycle stations onto the actual component-solver input contracts.

    The complete cycle stations remain available for provenance, while this
    projection contains only values that the migrated component solvers accept
    as design-point boundary inputs.  It is also used to upgrade saved legacy
    sessions that predate the explicit solver-boundary contract.
    """

    interfaces = (
        component_interfaces if isinstance(component_interfaces, Mapping) else {}
    )
    fixed_cfd = (
        combustion_fixed_cfd if isinstance(combustion_fixed_cfd, Mapping) else {}
    )
    boundaries: dict[str, dict[str, Any]] = {}

    for component in ("compressor", "turbine"):
        interface = interfaces.get(component)
        if not isinstance(interface, Mapping):
            continue
        inlet = interface.get("inlet")
        inlet = inlet if isinstance(inlet, Mapping) else {}
        outlet = interface.get("outlet")
        outlet = outlet if isinstance(outlet, Mapping) else {}
        projected: dict[str, Any] = {}
        for target_key, raw_value in (
            ("inlet_total_temperature_k", inlet.get("total_temperature_k")),
            ("inlet_total_pressure_pa", inlet.get("total_pressure_pa")),
            ("outlet_static_pressure_pa", outlet.get("static_pressure_pa")),
            ("rotation_speed_rpm", interface.get("rotation_speed_rpm")),
        ):
            try:
                number = float(raw_value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                projected[target_key] = number
        if projected:
            boundaries[component] = projected

    combustion_boundary: dict[str, Any] = {}
    for key in (
        "air_mass_flow_kg_s",
        "fuel_mass_flow_kg_s",
        "operating_pressure_pa",
        "fuel_temperature_k",
        "air_temperature_k",
        "fuel_lower_heating_value_j_kg",
    ):
        try:
            number = float(fixed_cfd.get(key))
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            combustion_boundary[key] = number
    if combustion_boundary:
        boundaries["combustion"] = combustion_boundary

    controls: dict[str, dict[str, Any]] = {}
    combustion_controls: dict[str, Any] = {}
    for key in ("iterations", "cores"):
        raw_value = fixed_cfd.get(key)
        if isinstance(raw_value, bool):
            continue
        try:
            number = int(raw_value)
        except (TypeError, ValueError, OverflowError):
            continue
        if number > 0:
            combustion_controls[key] = number
    if combustion_controls:
        controls["combustion"] = combustion_controls

    sources = {
        component: "overall_thermodynamic_design_point"
        for component in ("compressor", "turbine")
        if component in boundaries
    }
    if "combustion" in boundaries:
        sources["combustion"] = "fixed_component_design_point_with_overall_fuel_lhv"
    return {
        "boundaries": boundaries,
        "controls": controls,
        "sources": sources,
    }


def derive_component_targets(best_design: Mapping[str, Any]) -> dict[str, Any]:
    """Translate one accepted overall candidate into bounded component targets."""

    if not isinstance(best_design, Mapping):
        raise TypeError("best_design must be a mapping")
    design = best_design.get("design_params")
    performance = best_design.get("performance")
    condition = best_design.get("target")
    if not all(isinstance(value, Mapping) for value in (design, performance, condition)):
        raise ValueError("overall best design lacks design, performance, or target fields")

    raw_corrected_flow = _finite_number(
        design.get("Intake_mfr_cor_in"), "Intake_mfr_cor_in"
    )
    raw_flow = _finite_number(
        best_design.get("compressor_inlet_actual_mass_flow_kg_s")
        or condition.get("Compressor_mfr_in"),
        "Compressor_mfr_in",
    )
    raw_compressor_ratio = _finite_number(design.get("Compressor_pr"), "Compressor_pr")
    raw_compressor_efficiency = _finite_number(
        design.get("Compressor_eff"), "Compressor_eff"
    )
    raw_turbine_ratio = _finite_number(
        performance.get("ExpanRatio_Turb"), "ExpanRatio_Turb"
    )
    raw_turbine_efficiency = _finite_number(design.get("Turbine_eff"), "Turbine_eff")

    clipped_fields: list[str] = []

    def bounded(raw: float, bounds: tuple[float, float], name: str) -> float:
        lower, upper = bounds
        value = min(max(raw, lower), upper)
        if not math.isclose(value, raw, rel_tol=0.0, abs_tol=1.0e-12):
            clipped_fields.append(name)
        return value

    def calibrated(
        raw: float,
        raw_reference: float,
        component_reference: float,
        bounds: tuple[float, float],
        name: str,
    ) -> float:
        value, clipped = _calibrated_target(
            raw,
            raw_reference=raw_reference,
            component_reference=component_reference,
            bounds=bounds,
            name=name,
        )
        if clipped:
            clipped_fields.append(name)
        return value

    compressor = {
        "IsEff2": bounded(
            raw_compressor_efficiency,
            _COMPRESSOR_TARGET_BOUNDS["IsEff2"],
            "compressor.IsEff2",
        ),
        "MassOut": bounded(
            raw_flow,
            _COMPRESSOR_TARGET_BOUNDS["MassOut"],
            "compressor.MassOut",
        ),
        "PressRatio": bounded(
            raw_compressor_ratio,
            _COMPRESSOR_TARGET_BOUNDS["PressRatio"],
            "compressor.PressRatio",
        ),
    }
    turbine = {
        "mass_flow_kg_s": bounded(
            raw_flow,
            _TURBINE_TARGET_BOUNDS["mass_flow_kg_s"],
            "turbine.mass_flow_kg_s",
        ),
        "expansion_ratio": bounded(
            raw_turbine_ratio,
            _TURBINE_TARGET_BOUNDS["expansion_ratio"],
            "turbine.expansion_ratio",
        ),
        "isentropic_efficiency": bounded(
            raw_turbine_efficiency,
            _TURBINE_TARGET_BOUNDS["isentropic_efficiency"],
            "turbine.isentropic_efficiency",
        ),
    }

    altitude = _finite_number(condition.get("FlightInFlow_alt"), "FlightInFlow_alt")
    mach = _finite_number(condition.get("FlightInFlow_ma"), "FlightInFlow_ma")
    flight_total_temperature = _isa_static_temperature(altitude) * (1.0 + 0.2 * mach**2)
    compressor_exit_temperature = flight_total_temperature * (
        1.0
        + (raw_compressor_ratio ** ((1.4 - 1.0) / 1.4) - 1.0)
        / raw_compressor_efficiency
    )
    burner_exit_temperature = _finite_number(design.get("Burner_tt_ex"), "Burner_tt_ex")
    burner_efficiency = min(
        max(_finite_number(design.get("Burner_eff"), "Burner_eff"), 1.0e-6),
        1.0,
    )
    burner_pressure_recovery = _finite_number(design.get("Burner_tprc"), "Burner_tprc")
    lower_heating_value_kj_kg = _finite_number(condition.get("Burner_fhv"), "Burner_fhv")
    combustion = {
        "efficiency_target": burner_efficiency,
        "pressure_loss_target_pct": max(0.0, (1.0 - burner_pressure_recovery) * 100.0),
        "temperature_rise_target_k": max(
            1.0, burner_exit_temperature - compressor_exit_temperature
        ),
        "air_mass_flow_kg_s": compressor["MassOut"],
    }
    sector_air_mass_flow = compressor["MassOut"] / COMBUSTION_SECTOR_COUNT
    fixed_combustion_cfd = {
        "air_mass_flow_kg_s": sector_air_mass_flow,
        "fuel_mass_flow_kg_s": 0.0032,
        "operating_pressure_pa": 183559.0,
        "fuel_temperature_k": 700.0,
        "air_temperature_k": 424.0,
        "fuel_lower_heating_value_j_kg": lower_heating_value_kj_kg * 1000.0,
        "iterations": 10,
        "cores": 24,
    }
    combustion_flow_contract = {
        "sector_count": COMBUSTION_SECTOR_COUNT,
        "solver_scope": "one_fifth_sector",
        "display_scope": "full_annulus",
        "air_mass_flow_sector_kg_s": sector_air_mass_flow,
        "air_mass_flow_full_annulus_kg_s": compressor["MassOut"],
        "fuel_mass_flow_sector_kg_s": fixed_combustion_cfd["fuel_mass_flow_kg_s"],
        "fuel_mass_flow_full_annulus_kg_s": (
            fixed_combustion_cfd["fuel_mass_flow_kg_s"] * COMBUSTION_SECTOR_COUNT
        ),
    }
    component_interfaces = best_design.get("component_interfaces")
    component_interfaces = (
        deepcopy(dict(component_interfaces))
        if isinstance(component_interfaces, Mapping)
        else {}
    )
    simulation_requirements = project_component_simulation_requirements(
        component_interfaces,
        fixed_combustion_cfd,
    )
    return {
        "bridge_version": TARGET_BRIDGE_VERSION,
        "source_candidate_id": int(best_design.get("candidate_id", 0) or 0),
        "mapping_mode": "physical_overall_values_with_training_bounds",
        "clipped_fields": clipped_fields,
        "source_overall": {
            "corrected_mass_flow": raw_corrected_flow,
            "compressor_inlet_actual_mass_flow": raw_flow,
            "compressor_pressure_ratio": raw_compressor_ratio,
            "compressor_efficiency": raw_compressor_efficiency,
            "turbine_expansion_ratio": raw_turbine_ratio,
            "turbine_efficiency": raw_turbine_efficiency,
            "burner_exit_total_temperature_k": burner_exit_temperature,
            "burner_efficiency": burner_efficiency,
            "burner_total_pressure_recovery": burner_pressure_recovery,
        },
        "compressor": compressor,
        "turbine": turbine,
        "combustion": combustion,
        "combustion_fixed_cfd": fixed_combustion_cfd,
        "combustion_flow_contract": combustion_flow_contract,
        "component_interfaces": component_interfaces,
        "component_simulation_boundaries": simulation_requirements["boundaries"],
        "component_simulation_controls": simulation_requirements["controls"],
        "component_simulation_boundary_sources": simulation_requirements["sources"],
    }


def _read_ranked(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _public_station(value: Any) -> dict[str, float]:
    if not isinstance(value, Mapping):
        return {}
    projected: dict[str, float] = {}
    for source, target in (
        ("mfr", "mass_flow_kg_s"),
        ("mfr_cor", "corrected_mass_flow_kg_s"),
        ("tt", "total_temperature_k"),
        ("pt", "total_pressure_pa"),
        ("ts", "static_temperature_k"),
        ("ps", "static_pressure_pa"),
        ("ma", "mach"),
    ):
        raw = value.get(source)
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            projected[target] = number
    return projected


def _component_interfaces(result: Any) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    ports = result.get("port_and_bleed")
    performance = result.get("component_perf")
    if not isinstance(ports, Mapping):
        return {}
    performance = performance if isinstance(performance, Mapping) else {}
    interfaces: dict[str, Any] = {}
    definitions = {
        "compressor": ("port_ex_intake", "port_ex_comp", "Compressor"),
        "combustion": ("port_ex_comp", "port_ex_burner", None),
        "turbine": ("port_ex_burner", "port_ex_turbine", "Turbine"),
    }
    for component, (inlet_key, outlet_key, speed_key) in definitions.items():
        inlet = _public_station(ports.get(inlet_key))
        outlet = _public_station(ports.get(outlet_key))
        if not inlet and not outlet:
            continue
        item: dict[str, Any] = {
            "source": "overall_thermodynamic_design_point",
            "inlet": inlet,
            "outlet": outlet,
        }
        speed_data = performance.get(speed_key) if speed_key else None
        if isinstance(speed_data, Mapping):
            try:
                speed = float(speed_data.get("rs_phy"))
            except (TypeError, ValueError):
                speed = math.nan
            if math.isfinite(speed):
                item["rotation_speed_rpm"] = speed
        interfaces[component] = item
    return interfaces


def _candidate_interfaces(run_dir: Path, row: Mapping[str, str]) -> dict[str, Any]:
    relative = str(row.get("design_detail_path") or "").strip()
    if not relative:
        return {}
    root = run_dir.resolve()
    detail_path = (root / relative).resolve()
    if root != detail_path and root not in detail_path.parents:
        return {}
    try:
        detail = json.loads(detail_path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return _component_interfaces(detail.get("result"))


def _public_candidate(
    row: Mapping[str, str], *, run_dir: Path | None = None
) -> dict[str, Any]:
    design = {name: float(row[name]) for name in DESIGN_NAMES}
    performance = {
        name: float(row[name])
        for name in PERFORMANCE_NAMES
        if row.get(name) not in (None, "")
    }
    target = {name: float(row[name]) for name in CONDITION_NAMES}
    target["fuel_type"] = "RP3"
    candidate = {
        "candidate_id": int(row["candidate_id"]),
        "rank": int(row["rank"]) if row.get("rank") else None,
        "selected": row.get("selected_for_offdesign") == "true",
        "design_status": row.get("design_status"),
        "design_converged": row.get("design_converged") == "true",
        "target": target,
        "design_params": design,
        "performance": performance,
        "thrust_error_relative": (
            float(row["thrust_error_relative"])
            if row.get("thrust_error_relative")
            else None
        ),
        "compressor_inlet_actual_mass_flow_kg_s": (
            float(row["calculated_Compressor_mfr_in"])
            if row.get("calculated_Compressor_mfr_in")
            else None
        ),
        "compressor_mass_flow_error_relative": (
            float(row["compressor_mfr_in_error_relative"])
            if row.get("compressor_mfr_in_error_relative")
            else None
        ),
        "burner_exit_total_temperature_generated_k": design["Burner_tt_ex"],
        "burner_temperature_within_training_bounds": (
            row.get("burner_tt_ex_within_training_bounds") == "true"
        ),
        "two_target_relative_error_sum": (
            float(row["two_target_relative_error_sum"])
            if row.get("two_target_relative_error_sum")
            else None
        ),
        "ranking_score": float(row["ranking_score"]) if row.get("ranking_score") else None,
    }
    if run_dir is not None:
        interfaces = _candidate_interfaces(run_dir, row)
        if interfaces:
            candidate["component_interfaces"] = interfaces
    return candidate


def _design_handler(
    payload: OverallDesignInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="design",
        metadata={"target_type": "overall_engine"},
    )
    fuel_lower_heating_value_kj_kg = _FUEL_LOWER_HEATING_VALUE_KJ_KG[
        payload.fuel_type
    ]
    target = [
        payload.altitude_m,
        payload.mach,
        fuel_lower_heating_value_kj_kg,
        payload.target_thrust_n,
        payload.compressor_inlet_actual_mass_flow_kg_s,
    ]
    try:
        context.report(
            type="progress",
            stage="overall_generation",
            progress=10,
            message="正在生成总体候选方案",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        generated_candidate_count = max(payload.batch_size, payload.candidate_count)
        generate_schemes(
            target,
            n_schemes=generated_candidate_count,
            run_dir=run.bundle_dir,
            seed=payload.seed,
            device=payload.device,
            steps=payload.sampling_steps,
            checkpoint_path=runtime.settings.overall_model_path,
        )
        context.report(
            type="progress",
            stage="overall_evaluation",
            progress=45,
            message="正在计算总体设计点",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        calculate_design_points(run.bundle_dir)
        sort_schemes(run.bundle_dir, top_k=min(payload.top_k, payload.candidate_count))
        ranked_all = [
            _public_candidate(row, run_dir=run.bundle_dir)
            for row in _read_ranked(run.bundle_dir / "ranked_schemes.csv")
        ]
        ranked = ranked_all[: payload.candidate_count]
        valid = [item for item in ranked if item["rank"] is not None]

        shutil.copy2(runtime.image_path, run.bundle_dir / "engine_cutaway.png")
        records = publish_component_run(
            run,
            result_name="overall_design",
            domain_status="success" if valid else "partial",
            explicit_files={
                "generated_schemes.csv": "overall_candidates",
                "design_summary.csv": "overall_design_summary",
                "ranked_schemes.csv": "overall_ranked_schemes",
                "pareto_front.png": "overall_pareto_plot",
                "engine_cutaway.png": "overall_engine_image",
            },
            logical_directories={"design_details": "overall_design_details"},
        )
        image_url = artifact_url_for_name(records, "engine_cutaway.png")
        plot_url = artifact_url_for_name(records, "pareto_front.png")
        status = TaskStatus.SUCCESS if valid else TaskStatus.PARTIAL
        message = (
            f"总体方案设计完成，共获得 {len(valid)} 个有效设计点。"
            if valid
            else "总体候选方案已生成，但本批设计点未形成收敛解；结果已保留供检查。"
        )
        context.report(
            type="progress",
            stage="overall_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
        )
        best = valid[0] if valid else (ranked[0] if ranked else None)
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": {
                    "altitude_m": payload.altitude_m,
                    "mach": payload.mach,
                    "fuel_type": payload.fuel_type,
                    "fuel_lower_heating_value_kj_kg": fuel_lower_heating_value_kj_kg,
                    "target_thrust_n": payload.target_thrust_n,
                    "compressor_inlet_actual_mass_flow_kg_s": (
                        payload.compressor_inlet_actual_mass_flow_kg_s
                    ),
                },
                "candidates": ranked,
                "candidate_count": len(ranked),
                "generated_candidate_count": generated_candidate_count,
                "valid_candidate_count": len(valid),
                "selected_candidate_count": sum(
                    1 for item in ranked if item.get("selected") is True
                ),
                "best_design": best,
                "design_params": best["design_params"] if best else None,
                "visualization_path": image_url,
                "pareto_plot_path": plot_url,
                "artifacts": artifact_payload(records),
                "publish_partial": not bool(valid),
                "_config": {
                    "candidate_count": payload.candidate_count,
                    "batch_size": generated_candidate_count,
                    "sampling_steps": payload.sampling_steps,
                    "top_k": min(payload.top_k, payload.candidate_count),
                },
            },
            artifacts={
                key: value
                for key, value in {
                    "engine_image": image_url,
                    "pareto_plot": plot_url,
                }.items()
                if value is not None
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"总体方案设计失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _visualization_handler(
    payload: OverallVisualizationInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    run = begin_component_run(context, component_id=COMPONENT_ID, kind="visualization")
    try:
        image_name = "whole_engine_assembly.png"
        scene_name = "whole_engine_assembly.json"
        context.report(
            type="progress",
            stage="visualization_start",
            progress=10,
            message="正在校验压气机、燃烧室和涡轮几何并装配整机场景",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        manager = context.metadata.get("run_manager")
        if not isinstance(manager, RunManager):
            raise RuntimeError("整机几何装配需要应用 RunManager")
        source_paths: dict[str, Path] = {}
        component_image_paths: dict[str, Path] = {}
        artifact_ids = {
            "compressor": payload.compressor_json_artifact_id,
            "combustion": payload.combustion_json_artifact_id,
            "turbine": payload.turbine_json_artifact_id,
        }
        image_artifact_ids = {
            "compressor": payload.compressor_image_artifact_id,
            "combustion": payload.combustion_image_artifact_id,
            "turbine": payload.turbine_image_artifact_id,
        }
        for component_id, artifact_id in artifact_ids.items():
            record = manager.repository.get_artifact(artifact_id)
            if record is None:
                raise ValueError(f"{component_id} 几何产物不存在或已被清理")
            if record.get("session_id") != context.session_id:
                raise ValueError(f"{component_id} 几何产物不属于当前会话")
            if record.get("status") not in {"ready", "published", "available"}:
                raise ValueError(f"{component_id} 几何产物当前不可用")
            if record.get("is_directory") is not False:
                raise ValueError(f"{component_id} 几何产物必须是 JSON 文件")
            source_path = manager.verify_artifact_record(record)
            if source_path.suffix.casefold() != ".json":
                raise ValueError(f"{component_id} 几何产物不是 JSON 场景")
            source_paths[component_id] = source_path

            image_record = manager.repository.get_artifact(
                image_artifact_ids[component_id]
            )
            if image_record is None:
                raise ValueError(f"{component_id} 几何预览图不存在或已被清理")
            if image_record.get("session_id") != context.session_id:
                raise ValueError(f"{component_id} 几何预览图不属于当前会话")
            if image_record.get("status") not in {"ready", "published", "available"}:
                raise ValueError(f"{component_id} 几何预览图当前不可用")
            if image_record.get("is_directory") is not False:
                raise ValueError(f"{component_id} 几何预览必须是图片文件")
            image_path = manager.verify_artifact_record(image_record)
            if image_path.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".webp"}:
                raise ValueError(f"{component_id} 几何预览不是支持的图片格式")
            component_image_paths[component_id] = image_path

        composite = build_whole_engine_composite_preview(
            component_image_paths,
            runtime.image_path,
            run.bundle_dir / image_name,
        )
        scene = build_whole_engine_scene_from_files(
            source_paths,
            run.bundle_dir / scene_name,
            provenance={
                "overall_run_id": payload.overall_run_id,
                "overall_scheme_index": payload.overall_scheme_index,
                "component_artifact_ids": artifact_ids,
                "component_image_artifact_ids": image_artifact_ids,
                "components": payload.component_provenance,
            },
        )
        records = publish_component_run(
            run,
            result_name="overall_visualization",
            explicit_files={
                image_name: "overall_engine_geometry_preview",
                scene_name: "overall_engine_geometry_scene",
            },
        )
        image_url = artifact_url_for_name(records, image_name)
        json_url = artifact_url_for_name(records, scene_name)
        context.report(
            type="progress",
            stage="visualization_image",
            progress=100,
            message="压气机—燃烧室—涡轮整机三维装配已加载",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
            json_path=json_url,
            label="整机三维几何装配",
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message="压气机—燃烧室—涡轮整机三维几何已载入工作区。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "visualization_path": image_url,
                "visualization_json_path": json_url,
                "schema_version": WHOLE_ENGINE_SCHEMA_VERSION,
                "preview_layout_version": WHOLE_ENGINE_COMPOSITE_VERSION,
                "preview_panels": composite["panels"],
                "interactive_geometry": True,
                "static_reference": False,
                "geometry_components": [
                    component["id"] for component in scene["components"]
                ],
                "overall_run_id": payload.overall_run_id,
                "overall_scheme_index": payload.overall_scheme_index,
                "component_provenance": payload.component_provenance,
                "artifacts": artifact_payload(records),
            },
            artifacts={
                key: value
                for key, value in {
                    "engine_image": image_url,
                    "engine_scene": json_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"总体方案图载入失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _load_overall_design_result(
    manager: RunManager,
    *,
    session_id: str,
    overall_run_id: str,
    candidate_id: int,
) -> tuple[dict[str, Any], Path]:
    source_run = manager.repository.get_run(overall_run_id)
    if source_run is None:
        raise ValueError("总体设计运行不存在或已被清理")
    if source_run.get("session_id") != session_id:
        raise ValueError("总体设计运行不属于当前会话")
    if source_run.get("kind") != "performance_design":
        raise ValueError("指定运行不是总体设计运行")
    if source_run.get("status") not in {"succeeded", "recovered"}:
        raise ValueError("总体设计运行尚未成功发布")

    filename = f"candidate_{candidate_id:04d}.json"
    candidates: list[Path] = []
    for artifact in manager.repository.list_artifacts(run_id=overall_run_id):
        if (
            artifact.get("session_id") != session_id
            or artifact.get("status") not in {"ready", "published", "available"}
        ):
            continue
        try:
            verified = manager.verify_artifact_record(artifact)
        except (OSError, RuntimeError, ValueError):
            continue
        if verified.is_dir():
            candidates.extend(
                (
                    verified / filename,
                    verified / "design_details" / filename,
                    verified / "design" / "details" / filename,
                )
            )
        elif verified.name == filename:
            candidates.append(verified)

    for detail_path in candidates:
        if not detail_path.is_file() or detail_path.is_symlink():
            continue
        detail = json.loads(detail_path.read_text(encoding="utf-8"))
        if (
            not isinstance(detail, Mapping)
            or int(detail.get("candidate_id") or 0) != candidate_id
            or detail.get("status") != "success"
        ):
            continue
        result = detail.get("result")
        if isinstance(result, Mapping) and {"ref_params", "ind_vars"} <= result.keys():
            return deepcopy(dict(result)), detail_path
    raise ValueError(f"总体方案 {candidate_id} 缺少可复用的收敛设计点结果")


def _weak_coupling_handler(
    payload: OverallWeakCouplingInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    del runtime
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="weak_coupling",
        metadata={
            "source_overall_run_id": payload.overall_run_id,
            "source_candidate_id": payload.candidate_id,
            "model_mode": "weak_coupling_cfd_maps",
        },
    )
    try:
        manager = context.metadata.get("run_manager")
        if not isinstance(manager, RunManager):
            raise RuntimeError("弱耦合计算需要应用 RunManager")
        context.report(
            type="simulation_started",
            stage="weak_coupling_start",
            progress=5,
            message="正在读取总体最优方案和压气机/涡轮 100% 转速特性",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="weak_coupling",
        )
        design_result, detail_path = _load_overall_design_result(
            manager,
            session_id=context.session_id,
            overall_run_id=payload.overall_run_id,
            candidate_id=payload.candidate_id,
        )
        context.check_cancelled()
        context.report(
            type="simulation_progress",
            stage="weak_coupling_solve",
            progress=55,
            message="正在执行总体 0D 弱耦合平衡求解",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="weak_coupling",
        )
        outputs = calculate_wp100_weak_coupling(
            design_result,
            (payload.altitude_m, payload.mach, payload.shaft_speed_rpm),
            run.bundle_dir,
            control_steps=payload.control_steps,
        )
        records = publish_component_run(
            run,
            result_name="overall_weak_coupling",
            domain_status=outputs.status,
            explicit_files={
                outputs.summary_csv.name: "overall_weak_coupling_summary",
                outputs.result_json.name: "overall_weak_coupling_result",
                outputs.history_json.name: "overall_weak_coupling_history",
            },
        )
        summary_url = artifact_url_for_name(records, outputs.summary_csv.name)
        result_url = artifact_url_for_name(records, outputs.result_json.name)
        history_url = artifact_url_for_name(records, outputs.history_json.name)
        status = TaskStatus.SUCCESS if outputs.results_usable else TaskStatus.PARTIAL
        message = (
            "总体弱耦合计算完成，已得到匹配后的整机性能。"
            if outputs.results_usable
            else "总体弱耦合求解未完全收敛，诊断和中间结果已保留。"
        )
        context.report(
            type="simulation_complete",
            stage="weak_coupling_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="weak_coupling",
            performance=dict(outputs.performance),
        )
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "overall_run_id": payload.overall_run_id,
                "candidate_id": payload.candidate_id,
                "condition": {
                    "altitude_m": payload.altitude_m,
                    "mach": payload.mach,
                    "shaft_speed_rpm": payload.shaft_speed_rpm,
                },
                "control_steps": payload.control_steps,
                "status": outputs.status,
                "converged": outputs.converged,
                "results_usable": outputs.results_usable,
                "performance": dict(outputs.performance),
                "compressor_inlet_mass_flow_kg_s": (
                    outputs.compressor_inlet_mass_flow_kg_s
                ),
                "error_total": outputs.error_total,
                "profile": dict(outputs.profile),
                "source_design_detail": detail_path.name,
                "summary_path": summary_url,
                "result_path": result_url,
                "history_path": history_url,
                "weak_coupling_executed": True,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "summary": summary_url,
                    "result": result_url,
                    "history": history_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"总体弱耦合计算失败：{exc}",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "results_usable": False,
                "error": str(exc),
            },
        )


def _markdown_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.10g}"
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _markdown_mapping_table(values: Mapping[str, Any]) -> list[str]:
    rows = ["| 参数 | 数值 |", "|---|---:|"]
    rows.extend(
        f"| `{_markdown_value(key)}` | {_markdown_value(value)} |"
        for key, value in values.items()
    )
    return rows


def _metric_value(metrics: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if metrics.get(name) is not None:
            return metrics[name]
    return None


def _build_whole_engine_design_report(
    payload: OverallPipelineSummaryInput,
    *,
    summary_run_id: str,
) -> str:
    """Render the complete, user-facing Markdown design handoff."""

    document = payload.model_dump(mode="json")
    target = document["target"]
    bridge = document["target_bridge"]
    policy = document["solver_policy"]
    performances = document["component_performance"]
    selected_overall = document["selected_overall_design"]
    component_designs = document["component_designs"]
    evaluations = document["component_evaluations"]
    artifacts = document["component_artifacts"]
    characteristics = document["characteristic_results"]
    weak_coupling = document["weak_coupling"]
    status_names = {"success": "完成", "partial": "部分完成", "failed": "失败"}
    extended_scope = (
        "、100% 转速特性、总体弱耦合"
        if document["weak_coupling_executed"]
        else "、100% 转速特性"
        if document["characteristic_executed"]
        else ""
    )
    execution_route = (
        "总体 → 压气机 → 燃烧室 → 涡轮 → 特性匹配 → 弱耦合 → 整机装配 → 设计报告"
        if document["weak_coupling_executed"]
        else "总体 → 压气机 → 燃烧室 → 涡轮 → 特性匹配 → 整机装配 → 设计报告"
        if document["characteristic_executed"]
        else "总体 → 压气机 → 燃烧室 → 涡轮 → 整机装配 → 设计报告"
    )
    lines = [
        "# 航空发动机目标驱动生成式设计报告",
        "",
        f"> 报告运行编号：`{summary_run_id}`  ",
        f"> 流水线：`{payload.pipeline_version}`  ",
        f"> 状态：{status_names.get(payload.pipeline_status, payload.pipeline_status)}",
        "",
        "## 1. 任务范围与执行结论",
        "",
        "本报告覆盖总体方案生成与优选、压气机/燃烧室/涡轮多方案设计、性能评估、"
        "二维与三维几何、设计点 CFD、后处理"
        f"{extended_scope}、三部件整机装配及目标—实际性能对比。",
        "",
        f"执行顺序：**{execution_route}**。",
        "",
        "| 部件 | 状态 | 关联运行编号 |",
        "|---|---|---|",
    ]
    names = {"compressor": "压气机", "combustion": "燃烧室", "turbine": "涡轮"}
    for component in ("compressor", "combustion", "turbine"):
        run_ids = ", ".join(f"`{item}`" for item in document["component_runs"].get(component, []))
        status = document["component_statuses"].get(component, "failed")
        lines.append(f"| {names[component]} | {status_names.get(status, status)} | {run_ids or '—'} |")

    lines.extend(["", "## 2. 总体设计工况", ""])
    lines.extend(_markdown_mapping_table(target))
    lines.extend(
        [
            "",
            "## 3. 求解与验证配置",
            "",
            "| 项目 | 配置 |",
            "|---|---|",
            f"| 总体候选方案数 | {policy.get('overall_candidate_count', '—')} |",
            f"| 各部件候选方案数 | {policy.get('component_candidate_count', '—')} |",
        ]
    )
    for component, label, iteration_key in (
        ("compressor", "压气机", "maximum_iterations"),
        ("combustion", "燃烧室", "iterations"),
        ("turbine", "涡轮", "maximum_iterations"),
    ):
        config = policy.get(component) if isinstance(policy.get(component), Mapping) else {}
        lines.append(
            f"| {label}设计点仿真 | {config.get('cores', '—')} 核，"
            f"{config.get(iteration_key, '—')} 轮 |"
        )
    optimization_policy = policy.get("conditional_optimization")
    optimization_policy = (
        optimization_policy if isinstance(optimization_policy, Mapping) else {}
    )
    if optimization_policy.get("enabled"):
        lines.append(
            "| 压气机/涡轮条件优化 | "
            f"总体目标误差超过 {float(optimization_policy.get('relative_error_tolerance') or 0.03) * 100:g}% 时触发；"
            f"种群 {optimization_policy.get('population_size', 50)}，"
            f"迭代 {optimization_policy.get('generations', 100)} 轮 |"
        )
    lines.extend(
        [
            f"| 100% 转速特性 | {'已执行（既有 CFD 特性数据）' if document['characteristic_executed'] else '按要求未执行'} |",
            f"| 总体 0D 弱耦合 | {'已执行' if document['weak_coupling_executed'] else '按要求未执行'} |",
            f"| 结构强度 | {'已执行' if policy.get('structural_enabled') else '按要求未执行'} |",
            "",
            "## 4. 总体候选方案与最优方案",
            "",
            "| 方案 | 排名 | 是否选中 | 实际推力 (N) | SFC | 单位流量推力 |",
            "|---:|---:|---|---:|---:|---:|",
        ]
    )
    for index, candidate in enumerate(document["overall_candidates"], start=1):
        performance = candidate.get("performance") if isinstance(candidate.get("performance"), Mapping) else {}
        lines.append(
            f"| {candidate.get('candidate_id', index)} | {candidate.get('rank', index)} | "
            f"{'是' if candidate.get('selected') else '否'} | "
            f"{_markdown_value(performance.get('Actual_Thrust'))} | "
            f"{_markdown_value(performance.get('SFC'))} | "
            f"{_markdown_value(performance.get('Thrust_Specific'))} |"
        )
    overall_params = selected_overall.get("design_params")
    if isinstance(overall_params, Mapping):
        lines.extend(["", "### 4.1 最优总体方案设计参数", ""])
        lines.extend(_markdown_mapping_table(overall_params))

    overall_perf = performances.get("overall") if isinstance(performances.get("overall"), Mapping) else {}
    target_thrust = target.get("target_thrust_n")
    actual_thrust = overall_perf.get("Actual_Thrust")
    thrust_error = (
        (float(actual_thrust) - float(target_thrust)) / float(target_thrust) * 100.0
        if actual_thrust is not None and target_thrust not in (None, 0)
        else None
    )
    lines.extend(
        [
            "",
            "### 4.2 总体目标与实际性能",
            "",
            "| 指标 | 目标 | 实际 | 相对偏差 |",
            "|---|---:|---:|---:|",
            f"| 推力 (N) | {_markdown_value(target_thrust)} | {_markdown_value(actual_thrust)} | "
            f"{_markdown_value(thrust_error)}% |",
            f"| SFC | — | {_markdown_value(overall_perf.get('SFC'))} | — |",
            f"| 单位流量推力 | — | {_markdown_value(overall_perf.get('Thrust_Specific'))} | — |",
        ]
    )
    if document["weak_coupling_executed"] and isinstance(weak_coupling, Mapping):
        weak_performance = weak_coupling.get("performance")
        weak_performance = (
            weak_performance if isinstance(weak_performance, Mapping) else {}
        )
        weak_condition = weak_coupling.get("condition")
        weak_condition = weak_condition if isinstance(weak_condition, Mapping) else {}
        lines.extend(
            [
                "",
                "### 4.3 100% 转速特性下的总体弱耦合结果",
                "",
                "| 指标 | 数值 |",
                "|---|---:|",
                f"| 高度 (m) | {_markdown_value(weak_condition.get('altitude_m'))} |",
                f"| 马赫数 | {_markdown_value(weak_condition.get('mach'))} |",
                f"| 轴转速 (rpm) | {_markdown_value(weak_condition.get('shaft_speed_rpm'))} |",
                f"| 压气机进口实际流量 (kg/s) | {_markdown_value(weak_coupling.get('compressor_inlet_mass_flow_kg_s'))} |",
                f"| 涡轮膨胀比 | {_markdown_value(weak_performance.get('ExpanRatio_Turb'))} |",
                f"| 实际推力 (N) | {_markdown_value(weak_performance.get('Actual_Thrust'))} |",
                f"| SFC (kg/(h·N)) | {_markdown_value(weak_performance.get('SFC'))} |",
                f"| 单位流量推力 (N·s/kg) | {_markdown_value(weak_performance.get('Thrust_Specific'))} |",
                f"| 平衡残差 | {_markdown_value(weak_coupling.get('error_total'))} |",
            ]
        )
    lines.extend(["", "## 5. 总体到部件的设计需求与仿真边界"])
    boundaries = bridge.get("component_simulation_boundaries")
    boundaries = boundaries if isinstance(boundaries, Mapping) else {}
    component_targets = {
        "compressor": bridge.get("compressor"),
        "combustion": bridge.get("combustion"),
        "turbine": bridge.get("turbine"),
    }
    for component in ("compressor", "combustion", "turbine"):
        lines.extend(["", f"### 5.{('compressor','combustion','turbine').index(component)+1} {names[component]}", ""])
        values = component_targets.get(component)
        if isinstance(values, Mapping):
            lines.append("设计目标：")
            lines.append("")
            lines.extend(_markdown_mapping_table(values))
        values = boundaries.get(component)
        if isinstance(values, Mapping):
            lines.extend(["", "设计点仿真边界：", ""])
            lines.extend(_markdown_mapping_table(values))

    for section_number, component in enumerate(("compressor", "combustion", "turbine"), start=6):
        design = component_designs.get(component)
        design = design if isinstance(design, Mapping) else {}
        selected = design.get("selected_design")
        selected = selected if isinstance(selected, Mapping) else {}
        lines.extend(["", f"## {section_number}. {names[component]}设计与验证", ""])
        lines.append(
            f"共生成 **{design.get('candidate_count', 0)}** 个方案；"
            f"设计运行编号：`{design.get('run_id') or '—'}`。"
        )
        candidates = design.get("candidates")
        if isinstance(candidates, list) and candidates:
            lines.extend(
                [
                    "",
                    "### 候选方案",
                    "",
                    "| 序号 | 排名 | 方案标识 | 可行性/选中 | 预测性能 |",
                    "|---:|---:|---|---|---|",
                ]
            )
            for index, candidate in enumerate(candidates, start=1):
                if not isinstance(candidate, Mapping):
                    continue
                predicted = candidate.get("predicted_performance") or candidate.get("performance") or {}
                identifier = candidate.get("geometry_id") or candidate.get("design_id") or candidate.get("candidate_id") or index
                flag = candidate.get("selected")
                if flag is None:
                    flag = candidate.get("feasible")
                lines.append(
                    f"| {index} | {candidate.get('rank', index)} | {_markdown_value(identifier)} | "
                    f"{_markdown_value(flag)} | {_markdown_value(predicted)} |"
                )
        params = selected.get("params_by_name") or selected.get("design_params")
        if not isinstance(params, Mapping) or not params:
            params = {
                f"parameter_{index:02d}": value
                for index, value in enumerate(
                    selected.get("params_22d") or selected.get("params_66d") or [],
                    start=1,
                )
            }
        if params:
            lines.extend(["", "### 最佳方案设计参数", ""])
            lines.extend(_markdown_mapping_table(params))
        evaluation = evaluations.get(component)
        evaluation = evaluation if isinstance(evaluation, Mapping) else {}
        predicted = evaluation.get("performance")
        if isinstance(predicted, Mapping) and predicted:
            lines.extend(["", "### 性能评估结果", ""])
            lines.extend(_markdown_mapping_table(predicted))
        optimization = evaluation.get("optimization")
        if isinstance(optimization, Mapping) and optimization:
            if optimization.get("optimization_triggered"):
                lines.extend(["", "### 总体目标驱动优化", ""])
                lines.append(
                    f"已对当前最佳方案执行优化：种群 {optimization.get('population_size', 50)}，"
                    f"迭代 {optimization.get('generations', 100)} 轮。"
                )
                before = optimization.get("target_assessment_before")
                after = optimization.get("target_assessment_after")
                if isinstance(before, Mapping):
                    lines.append(
                        f"优化前最大相对误差：{_markdown_value(before.get('maximum_relative_error_pct'))}%。"
                    )
                if isinstance(after, Mapping):
                    lines.append(
                        f"优化后最大相对误差：{_markdown_value(after.get('maximum_relative_error_pct'))}%。"
                    )
            elif optimization.get("skipped"):
                lines.extend(["", "### 总体目标误差检查", ""])
                lines.append(str(optimization.get("error") or "当前方案无需启动优化。"))
        actual = performances.get(component)
        if isinstance(actual, Mapping) and actual:
            lines.extend(["", "### 设计点实际性能/后处理", ""])
            actual_values = actual.get("metrics") if isinstance(actual.get("metrics"), Mapping) else actual
            lines.extend(_markdown_mapping_table(actual_values))
            if actual.get("performance_status"):
                lines.append("")
                lines.append(
                    f"性能有效性：`{actual.get('performance_status')}`；"
                    f"诊断：{_markdown_value(actual.get('invalid_reasons') or [])}。"
                )
        characteristic = characteristics.get(component)
        characteristic = (
            characteristic if isinstance(characteristic, Mapping) else {}
        )
        points = characteristic.get("characteristic_points")
        if isinstance(points, list) and points:
            lines.extend(
                [
                    "",
                    "### 100% 转速特性",
                    "",
                    f"数据来源：WP100 既有 CFD 特性数据（`{characteristic.get('source_map') or 'WP100'}`）；"
                    f"共 {len(points)} 个有效工况点。",
                    "",
                ]
            )
            if component == "compressor":
                lines.extend(
                    [
                        "| 工况点 | 修正流量 (kg/s) | 总压比 | 等熵效率 |",
                        "|---:|---:|---:|---:|",
                    ]
                )
                for point in points:
                    if isinstance(point, Mapping):
                        lines.append(
                            f"| {point.get('point_index')} | "
                            f"{_markdown_value(point.get('corrected_mass_flow_kg_s'))} | "
                            f"{_markdown_value(point.get('pressure_ratio'))} | "
                            f"{_markdown_value(point.get('isentropic_efficiency'))} |"
                        )
            elif component == "turbine":
                lines.extend(
                    [
                        "| 工况点 | 修正流量 (kg/s) | 总压膨胀比 | 等熵效率 |",
                        "|---:|---:|---:|---:|",
                    ]
                )
                for point in points:
                    if isinstance(point, Mapping):
                        lines.append(
                            f"| {point.get('point_index')} | "
                            f"{_markdown_value(point.get('corrected_mass_flow_kg_s'))} | "
                            f"{_markdown_value(point.get('expansion_ratio'))} | "
                            f"{_markdown_value(point.get('isentropic_efficiency'))} |"
                        )
        component_links = artifacts.get(component)
        if isinstance(component_links, Mapping) and component_links:
            lines.extend(["", "### 几何、仿真与后处理产物", ""])
            for name, url in component_links.items():
                lines.append(f"- [{name}]({url})")

    overall_links = artifacts.get("overall")
    lines.extend(["", "## 9. 整机三维装配与汇总产物", ""])
    if isinstance(overall_links, Mapping) and overall_links:
        for name, url in overall_links.items():
            lines.append(f"- [{name}]({url})")
    else:
        lines.append("- 整机装配产物未形成；请查看流水线诊断。")
    lines.extend(
        [
            "",
            "## 10. 结果解释与限制",
            "",
            "- 本次 CFD 仅执行用户指定的短迭代设计点验证；实际性能应结合残差与性能历史判断，不能等同于充分收敛结果。",
            "- 燃烧室当前对多个几何方案进行目标驱动选择，但 CFD 使用固定设计点网格与可修改工况边界。",
            (
                "- 压气机与涡轮特性页使用 WP100 既有 CFD 特性数据整理 100% 转速线，"
                "未启动新的多工况 CFX 特性线求解。"
                if document["characteristic_executed"]
                else "- 本次未执行压气机与涡轮特性计算。"
            ),
            (
                "- 总体弱耦合调用本机 0D 求解器，并以两张 WP100 特性图参与部件匹配。"
                if document["weak_coupling_executed"]
                else "- 本次未执行总体弱耦合。"
            ),
            f"- 结构强度{'已执行；具体结论见对应部件章节' if policy.get('structural_enabled') else '按要求未执行'}。",
            "- 完整机器可视化仅装配压气机、燃烧室和涡轮的已有几何，不虚构未提供的轴、机匣、短舱或过渡段。",
            "",
            "## 11. 机器可读数据",
            "",
            "与本报告同时发布的 `whole_engine_summary.json` 保存全部目标、边界、运行编号、设计与性能字段，供后续 Agent 连续对话和程序读取。",
            "",
        ]
    )
    return "\n".join(lines)


def _pipeline_summary_handler(
    payload: OverallPipelineSummaryInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="pipeline_summary",
        metadata={
            "target_type": "whole_engine",
            "pipeline_version": payload.pipeline_version,
        },
    )
    try:
        document = payload.model_dump(mode="json")
        document["summary_run_id"] = run.run_id
        summary_path = run.bundle_dir / "whole_engine_summary.json"
        summary_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        report_path = run.bundle_dir / "whole_engine_design_report.md"
        report_path.write_text(
            _build_whole_engine_design_report(
                payload,
                summary_run_id=run.run_id,
            ),
            encoding="utf-8",
        )
        shutil.copy2(runtime.image_path, run.bundle_dir / "engine_cutaway.png")
        records = publish_component_run(
            run,
            result_name="whole_engine_pipeline_summary",
            domain_status=payload.pipeline_status,
            explicit_files={
                "whole_engine_summary.json": "whole_engine_pipeline_summary",
                "whole_engine_design_report.md": "whole_engine_design_report",
                "engine_cutaway.png": "overall_engine_image",
            },
        )
        summary_url = artifact_url_for_name(records, "whole_engine_summary.json")
        report_url = artifact_url_for_name(records, "whole_engine_design_report.md")
        image_url = artifact_url_for_name(records, "engine_cutaway.png")
        status = {
            "success": TaskStatus.SUCCESS,
            "partial": TaskStatus.PARTIAL,
            "failed": TaskStatus.ERROR,
        }[payload.pipeline_status]
        message = {
            "success": "整机流程完成，全部部件均形成可用结果。",
            "partial": "整机流程完成，部分部件结果可用并已保留诊断。",
            "failed": "整机流程结束，但没有形成完整可用的部件结果。",
        }[payload.pipeline_status]
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "pipeline_version": payload.pipeline_version,
                "pipeline_status": payload.pipeline_status,
                "summary": document,
                "summary_path": summary_url,
                "design_report_path": report_url,
                "visualization_path": image_url,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "summary": summary_url,
                    "design_report": report_url,
                    "engine_image": image_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"整机汇总失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def build_performance_component(
    settings: Settings,
    runtime_paths: RuntimePaths,
) -> BuiltPerformanceComponent:
    image_path = (
        Path(__file__).resolve().parents[2]
        / "web"
        / "static"
        / "images"
        / "performance"
        / "engine_cutaway.png"
    ).resolve()
    if not image_path.is_file():
        raise FileNotFoundError(f"overall engine image is missing: {image_path}")
    runtime = PerformanceRuntime(
        settings,
        runtime_paths,
        image_path,
    )
    specs = (
        ToolSpec(
            name="overall_design_tool",
            component=COMPONENT_ID,
            capability="design",
            input_model=OverallDesignInput,
            handler=lambda payload, context: _design_handler(payload, context, runtime),
            description=(
                "根据高度、马赫数、RP3燃料、目标推力和压气机进口实际流量生成并评估"
                "总体方案；燃烧室出口总温由模型生成。"
            ),
        ),
        ToolSpec(
            name="overall_visualization_tool",
            component=COMPONENT_ID,
            capability="visualization",
            input_model=OverallVisualizationInput,
            handler=lambda payload, context: _visualization_handler(payload, context, runtime),
            description="在工作区装配并展示压气机、燃烧室和涡轮整机三维几何。",
        ),
        ToolSpec(
            name="overall_weak_coupling_tool",
            component=COMPONENT_ID,
            capability="simulation",
            input_model=OverallWeakCouplingInput,
            handler=lambda payload, context: _weak_coupling_handler(
                payload, context, runtime
            ),
            description=(
                "使用总体最优设计点以及压气机、涡轮 WP100 特性数据执行 0D 弱耦合计算。"
            ),
        ),
        ToolSpec(
            name="overall_pipeline_summary_tool",
            component=COMPONENT_ID,
            capability="simulation",
            input_model=OverallPipelineSummaryInput,
            handler=lambda payload, context: _pipeline_summary_handler(
                payload, context, runtime
            ),
            description="发布总体到各部件的整机验收摘要。",
        ),
    )

    def register_tools(registry: ToolRegistry) -> None:
        for spec in specs:
            registry.register(spec)

    def derive_targets_operation(
        context: ExecutionContext,
        best_design: Mapping[str, Any],
    ) -> dict[str, Any]:
        del context
        return derive_component_targets(best_design)

    module = ComponentModule(
        component_id=COMPONENT_ID,
        display_name="Overall Engine",
        capabilities=frozenset({"design", "evaluation", "visualization", "simulation"}),
        prompt_config=MappingProxyType(
            {
                "domain": "overall engine performance",
                "routing": "Route overall cycle design and engine-level target requests here.",
            }
        ),
        register_tools=register_tools,
    )
    return BuiltPerformanceComponent(
        module,
        runtime,
        specs,
        MappingProxyType({"derive_component_targets": derive_targets_operation}),
    )


__all__ = [
    "BuiltPerformanceComponent",
    "COMPONENT_ID",
    "IMPLEMENTED",
    "OverallDesignInput",
    "OverallPipelineSummaryInput",
    "OverallVisualizationInput",
    "OverallWeakCouplingInput",
    "PIPELINE_VERSION",
    "PerformanceRuntime",
    "TOOL_NAMES",
    "TARGET_BRIDGE_VERSION",
    "build_performance_component",
    "derive_component_targets",
]
