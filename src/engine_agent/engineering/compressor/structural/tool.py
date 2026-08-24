"""压气机结构强度工具合同。"""

from __future__ import annotations

from engine_agent.tooling.contracts import ToolSpec

from ..tool_support import tool_spec_from_function
from .service import structural_simulation_tool, structural_status_check_tool


def build_tool_specs(runtime) -> tuple[ToolSpec, ...]:
    return (
        tool_spec_from_function(runtime, structural_simulation_tool, capability="simulation"),
        tool_spec_from_function(runtime, structural_status_check_tool, capability="simulation"),
    )


__all__ = [
    "build_tool_specs",
    "structural_simulation_tool",
    "structural_status_check_tool",
]
