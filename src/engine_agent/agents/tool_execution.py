"""Request-scoped bridge from experts to the formal component tool registry.

Experts know stable tool names, while the application composition layer binds
an already assembled registry and ``ExecutionContext`` for one request.
``ContextVar`` isolation prevents credentials or artifact stores from leaking
between nested or concurrent application scopes.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Iterator
import re
import uuid

from engine_agent.platform.paths import validate_run_id
from engine_agent.tooling.contracts import ExecutionContext, TaskResult
from engine_agent.tooling.langchain import task_result_to_legacy_payload
from engine_agent.tooling.registry import ToolRegistry


class _CheckpointLifecycle:
    """Serialize request-local checkpoint writes and emit ``planned`` once."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._planned = False

    def before_tool(
        self,
        callback: Any,
        state: Mapping[str, Any],
        summary: Mapping[str, str],
    ) -> None:
        with self._lock:
            if not self._planned:
                callback("planned", state, {**summary, "status": "planned"})
                self._planned = True
            callback("before_tool", state, {**summary, "status": "running"})

    def after_tool(
        self,
        callback: Any,
        state: Mapping[str, Any],
        summary: Mapping[str, str],
    ) -> None:
        with self._lock:
            callback("after_tool", state, summary)


@dataclass(frozen=True, slots=True)
class AgentToolExecution:
    """All per-request dependencies required by a formal tool invocation."""

    registry: ToolRegistry
    context: ExecutionContext
    _checkpoint_lifecycle: _CheckpointLifecycle = field(
        default_factory=_CheckpointLifecycle,
        repr=False,
    )
    _state_lock: RLock = field(default_factory=RLock, repr=False)


_active_execution: ContextVar[AgentToolExecution | None] = ContextVar(
    "engine_agent_agent_tool_execution",
    default=None,
)


def new_execution_id(prefix: str = "web") -> str:
    """Return a collision-resistant identifier for one agent execution."""

    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", prefix):
        raise ValueError(f"invalid execution task prefix: {prefix!r}")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"task_{timestamp}_{prefix}_{uuid.uuid4().hex[:8]}"


def new_execution_task_id(prefix: str = "web") -> str:
    """Compatibility alias for callers using the former ambiguous name."""

    return new_execution_id(prefix)


@contextmanager
def bind_tool_execution(
    registry: ToolRegistry,
    context: ExecutionContext,
) -> Iterator[AgentToolExecution]:
    """Bind an assembled registry/context pair to the current request/task."""

    execution = AgentToolExecution(registry=registry, context=context)
    token = _active_execution.set(execution)
    try:
        yield execution
    finally:
        _active_execution.reset(token)


def current_tool_execution() -> AgentToolExecution | None:
    """Return the current request binding without creating hidden global state."""

    return _active_execution.get()


def current_execution_settings():
    """Return request-bound settings, with a source-checkout fallback for direct nodes."""

    execution = current_tool_execution()
    if execution is not None:
        settings = execution.context.metadata.get("settings")
        if settings is not None:
            return settings
    from engine_agent.platform.settings import load_settings

    return load_settings()


def invoke_component_operation(
    component_id: str,
    operation_name: str,
    /,
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Invoke a request-bound non-tool component service such as version persistence."""

    execution = current_tool_execution()
    if execution is None:
        raise RuntimeError("component operation requires an active application execution")
    operations = execution.context.metadata.get("component_operations", {})
    component_operations = (
        operations.get(component_id, {}) if isinstance(operations, Mapping) else {}
    )
    operation = (
        component_operations.get(operation_name)
        if isinstance(component_operations, Mapping)
        else None
    )
    if not callable(operation):
        raise RuntimeError(f"component operation is unavailable: {component_id}/{operation_name}")
    return operation(*args, **kwargs)


def _append_turn_run_id(
    execution: AgentToolExecution,
    state: Mapping[str, Any] | None,
    payload: Any,
) -> None:
    """Collect validated managed run IDs without trusting arbitrary tool payloads."""

    if not isinstance(state, MutableMapping) or not isinstance(payload, Mapping):
        return
    try:
        run_id = validate_run_id(payload.get("run_id"))
    except ValueError:
        return

    with execution._state_lock:
        current = state.get("_turn_run_ids")
        normalized: list[str] = []
        if isinstance(current, (list, tuple)):
            for item in current:
                try:
                    safe_item = validate_run_id(item)
                except ValueError:
                    continue
                if safe_item not in normalized:
                    normalized.append(safe_item)
        if run_id not in normalized:
            normalized.append(run_id)
        state["_turn_run_ids"] = normalized


def invoke_registered_tool(
    component_id: str,
    tool_name: str,
    payload: Mapping[str, Any],
    *,
    state: Mapping[str, Any] | None = None,
) -> Any:
    """Invoke a component tool through the request-bound formal registry.

    Expert nodes are internal application nodes, not standalone public entry
    points.  Refusing an unbound call keeps dependency assembly exclusively in
    the composition layer and prevents hidden runtime assembly.
    """

    execution = current_tool_execution()
    if execution is None:
        raise RuntimeError(
            "agent tool execution is not bound; invoke experts through the composed application"
        )

    checkpoint_callback = execution.context.metadata.get("checkpoint_callback")
    if checkpoint_callback is not None:
        if not callable(checkpoint_callback):
            raise TypeError("checkpoint_callback must be callable")
        if not isinstance(state, Mapping):
            raise TypeError("checkpointed tool execution requires a mapping state")
        execution._checkpoint_lifecycle.before_tool(
            checkpoint_callback,
            state,
            {"tool": f"{component_id}/{tool_name}"},
        )

    try:
        result = execution.registry.invoke(
            component_id,
            tool_name,
            payload,
            execution.context,
        )
        if not isinstance(result, TaskResult):
            raise TypeError(
                f"registry returned {type(result).__name__} for {tool_name}, expected TaskResult"
            )
        legacy_payload = task_result_to_legacy_payload(result)
    except BaseException as tool_error:
        if checkpoint_callback is not None:
            try:
                execution._checkpoint_lifecycle.after_tool(
                    checkpoint_callback,
                    state,
                    {
                        "tool": f"{component_id}/{tool_name}",
                        "status": "error",
                        "error": type(tool_error).__name__,
                    },
                )
            except BaseException as checkpoint_error:
                tool_error.add_note(
                    "after_tool checkpoint failed: " f"{type(checkpoint_error).__name__}"
                )
        raise

    _append_turn_run_id(execution, state, legacy_payload)
    if checkpoint_callback is not None:
        execution._checkpoint_lifecycle.after_tool(
            checkpoint_callback,
            state,
            {
                "tool": f"{component_id}/{tool_name}",
                "status": result.status.value,
            },
        )
    return legacy_payload


__all__ = [
    "AgentToolExecution",
    "bind_tool_execution",
    "current_tool_execution",
    "current_execution_settings",
    "invoke_component_operation",
    "invoke_registered_tool",
    "new_execution_id",
    "new_execution_task_id",
]
