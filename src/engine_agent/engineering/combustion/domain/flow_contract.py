"""燃烧室扇区/整环流量合同与组件身份（纯领域逻辑）。

从 ``component.py`` 原样下移 ``_with_full_annulus_flow_display``（1/5 扇区 →
full-annulus 显示合同）与组件身份常量 ``COMPONENT_ID``/``TOOL_NAMES``。不依赖
Fluent、ToolRegistry、Web 或 ArtifactStore。
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from engine_agent.core.component_contracts import COMBUSTION_SECTOR_COUNT

COMPONENT_ID = "combustion"


TOOL_NAMES = (
    "combustion_design_tool",
    "combustion_geometry_tool",
    "combustion_visualization_tool",
    "combustion_simulation_tool",
    "combustion_solve_stop_tool",
    "combustion_status_check_tool",
    "combustion_preflight_tool",
)


def _with_full_annulus_flow_display(
    performance: Mapping[str, Any] | None,
    *,
    air_mass_flow_sector_kg_s: float,
    fuel_mass_flow_sector_kg_s: float,
) -> dict[str, Any] | None:
    """Add full-annulus display values while preserving sector conservation data."""

    if not isinstance(performance, Mapping):
        return None
    projected = deepcopy(dict(performance))
    raw_values = performance.get("raw_report_values")
    raw_values = raw_values if isinstance(raw_values, Mapping) else {}

    def flow_value(key: str, fallback: float) -> float:
        value = raw_values.get(key)
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(fallback)

    outlet_sector = raw_values.get("mass_flow_out_kg_s")
    try:
        outlet_sector_value = abs(float(outlet_sector))
    except (TypeError, ValueError):
        outlet_sector_value = None
    sector_flows = {
        "air_in": flow_value("mass_flow_air_in_kg_s", air_mass_flow_sector_kg_s),
        "fuel_in": flow_value("mass_flow_fuel_in_kg_s", fuel_mass_flow_sector_kg_s),
        "outlet": outlet_sector_value,
    }
    projected["flow_contract"] = {
        "sector_count": COMBUSTION_SECTOR_COUNT,
        "solver_scope": "one_fifth_sector",
        "display_scope": "full_annulus",
    }
    projected["sector_flow_rates_kg_s"] = sector_flows
    projected["full_annulus_flow_rates_kg_s"] = {
        key: value * COMBUSTION_SECTOR_COUNT if value is not None else None
        for key, value in sector_flows.items()
    }
    return projected
