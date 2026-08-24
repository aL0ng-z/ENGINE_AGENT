"""压气机 CFD 工具合同。"""

from __future__ import annotations

from engine_agent.tooling.contracts import ToolSpec

from ..tool_support import tool_spec_from_function
from .service import (
    cfd_simulation_tool,
    cfd_solve_stop_tool,
    cfd_status_check_tool,
)


def build_tool_specs(runtime) -> tuple[ToolSpec, ...]:
    """构建绑定到单个 runtime 的 CFD 工具，顺序属于发布合同。"""

    return (
        tool_spec_from_function(runtime, cfd_simulation_tool, capability="simulation"),
        tool_spec_from_function(runtime, cfd_solve_stop_tool, capability="simulation"),
        tool_spec_from_function(runtime, cfd_status_check_tool, capability="simulation"),
    )


__all__ = [
    "build_tool_specs",
    "cfd_simulation_tool",
    "cfd_solve_stop_tool",
    "cfd_status_check_tool",
]
