"""ComponentCatalog 合同：注册来自 ToolRegistry 的单一来源描述符。"""

from __future__ import annotations

import pytest

from engine_agent.core.workflow.model import Action, ComponentId, StageOutcome
from engine_agent.orchestration.component_catalog import ComponentCatalog, ComponentDescriptor


class _Module:
    """模拟 ToolRegistry.components 中的 ComponentModule。"""

    def __init__(self, capabilities: frozenset[str]) -> None:
        self.capabilities = capabilities


def test_catalog_registers_all_four_components():
    catalog = ComponentCatalog()
    catalog.register(
        ComponentId.PERFORMANCE,
        capabilities=frozenset({"design", "evaluation"}),
    )
    catalog.register(
        ComponentId.COMPRESSOR,
        capabilities=frozenset({"design", "simulation"}),
    )
    catalog.register(
        ComponentId.COMBUSTION,
        capabilities=frozenset({"design"}),
    )
    catalog.register(
        ComponentId.TURBINE,
        capabilities=frozenset({"design", "structural"}),
    )
    assert catalog.components == frozenset(
        {
            ComponentId.PERFORMANCE,
            ComponentId.COMPRESSOR,
            ComponentId.COMBUSTION,
            ComponentId.TURBINE,
        }
    )
    assert "compressor" in catalog
    assert "performance" in catalog
    assert "unknown-component" not in catalog


def test_from_registry_uses_module_capabilities_without_a_second_config():
    components = {
        "performance": _Module(frozenset({"design", "evaluation", "visualization", "simulation"})),
        "compressor": _Module(
            frozenset(
                {
                    "design",
                    "evaluation",
                    "optimization",
                    "geometry",
                    "visualization",
                    "simulation",
                    "characteristic",
                    "structural",
                }
            )
        ),
        "combustion": _Module(frozenset({"design", "visualization", "simulation"})),
        "turbine": _Module(frozenset({"design", "evaluation", "optimization", "simulation"})),
    }
    catalog = ComponentCatalog.from_registry(components)
    descriptor = catalog.get(ComponentId.COMPRESSOR)
    assert descriptor.capabilities == components["compressor"].capabilities
    assert descriptor.display_name_zh == "压气机"
    assert descriptor.display_name_en == "Compressor"
    assert descriptor.executor is None  # 未迁移部件不预建空实现
    assert descriptor.supports("optimization")
    assert not descriptor.supports("chat")


def test_descriptor_validates_display_names_and_executor_shape():
    with pytest.raises(ValueError, match="display_name"):
        ComponentDescriptor(
            component_id=ComponentId.TURBINE,
            display_name_zh="",
            display_name_en="Turbine",
            capabilities=frozenset({"design"}),
        )

    class _NotCallable:
        pass

    with pytest.raises(TypeError, match="execute"):
        ComponentDescriptor(
            component_id=ComponentId.TURBINE,
            display_name_zh="涡轮",
            display_name_en="Turbine",
            capabilities=frozenset({"design"}),
            executor=_NotCallable(),  # type: ignore[arg-type]
        )


def test_executor_binding_is_injected_after_registration():
    catalog = ComponentCatalog()
    catalog.register(ComponentId.PERFORMANCE, capabilities=frozenset({"design"}))

    class _Executor:
        def execute(self, stage, context, resolved_payload):
            return StageOutcome(
                stage_id=stage.stage_id,
                component=stage.component,
                action=stage.action,
                status=__import__(
                    "engine_agent.core.workflow.model", fromlist=["StageStatus"]
                ).StageStatus.SUCCESS,
            )

    executor = _Executor()
    catalog.bind_executor(ComponentId.PERFORMANCE, executor)
    assert catalog.get(ComponentId.PERFORMANCE).executor is executor


def test_unregistered_component_raises_key_error():
    catalog = ComponentCatalog()
    with pytest.raises(KeyError, match="未注册组件"):
        catalog.get(ComponentId.TURBINE)


def test_catalog_source_has_no_component_specific_branching():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "engine_agent"
        / "orchestration"
        / "component_catalog.py"
    ).read_text(encoding="utf-8")
    assert 'component == "compressor"' not in source
    assert 'component == "turbine"' not in source
    assert "if component ==" not in source


def test_descriptor_supports_action():
    descriptor = ComponentDescriptor(
        component_id=ComponentId.COMPRESSOR,
        display_name_zh="压气机",
        display_name_en="Compressor",
        capabilities=frozenset({"design", "simulation"}),
    )
    assert descriptor.supports_action(Action.DESIGN)
    assert descriptor.supports_action(Action.SIMULATE)
    assert not descriptor.supports_action(Action.CHAT)
