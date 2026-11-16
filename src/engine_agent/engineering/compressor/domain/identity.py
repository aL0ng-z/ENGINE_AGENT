"""压气机组件身份与工具合同（PLAN.md Phase 11D，从 component.py 原样下移）。

仅依赖标准库；不依赖 ToolRegistry、Web、ArtifactStore 或求解器。
``COMPONENT_ID``/``TOOL_NAMES``/``TOOL_CAPABILITIES``/``COMPRESSOR_CAPABILITIES``
是对 Agent、LangChain adapter 与发布 golden 的公共合同，逐字保留。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

COMPONENT_ID = "compressor"

# 该顺序是对 Agent、LangChain adapter 与发布 golden 的公共合同。
TOOL_NAMES = (
    "blade_design_tool",
    "blade_performance_evaluation_tool",
    "blade_visualization_tool",
    "blade_optimization_tool",
    "geometry_preprocessing_tool",
    "cfd_simulation_tool",
    "cfd_solve_stop_tool",
    "cfd_status_check_tool",
    "characteristic_line_tool",
    "structural_simulation_tool",
    "structural_status_check_tool",
    "compressor_geometry_tool",
    "compressor_geometry_import_tool",
    "compressor_b2b_tool",
    "compressor_preflight_tool",
)

TOOL_CAPABILITIES: Mapping[str, str] = MappingProxyType(
    {
        "blade_design_tool": "design",
        "blade_performance_evaluation_tool": "evaluation",
        "blade_visualization_tool": "visualization",
        "blade_optimization_tool": "optimization",
        "geometry_preprocessing_tool": "geometry",
        "cfd_simulation_tool": "simulation",
        "cfd_solve_stop_tool": "simulation",
        "cfd_status_check_tool": "simulation",
        "characteristic_line_tool": "simulation",
        "structural_simulation_tool": "simulation",
        "structural_status_check_tool": "simulation",
        "compressor_geometry_tool": "geometry",
        "compressor_geometry_import_tool": "geometry",
        "compressor_b2b_tool": "visualization",
        "compressor_preflight_tool": "simulation",
    }
)
COMPRESSOR_CAPABILITIES = frozenset(TOOL_CAPABILITIES.values())

_RUN_KINDS: Mapping[str, str] = MappingProxyType(
    {
        "blade_design_tool": "design",
        "blade_performance_evaluation_tool": "evaluation",
        "blade_visualization_tool": "visualization",
        "blade_optimization_tool": "optimization",
        "geometry_preprocessing_tool": "geomturbo",
        "cfd_simulation_tool": "cfd",
        "characteristic_line_tool": "characteristic",
        "structural_simulation_tool": "structural",
        "compressor_geometry_tool": "geomturbo",
        "compressor_geometry_import_tool": "geometry_import",
    }
)

__all__ = [
    "COMPONENT_ID",
    "COMPRESSOR_CAPABILITIES",
    "TOOL_CAPABILITIES",
    "TOOL_NAMES",
    "_RUN_KINDS",
]
