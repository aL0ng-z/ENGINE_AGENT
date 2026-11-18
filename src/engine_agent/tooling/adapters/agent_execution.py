"""Request-scoped bridge from experts to the formal component tool registry.

Experts know stable tool names, while the application composition layer binds
an already assembled registry and ``ExecutionContext`` for one request.
``ContextVar`` isolation prevents credentials or artifact stores from leaking
between nested or concurrent application scopes.

Phase 3 起，实际调用 registry、checkpoint（planned/before_tool/after_tool）、
run ID 收集与异常优先级的职责统一委托
:mod:`engine_agent.tooling.adapters.request_execution` 的正式入口；本模块保留
ContextVar 绑定与 ``invoke_registered_tool`` 的 legacy payload 转换 facade。
新旧入口共用一次 handler 调用与同一套请求生命周期，不在两处各写一遍 checkpoint。
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator
import re
import uuid

from engine_agent.core.results import TaskResult
from engine_agent.tooling.adapters.request_execution import RequestToolExecution
from engine_agent.tooling.contracts import ExecutionContext
from engine_agent.tooling.langchain import task_result_to_legacy_payload
from engine_agent.tooling.registry import ToolRegistry


@dataclass(frozen=True, slots=True)
class AgentToolExecution:
    """All per-request dependencies required by a formal tool invocation.

    ``request_execution`` 持有正式调用入口的全部请求级状态（planned 标记、
    run ID 收集锁）；ContextVar 绑定与 legacy payload 转换继续由本 facade 提供。
    新旧入口共用同一实例，planned 只写一次。
    """

    registry: ToolRegistry
    context: ExecutionContext
    _request_execution: RequestToolExecution | None = field(
        default=None,
        init=False,
        repr=False,
    )

    @property
    def request_execution(self) -> RequestToolExecution:
        """Return the lazily-created formal entry bound to this request scope."""

        if self._request_execution is None:
            object.__setattr__(
                self,
                "_request_execution",
                RequestToolExecution(self.registry, self.context),
            )
        return self._request_execution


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
    if hasattr(execution.registry, "client"):
        context = execution.context
        return execution.registry.client.call(
            "host_operation",
            {
                "context_id": context.metadata.get("engineering_context_id") or context.session_id,
                "execution_id": context.execution_id, "turn_id": context.turn_id,
                "component": component_id, "name": operation_name,
                "args": list(args), "kwargs": kwargs,
            },
        )["value"]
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

    Phase 3 起委托 :class:`RequestToolExecution` 的正式入口返回 ``TaskResult``，
    再在兼容边界转换为既有 legacy payload；签名、异常与 payload 不变。
    """

    execution = current_tool_execution()
    if execution is None:
        raise RuntimeError(
            "agent tool execution is not bound; invoke experts through the composed application"
        )

    result = execution.request_execution.invoke_tool(
        component_id,
        tool_name,
        payload,
        state=state,
    )
    legacy_payload = task_result_to_legacy_payload(result)
    # run ID 已由正式入口从 result.data 收集；legacy_payload 与 result 共享同一
    # data mapping，无需重复收集。
    return legacy_payload


__all__ = [
    "AgentToolExecution",
    "RequestToolExecution",
    "bind_tool_execution",
    "current_tool_execution",
    "current_execution_settings",
    "invoke_component_operation",
    "invoke_registered_tool",
    "new_execution_id",
    "new_execution_task_id",
]
