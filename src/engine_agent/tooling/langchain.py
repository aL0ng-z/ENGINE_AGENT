"""The sole adapter between object-neutral tool specs and LangChain.

Engineering components publish :class:`~engine_agent.tooling.contracts.ToolSpec`
instances and never import LangChain.  This module preserves each spec's name,
description, input-model object, and source order while exposing LangChain's
``StructuredTool`` interface at the application boundary.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from types import MappingProxyType
from typing import Any, TypeAlias

from langchain_core.tools import StructuredTool

from .contracts import ExecutionContext, TaskResult, TaskStatus, ToolSpec
from .registry import ToolRegistry

ContextProvider: TypeAlias = ExecutionContext | Callable[[], ExecutionContext]

_STATUS_ALIASES: Mapping[str, TaskStatus] = MappingProxyType(
    {
        "pending": TaskStatus.PENDING,
        "not_started": TaskStatus.PENDING,
        "running": TaskStatus.RUNNING,
        "in_progress": TaskStatus.RUNNING,
        "success": TaskStatus.SUCCESS,
        "succeeded": TaskStatus.SUCCESS,
        "ok": TaskStatus.SUCCESS,
        "complete": TaskStatus.SUCCESS,
        "completed": TaskStatus.SUCCESS,
        "partial": TaskStatus.PARTIAL,
        "error": TaskStatus.ERROR,
        "failed": TaskStatus.ERROR,
        "failure": TaskStatus.ERROR,
        "stopped": TaskStatus.STOPPED,
        "cancelled": TaskStatus.STOPPED,
        "canceled": TaskStatus.STOPPED,
        "waiting_for_user": TaskStatus.WAITING_FOR_USER,
    }
)


def _mapping_status(payload: Mapping[str, Any]) -> TaskStatus:
    raw_status = payload.get("status")
    if isinstance(raw_status, TaskStatus):
        return raw_status
    if isinstance(raw_status, str):
        normalized = _STATUS_ALIASES.get(raw_status.strip().lower())
        if normalized is not None:
            return normalized

    success = payload.get("success")
    if isinstance(success, bool):
        return TaskStatus.SUCCESS if success else TaskStatus.ERROR
    if payload.get("error") not in (None, "", False):
        return TaskStatus.ERROR
    return TaskStatus.SUCCESS


def _mapping_message(payload: Mapping[str, Any]) -> str:
    for key in ("message", "error"):
        value = payload.get(key)
        if value not in (None, ""):
            return value if isinstance(value, str) else str(value)
    return ""


def legacy_payload_to_task_result(payload: Any) -> TaskResult:
    """Convert a legacy mapping or scalar without discarding its public payload."""

    if isinstance(payload, TaskResult):
        return payload
    if isinstance(payload, Mapping):
        data = dict(payload)
        raw_artifacts = payload.get("artifacts")
        artifacts = (
            {str(key): str(value) for key, value in raw_artifacts.items()}
            if isinstance(raw_artifacts, Mapping)
            else {}
        )
        return TaskResult(
            status=_mapping_status(payload),
            message=_mapping_message(payload),
            data=data,
            artifacts=artifacts,
        )
    return TaskResult(TaskStatus.SUCCESS, data={"result": payload})


def adapt_legacy_result(result: Any) -> TaskResult:
    """Compatibility name for :func:`legacy_payload_to_task_result`."""

    return legacy_payload_to_task_result(result)


def task_result_to_legacy_payload(
    result: TaskResult,
    *,
    unwrap_scalar: bool = False,
) -> Any:
    """Restore the top-level payload consumed by existing agent nodes."""

    if not isinstance(result, TaskResult):
        raise TypeError(f"expected TaskResult, got {type(result).__name__}")
    data = dict(result.data)
    if result.artifacts and "artifacts" not in data:
        data["artifacts"] = dict(result.artifacts)
    if result.status is TaskStatus.ERROR and "error" not in data and result.message:
        data["error"] = result.message
    if unwrap_scalar and set(data) == {"result"}:
        return data["result"]
    return data


def _resolve_context(context_provider: ContextProvider) -> ExecutionContext:
    context = (
        context_provider if isinstance(context_provider, ExecutionContext) else context_provider()
    )
    if not isinstance(context, ExecutionContext):
        raise TypeError(
            "context_provider must be an ExecutionContext or return an ExecutionContext"
        )
    return context


def tool_spec_to_structured_tool(
    spec: ToolSpec,
    context_provider: ContextProvider,
) -> StructuredTool:
    """Adapt one spec while preserving its stable metadata and schema object."""

    if not isinstance(spec, ToolSpec):
        raise TypeError("tool_spec_to_structured_tool expects a ToolSpec")
    if not isinstance(context_provider, ExecutionContext) and not callable(context_provider):
        raise TypeError("context_provider must be an ExecutionContext or a callable")

    def invoke_spec(**payload: Any) -> Any:
        result = spec.invoke(payload, _resolve_context(context_provider))
        return task_result_to_legacy_payload(result)

    return StructuredTool(
        name=spec.name,
        description=spec.description,
        args_schema=spec.input_model,
        func=invoke_spec,
    )


def tool_specs_to_structured_tools(
    specs: Iterable[ToolSpec],
    context_provider: ContextProvider,
) -> tuple[StructuredTool, ...]:
    """Adapt a spec sequence in iteration order without rebuilding its schemas."""

    return tuple(tool_spec_to_structured_tool(spec, context_provider) for spec in specs)


def registry_to_structured_tools(
    registry: ToolRegistry,
    context_provider: ContextProvider,
    *,
    component: str | None = None,
    capability: str | None = None,
) -> tuple[StructuredTool, ...]:
    """Adapt an insertion-ordered registry query to ``StructuredTool`` objects."""

    if not isinstance(registry, ToolRegistry):
        raise TypeError("registry_to_structured_tools expects a ToolRegistry")
    return tool_specs_to_structured_tools(
        registry.query(component=component, capability=capability),
        context_provider,
    )


__all__ = [
    "ContextProvider",
    "adapt_legacy_result",
    "legacy_payload_to_task_result",
    "registry_to_structured_tools",
    "task_result_to_legacy_payload",
    "tool_spec_to_structured_tool",
    "tool_specs_to_structured_tools",
]
