"""整机三维装配可视化用例（PLAN.md Phase 11A）。"""

from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.performance.adapters.inbound.tool_specs import (
    OverallVisualizationInput,
)
from engine_agent.engineering.performance.domain.target import COMPONENT_ID
from engine_agent.engineering.performance.geometry_preview import (
    WHOLE_ENGINE_COMPOSITE_VERSION,
    WHOLE_ENGINE_SCHEMA_VERSION,
    build_whole_engine_composite_preview,
    build_whole_engine_scene_from_files,
)
from engine_agent.engineering.performance.runtime import PerformanceRuntime
from engine_agent.platform.run_manager import RunManager
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _visualization_handler(
    payload: OverallVisualizationInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    run = begin_component_run(context, component_id=COMPONENT_ID, kind="visualization")
    try:
        image_name = "whole_engine_assembly.png"
        scene_name = "whole_engine_assembly.json"
        context.report(
            type="progress",
            stage="visualization_start",
            progress=10,
            message="正在校验压气机、燃烧室和涡轮几何并装配整机场景",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        manager = context.metadata.get("run_manager")
        if not isinstance(manager, RunManager):
            raise RuntimeError("整机几何装配需要应用 RunManager")
        source_paths: dict[str, Path] = {}
        component_image_paths: dict[str, Path] = {}
        artifact_ids = {
            "compressor": payload.compressor_json_artifact_id,
            "combustion": payload.combustion_json_artifact_id,
            "turbine": payload.turbine_json_artifact_id,
        }
        image_artifact_ids = {
            "compressor": payload.compressor_image_artifact_id,
            "combustion": payload.combustion_image_artifact_id,
            "turbine": payload.turbine_image_artifact_id,
        }
        for component_id, artifact_id in artifact_ids.items():
            record = manager.repository.get_artifact(artifact_id)
            if record is None:
                raise ValueError(f"{component_id} 几何产物不存在或已被清理")
            if record.get("session_id") != context.session_id:
                raise ValueError(f"{component_id} 几何产物不属于当前会话")
            if record.get("status") not in {"ready", "published", "available"}:
                raise ValueError(f"{component_id} 几何产物当前不可用")
            if record.get("is_directory") is not False:
                raise ValueError(f"{component_id} 几何产物必须是 JSON 文件")
            source_path = manager.verify_artifact_record(record)
            if source_path.suffix.casefold() != ".json":
                raise ValueError(f"{component_id} 几何产物不是 JSON 场景")
            source_paths[component_id] = source_path

            image_record = manager.repository.get_artifact(image_artifact_ids[component_id])
            if image_record is None:
                raise ValueError(f"{component_id} 几何预览图不存在或已被清理")
            if image_record.get("session_id") != context.session_id:
                raise ValueError(f"{component_id} 几何预览图不属于当前会话")
            if image_record.get("status") not in {"ready", "published", "available"}:
                raise ValueError(f"{component_id} 几何预览图当前不可用")
            if image_record.get("is_directory") is not False:
                raise ValueError(f"{component_id} 几何预览必须是图片文件")
            image_path = manager.verify_artifact_record(image_record)
            if image_path.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".webp"}:
                raise ValueError(f"{component_id} 几何预览不是支持的图片格式")
            component_image_paths[component_id] = image_path

        composite = build_whole_engine_composite_preview(
            component_image_paths,
            runtime.image_path,
            run.bundle_dir / image_name,
        )
        scene = build_whole_engine_scene_from_files(
            source_paths,
            run.bundle_dir / scene_name,
            provenance={
                "overall_run_id": payload.overall_run_id,
                "overall_scheme_index": payload.overall_scheme_index,
                "component_artifact_ids": artifact_ids,
                "component_image_artifact_ids": image_artifact_ids,
                "components": payload.component_provenance,
            },
        )
        records = publish_component_run(
            run,
            result_name="overall_visualization",
            explicit_files={
                image_name: "overall_engine_geometry_preview",
                scene_name: "overall_engine_geometry_scene",
            },
        )
        image_url = artifact_url_for_name(records, image_name)
        json_url = artifact_url_for_name(records, scene_name)
        context.report(
            type="progress",
            stage="visualization_image",
            progress=100,
            message="压气机—燃烧室—涡轮整机三维装配已加载",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
            json_path=json_url,
            label="整机三维几何装配",
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message="压气机—燃烧室—涡轮整机三维几何已载入工作区。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "visualization_path": image_url,
                "visualization_json_path": json_url,
                "schema_version": WHOLE_ENGINE_SCHEMA_VERSION,
                "preview_layout_version": WHOLE_ENGINE_COMPOSITE_VERSION,
                "preview_panels": composite["panels"],
                "interactive_geometry": True,
                "static_reference": False,
                "geometry_components": [component["id"] for component in scene["components"]],
                "overall_run_id": payload.overall_run_id,
                "overall_scheme_index": payload.overall_scheme_index,
                "component_provenance": payload.component_provenance,
                "artifacts": artifact_payload(records),
            },
            artifacts={
                key: value
                for key, value in {
                    "engine_image": image_url,
                    "engine_scene": json_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"总体方案图载入失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
