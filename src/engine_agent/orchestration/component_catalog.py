"""组件目录：编排所需的组件描述符注册表（PLAN.md Phase 3）。

组件 ID、capabilities 与工具集合来自既有 ``ToolRegistry``/``ComponentModule``，
不维护第二份独立配置；Catalog 只补充编排所需的 executor 绑定与展示信息。
执行器绑定随调用链迁移，不为未迁移部件预建空实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping
from engine_agent.application.ports.component_executor import (
    ComponentExecutor as ComponentStageExecutor,
)

from engine_agent.core.workflow.model import (
    Action,
    ComponentId,
    StageOutcome,
)
from engine_agent.core.workflow.model import StageSpec as _StageSpec


@dataclass(frozen=True, slots=True)
class ComponentDescriptor:
    """一个已注册组件的编排描述符。"""

    component_id: ComponentId
    display_name_zh: str
    display_name_en: str
    capabilities: frozenset[str]
    executor: ComponentStageExecutor | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.component_id, ComponentId):
            raise TypeError("ComponentDescriptor.component_id must be a ComponentId")
        for label, value in (
            ("display_name_zh", self.display_name_zh),
            ("display_name_en", self.display_name_en),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"ComponentDescriptor.{label} must be a non-empty string")
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))
        if self.executor is not None and not callable(getattr(self.executor, "execute", None)):
            raise TypeError("ComponentDescriptor.executor must expose execute()")

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def supports_action(self, action: Action) -> bool:
        supported = getattr(self.executor, "supported_actions", None)
        if supported is not None:
            return action in supported
        capability = {
            Action.DESIGN: "design",
            Action.EVALUATE: "evaluation",
            Action.REPORT: "evaluation",
            Action.OPTIMIZE: "optimization",
            Action.VISUALIZE: "visualization",
            Action.POSTPROCESS: "visualization",
            Action.SIMULATE: "simulation",
            Action.CHARACTERISTIC: "simulation",
            Action.STATUS: "simulation",
            Action.STOP: "simulation",
            Action.STRUCTURAL: "structural",
        }.get(action)
        return capability is not None and self.supports(capability)


_DISPLAY_NAMES: dict[ComponentId, tuple[str, str]] = {
    ComponentId.PERFORMANCE: ("总体性能", "Overall Engine"),
    ComponentId.COMPRESSOR: ("压气机", "Compressor"),
    ComponentId.COMBUSTION: ("燃烧室", "Combustor"),
    ComponentId.TURBINE: ("涡轮", "Turbine"),
}


class ComponentCatalog:
    """注册 performance/compressor/combustion/turbine 的编排目录。

    capabilities 来自 ``ToolRegistry.components``（单一来源）；executor 由
    composition 装配层注入，未迁移部件为 ``None`` 而非空实现。
    """

    def __init__(self) -> None:
        self._descriptors: dict[ComponentId, ComponentDescriptor] = {}

    def register(
        self,
        component_id: ComponentId,
        *,
        capabilities: frozenset[str] | set[str],
        executor: ComponentStageExecutor | None = None,
        display_name_zh: str | None = None,
        display_name_en: str | None = None,
    ) -> ComponentDescriptor:
        descriptor = ComponentDescriptor(
            component_id=component_id,
            display_name_zh=display_name_zh or _DISPLAY_NAMES[component_id][0],
            display_name_en=display_name_en or _DISPLAY_NAMES[component_id][1],
            capabilities=frozenset(capabilities),
            executor=executor,
        )
        self._descriptors[component_id] = descriptor
        return descriptor

    @classmethod
    def from_registry(
        cls,
        registry_components: Mapping[str, object],
    ) -> "ComponentCatalog":
        """Build a catalog from a ``ToolRegistry.components`` snapshot.

        ``registry_components`` 的键为 component_id，值为 ``ComponentModule``；
        capabilities 直接取自模块声明，不复制第二份配置。
        """

        catalog = cls()
        for component_id, module in registry_components.items():
            catalog.register(
                ComponentId(component_id),
                capabilities=frozenset(getattr(module, "capabilities", ())),
            )
        return catalog

    def get(self, component_id: ComponentId) -> ComponentDescriptor:
        try:
            return self._descriptors[component_id]
        except KeyError as exc:
            raise KeyError(f"未注册组件: {component_id!r}") from exc

    def bind_executor(
        self,
        component_id: ComponentId,
        executor: ComponentStageExecutor,
    ) -> None:
        """由装配层为已注册组件注入执行器绑定。"""

        descriptor = self.get(component_id)
        self._descriptors[component_id] = ComponentDescriptor(
            component_id=descriptor.component_id,
            display_name_zh=descriptor.display_name_zh,
            display_name_en=descriptor.display_name_en,
            capabilities=descriptor.capabilities,
            executor=executor,
        )

    @property
    def components(self) -> frozenset[ComponentId]:
        return frozenset(self._descriptors)

    def __contains__(self, component_id: object) -> bool:
        try:
            return ComponentId(component_id) in self._descriptors
        except ValueError:
            return False


__all__ = ["ComponentCatalog", "ComponentDescriptor"]
