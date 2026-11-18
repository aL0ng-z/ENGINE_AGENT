"""由同一组 ToolSpec 注册标准 MCP 工具。"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from .contracts import ToolSpec


@runtime_checkable
class McpToolAdapter(Protocol):
    """Canonical tool registration boundary for an MCP server."""

    def register_tool(self, spec: ToolSpec) -> None: ...


class FastMcpToolAdapter:
    """将正式工具注册到当前工程服务的 FastMCP 实例。"""

    def __init__(self, server, service):
        self.server = server
        self.service = service

    def register_tool(self, spec: ToolSpec) -> None:
        from engine_agent.engineering.mcp_tool import EngineeringTool

        self.server.add_tool(EngineeringTool.from_spec(spec, self.service))


def register_specs_with_mcp(
    specs: Iterable[ToolSpec],
    adapter: McpToolAdapter,
) -> None:
    """Register canonical specs without importing an MCP implementation."""

    if not isinstance(adapter, McpToolAdapter):
        raise TypeError("adapter must implement McpToolAdapter")
    for spec in specs:
        if not isinstance(spec, ToolSpec):
            raise TypeError("MCP registration expects ToolSpec values")
        adapter.register_tool(spec)


__all__ = ["FastMcpToolAdapter", "McpToolAdapter", "register_specs_with_mcp"]
