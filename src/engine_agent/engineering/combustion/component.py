"""燃烧室组件的装配入口（PLAN.md Phase 11B）。

领域/应用/适配器拆分后，本模块只负责：构建 runtime、经入站适配器构建
ToolSpec、构建 operations，并 re-export 旧导入路径
（``engine_agent.engineering.combustion.component``）中的公开与既有私有符号。
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionDesignInput,
    CombustionRunInput,
    CombustionSimulationInput,
    CombustionVisualizationInput,
    _StrictInput,
    build_tool_specs,
)
from engine_agent.engineering.combustion.adapters.outbound.artifact_publisher import (
    _resolve_postprocess_artifact,
)
from engine_agent.engineering.combustion.adapters.outbound.geometry_library import (
    _catalog_record,
    _geometry_source,
    _render_geometry,
)
from engine_agent.engineering.combustion.application.design import _design_handler
from engine_agent.engineering.combustion.application.geometry import geometry_handler
from engine_agent.engineering.combustion.application.preflight import bind_preflight_inputs, preflight_handler
from engine_agent.engineering.combustion.application.simulate import (
    _simulation_handler,
    _simulation_paths,
)
from engine_agent.engineering.combustion.application.status import _status_handler
from engine_agent.engineering.combustion.application.stop import _stop_handler
from engine_agent.engineering.combustion.application.visualize import (
    _visualization_handler,
)
from engine_agent.engineering.combustion.common import ProjectPaths
from engine_agent.engineering.combustion.domain.flow_contract import (
    COMPONENT_ID,
    TOOL_NAMES,
    _with_full_annulus_flow_display,
)
from engine_agent.engineering.combustion.runtime import (
    BuiltCombustionComponent,
    CombustionRuntime,
)
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import ComponentModule
from engine_agent.tooling.registry import ToolRegistry

IMPLEMENTED = True


def build_combustion_component(
    settings: Settings,
    runtime_paths: RuntimePaths,
) -> BuiltCombustionComponent:
    """装配燃烧室组件；Fluent 可执行文件路径由环境变量注入。"""

    paths = ProjectPaths.from_root(settings.project_root, asset_dir=settings.asset_dir, data_dir=runtime_paths.data_dir)
    configured = settings.environment_value(
        "ENGINE_AGENT_FLUENT_EXE",
        r"C:\Program Files\ANSYS Inc\v212\fluent\ntbin\win64\fluent.exe",
    )
    runtime = CombustionRuntime(
        settings=settings,
        runtime_paths=runtime_paths,
        paths=paths,
        fluent_executable=Path(str(configured)).expanduser().resolve(),
    )
    specs = build_tool_specs(
        runtime,
        design_handler=_design_handler,
        geometry_handler=geometry_handler,
        visualization_handler=_visualization_handler,
        simulation_handler=_simulation_handler,
        preflight_handler=preflight_handler,
        stop_handler=_stop_handler,
        status_handler=_status_handler,
    )

    def register_tools(registry: ToolRegistry) -> None:
        for spec in specs:
            registry.register(spec)

    module = ComponentModule(
        component_id=COMPONENT_ID,
        display_name="Combustor",
        capabilities=frozenset({"design", "geometry", "visualization", "simulation"}),
        prompt_config=MappingProxyType(
            {
                "domain": "combustor target-driven generative design",
                "routing": "Route combustor design, geometry, Fluent simulation, and results here.",
            }
        ),
        register_tools=register_tools,
    )
    return BuiltCombustionComponent(
        module,
        runtime,
        specs,
        MappingProxyType({"resolve_postprocess_artifact": _resolve_postprocess_artifact,
                          "bind_tool_inputs": bind_preflight_inputs}),
    )


__all__ = [
    "BuiltCombustionComponent",
    "COMPONENT_ID",
    "CombustionDesignInput",
    "CombustionRunInput",
    "CombustionRuntime",
    "CombustionSimulationInput",
    "CombustionVisualizationInput",
    "IMPLEMENTED",
    "TOOL_NAMES",
    "build_combustion_component",
]
