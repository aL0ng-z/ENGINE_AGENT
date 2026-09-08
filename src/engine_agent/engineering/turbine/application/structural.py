"""涡轮热—离心结构强度用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

from typing import Any, Mapping

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineStructuralInput,
)
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.runtime import (
    TurbineRuntime,
    _run_root,
)
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _structural_handler(
    payload: TurbineStructuralInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    source_root = _run_root(runtime, payload.run_id)
    repository = context.metadata.get("session_repository")
    source_record = repository.get_run(payload.run_id) if repository is not None else None
    source_record = source_record if isinstance(source_record, Mapping) else {}
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="structural",
        design_task_id=source_record.get("design_task_id"),
        scheme_index=int(source_record.get("scheme_index") or 1),
        design_version=int(source_record.get("design_version") or 1),
        metadata={
            "source_cfd_run_id": payload.run_id,
            "analysis_type": "structural",
            "target_task": "structural_visualization",
        },
    )
    try:
        context.report(
            type="simulation_started",
            stage="simulation_start",
            progress=0,
            message="涡轮结构强度分析已启动",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            scheme_index=run.run_context.scheme_index,
            version=run.run_context.design_version,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        context.report(
            type="simulation_progress",
            stage="simulation_step",
            progress=10,
            message="正在读取涡轮几何与设计点流场载荷",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="structural",
            target_task="structural_visualization",
        )

        def on_start():
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=35,
                message="开始涡轮热—离心结构求解",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                analysis_type="structural",
                target_task="structural_visualization",
            )

        def on_complete():
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=80,
                message="结构求解完成，正在整理应力与位移结果",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                analysis_type="structural",
                target_task="structural_visualization",
            )

        summary = runtime.engineering_io.structural(
            source_root,
            run.bundle_dir,
            payload.rotation_speed_rpm,
            on_start=on_start,
            on_complete=on_complete,
        )
        records = publish_component_run(
            run,
            result_name="turbine_structural_simulation",
            logical_directories={"structural/results": "structural"},
        )
        presentation_artifact = next(
            (record for record in records if record.is_directory and record.kind == "structural"),
            None,
        )
        artifact_id = presentation_artifact.artifact_id if presentation_artifact is not None else ""
        visualization_url = (
            f"http://127.0.0.1:{runtime.settings.viewer_port}/" f"?artifact_id={artifact_id}"
            if artifact_id
            else ""
        )
        try:
            viewer_started = bool(
                artifact_id
                and runtime.viewer_launcher(
                    port=runtime.settings.viewer_port,
                    artifact_id=artifact_id,
                )
            )
        except Exception as exc:
            viewer_started = False
            viewer_message = f"涡轮结构 Viewer 启动异常：{exc}"
        else:
            viewer_message = (
                "涡轮结构后处理 Viewer 已就绪" if viewer_started else "涡轮结构 Viewer 暂不可用"
            )
        presentation_event = {
            "stage": (
                "visualization_interactive" if viewer_started else "visualization_unavailable"
            ),
            "progress": 95,
            "message": viewer_message,
            "component_id": COMPONENT_ID,
            "run_id": run.run_id,
            "scheme_index": run.run_context.scheme_index,
            "version": run.run_context.design_version,
            "analysis_type": "structural",
            "target_task": "structural_visualization",
            "artifact_id": artifact_id,
            "visualization_url": visualization_url if viewer_started else "",
            "viz_type": "structural",
            "viewer_status": "ready" if viewer_started else "unavailable",
            "retryable": bool(artifact_id and not viewer_started),
        }
        context.report(type="visualization", **presentation_event)
        finalize = getattr(context.metadata.get("presentation_sink"), "finalize", None)
        if callable(finalize):
            finalize(presentation_event)
        context.report(
            type="simulation_complete",
            stage="simulation_complete",
            progress=100,
            message="涡轮热—离心结构计算完成",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            scheme_index=run.run_context.scheme_index,
            version=run.run_context.design_version,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message="涡轮热—离心结构计算完成；应力按求解器原始单位返回。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "source_cfd_run_id": payload.run_id,
                "summary": summary,
                "stress": summary.get("stress"),
                "artifact_id": artifact_id,
                "visualization_url": visualization_url if viewer_started else "",
                "viewer_status": "ready" if viewer_started else "unavailable",
                "artifacts": artifact_payload(records),
            },
        )
    except Exception as exc:
        context.report(
            type="error",
            stage="simulation_error",
            progress=0,
            message=f"涡轮结构计算失败：{exc}",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮结构计算失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
