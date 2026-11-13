"""涡轮热—离心结构强度用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

from typing import Any, Mapping
import json
import math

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
from engine_agent.tooling.contracts import ExecutionContext, ExecutionCancelled, TaskResult, TaskStatus


def _source(context, runtime, run_id):
    repository = context.metadata.get("session_repository")
    manager = context.metadata.get("run_manager")
    record = repository.get_run(run_id) if repository is not None else None
    if (
        not record
        or record.get("session_id") != context.session_id
        or record.get("kind") not in {"turbine_simulation", "turbine_characteristic"}
        or record.get("status") not in {"succeeded", "recovered"}
    ):
        raise ValueError("需要当前会话已发布的涡轮 CFD 设计点结果")
    root = _run_root(runtime, run_id).resolve()
    verified = [
        manager.verify_artifact_record(item)
        for item in repository.list_artifacts(run_id=run_id)
        if item.get("is_directory") and item.get("status") in {"ready", "published", "available"}
    ]
    if root not in verified:
        raise ValueError("涡轮 CFD 来源缺少可验证的已发布产物")
    source = json.loads((root / "result_source.json").read_text(encoding="utf-8"))
    point = source.get("cfd_design_point") or {}
    performance = point.get("performance") or {}
    try:
        numbers = {key: float(value) for key, value in performance.items()}
        valid = (
            all(math.isfinite(value) for value in numbers.values())
            and numbers["massflow"] > 0
            and numbers["ExpRatio"] > 1
            and 0 < numbers["isEff"] <= 1
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("涡轮设计点性能数值无效，不能作为结构载荷")
    # 收敛和目标匹配单独记录，不作为结构载荷门槛。
    result = runtime.engineering_io.resolve_cfd_result(root)
    geometries = list(root.glob("geometry/**/*.geomTurbo"))
    if not geometries or any(not path.stat().st_size for path in geometries):
        raise ValueError("涡轮设计点缺少完整几何")
    return (
        record,
        root,
        {
            "source_cfd_run_id": run_id,
            "source_execution_status": point.get("execution_status"),
            "source_result_path": result.relative_to(root).as_posix(),
            "source_convergence": point.get("convergence"),
            "source_target_assessment": point.get("target_assessment"),
            "source_rotation_speed_rpm": (point.get("condition") or {}).get("rotation_speed_rpm"),
        },
    )


def _structural_handler(
    payload: TurbineStructuralInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    try:
        source_record, source_root, source_metadata = _source(context, runtime, payload.run_id)
        rotation_speed_rpm = payload.rotation_speed_rpm
        if rotation_speed_rpm is None:
            rotation_speed_rpm = source_metadata.get("source_rotation_speed_rpm")
        if rotation_speed_rpm is None:
            boundaries = (context.metadata.get("input_refs") or {}).get("overall_simulation_boundaries") or {}
            rotation_speed_rpm = boundaries.get("turbine", boundaries).get("rotation_speed_rpm")
        if rotation_speed_rpm is not None:
            rotation_speed_rpm = float(rotation_speed_rpm)
            if not math.isfinite(rotation_speed_rpm) or rotation_speed_rpm <= 0:
                raise ValueError("结构转速必须是正有限值")
        repository = context.metadata["session_repository"]
        previous = [
            item
            for item in repository.list_runs(
                session_id=context.session_id,
                design_task_id=source_record["design_task_id"],
                kind="turbine_structural",
            )
            if item.get("scheme_index") == source_record.get("scheme_index")
            and item.get("design_version") == source_record.get("design_version")
        ]
        prior = max(previous, key=lambda item: int(item.get("attempt") or 1)) if previous else None
        allocated = None
        metadata = {
            **source_metadata,
            "rotation_speed_rpm": rotation_speed_rpm,
            "analysis_type": "structural",
            "target_task": "structural_visualization",
        }
        if prior is not None:
            if prior["status"] in {"running", "waiting", "pending"}:
                raise ValueError("该设计已有活动结构计算，请先等待完成或停止")
            manager = context.metadata["run_manager"]
            allocate = (
                manager.rerun if prior["status"] in {"succeeded", "recovered"} else manager.retry
            )
            allocated = allocate(
                prior["run_id"],
                turn_id=context.turn_id,
                execution_id=context.execution_id,
                metadata=metadata,
            )
    except (ValueError, OSError, RuntimeError) as exc:
        return TaskResult(TaskStatus.ERROR, message=str(exc), data={"error": str(exc)})
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="structural",
        design_task_id=source_record.get("design_task_id"),
        scheme_index=int(source_record.get("scheme_index") or 1),
        design_version=int(source_record.get("design_version") or 1),
        metadata=metadata,
        run_context=allocated,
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
            rotation_speed_rpm,
            on_start=on_start,
            on_complete=on_complete,
            context=context,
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
                **source_metadata,
                "summary": summary,
                "stress": summary.get("stress"),
                "artifact_id": artifact_id,
                "visualization_url": visualization_url if viewer_started else "",
                "viewer_status": "ready" if viewer_started else "unavailable",
                "artifacts": artifact_payload(records),
            },
        )
    except ExecutionCancelled as exc:
        fail_component_run(run, exc)
        raise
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
