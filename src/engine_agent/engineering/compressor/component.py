"""压气机组件的对象化装配入口。

本模块只组装压气机自身的依赖与工具合同。Web、Viewer 等可选能力由
``bootstrap`` 以 callable 形式注入，工程代码不反向依赖应用层。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import hashlib
from importlib import import_module
from pathlib import Path
from types import MappingProxyType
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
from .cfd.performance import (
    resolve_cfd_performance_artifact,
    resolve_latest_cfd_performance_artifact,
)
from .context import CompressorRuntime, current_compressor_runtime, current_engineering_context
from .geometry.data import load_numeric_geometry_data
from .geometry.step import save_versioned_scheme_csv
from .design.references import (
    describe_design_version as describe_design_version_reference,
    read_design_version_params as read_design_version_parameters,
    resolve_design_version_csv as resolve_design_version_csv_path,
)
from .models.assets import FilesystemModelAssetLoader
from .optimization.artifacts import FilesystemOptimizationArtifactWriter
from .paths import CompressorPaths
from .run_lifecycle import invoke_managed_operation, invoke_managed_tool
from .visualization.artifacts import FilesystemVisualizationArtifactWriter

COMPONENT_ID = "compressor"

# 该顺序是对 Agent、LangChain adapter 与发布 golden 的公共合同。
TOOL_NAMES = (
    "blade_design_tool",
    "blade_performance_evaluation_tool",
    "blade_visualization_tool",
    "blade_optimization_tool",
    "geometry_preprocessing_tool",
    "cfd_simulation_tool",
    "cfd_solve_stop_tool",
    "cfd_status_check_tool",
    "characteristic_line_tool",
    "structural_simulation_tool",
    "structural_status_check_tool",
)

TOOL_CAPABILITIES: Mapping[str, str] = MappingProxyType(
    {
        "blade_design_tool": "design",
        "blade_performance_evaluation_tool": "evaluation",
        "blade_visualization_tool": "visualization",
        "blade_optimization_tool": "optimization",
        "geometry_preprocessing_tool": "geometry",
        "cfd_simulation_tool": "simulation",
        "cfd_solve_stop_tool": "simulation",
        "cfd_status_check_tool": "simulation",
        "characteristic_line_tool": "simulation",
        "structural_simulation_tool": "simulation",
        "structural_status_check_tool": "simulation",
    }
)
COMPRESSOR_CAPABILITIES = frozenset(TOOL_CAPABILITIES.values())

_RUN_KINDS: Mapping[str, str] = MappingProxyType(
    {
        "blade_design_tool": "design",
        "blade_performance_evaluation_tool": "evaluation",
        "blade_visualization_tool": "visualization",
        "blade_optimization_tool": "optimization",
        "geometry_preprocessing_tool": "geomturbo",
        "cfd_simulation_tool": "cfd",
        "characteristic_line_tool": "characteristic",
        "structural_simulation_tool": "structural",
    }
)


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
    """构建 Agent 所需、但不属于公共工具合同的请求级服务。"""

    def run_manager(execution: ExecutionContext) -> Any:
        manager = execution.metadata.get("run_manager")
        if manager is None:
            raise RuntimeError("design artifact operations require a RunManager")
        return manager

    def resolve_design_version_csv(
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ):
        return resolve_design_version_csv_path(
            runtime,
            run_manager(execution),
            task_id,
            scheme_idx,
            version,
            session_id=execution.session_id,
            legacy_reference=legacy_reference,
        )

    def resolve_published_cfd_source_identity(
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
    ) -> dict[str, Any] | None:
        from .characteristic.service import (
            resolve_published_cfd_source_identity as resolve_source,
        )

        with runtime.bind(execution):
            return resolve_source(task_id, scheme_idx, version)

    def resolve_cfd_performance(
        execution: ExecutionContext,
        *,
        run_id: str | None = None,
        artifact_reference: str | None = None,
        design_task_id: str | None = None,
        scheme_index: int | None = None,
        design_version: int | None = None,
    ) -> dict[str, float]:
        """Resolve current or legacy CFD performance through trusted run artifacts."""

        manager = run_manager(execution)
        if run_id is not None:
            return resolve_cfd_performance_artifact(
                manager,
                session_id=execution.session_id,
                run_id=run_id,
                artifact_reference=artifact_reference,
            )
        if not design_task_id or scheme_index is None or design_version is None:
            raise ValueError(
                "legacy CFD performance lookup requires design task, scheme, and version"
            )
        return resolve_latest_cfd_performance_artifact(
            manager,
            session_id=execution.session_id,
            design_task_id=design_task_id,
            scheme_index=scheme_index,
            design_version=design_version,
        )

    def read_design_version_params(
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ) -> list[float]:
        return read_design_version_parameters(
            runtime,
            run_manager(execution),
            task_id,
            scheme_idx,
            version,
            session_id=execution.session_id,
            legacy_reference=legacy_reference,
        )

    def describe_design_version(
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ) -> dict[str, Any]:
        return describe_design_version_reference(
            runtime,
            run_manager(execution),
            task_id,
            scheme_idx,
            version,
            session_id=execution.session_id,
            legacy_reference=legacy_reference,
        )

    def write_versioned_scheme_csv(
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> str:
        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        scheme_idx = args[1] if len(args) > 1 else kwargs.get("scheme_idx")
        version = args[2] if len(args) > 2 else kwargs.get("version")
        identity = {
            "design_task_id": task_id,
            "scheme_index": scheme_idx,
            "design_version": version,
        }
        return invoke_managed_operation(
            runtime,
            execution,
            name="write_versioned_scheme_csv",
            kind="design",
            identity=identity,
            operation=lambda _managed: save_versioned_scheme_csv(*args, **kwargs),
        )

    def visualize_schemes_versioned(
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        from .visualization.service import visualize_schemes_versioned as operation

        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        schemes = tuple(args[1] if len(args) > 1 else kwargs.get("scheme_indices", ()))
        versions = args[2] if len(args) > 2 else kwargs.get("scheme_versions", {})
        legacy_references = kwargs.get("legacy_references", {})
        first_scheme = int(next(iter(schemes), 1))
        first_version = int(versions.get(first_scheme, 1))
        resolved_csv_paths: dict[int, Any] = {}
        for scheme in schemes:
            normalized_scheme = int(scheme)
            resolved_csv_paths[normalized_scheme] = resolve_design_version_csv_path(
                runtime,
                run_manager(execution),
                task_id,
                normalized_scheme,
                int(versions.get(normalized_scheme, 1)),
                session_id=execution.session_id,
                legacy_reference=legacy_references.get(normalized_scheme),
            )
        identity = {
            "design_task_id": task_id,
            "scheme_index": first_scheme,
            "design_version": first_version,
        }
        return invoke_managed_operation(
            runtime,
            execution,
            name="visualize_schemes_versioned",
            kind="visualization_batch_versioned",
            identity=identity,
            operation=lambda managed: operation(
                task_id,
                schemes,
                versions,
                runtime=current_compressor_runtime(),
                context=managed,
                resolved_csv_paths=resolved_csv_paths,
                generation_id=kwargs.get("generation_id"),
            ),
        )

    def visualize_schemes_from_csv(
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        from .visualization.service import visualize_schemes_from_csv as operation

        csv_path = args[0] if len(args) > 0 else kwargs.get("csv_path", "")
        schemes = args[1] if len(args) > 1 else kwargs.get("scheme_indices", ())
        first_scheme = int(next(iter(schemes), 1))
        digest = hashlib.sha256(f"{execution.execution_id}|{csv_path}".encode("utf-8")).hexdigest()[
            :12
        ]
        identity = {
            "design_task_id": f"task_19700101_000000_csv_{digest}",
            "scheme_index": first_scheme,
            "design_version": 1,
        }
        return invoke_managed_operation(
            runtime,
            execution,
            name="visualize_schemes_from_csv",
            kind="visualization_batch_csv",
            identity=identity,
            operation=lambda managed: operation(
                *args,
                runtime=current_compressor_runtime(),
                context=managed,
                **kwargs,
            ),
        )

    def render_b2b_contour(
        execution: ExecutionContext,
        *,
        task_id: str | None,
        scheme_index: int,
        version: int,
        variable_keys: Iterable[str],
        spans: Iterable[float],
        source_text: str = "",
        source_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Render span contours from the latest trusted CFD result only."""

        from engine_agent.engineering.turbomachinery_postprocess import (
            public_image_payloads,
            render_b2b_contours,
            request_from_payload,
        )

        manager = run_manager(execution)
        source_identity = None
        result_path: Path | None = None
        if task_id and not source_run_id:
            source_identity = resolve_published_cfd_source_identity(
                execution,
                task_id,
                int(scheme_index),
                int(version),
            )
        if isinstance(source_identity, Mapping):
            artifact_id = source_identity.get("artifact_id")
            result_name = source_identity.get("result_file")
            if isinstance(artifact_id, str) and isinstance(result_name, str):
                artifact = manager.repository.get_artifact(artifact_id)
                if artifact is not None:
                    source_root = Path(manager.verify_artifact_record(artifact)).resolve()
                    candidate = (
                        source_root
                        if source_root.is_file()
                        else (source_root / result_name).resolve()
                    )
                    if source_root.is_dir():
                        try:
                            candidate.relative_to(source_root)
                        except ValueError as exc:
                            raise RuntimeError(
                                "CFD 结果文件超出已发布 Artifact 范围"
                            ) from exc
                    if candidate.is_file() and candidate.suffix.casefold() == ".res":
                        result_path = candidate

        if result_path is None:
            repository = manager.repository
            explicit = repository.get_run(source_run_id) if source_run_id else None
            runs = (
                [explicit]
                if isinstance(explicit, Mapping)
                else list(repository.list_runs(session_id=execution.session_id))
            )
            eligible: list[Mapping[str, Any]] = []
            for record in runs:
                if not isinstance(record, Mapping):
                    continue
                metadata = record.get("metadata")
                metadata = metadata if isinstance(metadata, Mapping) else {}
                kind = str(record.get("kind") or "").casefold()
                if (
                    record.get("session_id") != execution.session_id
                    or record.get("status") not in {"succeeded", "recovered"}
                    or not (
                        kind in {"cfd", "compressor_cfd", "compressor_simulation"}
                        or (
                            metadata.get("component_id") == COMPONENT_ID
                            and metadata.get("analysis_type") == "cfd"
                        )
                    )
                ):
                    continue
                eligible.append(record)
            eligible.sort(
                key=lambda record: (
                    record.get("scheme_index") == int(scheme_index),
                    record.get("design_version") == int(version),
                    record.get("finished_at")
                    or record.get("updated_at")
                    or record.get("created_at")
                    or "",
                    str(record.get("run_id") or ""),
                ),
                reverse=True,
            )
            for record in eligible:
                verified: list[tuple[Any, Path]] = []
                for artifact in repository.list_artifacts(run_id=record["run_id"]):
                    if artifact.get("status") not in {
                        "ready",
                        "published",
                        "available",
                    }:
                        continue
                    try:
                        artifact_path = Path(
                            manager.verify_artifact_record(artifact)
                        ).resolve()
                    except (OSError, TypeError, ValueError):
                        continue
                    if artifact_path.is_file() and artifact_path.suffix.casefold() == ".res":
                        verified.append((artifact, artifact_path))
                if not verified:
                    continue
                verified.sort(
                    key=lambda item: (
                        "design_point" in item[1].as_posix().casefold(),
                        "centrifugal" in item[1].name.casefold(),
                        item[1].name.casefold(),
                    ),
                    reverse=True,
                )
                artifact, result_path = verified[0]
                source_identity = {
                    "run_id": record.get("run_id"),
                    "artifact_id": artifact.get("artifact_id"),
                    "design_task_id": record.get("design_task_id"),
                    "scheme_index": record.get("scheme_index"),
                    "design_version": record.get("design_version"),
                    "result_file": result_path.name,
                }
                break

        if result_path is None or not isinstance(source_identity, Mapping):
            raise RuntimeError("当前会话没有可用于后处理的已发布压气机 CFD .res 结果")

        task_id = str(
            source_identity.get("design_task_id") or task_id or execution.execution_id
        )
        scheme_index = int(source_identity.get("scheme_index") or scheme_index)
        version = int(source_identity.get("design_version") or version)

        request = request_from_payload(
            variable_keys=tuple(variable_keys),
            spans=tuple(spans),
            source_text=source_text,
        )
        identity = {
            "design_task_id": task_id,
            "scheme_index": int(scheme_index),
            "design_version": int(version),
        }

        def operation(managed: ExecutionContext) -> dict[str, Any]:
            managed.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=10,
                message="正在读取已有 CFX 结果并生成二维叶高云图",
                component_id=COMPONENT_ID,
                analysis_type="postprocess",
                target_task="b2b_postprocess",
                source_run_id=source_identity.get("run_id"),
            )
            scratch = Path(managed.metadata["run_scratch_root"]) / "b2b_postprocess"
            rendered = render_b2b_contours(
                component_id=COMPONENT_ID,
                result_file=result_path,
                output_dir=scratch,
                request=request,
                cfx_post_executable=Path(
                    runtime.settings.cfx_post_executable
                    or r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe"
                ),
                command_runner=runtime.command_runner,
                timeout_seconds=runtime.settings.command_timeout_seconds,
            )
            entries: list[dict[str, Any]] = []
            public_metadata = public_image_payloads(rendered.images)
            for image, image_metadata in zip(rendered.images, public_metadata, strict=True):
                image_url = managed.publish_artifact(
                    image.path,
                    category="b2b_contour",
                    name=image.path.name,
                )
                label = f"方案{scheme_index} · {image.span * 100:g}%叶高 · {image.label_zh}"
                entry = {
                    **image_metadata,
                    "image_path": image_url,
                    "label": label,
                    "scheme_index": int(scheme_index),
                    "version": int(version),
                }
                entries.append(entry)
                managed.report(
                    type="visualization",
                    stage="visualization_image",
                    progress=90,
                    message=f"{label}已生成",
                    component_id=COMPONENT_ID,
                    analysis_type="postprocess",
                    target_task="b2b_postprocess",
                    image_path=image_url,
                    label=label,
                    display_target="chat_only",
                    scheme_index=int(scheme_index),
                    version=int(version),
                    source_run_id=source_identity.get("run_id"),
                )
            manifest_url = managed.publish_artifact(
                rendered.manifest_path,
                category="b2b_contour_metadata",
                name=rendered.manifest_path.name,
            )
            return {
                "status": "success",
                "component_id": COMPONENT_ID,
                "run_id": managed.run_context.run_id if managed.run_context else None,
                "source_run_id": source_identity.get("run_id"),
                "source_result_name": rendered.source_result_name,
                "scheme_index": int(scheme_index),
                "version": int(version),
                "analysis_type": "postprocess",
                "target_task": "b2b_postprocess",
                "solver_started": False,
                "elapsed_seconds": rendered.elapsed_seconds,
                "images": entries,
                "visualization_path": entries[0]["image_path"],
                "result_image_path": entries[0]["image_path"],
                "metadata_path": manifest_url,
                "message": f"已从现有 CFD 结果生成 {len(entries)} 张二维叶高云图。",
            }

        return invoke_managed_operation(
            runtime,
            execution,
            name="render_b2b_contour",
            kind="b2b_postprocess",
            identity=identity,
            operation=operation,
        )

    return MappingProxyType(
        {
            "write_versioned_scheme_csv": write_versioned_scheme_csv,
            "resolve_design_version_csv": resolve_design_version_csv,
            "resolve_published_cfd_source_identity": (resolve_published_cfd_source_identity),
            "resolve_cfd_performance": resolve_cfd_performance,
            "read_design_version_params": read_design_version_params,
            "describe_design_version": describe_design_version,
            "visualize_schemes_versioned": visualize_schemes_versioned,
            "visualize_schemes_from_csv": visualize_schemes_from_csv,
            "render_b2b_contour": render_b2b_contour,
        }
    )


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
