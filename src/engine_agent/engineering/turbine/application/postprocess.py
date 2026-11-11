"""涡轮已有 CFD 结果的二维后处理用例。"""

from __future__ import annotations
from pathlib import Path
from typing import Any, Mapping
from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.turbine.runtime import TurbineRuntime, _run_root
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.tooling.contracts import (
    ExecutionContext,
    ExecutionCancelled,
    TaskResult,
    TaskStatus,
)


def b2b_tool_handler(payload, context, runtime):
    try:
        data = render_b2b_contour(runtime, context, **payload.model_dump())
        return TaskResult(TaskStatus.SUCCESS, message=data.get("message", ""), data=data)
    except ExecutionCancelled:
        raise
    except Exception as exc:
        return TaskResult(
            TaskStatus.ERROR, message=str(exc), data={"error": str(exc), "solver_started": False}
        )


def render_b2b_contour(
    runtime: TurbineRuntime,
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
        request_from_payload,
    )

    manager = context.metadata.get("run_manager")
    repository = context.metadata.get("session_repository") or getattr(manager, "repository", None)
    record = repository.get_run(source_run_id) if repository is not None else None
    if (
        not isinstance(record, Mapping)
        or record.get("session_id") != context.session_id
        or str(record.get("kind") or "") not in {"turbine_simulation", "turbine_characteristic"}
        or record.get("status") not in {"succeeded", "recovered"}
    ):
        raise RuntimeError("当前会话中未找到可用于后处理的已完成涡轮仿真")
    source_root = _run_root(runtime, source_run_id).resolve()
    result_file = runtime.engineering_io.resolve_cfd_result(source_root)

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
        rendered = runtime.engineering_io.render_b2b(
            result_file=result_file, output_dir=scratch, bundle_dir=run.bundle_dir, request=request
        )
        published_manifest = run.bundle_dir / rendered.manifest_path.name
        explicit_files: dict[str, str] = {published_manifest.name: "b2b_contour_metadata"}
        published_images: dict[str, Path] = {}
        for image in rendered.images:
            published_image = run.bundle_dir / image.path.name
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


__all__ = ["render_b2b_contour"]
