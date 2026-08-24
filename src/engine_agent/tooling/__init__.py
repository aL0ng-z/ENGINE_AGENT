"""Object-neutral contracts and deterministic registration for EngineAgent tools."""

from .contracts import (
    ArtifactStore,
    CancellationToken,
    ComponentModule,
    ExecutionCancelled,
    ExecutionContext,
    NullProgressSink,
    ProgressSink,
    RunContext,
    TaskResult,
    TaskStatus,
    ToolHandler,
    ToolSpec,
    UnavailableArtifactStore,
)
from .registry import (
    DuplicateComponentError,
    DuplicateToolError,
    ToolRegistry,
    UnknownToolError,
)
from .mcp import McpToolAdapter, register_specs_with_mcp

__all__ = [
    "ArtifactStore",
    "CancellationToken",
    "ComponentModule",
    "DuplicateComponentError",
    "DuplicateToolError",
    "ExecutionCancelled",
    "ExecutionContext",
    "McpToolAdapter",
    "NullProgressSink",
    "ProgressSink",
    "RunContext",
    "TaskResult",
    "TaskStatus",
    "ToolHandler",
    "ToolRegistry",
    "ToolSpec",
    "UnavailableArtifactStore",
    "UnknownToolError",
    "register_specs_with_mcp",
]
