"""Deterministic registry for component modules and their tools."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import threading
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel

from .contracts import ComponentModule, ExecutionContext, TaskResult, ToolSpec


class DuplicateToolError(ValueError):
    """A component attempted to register an existing stable tool name."""


class UnknownToolError(KeyError):
    """A requested component tool is not registered."""


class DuplicateComponentError(ValueError):
    """A component ID was registered more than once."""


class ToolRegistry:
    """Thread-safe, insertion-ordered registry used by the bootstrap layer."""

    def __init__(self) -> None:
        self._tools: dict[tuple[str, str], ToolSpec] = {}
        self._components: dict[str, ComponentModule] = {}
        self._lock = threading.RLock()

    @property
    def tools(self) -> Mapping[tuple[str, str], ToolSpec]:
        with self._lock:
            return MappingProxyType(dict(self._tools))

    @property
    def components(self) -> Mapping[str, ComponentModule]:
        with self._lock:
            return MappingProxyType(dict(self._components))

    def register(self, spec: ToolSpec) -> ToolSpec:
        if not isinstance(spec, ToolSpec):
            raise TypeError("ToolRegistry.register expects a ToolSpec")
        with self._lock:
            if spec.key in self._tools:
                raise DuplicateToolError(
                    f"tool already registered for component {spec.component!r}: {spec.name!r}"
                )
            component = self._components.get(spec.component)
            if component is not None and spec.capability not in component.capabilities:
                raise ValueError(
                    f"tool capability {spec.capability!r} is not declared by "
                    f"component {spec.component!r}"
                )
            self._tools[spec.key] = spec
        return spec

    def register_component(self, module: ComponentModule) -> ComponentModule:
        if not isinstance(module, ComponentModule):
            raise TypeError("ToolRegistry.register_component expects a ComponentModule")
        with self._lock:
            if module.component_id in self._components:
                raise DuplicateComponentError(
                    f"component already registered: {module.component_id!r}"
                )
            snapshot = dict(self._tools)
            self._components[module.component_id] = module
            try:
                module.register_tools(self)
                foreign = [
                    spec.key
                    for spec in self._tools.values()
                    if spec.key not in snapshot and spec.component != module.component_id
                ]
                if foreign:
                    raise ValueError(
                        f"component {module.component_id!r} registered foreign tools: {foreign}"
                    )
            except Exception:
                self._tools = snapshot
                self._components.pop(module.component_id, None)
                raise
        return module

    def get(self, component: str, tool_name: str) -> ToolSpec:
        with self._lock:
            try:
                return self._tools[(component, tool_name)]
            except KeyError as exc:
                raise UnknownToolError(f"unknown tool: {component}/{tool_name}") from exc

    def query(
        self,
        *,
        component: str | None = None,
        capability: str | None = None,
    ) -> tuple[ToolSpec, ...]:
        with self._lock:
            values: Iterable[ToolSpec] = self._tools.values()
            return tuple(
                spec
                for spec in values
                if (component is None or spec.component == component)
                and (capability is None or spec.capability == capability)
            )

    def invoke(
        self,
        component: str,
        tool_name: str,
        payload: BaseModel | Mapping[str, Any],
        context: ExecutionContext,
    ) -> TaskResult:
        return self.get(component, tool_name).invoke(payload, context)


__all__ = [
    "DuplicateComponentError",
    "DuplicateToolError",
    "ToolRegistry",
    "UnknownToolError",
]
