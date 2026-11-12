"""涡轮组件的装配入口（PLAN.md Phase 11C）。

领域/应用/适配器拆分后，本模块只负责：构建 runtime、经入站适配器构建
ToolSpec、构建 operations，并 re-export 旧导入路径
（``engine_agent.engineering.turbine.component``）中的公开与既有私有符号。
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from functools import partial
from engine_agent.engineering.turbine.application.postprocess import (
    render_b2b_contour,
    b2b_tool_handler,
)
from engine_agent.engineering.turbine.adapters.outbound.boundaries import (
    read_design_boundary_conditions,
)
from engine_agent.engineering.turbine.adapters.outbound.engineering_io import (
    NativeTurbineEngineeringIO,
)
from typing import Any, Callable, Mapping

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import (
    ComponentModule,
    ExecutionContext,
    ToolSpec,
)
from engine_agent.tooling.registry import ToolRegistry

from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    _StrictInput,
    TurbineDesignInput,
    TurbineGeometryInput,
    TurbineOptimizationInput,
    TurbineParamsInput,
    TurbineRunInput,
    TurbineSimulationInput,
    TurbineStructuralInput,
    TurbineTargetInput,
    build_tool_specs,
)
from engine_agent.engineering.turbine.adapters.outbound.geometry_library import (
    _find_geomturbo,
    _write_design_table,
)
from engine_agent.engineering.turbine.adapters.outbound.solver_stop import (
    request_turbine_stop_details,
)
from engine_agent.engineering.turbine.application.design import (
    _design_handler,
    _read_ranked_design_candidates,
)
from engine_agent.engineering.turbine.application.evaluate import _evaluation_handler
from engine_agent.engineering.turbine.application.geometry import _geometry_handler
from engine_agent.engineering.turbine.application.optimize import _optimization_handler
from engine_agent.engineering.turbine.application.simulate import (
    _artifact_url_ending_with,
    _condition_payload,
    _reference_characteristic_handler,
    _simulation_handler,
)
from engine_agent.engineering.turbine.application.status import _status_handler
from engine_agent.engineering.turbine.application.stop import _stop_handler
from engine_agent.engineering.turbine.application.structural import _structural_handler
from engine_agent.engineering.turbine.application.source_inputs import bind_tool_inputs
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID, TOOL_NAMES
from engine_agent.engineering.turbine.full_pipeline import (
    read_turbine_design_boundary_conditions,
    run_turbine_pipeline,
)
from engine_agent.engineering.turbine.pipeline import load_resource_bundle
from engine_agent.engineering.turbine.runtime import (
    BuiltTurbineComponent,
    TurbineRuntime,
    _design_settings,
    _optimization_settings,
    _path,
    _pipeline_settings,
    _run_root,
)

IMPLEMENTED = True


def _unavailable_monitor_launcher(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("CFD统一求解监控尚未装配")


def _unavailable_viewer_launcher(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("Viewer launcher 尚未装配")


def build_turbine_component(
    settings: Settings,
    runtime_paths: RuntimePaths,
    *,
    monitor_launcher: Callable[..., Any] | None = None,
    viewer_launcher: Callable[..., Any] | None = None,
) -> BuiltTurbineComponent:
    runtime = TurbineRuntime(
        settings=settings,
        runtime_paths=runtime_paths,
        assets_root=(settings.asset_dir / "turbine").resolve(),
        engineering_io=NativeTurbineEngineeringIO(
            settings, (settings.asset_dir / "turbine").resolve()
        ),
        monitor_launcher=(
            _unavailable_monitor_launcher if monitor_launcher is None else monitor_launcher
        ),
        viewer_launcher=(
            _unavailable_viewer_launcher if viewer_launcher is None else viewer_launcher
        ),
    )
    specs = build_tool_specs(
        runtime,
        design_handler=_design_handler,
        evaluation_handler=_evaluation_handler,
        optimization_handler=_optimization_handler,
        geometry_handler=_geometry_handler,
        simulation_handler=_simulation_handler,
        stop_handler=_stop_handler,
        status_handler=_status_handler,
        structural_handler=_structural_handler,
        postprocess_handler=b2b_tool_handler,
    )

    def register_tools(registry: ToolRegistry) -> None:
        for spec in specs:
            registry.register(spec)

    module = ComponentModule(
        component_id=COMPONENT_ID,
        display_name="Turbine",
        capabilities=frozenset(
            {
                "design",
                "evaluation",
                "optimization",
                "geometry",
                "visualization",
                "simulation",
                "structural",
            }
        ),
        prompt_config=MappingProxyType(
            {
                "domain": "turbine target-driven generative design",
                "routing": "Route turbine design, optimization, full-annulus geometry, CFX simulation, and structural analysis here.",
            }
        ),
        register_tools=register_tools,
    )
    return BuiltTurbineComponent(
        module,
        runtime,
        specs,
        MappingProxyType(
            {
                "read_design_boundary_conditions": partial(
                    read_design_boundary_conditions, runtime
                ),
                "render_b2b_contour": partial(render_b2b_contour, runtime),
                "bind_tool_inputs": bind_tool_inputs,
            }
        ),
    )


__all__ = [
    "BuiltTurbineComponent",
    "COMPONENT_ID",
    "IMPLEMENTED",
    "TOOL_NAMES",
    "TurbineDesignInput",
    "TurbineGeometryInput",
    "TurbineOptimizationInput",
    "TurbineParamsInput",
    "TurbineRunInput",
    "TurbineRuntime",
    "TurbineSimulationInput",
    "TurbineStructuralInput",
    "build_turbine_component",
]
