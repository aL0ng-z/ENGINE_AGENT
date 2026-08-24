"""Dependency-free extension point for a future MCP transport adapter.

EngineAgent 0.3 deliberately does not depend on FastMCP.  A later transport can
implement this protocol while continuing to consume the same canonical
``ToolSpec`` objects used by the in-process registry and LangChain adapter.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from .contracts import ToolSpec


@runtime_checkable
class McpToolAdapter(Protocol):
    """Minimal registration boundary expected from a future MCP transport."""

    def register_tool(self, spec: ToolSpec) -> None: ...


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


__all__ = ["McpToolAdapter", "register_specs_with_mcp"]
