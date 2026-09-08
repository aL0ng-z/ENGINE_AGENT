"""涡轮组件的装配入口（PLAN.md Phase 11C）。

领域/应用/适配器拆分后，本模块只负责：构建 runtime、经入站适配器构建
ToolSpec、构建 operations，并 re-export 旧导入路径
（``engine_agent.engineering.turbine.component``）中的公开与既有私有符号。
"""

from __future__ import annotations

from pathlib import Path
import shutil
from types import MappingProxyType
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
    )

    def register_tools(registry: ToolRegistry) -> None:
        for spec in specs:
            registry.register(spec)

    def read_design_boundary_conditions(
        _context: ExecutionContext,
    ) -> dict[str, float]:
        pipeline_settings = _pipeline_settings(runtime, runtime_paths.runs_dir)
        resources = load_resource_bundle(settings=pipeline_settings)
        return read_turbine_design_boundary_conditions(
            pipeline_settings,
            resources.cfx_template,
        )

    def render_b2b_contour(
        context: ExecutionContext,
        *,
        source_run_id: str,
        variable_keys: list[str] | tuple[str, ...],
        spans: list[float] | tuple[float, ...],
        source_text: str = "",
    ) -> dict[str, Any]:
        """Render span contours from an existing turbine design-point result."""

        from engine_agent.engineering.turbomachinery_postprocess import (
            public_image_payloads,
            render_b2b_contours,
            request_from_payload,
        )
        from engine_agent.platform.process import CommandRunner

        manager = context.metadata.get("run_manager")
        repository = context.metadata.get("session_repository") or getattr(
            manager, "repository", None
        )
        record = repository.get_run(source_run_id) if repository is not None else None
        if (
            not isinstance(record, Mapping)
            or record.get("session_id") != context.session_id
            or str(record.get("kind") or "") not in {"turbine_simulation", "turbine_characteristic"}
            or record.get("status") not in {"succeeded", "recovered"}
        ):
            raise RuntimeError("当前会话中未找到可用于后处理的已完成涡轮仿真")
        source_root = _run_root(runtime, source_run_id).resolve()
        result_files = [
            path.resolve()
            for path in sorted(source_root.glob("cfd/**/*.res"))
            if path.is_file() and path.stat().st_size > 0
        ]
        design_point = [
            path for path in result_files if "design_point" in path.as_posix().casefold()
        ]
        if len(design_point) == 1:
            result_file = design_point[0]
        elif len(result_files) == 1:
            result_file = result_files[0]
        elif not result_files:
            raise RuntimeError("该涡轮仿真运行中没有可用的 CFX .res 文件")
        else:
            raise RuntimeError("该运行包含多个非设计点工况，请先指定唯一的设计点结果")
        try:
            result_file.relative_to(source_root)
        except ValueError as exc:
            raise RuntimeError("涡轮 CFD 结果超出已发布运行目录") from exc

        request = request_from_payload(
            variable_keys=tuple(variable_keys),
            spans=tuple(spans),
            source_text=source_text,
        )
        run = begin_component_run(
            context,
            component_id=COMPONENT_ID,
            kind="b2b_postprocess",
            # 后处理是一次对话级派生运行；使用本轮 execution 身份允许用户
            # 对同一 CFD 结果重复提取不同变量，而不与上一张图发生唯一键冲突。
            design_task_id=context.execution_id,
            scheme_index=int(record.get("scheme_index") or 1),
            design_version=int(record.get("design_version") or 1),
            metadata={
                "analysis_type": "postprocess",
                "source_run_id": source_run_id,
                "source_design_task_id": record.get("design_task_id"),
                "solver_started": False,
            },
        )
        try:
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=10,
                message="正在读取已有涡轮 CFX 结果并生成二维叶高云图",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                source_run_id=source_run_id,
                analysis_type="postprocess",
                target_task="b2b_postprocess",
            )
            scratch = run.run_context.work_path(
                runtime.runtime_paths,
                "scratch",
                "b2b_postprocess",
            )
            rendered = render_b2b_contours(
                component_id=COMPONENT_ID,
                result_file=result_file,
                output_dir=scratch,
                request=request,
                cfx_post_executable=_path(
                    runtime.settings.cfx_post_executable,
                    r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe",
                ),
                command_runner=CommandRunner(),
                timeout_seconds=runtime.settings.command_timeout_seconds,
            )
            published_manifest = run.bundle_dir / rendered.manifest_path.name
            shutil.copy2(rendered.manifest_path, published_manifest)
            explicit_files: dict[str, str] = {published_manifest.name: "b2b_contour_metadata"}
            published_images: dict[str, Path] = {}
            for image in rendered.images:
                published_image = run.bundle_dir / image.path.name
                shutil.copy2(image.path, published_image)
                published_images[image.path.name] = published_image
                explicit_files[published_image.name] = "b2b_contour"
            records = publish_component_run(
                run,
                result_name="turbine_b2b_postprocess",
                explicit_files=explicit_files,
            )
            entries: list[dict[str, Any]] = []
            for image, metadata in zip(
                rendered.images,
                public_image_payloads(rendered.images),
                strict=True,
            ):
                image_url = artifact_url_for_name(records, published_images[image.path.name].name)
                if image_url is None:
                    raise RuntimeError(f"后处理图片未进入发布清单：{image.path.name}")
                label = f"{image.span * 100:g}%叶高 · {image.label_zh}"
                entries.append({**metadata, "image_path": image_url, "label": label})
                context.report(
                    type="visualization",
                    stage="visualization_image",
                    progress=90,
                    message=f"{label}已生成",
                    component_id=COMPONENT_ID,
                    run_id=run.run_id,
                    source_run_id=source_run_id,
                    analysis_type="postprocess",
                    target_task="b2b_postprocess",
                    image_path=image_url,
                    label=label,
                    display_target="chat_only",
                )
            metadata_url = artifact_url_for_name(records, published_manifest.name)
            return {
                "status": "success",
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "source_run_id": source_run_id,
                "source_result_name": rendered.source_result_name,
                "analysis_type": "postprocess",
                "target_task": "b2b_postprocess",
                "solver_started": False,
                "elapsed_seconds": rendered.elapsed_seconds,
                "images": entries,
                "visualization_path": entries[0]["image_path"],
                "result_image_path": entries[0]["image_path"],
                "metadata_path": metadata_url,
                "message": f"已从现有涡轮 CFD 结果生成 {len(entries)} 张二维叶高云图。",
                "artifacts": artifact_payload(records),
            }
        except Exception as exc:
            fail_component_run(run, exc)
            raise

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
                "read_design_boundary_conditions": read_design_boundary_conditions,
                "render_b2b_contour": render_b2b_contour,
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
