"""涡轮设计点与特性线仿真用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping
from engine_agent.core.provenance import source_metadata, SOURCE_FIELDS

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.compressor.cfd.monitoring import MonitorGroupKey
from engine_agent.engineering.performance_projection import project_performance_to_target
from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineSimulationInput,
)
from engine_agent.engineering.turbine.adapters.outbound.geometry_library import (
    _find_geomturbo,
)
from engine_agent.engineering.turbine.cfd.convergence import convergence_assessment_as_dict
from engine_agent.engineering.turbine.cfd.target import (
    target_assessment_as_dict,
)
from engine_agent.engineering.turbine.design.parameter_space import params_by_name
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.full_pipeline import run_turbine_pipeline
from engine_agent.engineering.turbine.geometry_preview import render_turbine_preview
from engine_agent.engineering.turbine.runtime import (
    TurbineRuntime,
    _design_settings,
    _optimization_settings,
    _pipeline_settings,
)
from engine_agent.engineering.turbomachinery_characteristics import (
    write_wp100_characteristic,
)
from engine_agent.tooling.contracts import ExecutionCancelled, ExecutionContext, TaskResult, TaskStatus
from engine_agent.engineering.geometry_references import resolve_geometry_reference
from engine_agent.engineering.turbine.run_control import TurbineRunControl
from .source_inputs import parameter_source_metadata


def _artifact_url_ending_with(records: Any, suffix: str) -> str | None:
    normalized = suffix.casefold()
    for record in records:
        name = record.name or Path(record.relative_path).name
        if str(name).casefold().endswith(normalized):
            return record.download_url
    return None


def _condition_payload(condition: Any | None) -> dict[str, Any] | None:
    if condition is None:
        return None
    return {
        **source_metadata("cfd" if condition.performance else "unknown"),
        "condition": condition.condition.model_dump(mode="json"),
        "performance": dict(condition.performance),
        "accepted": bool(condition.accepted),
        "rejection_reason": condition.rejection_reason,
        "execution_status": condition.execution_status,
        "message": condition.message,
        "convergence": (
            convergence_assessment_as_dict(condition.convergence_assessment)
            if condition.convergence_assessment is not None
            else None
        ),
        "target_assessment": (
            target_assessment_as_dict(condition.target_assessment)
            if condition.target_assessment is not None
            else None
        ),
    }


def _report_published_result(context: ExecutionContext, task: TaskResult, **event: Any) -> None:
    try:
        context.report(**event)
    except ExecutionCancelled as exc:
        exc.completed_result = task
        raise


def _reference_characteristic_handler(
    payload: TurbineSimulationInput,
    context: ExecutionContext,
    run: Any,
) -> TaskResult:
    context.report(
        type="simulation_started",
        stage="simulation_start",
        progress=0,
        message="涡轮 WP100 内置参考特性图整理已启动，未执行当前几何 CFD",
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        scheme_index=run.run_context.scheme_index,
        version=run.run_context.design_version,
    )
    context.report(
        type="simulation_started",
        stage="characteristic_progress",
        event="started",
        progress=5,
        message="涡轮 WP100 100% 转速参考数据整理已启动",
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        speed_fraction=1.0,
        rpm=61000.0,
    )
    context.check_cancelled()
    outputs = write_wp100_characteristic("turbine", run.bundle_dir)
    rows = [dict(row) for row in outputs.dataset.rows]
    context.report(
        type="simulation_progress",
        stage="characteristic_progress",
        event="speed_complete",
        progress=85,
        message=f"涡轮 100% 转速线已形成 {len(rows)} 个有效工况点",
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        speed_fraction=1.0,
        speed_index=1,
        total_speeds=1,
        rpm=outputs.dataset.rotation_speed_rpm,
        num_points=len(rows),
    )
    context.check_cancelled()
    records = publish_component_run(
        run,
        result_name="turbine_characteristic_line",
        domain_status="success",
        include_all_files=True,
    )
    plot_url = artifact_url_for_name(records, outputs.png_path.name)
    csv_url = artifact_url_for_name(records, outputs.csv_path.name)
    json_url = artifact_url_for_name(records, outputs.json_path.name)
    message = f"涡轮 WP100 内置参考特性图整理完成，共 {len(rows)} 个工况点；未执行当前几何 CFD，不能用于本次 CFD 验收。"
    task = TaskResult(
        TaskStatus.SUCCESS,
        message=message,
        data={
            "component_id": COMPONENT_ID,
            "run_id": run.run_id,
            "target": payload.target(),
            "source_mode": "reference_map",
            **{key: outputs.dataset.as_dict()[key] for key in SOURCE_FIELDS},
            "speed_fraction": outputs.dataset.speed_fraction,
            "speed_percent": outputs.dataset.speed_fraction * 100.0,
            "rotation_speed_rpm": outputs.dataset.rotation_speed_rpm,
            "point_count": len(rows),
            "characteristic_points": rows,
            "visualization_path": plot_url,
            "image_path": plot_url,
            "csv_path": csv_url,
            "json_path": json_url,
            "results_usable": True,
            "characteristic_executed": True,
            "artifacts": artifact_payload(records),
        },
        artifacts={
            key: value
            for key, value in {
                "characteristic_plot": plot_url,
                "characteristic_data": csv_url,
                "characteristic_metadata": json_url,
            }.items()
            if value
        },
    )
    _report_published_result(
        context,
        task,
        type="simulation_progress",
        stage="characteristic_progress",
        event="completed",
        progress=100,
        message=message,
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        scheme_index=run.run_context.scheme_index,
        speed_fraction=1.0,
        actual_points=len(rows),
        successful_lines=1,
        failed_lines=0,
        partial_lines=0,
        cancelled_lines=0,
        status="success",
        image_path=plot_url,
        json_path=json_url,
    )
    _report_published_result(
        context,
        task,
        type="simulation_complete",
        stage="simulation_complete",
        progress=100,
        message=message,
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        speed_fraction=1.0,
        actual_points=len(rows),
        image_path=plot_url,
        json_path=json_url,
    )
    return task


def _simulation_handler(
    payload: TurbineSimulationInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
    *,
    run_characteristic: bool,
) -> TaskResult:
    runtime = replace(runtime, settings=context.metadata.get("settings") or runtime.settings)
    payload = payload.model_copy(update={
        "cores": runtime.settings.cfx_solve_partitions if payload.cores is None else payload.cores,
        "maximum_iterations": (
            runtime.settings.cfx_max_iterations
            if payload.maximum_iterations is None else payload.maximum_iterations
        ),
    })
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="characteristic" if run_characteristic else "simulation",
        metadata={
            **parameter_source_metadata(context, payload),
            "analysis_type": "characteristic" if run_characteristic else "cfd",
            "target_task": ("turbine_characteristic" if run_characteristic else "turbine_cfd"),
            **(
                source_metadata("reference_map")
                if run_characteristic and payload.reference_map_only
                else {
                    "solver": "CFX 21.2",
                    "mesh": "NUMECA AutoGrid 17.1",
                    "cores": payload.cores,
                    "maximum_iterations": payload.maximum_iterations,
                }
            ),
        },
    )
    target = payload.target()
    analysis_type = "characteristic" if run_characteristic else "cfd"
    target_task = "turbine_characteristic" if run_characteristic else "turbine_cfd"
    monitor_lease: Any | None = None
    monitor_group: Any | None = None
    monitor_cases: dict[str, str] = {}
    monitor_url = ""
    monitor_port: int | None = None

    def record_stop(details):
        run.manager.repository.add_run_event(
            run.run_id,
            "stop_failed" if details["stop_state"] == "stop_error" else "stop_requested",
            session_id=context.session_id,
            stage="stopping",
            status=details["stop_state"],
            detail={**details, "matched_run_ids": [run.run_id]},
        )

    control = TurbineRunControl(
        runtime.settings.cfx_stop_executable
        or r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5stop.exe",
        runtime.settings.cfx_stop_confirm_timeout_seconds,
        record_stop,
    )
    with runtime.control_lock:
        runtime.run_controls[run.run_id] = control

    def report_pipeline_progress(
        event: str,
        details: Mapping[str, Any],
    ) -> None:
        nonlocal monitor_lease, monitor_group, monitor_url, monitor_port
        stage_messages = {
            "geometry_start": (10, "开始涡轮几何生成..."),
            "geometry_complete": (20, "涡轮几何生成完成"),
            "mesh_start": (25, "开始NUMECA网格前处理..."),
            "mesh_complete": (40, "NUMECA网格前处理完成"),
            "cfx_pre_start": (45, "开始CFX-Pre求解前处理..."),
            "cfx_pre_complete": (50, "CFX-Pre求解前处理完成"),
            "postprocess_start": (80, "开始涡轮CFD后处理..."),
            "postprocess_complete": (95, "涡轮CFD后处理完成"),
        }
        if event in stage_messages:
            progress, message = stage_messages[event]
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=progress,
                message=message,
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                analysis_type=analysis_type,
                target_task=target_task,
            )
            if event == "postprocess_complete" and monitor_group is not None:
                case_id = monitor_cases.get(str(details.get("condition_id") or ""))
                if case_id:
                    monitor_group.update_case(
                        case_id,
                        status=("success" if details.get("status") == "success" else "error"),
                        message=(
                            "涡轮求解与后处理完成"
                            if details.get("status") == "success"
                            else "涡轮后处理失败"
                        ),
                    )
            return

        condition_id = str(details.get("condition_id") or "design")
        if event == "solve_start":
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=55,
                message="开始涡轮CFD求解...",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                analysis_type=analysis_type,
                target_task=target_task,
            )
            if monitor_group is None:
                acquire_monitor = getattr(runtime.monitor_launcher, "acquire", None)
                if callable(acquire_monitor):
                    requested_port = int(
                        runtime.settings.environment_value(
                            "ENGINE_AGENT_TURBINE_CFD_MONITOR_PORT_BASE",
                            "5200",
                        )
                        or "5200"
                    )
                    monitor_key = MonitorGroupKey(
                        session_id=context.session_id,
                        design_task_id=run.run_context.design_task_id,
                        scheme_index=run.run_context.scheme_index,
                        version=run.run_context.design_version,
                    )
                    try:
                        monitor_lease = acquire_monitor(
                            monitor_key,
                            base_dir=str(Path(str(details["out_file"])).parent),
                            port=requested_port,
                            open_browser=False,
                            title="涡轮 CFD 求解监控",
                        )
                        monitor_group = monitor_lease.monitor
                        monitor_url = str(monitor_lease.url or "")
                        monitor_port = int(monitor_lease.port or 0) or None
                    except Exception as exc:
                        print(f"[Turbine] CFD统一求解监控不可用，继续执行求解: {exc}")
                        monitor_lease = None
                        monitor_group = None
            if monitor_group is not None:
                monitor_case_id = monitor_group.register_case(
                    stage=("cfd" if details.get("is_design_point") else "characteristic"),
                    run_identity=f"turbine:{run.run_id}:{condition_id}",
                    label=(
                        "涡轮设计点 CFD"
                        if details.get("is_design_point")
                        else f"涡轮特性工况 {condition_id}"
                    ),
                    out_file=str(details["out_file"]),
                    status="pending",
                    message="等待涡轮 CFX 求解",
                    performance_enabled=False,
                )
                monitor_cases[condition_id] = monitor_case_id
                monitor_group.start_case(monitor_case_id, "涡轮 CFX 求解中")
                context.report(
                    type="monitor_ready",
                    stage="solver_monitor_ready",
                    progress=55,
                    message="涡轮CFD求解监控已就绪",
                    component_id=COMPONENT_ID,
                    run_id=run.run_id,
                    monitor_id=monitor_group.monitor_id,
                    web_monitor_port=monitor_port,
                    web_monitor_url=monitor_url,
                    scheme_index=run.run_context.scheme_index,
                    version=run.run_context.design_version,
                    analysis_type=analysis_type,
                    target_task=target_task,
                )
            context.report(
                type="simulation_progress",
                stage="simulation_solve_start",
                progress=55,
                message="涡轮CFD求解开始",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                monitor_id=(monitor_group.monitor_id if monitor_group is not None else ""),
                web_monitor_port=monitor_port,
                web_monitor_url=monitor_url,
                scheme_index=run.run_context.scheme_index,
                version=run.run_context.design_version,
                analysis_type=analysis_type,
                target_task=target_task,
            )
            return

        if event == "solve_complete":
            solve_status = "success" if details.get("status") == "success" else "error"
            if monitor_group is not None:
                case_id = monitor_cases.get(condition_id)
                if case_id:
                    monitor_group.update_case(
                        case_id,
                        status=("postprocessing" if solve_status == "success" else "error"),
                        message=(
                            "CFX求解完成，正在后处理"
                            if solve_status == "success"
                            else "CFX求解失败"
                        ),
                    )
            context.report(
                type="simulation_progress",
                stage="simulation_solve_end",
                progress=70,
                message=(
                    "涡轮CFD求解完成，正在进入后处理"
                    if solve_status == "success"
                    else "涡轮CFD求解未成功"
                ),
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                monitor_id=(monitor_group.monitor_id if monitor_group is not None else ""),
                scheme_index=run.run_context.scheme_index,
                version=run.run_context.design_version,
                solve_status=solve_status,
                analysis_type=analysis_type,
                target_task=target_task,
            )

    try:
        if run_characteristic and payload.reference_map_only:
            return _reference_characteristic_handler(payload, context, run)
        context.report(
            type="simulation_started",
            stage="simulation_start",
            progress=5,
            message=(
                f"涡轮设计点与特性线流水线已启动（{payload.cores} 核）"
                if run_characteristic
                else f"涡轮设计点流水线已启动（{payload.cores} 核）"
            ),
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="characteristic" if run_characteristic else "cfd",
            target_task=("turbine_characteristic" if run_characteristic else "turbine_cfd"),
        )
        geometry_source = None
        if payload.geometry_reference:
            if payload.run_optimization:
                raise ValueError("使用已有几何时不能同时重新优化参数")
            source = resolve_geometry_reference(
                payload.geometry_reference, context, component=COMPONENT_ID
            )
            geometry_source = next(
                (
                    parent
                    for parent in source.parents
                    if (parent / "geometry_stage_manifest.json").is_file()
                ),
                None,
            )
            if geometry_source is None:
                raise ValueError(
                    "已有几何缺少质量通过的 geometry_stage_manifest.json，不能直接用于仿真"
                )
        result = run_turbine_pipeline(
            case_id=run.bundle_dir.name,
            target_mass_flow=target["mass_flow"],
            target_expansion_ratio=target["expansion_ratio"],
            target_efficiency=target["efficiency"],
            run_ranking=True,
            run_optimization=payload.run_optimization,
            run_geometry=True,
            run_cfd_design_point=True,
            run_characteristic=run_characteristic,
            initial_params_66d=payload.params_66d,
            geometry_source=geometry_source,
            inlet_total_temperature_k=payload.inlet_total_temperature_k,
            inlet_total_pressure_pa=payload.inlet_total_pressure_pa,
            outlet_static_pressure_pa=payload.outlet_static_pressure_pa,
            rotation_speed_rpm=payload.rotation_speed_rpm,
            pipeline_settings=_pipeline_settings(
                runtime,
                run.bundle_dir.parent,
                maximum_iterations=payload.maximum_iterations,
                solver_partitions=payload.cores,
            ),
            design_settings=_design_settings(runtime, seed=payload.seed),
            optimization_settings=_optimization_settings(
                runtime,
                seed=payload.seed,
                algorithm=payload.optimization_algorithm,
                population_size=payload.optimization_population_size,
                generations=payload.optimization_generations,
            ),
            progress_callback=report_pipeline_progress,
            check_cancelled=context.check_cancelled,
            run_control=control,
        )
        if control.requested.is_set() and result.status == "stopped":
            run.manager.repository.add_run_event(
                run.run_id,
                "stop_confirmed",
                session_id=context.session_id,
                stage="stopping",
                status="stopped",
                detail={
                    "stop_state": "stopped",
                    "matched_run_ids": [run.run_id],
                    "stop_confirm_timeout_seconds": None,
                },
            )
        preview: dict[str, Any] | None = None
        try:
            preview = render_turbine_preview(
                _find_geomturbo(run.bundle_dir),
                run.bundle_dir / "turbine_geometry.png",
                run.bundle_dir / "turbine_geometry.json",
            )
        except Exception as preview_error:
            result.warnings.append(f"geometry preview unavailable: {preview_error}")
        cfd_condition = _condition_payload(result.cfd_design_point)
        cfd_performance = (
            cfd_condition.get("performance") if isinstance(cfd_condition, dict) else None
        )
        performance_projection = None
        if runtime.settings.demo_performance_projection:
            performance_projection = project_performance_to_target(
                "turbine",
                cfd_performance,
                target,
                seed=f"{run.run_id}:{payload.seed}",
            )
        if performance_projection is not None and isinstance(cfd_condition, dict):
            cfd_condition.update(
                {
                    "raw_performance": dict(performance_projection.raw_performance),
                    "demo_performance": {
                        **dict(performance_projection.performance),
                        **source_metadata("demo_projection"),
                    },
                    "performance_adjustment": performance_projection.metadata(),
                    "raw_target_assessment": cfd_condition.get("target_assessment"),
                    "raw_accepted": cfd_condition.get("accepted"),
                    "raw_rejection_reason": cfd_condition.get("rejection_reason"),
                }
            )
        design_accepted = bool(cfd_condition and cfd_condition["accepted"])
        acceptance_counts = {}
        if run_characteristic:
            scan_conditions = [
                item for item in result.conditions if not item.condition.is_design_point
            ]
            scan_accepted = sum(item.accepted for item in scan_conditions)
            acceptance_counts = {
                "characteristic_condition_count": len(scan_conditions),
                "characteristic_accepted_count": scan_accepted,
            }
            accepted = (
                design_accepted
                and bool(scan_conditions)
                and scan_accepted == len(scan_conditions)
            )
            usable = scan_accepted > 0
        else:
            accepted = design_accepted
            usable = bool(cfd_performance) and any(
                item.is_file() and item.stat().st_size
                for item in run.bundle_dir.glob("cfd/solve/design_point/**/*.res")
            )
        stopped = result.status == "stopped"
        if stopped:
            status = TaskStatus.STOPPED
        elif result.success and accepted and usable:
            status = TaskStatus.SUCCESS
        elif result.success or usable:
            status = TaskStatus.PARTIAL
        else:
            status = TaskStatus.ERROR
        records = publish_component_run(
            run,
            result_name=(
                "turbine_characteristic_line" if run_characteristic else "turbine_simulation"
            ),
            domain_status=status.value,
            result_metadata={
                **source_metadata(
                    "cfd"
                    if cfd_performance
                    else "surrogate" if result.predicted_performance else "unknown"
                ),
                "performance": cfd_performance or result.predicted_performance,
                "cfd_design_point": cfd_condition,
                "execution_status": result.status,
                "results_usable": usable,
                **acceptance_counts,
                **(
                    {
                        "demo_performance": {
                            **dict(performance_projection.performance),
                            **source_metadata("demo_projection"),
                        }
                    }
                    if performance_projection is not None
                    else {}
                ),
            },
            include_all_files=True,
        )
        geometry_url = artifact_url_for_name(records, "turbine_geometry.png")
        scene_url = artifact_url_for_name(records, "turbine_geometry.json")
        result_image_url = _artifact_url_ending_with(records, "performance_history.png")
        if stopped:
            message = "涡轮运行已停止，已完成工况和诊断已保留，后续工况未启动。"
        elif status is TaskStatus.SUCCESS:
            message = (
                "涡轮设计点与特性线求解、后处理及验收完成。"
                if run_characteristic
                else "涡轮设计点求解与后处理完成，结果通过验收。"
            )
        elif status is TaskStatus.PARTIAL:
            message = "涡轮仿真未通过全部工况验收，诊断与后处理产物已保留。"
        else:
            message = f"涡轮仿真未形成可用结果：{result.message}"
        task = TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": target,
                "params_66d": result.selected_params_66d,
                "design_params": (
                    params_by_name(result.selected_params_66d)
                    if result.selected_params_66d
                    else None
                ),
                "predicted_performance": result.predicted_performance,
                "performance": cfd_performance or result.predicted_performance,
                "performance_source": "cfd" if cfd_performance else "surrogate",
                **source_metadata(
                    "cfd"
                    if cfd_performance
                    else "surrogate" if result.predicted_performance else "unknown"
                ),
                **(
                    {
                        "raw_performance": dict(performance_projection.raw_performance),
                        "performance_adjustment": performance_projection.metadata(),
                        "demo_performance": {
                            **dict(performance_projection.performance),
                            **source_metadata("demo_projection"),
                        },
                    }
                    if performance_projection is not None
                    else {}
                ),
                "cfd_design_point": cfd_condition,
                **acceptance_counts,
                "results_usable": usable,
                "pipeline_status": result.status,
                "execution_status": result.status,
                "solver": {
                    "name": "ANSYS CFX",
                    "version": "21.2",
                    "cores": payload.cores,
                    "maximum_iterations": payload.maximum_iterations,
                },
                "mesh": {"name": "NUMECA AutoGrid", "version": "17.1"},
                "visualization_path": geometry_url,
                "visualization_json_path": scene_url,
                "result_image_path": result_image_url,
                "geometry_summary": preview,
                "warnings": result.warnings,
                "characteristic_executed": run_characteristic,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "geometry": geometry_url,
                    "scene": scene_url,
                }.items()
                if value
            },
        )
        reported_complete = status is not TaskStatus.ERROR
        _report_published_result(
            context,
            task,
            type="simulation_complete" if reported_complete else "error",
            stage="simulation_complete" if reported_complete else "simulation_error",
            progress=100 if reported_complete else 0,
            status=status.value,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            json_path=scene_url,
            analysis_type=analysis_type,
            performance=cfd_performance or result.predicted_performance or {},
            target_task=target_task,
            image_path=result_image_url,
            label="涡轮 CFD 结果图" if result_image_url else "",
        )
        return task
    except ExecutionCancelled:
        current = run.manager.repository.get_run(run.run_id)
        if current is not None and current["status"] == "running":
            run.manager.transition(run.run_id, "cancelled", event_type="cancelled", stage="terminal")
        raise
    except Exception as exc:
        fail_component_run(run, exc)
        if monitor_group is not None:
            for monitor_case_id in monitor_cases.values():
                try:
                    monitor_group.update_case(
                        monitor_case_id,
                        status="error",
                        message="涡轮仿真流程失败",
                    )
                except Exception:
                    pass
        context.report(
            type="error",
            stage="simulation_error",
            progress=0,
            message=f"涡轮仿真失败：{exc}",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="characteristic" if run_characteristic else "cfd",
            target_task=("turbine_characteristic" if run_characteristic else "turbine_cfd"),
        )
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮仿真失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
    finally:
        with runtime.control_lock:
            runtime.run_controls.pop(run.run_id, None)
        if monitor_lease is not None:
            monitor_lease.release()
