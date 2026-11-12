"""总体性能组件的装配入口（PLAN.md Phase 11A）。

领域/应用/适配器拆分后，本模块只负责：构建 runtime、经入站适配器构建
ToolSpec、构建 operations，并 re-export 旧导入路径
（``engine_agent.engineering.performance.component``）中的公开与既有私有符号。
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping

from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import ComponentModule, ExecutionContext, ToolSpec
from engine_agent.tooling.registry import ToolRegistry

from engine_agent.engineering.performance.adapters.inbound.tool_specs import (
    OverallDesignInput,
    OverallPipelineSummaryInput,
    OverallVisualizationInput,
    OverallWeakCouplingInput,
    _StrictInput,
    build_tool_specs,
)
from engine_agent.engineering.performance.adapters.outbound.report_writer import (
    _build_whole_engine_design_report,
    _markdown_mapping_table,
    _markdown_value,
    _metric_value,
)
from engine_agent.engineering.performance.application.overall_design import (
    _candidate_interfaces,
    _component_interfaces,
    _design_handler,
    _public_candidate,
    _public_station,
    _read_ranked,
    load_candidate_facts,
)
from engine_agent.engineering.performance.application.summarize_pipeline import (
    _pipeline_summary_handler,
)
from engine_agent.engineering.performance.application.visualize_overall import (
    _visualization_handler,
)
from engine_agent.engineering.performance.application.weak_coupling import (
    _load_overall_design_result,
    _weak_coupling_handler,
)
from engine_agent.engineering.performance.domain.target import (
    COMPONENT_ID,
    PIPELINE_VERSION,
    TARGET_BRIDGE_VERSION,
    TOOL_NAMES,
    _COMPRESSOR_REFERENCE,
    _COMPRESSOR_TARGET_BOUNDS,
    _FUEL_LOWER_HEATING_VALUE_KJ_KG,
    _OVERALL_REFERENCE,
    _TURBINE_REFERENCE,
    _TURBINE_TARGET_BOUNDS,
    _calibrated_target,
    _finite_number,
    _isa_static_temperature,
    derive_component_targets,
    project_component_simulation_requirements,
)
from engine_agent.engineering.performance.runtime import (
    BuiltPerformanceComponent,
    PerformanceRuntime,
    default_engine_cutaway_image_path,
)

IMPLEMENTED = True


def build_performance_component(
    settings: Settings,
    runtime_paths: RuntimePaths,
    image_path: Path | None = None,
) -> BuiltPerformanceComponent:
    """装配总体性能组件；presentation asset 路径由 composition 注入。"""

    if image_path is None:
        image_path = default_engine_cutaway_image_path()
    if not image_path.is_file():
        raise FileNotFoundError(f"overall engine image is missing: {image_path}")
    runtime = PerformanceRuntime(settings, runtime_paths, image_path)
    specs = build_tool_specs(
        runtime,
        design_handler=_design_handler,
        visualization_handler=_visualization_handler,
        weak_coupling_handler=_weak_coupling_handler,
        pipeline_summary_handler=_pipeline_summary_handler,
    )

    def register_tools(registry: ToolRegistry) -> None:
        for spec in specs:
            registry.register(spec)

    def derive_targets_operation(
        context: ExecutionContext,
        best_design: Mapping[str, Any],
    ) -> dict[str, Any]:
        del context
        return derive_component_targets(best_design)

    module = ComponentModule(
        component_id=COMPONENT_ID,
        display_name="Overall Engine",
        capabilities=frozenset({"design", "evaluation", "visualization", "simulation"}),
        prompt_config=MappingProxyType(
            {
                "domain": "overall engine performance",
                "routing": "Route overall cycle design and engine-level target requests here.",
            }
        ),
        register_tools=register_tools,
    )
    return BuiltPerformanceComponent(
        module,
        runtime,
        specs,
        MappingProxyType(
            {
                "derive_component_targets": derive_targets_operation,
                "load_candidate_facts": load_candidate_facts,
            }
        ),
    )


__all__ = [
    "BuiltPerformanceComponent",
    "COMPONENT_ID",
    "IMPLEMENTED",
    "OverallDesignInput",
    "OverallPipelineSummaryInput",
    "OverallVisualizationInput",
    "OverallWeakCouplingInput",
    "PIPELINE_VERSION",
    "PerformanceRuntime",
    "TOOL_NAMES",
    "TARGET_BRIDGE_VERSION",
    "build_performance_component",
    "derive_component_targets",
]
