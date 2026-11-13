"""总体性能组件的目标桥接与接口条件投影（纯领域逻辑）。

从 ``component.py`` 原样下移：总体目标常量、校准/截断辅助、接口条件投影
``project_component_simulation_requirements`` 与目标桥接
``derive_component_targets``。不依赖 ToolRegistry、Web 或 ArtifactStore。
"""

from __future__ import annotations

from copy import deepcopy
import math
from types import MappingProxyType
from typing import Any, Mapping

from engine_agent.core.component_contracts import COMBUSTION_SECTOR_COUNT

COMPONENT_ID = "performance"


TOOL_NAMES = (
    "overall_design_tool",
    "overall_visualization_tool",
    "overall_weak_coupling_tool",
    "overall_pipeline_summary_tool",
)


PIPELINE_VERSION = "whole-engine-pipeline-v1"


TARGET_BRIDGE_VERSION = "overall-component-physical-v3"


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

    interfaces = component_interfaces if isinstance(component_interfaces, Mapping) else {}
    fixed_cfd = combustion_fixed_cfd if isinstance(combustion_fixed_cfd, Mapping) else {}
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

    raw_corrected_flow = _finite_number(design.get("Intake_mfr_cor_in"), "Intake_mfr_cor_in")
    raw_flow = _finite_number(
        best_design.get("compressor_inlet_actual_mass_flow_kg_s")
        or condition.get("Compressor_mfr_in"),
        "Compressor_mfr_in",
    )
    raw_compressor_ratio = _finite_number(design.get("Compressor_pr"), "Compressor_pr")
    raw_compressor_efficiency = _finite_number(design.get("Compressor_eff"), "Compressor_eff")
    raw_turbine_ratio = _finite_number(performance.get("ExpanRatio_Turb"), "ExpanRatio_Turb")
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
        1.0 + (raw_compressor_ratio ** ((1.4 - 1.0) / 1.4) - 1.0) / raw_compressor_efficiency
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
        deepcopy(dict(component_interfaces)) if isinstance(component_interfaces, Mapping) else {}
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
        "warnings": [
            "燃烧室使用固定部件设计点（继承总体燃料热值），不等同于总体热力站位工况。",
            *(["部分部件目标已截断到代理模型训练范围，不代表原始总体站位值：" + ", ".join(clipped_fields)] if clipped_fields else []),
        ],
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
