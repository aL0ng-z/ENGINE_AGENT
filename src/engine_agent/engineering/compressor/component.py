"""压气机组件的对象化装配入口。

本模块只组装压气机自身的依赖与工具合同。Web、Viewer 等可选能力由
``bootstrap`` 以 callable 形式注入，工程代码不反向依赖应用层。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from engine_agent.platform.chat_models import ConfiguredChatModelFactory
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.process import CommandRunner
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import (
    ComponentModule,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)
from engine_agent.tooling.registry import ToolRegistry

from .config import CompressorConfig
from .capabilities import missing_cfd_configuration
from .application.services import build_compressor_services
from .domain.identity import (
    COMPONENT_ID,
    COMPRESSOR_CAPABILITIES,
    TOOL_CAPABILITIES,
    TOOL_NAMES,
    _RUN_KINDS,
)
from .context import CompressorRuntime, current_engineering_context
from .geometry.data import load_numeric_geometry_data
from .geometry.step import save_versioned_scheme_csv
from .models.assets import FilesystemModelAssetLoader
from .optimization.artifacts import FilesystemOptimizationArtifactWriter
from .paths import CompressorPaths
from .run_lifecycle import invoke_managed_tool
from .visualization.artifacts import FilesystemVisualizationArtifactWriter


def _unavailable_viewer_launcher(**_kwargs: Any) -> Any:
    raise RuntimeError("Viewer launcher 未注入压气机组件")


def _unavailable_monitor_launcher(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("CFD monitor launcher 未注入压气机组件")


def _contextual_chat_model_factory(
    default_config: CompressorConfig,
) -> Callable[..., Any]:
    """从当前 ExecutionContext 读取 Web 调用期凭据，无上下文时用容器配置。"""

    default_factory = ConfiguredChatModelFactory(default_config)

    def create(**kwargs: Any) -> Any:
        context = current_engineering_context(required=False)
        selected = context.metadata.get("settings") if context is not None else None
        if isinstance(selected, Settings) and selected is not default_config.settings:
            return ConfiguredChatModelFactory(CompressorConfig.from_settings(selected))(**kwargs)
        return default_factory(**kwargs)

    return create


def build_compressor_runtime(
    settings: Settings,
    runtime_paths: RuntimePaths,
    *,
    viewer_launcher: Callable[..., Any] | None = None,
    monitor_launcher: Callable[..., Any] | None = None,
    command_runner: Any | None = None,
    model_loader: Any | None = None,
    geometry_data_loader: Callable[..., Any] | None = None,
    geometry_artifact_writer: Callable[..., str] | None = None,
    optimization_llm_factory: Callable[..., Any] | None = None,
    optimization_artifact_writer: Any | None = None,
    visualization_artifact_writer: Callable[..., tuple[str, str]] | None = None,
) -> CompressorRuntime:
    """为一个 ApplicationContainer 构建独占且惰性加载的运行时。"""

    expected_runtime_paths = RuntimePaths.from_settings(settings)
    if runtime_paths != expected_runtime_paths:
        raise ValueError("runtime_paths 必须来自同一个 Settings 快照")

    config = CompressorConfig.from_settings(settings)
    return CompressorRuntime(
        config=config,
        paths=CompressorPaths.from_settings(settings),
        model_loader=(FilesystemModelAssetLoader() if model_loader is None else model_loader),
        geometry_data_loader=(
            load_numeric_geometry_data if geometry_data_loader is None else geometry_data_loader
        ),
        geometry_artifact_writer=(
            save_versioned_scheme_csv
            if geometry_artifact_writer is None
            else geometry_artifact_writer
        ),
        optimization_llm_factory=(
            _contextual_chat_model_factory(config)
            if optimization_llm_factory is None
            else optimization_llm_factory
        ),
        optimization_artifact_writer=(
            FilesystemOptimizationArtifactWriter(runtime_paths.cache_dir / "engineering")
            if optimization_artifact_writer is None
            else optimization_artifact_writer
        ),
        visualization_artifact_writer=(
            FilesystemVisualizationArtifactWriter(
                runtime_paths.cache_dir / "engineering" / "visualization"
            )
            if visualization_artifact_writer is None
            else visualization_artifact_writer
        ),
        command_runner=(
            CommandRunner(base_env=settings.canonical_environment())
            if command_runner is None
            else command_runner
        ),
        viewer_launcher=(
            _unavailable_viewer_launcher if viewer_launcher is None else viewer_launcher
        ),
        monitor_launcher=(
            _unavailable_monitor_launcher if monitor_launcher is None else monitor_launcher
        ),
    )


_FEATURE_BUILDERS = (
    ("design.tool", "build_tool_spec"),
    ("evaluation.tool", "build_tool_spec"),
    ("visualization.tool", "build_tool_spec"),
    ("optimization.tool", "build_tool_spec"),
    ("geometry.tool", "build_tool_spec"),
    ("cfd.tool", "build_tool_specs"),
    ("characteristic.tool", "build_tool_spec"),
    ("structural.tool", "build_tool_specs"),
)


def _as_specs(value: ToolSpec | Iterable[ToolSpec]) -> tuple[ToolSpec, ...]:
    if isinstance(value, ToolSpec):
        return (value,)
    specs = tuple(value)
    if not all(isinstance(spec, ToolSpec) for spec in specs):
        raise TypeError("compressor tool builder 必须返回 ToolSpec 或 ToolSpec 序列")
    return specs


def _runtime_bound_spec(spec: ToolSpec, runtime: CompressorRuntime) -> ToolSpec:
    """保证所有新旧 feature handler 都在同一请求级 runtime 中执行。"""

    def handler(payload: Any, context: ExecutionContext) -> TaskResult:
        if (
            spec.name == "cfd_simulation_tool"
            and spec.input_model.__name__ == "cfd_simulation_tool"
        ):
            missing = missing_cfd_configuration(runtime.config.settings)
            if missing:
                return TaskResult(
                    TaskStatus.ERROR,
                    message="external_prerequisite_missing",
                    data={
                        "status": "error",
                        "error": "external_prerequisite_missing",
                        "code": "external_prerequisite_missing",
                        "missing_configuration": missing,
                        "completed_steps": [],
                        "results": {},
                        "message": ("CFD 外部前置条件未满足，请配置：" + ", ".join(missing)),
                    },
                )
        kind = _RUN_KINDS.get(spec.name)
        if kind is not None:
            return invoke_managed_tool(runtime, spec, payload, context, kind=kind)
        with runtime.bind(context):
            return spec.handler(payload, context)

    return ToolSpec(
        name=spec.name,
        component=spec.component,
        capability=spec.capability,
        input_model=spec.input_model,
        handler=handler,
        description=spec.description,
    )


def build_compressor_tool_specs(runtime: CompressorRuntime) -> tuple[ToolSpec, ...]:
    """从功能邻近的 builder 汇总并锁定 11 个工具合同。"""

    discovered: dict[str, ToolSpec] = {}
    package = __package__ or "engine_agent.engineering.compressor"
    for relative_module, builder_name in _FEATURE_BUILDERS:
        module = import_module(f"{package}.{relative_module}")
        builder = getattr(module, builder_name)
        for spec in _as_specs(builder(runtime)):
            if spec.name in discovered:
                raise ValueError(f"重复的压气机工具名: {spec.name}")
            discovered[spec.name] = spec

    missing = [name for name in TOOL_NAMES if name not in discovered]
    unexpected = sorted(set(discovered).difference(TOOL_NAMES))
    if missing or unexpected:
        raise ValueError("压气机工具集合发生变化；" f"missing={missing}, unexpected={unexpected}")

    ordered: list[ToolSpec] = []
    for name in TOOL_NAMES:
        spec = discovered[name]
        expected_capability = TOOL_CAPABILITIES[name]
        if spec.component != COMPONENT_ID:
            raise ValueError(f"工具 {name} 注册到了错误组件 {spec.component!r}")
        if spec.capability != expected_capability:
            raise ValueError(
                f"工具 {name} capability 应为 {expected_capability!r}，"
                f"实际为 {spec.capability!r}"
            )
        ordered.append(_runtime_bound_spec(spec, runtime))
    return tuple(ordered)


def build_compressor_operations(
    runtime: CompressorRuntime,
) -> Mapping[str, Callable[..., Any]]:
    """构建 Agent 所需、但不属于公共工具合同的请求级服务（兼容投影）。"""

    return build_compressor_services(runtime).operations()


@dataclass(frozen=True, slots=True)
class BuiltCompressorComponent:
    """一次组件装配的不可变结果。"""

    module: ComponentModule
    runtime: CompressorRuntime
    tool_specs: tuple[ToolSpec, ...]
    operations: Mapping[str, Callable[..., Any]]


def build_compressor_component(
    settings: Settings,
    runtime_paths: RuntimePaths,
    *,
    viewer_launcher: Callable[..., Any] | None = None,
    monitor_launcher: Callable[..., Any] | None = None,
    command_runner: Any | None = None,
    model_loader: Any | None = None,
    geometry_data_loader: Callable[..., Any] | None = None,
    geometry_artifact_writer: Callable[..., str] | None = None,
    optimization_llm_factory: Callable[..., Any] | None = None,
    optimization_artifact_writer: Any | None = None,
    visualization_artifact_writer: Callable[..., tuple[str, str]] | None = None,
) -> BuiltCompressorComponent:
    """构建独立 runtime、固定 ToolSpec 集与 ComponentModule。"""

    runtime = build_compressor_runtime(
        settings,
        runtime_paths,
        viewer_launcher=viewer_launcher,
        monitor_launcher=monitor_launcher,
        command_runner=command_runner,
        model_loader=model_loader,
        geometry_data_loader=geometry_data_loader,
        geometry_artifact_writer=geometry_artifact_writer,
        optimization_llm_factory=optimization_llm_factory,
        optimization_artifact_writer=optimization_artifact_writer,
        visualization_artifact_writer=visualization_artifact_writer,
    )
    tool_specs = build_compressor_tool_specs(runtime)

    def register_tools(registry: ToolRegistry) -> None:
        for spec in tool_specs:
            registry.register(spec)

    module = ComponentModule(
        component_id=COMPONENT_ID,
        display_name="Compressor",
        capabilities=COMPRESSOR_CAPABILITIES,
        prompt_config={
            "domain": COMPONENT_ID,
            "routing": (
                "Route only compressor design, evaluation, optimization, geometry, "
                "simulation, and visualization capabilities."
            ),
        },
        register_tools=register_tools,
    )
    return BuiltCompressorComponent(
        module=module,
        runtime=runtime,
        tool_specs=tool_specs,
        operations=build_compressor_operations(runtime),
    )


__all__ = [
    "BuiltCompressorComponent",
    "COMPONENT_ID",
    "COMPRESSOR_CAPABILITIES",
    "TOOL_CAPABILITIES",
    "TOOL_NAMES",
    "build_compressor_component",
    "build_compressor_operations",
    "build_compressor_runtime",
    "build_compressor_tool_specs",
]
