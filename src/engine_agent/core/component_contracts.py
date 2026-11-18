"""总体与部件共享的纯接口常量。"""

import math
from typing import Any, Mapping

# 燃烧室 1/5 扇区与整环流量交换必须使用同一合同。
COMBUSTION_SECTOR_COUNT = 5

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
