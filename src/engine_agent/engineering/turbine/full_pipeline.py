"""Formal target-driven turbine design and multi-condition CFD pipeline."""

from __future__ import annotations

import csv
import io
import math
import re
import shutil
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from engine_agent.tooling.contracts import ExecutionCancelled
from .runner import run_external_process
from ._project_config import read_project_env
from .monitor import (
    FinalEvidence,
    PipelineMonitor,
    expected_evidence_paths,
    publish_final_evidence,
    start_dashboard_lifecycle,
)
from .cfd.cfx_profile import build_cfx_profile
from .cfd.cfx_stage import run_cfx_stage
from .cfd.cfx_stage_contracts import (
    CFXPairRequest,
    CFXStageRequest,
)
from .cfd.convergence import assess_turbine_cfd_convergence
from .cfd.solver import (
    attach_solver_evidence,
    run_solver_stage as run_cfd_solver_stage,
)
from .cfd.solver_contracts import (
    SolverInitialField,
    SolverPairRequest,
    SolverStageRequest,
)
from .cfd.target import assess_turbine_cfd_target
from .config import (
    PipelineSettings,
    TurbineDesignSettings,
    TurbineOptimizationSettings,
)
from .context import RunContext
from .design import predict_performance_from_params, run_turbine_design_stage
from .design.contracts import TurbineDesignResult, validate_performance_target
from .design.parameter_space import (
    coerce_parameter_matrix,
    design_table_row,
    load_parameter_space,
)
from .optimization import run_turbine_optimization_stage
from .log import RunLogger
from .pipeline import (
    build_turbine_condition_matrix,
    load_resource_bundle,
    run_geometry_stage,
    run_mesh_stage,
)
from .pipeline.io import atomic_write_json, atomic_write_text
from .pipeline.results import (
    CORE_RESULT_NAMES,
    P001_RESULT_NAMES,
    TURBINE_CONDITION_STATUS_FIELDS,
    composite_condition_acceptance,
    publish_turbine_condition_results,
)
from .postprocess import (
    PostprocessBatchRequest,
    postprocess_inputs_from_solver_manifest,
    run_postprocess_batch,
)

from .full_pipeline_contracts import TurbineConditionResult, TurbinePipelineResult

_CASE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _copy_existing_geometry(source: Path, destination: RunContext):
    """复制已通过质量门控的几何输入，不修改原运行，也不重建几何。"""
    from .pipeline.geometry_stage import _read_manifest, _validate_reusable_geometry
    from .pipeline.contracts import GeometryStageResult

    source = Path(source).resolve()
    manifest = _read_manifest(source / "geometry_stage_manifest.json")
    case_ids = tuple(str(value) for value in manifest["case_ids"])
    accepted = tuple(str(value) for value in manifest["downstream_case_ids"])
    if len(accepted) != 1:
        raise ValueError("已有几何必须包含唯一质量通过的涡轮方案")
    _validate_reusable_geometry(
        RunContext(str(manifest["run_id"]), source.parent), case_ids, accepted
    )
    shutil.copytree(source, destination.geometry_dir, dirs_exist_ok=True)
    manifest["run_id"] = destination.run_id
    output = destination.geometry_dir / "geometry_stage_manifest.json"
    atomic_write_json(output, manifest)
    return GeometryStageResult(destination.root, output, case_ids, accepted)


def _notify_progress(
    callback: Callable[[str, Mapping[str, Any]], None] | None,
    event: str,
    **payload: Any,
) -> None:
    if callback is None:
        return
    try:
        callback(event, payload)
    except Exception:
        # Progress presentation must never interrupt an engineering program.
        return


def run_turbine_pipeline(
    *,
    case_id: str,
    target_mass_flow: float,
    target_expansion_ratio: float,
    target_efficiency: float,
    run_ranking: bool = True,
    run_optimization: bool = True,
    run_geometry: bool = True,
    run_cfd_design_point: bool = True,
    run_characteristic: bool = True,
    initial_params_66d: Sequence[float] | None = None,
    geometry_source: Path | None = None,
    inlet_total_temperature_k: float | None = None,
    inlet_total_pressure_pa: float | None = None,
    outlet_static_pressure_pa: float | None = None,
    rotation_speed_rpm: float | None = None,
    pipeline_settings: PipelineSettings | None = None,
    design_settings: TurbineDesignSettings | None = None,
    optimization_settings: TurbineOptimizationSettings | None = None,
    progress_callback: Callable[[str, Mapping[str, Any]], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
    run_control: Any | None = None,
) -> TurbinePipelineResult:
    """Run the target → Design → Optimization → one-geometry turbine chain."""

    try:
        target = validate_performance_target(
            target_mass_flow,
            target_expansion_ratio,
            target_efficiency,
        )
    except (TypeError, ValueError) as exc:
        return TurbinePipelineResult(status="error", message=str(exc))
    normalized_case_id = str(case_id).strip()
    if not _CASE_ID.fullmatch(normalized_case_id):
        return TurbinePipelineResult(
            status="error",
            message="case_id may contain only letters, digits, '_' and '-'",
            target=target,
        )
    if (run_cfd_design_point or run_characteristic) and not run_geometry:
        return TurbinePipelineResult(
            status="error",
            message="enabled turbine CFD stages require run_geometry=True",
            target=target,
        )

    try:
        settings = pipeline_settings or PipelineSettings()
        active_design_settings = design_settings or TurbineDesignSettings()
        active_optimization_settings = (
            optimization_settings or TurbineOptimizationSettings()
        )
    except Exception as exc:
        return TurbinePipelineResult(
            status="error",
            message=str(exc) or exc.__class__.__name__,
            target=target,
        )

    run_dir = Path(settings.runs_root).resolve() / normalized_case_id
    try:
        _reset_formal_case(run_dir)
    except Exception as exc:
        return TurbinePipelineResult(
            status="error",
            message=str(exc) or exc.__class__.__name__,
            run_dir=run_dir,
            target=target,
        )
    run_context = RunContext.create(
        run_dir,
        settings=settings,
        run_id=normalized_case_id,
    )
    logger = RunLogger(run_context)
    result = TurbinePipelineResult(
        status="error",
        message="turbine pipeline did not complete",
        run_dir=run_dir,
        target=target,
    )
    logger.message(f"pipeline started: case_id={normalized_case_id} target={target}")

    monitor_warnings: list[str] = []
    env: dict[str, str] = {}
    monitor: PipelineMonitor | None = None
    monitor_lifecycle = None
    execution_errors: list[str] = []
    stopped = False

    def check_boundary():
        if run_control is not None:
            run_control.check_start()
        if check_cancelled is not None:
            check_cancelled()

    try:
        check_boundary()
        if geometry_source is not None:
            if run_optimization:
                raise ValueError("已有几何不能与重新优化同时执行")
            result.design = TurbineDesignResult(
                status="success",
                message="使用明确的已有几何，不调用设计/评估模型",
                target=dict(target),
                selected_params_66d=[],
                predicted_performance={},
                generated_count=0,
            )
        elif initial_params_66d is None:
            result.design = run_turbine_design_stage(
                target=target,
                output_dir=run_context.design_dir,
                settings=active_design_settings,
                run_ranking=run_ranking,
            )
        else:
            normalized, _ = coerce_parameter_matrix(initial_params_66d)
            selected_params = normalized[0].astype(float).tolist()
            prediction = predict_performance_from_params(
                selected_params,
                settings=active_design_settings,
            )
            result.design = TurbineDesignResult(
                status="success",
                message="using the selected session turbine design",
                target=dict(target),
                selected_params_66d=selected_params,
                predicted_performance=dict(prediction),
                generated_count=1,
            )
        if not result.design.success:
            raise RuntimeError(result.design.message or "turbine Design failed")

        check_boundary()
        if run_optimization:
            result.optimization = run_turbine_optimization_stage(
                design_result=result.design,
                target=target,
                output_dir=run_context.optimization_dir,
                settings=active_optimization_settings,
            )
            if not result.optimization.success:
                raise RuntimeError(
                    result.optimization.message or "turbine Optimization failed"
                )

        selected = result.optimization or result.design
        result.selected_params_66d = list(selected.selected_params_66d)
        result.predicted_performance = dict(
            selected.predicted_performance or {}
        )
        result.warnings = list(
            dict.fromkeys(
                [
                    *result.design.warnings,
                    *(result.optimization.warnings if result.optimization else []),
                    *monitor_warnings,
                ]
            )
        )
        if not run_geometry:
            result.status = "success"
            result.message = "turbine design chain completed"
            return result

        check_boundary()
        _notify_progress(progress_callback, "geometry_start")
        final_parameters = run_context.geometry_input_dir / "design_table.csv"
        if geometry_source is not None:
            result.geometry = _copy_existing_geometry(geometry_source, run_context)
        else:
            result.selected_parameters_csv = _write_final_parameters_csv(
                final_parameters,
                result.selected_params_66d,
                target,
            )
            result.geometry = run_geometry_stage(
                result.selected_parameters_csv,
                run_dir,
                settings=settings,
                run_id=normalized_case_id,
            )
        geometry_ids = tuple(result.geometry.downstream_case_ids)
        if (
            len(geometry_ids) != 1
            and result.optimization is not None
            and result.design.selected_params_66d
            and result.design.selected_params_66d != result.selected_params_66d
        ):
            result.warnings = list(
                dict.fromkeys(
                    [
                        *result.design.warnings,
                        *monitor_warnings,
                        "optimized turbine design did not pass the mandatory geometry "
                        "quality gates; using the target-driven generated candidate",
                    ]
                )
            )
            _preserve_rejected_geometry_evidence(run_context)
            _reset_geometry_stage(run_context)
            result.selected_params_66d = list(result.design.selected_params_66d)
            result.predicted_performance = dict(
                result.design.predicted_performance or {}
            )
            result.selected_parameters_csv = _write_final_parameters_csv(
                final_parameters,
                result.selected_params_66d,
                target,
            )
            result.geometry = run_geometry_stage(
                result.selected_parameters_csv,
                run_dir,
                settings=settings,
                run_id=normalized_case_id,
            )
            geometry_ids = tuple(result.geometry.downstream_case_ids)
        if len(geometry_ids) != 1:
            raise RuntimeError(
                "formal turbine geometry did not produce one quality-approved case"
            )
        geometry_case_id = geometry_ids[0]
        _notify_progress(
            progress_callback,
            "geometry_complete",
            geometry_case_id=geometry_case_id,
        )

        if not (run_cfd_design_point or run_characteristic):
            result.status = "success"
            result.message = "turbine geometry chain completed"
            return result

        check_boundary()
        _notify_progress(progress_callback, "mesh_start")
        resources = load_resource_bundle(settings=settings)
        result.mesh = run_mesh_stage(
            run_dir,
            settings=settings,
            resources=resources,
        )
        mesh_summary = next(
            (
                item
                for item in result.mesh.manifest.cases
                if item.case_id == geometry_case_id
            ),
            None,
        )
        if mesh_summary is None or mesh_summary.status != "completed":
            raise RuntimeError("formal turbine mesh did not complete")
        _notify_progress(
            progress_callback,
            "mesh_complete",
            geometry_case_id=geometry_case_id,
        )

        boundary_defaults = read_turbine_design_boundary_conditions(
            settings, resources.cfx_template
        )
        design_speed = float(
            rotation_speed_rpm or boundary_defaults["rotation_speed_rpm"]
        )
        design_pressure = float(
            outlet_static_pressure_pa
            or boundary_defaults["outlet_static_pressure_pa"]
        )
        inlet_temperature = float(
            inlet_total_temperature_k
            or boundary_defaults["inlet_total_temperature_k"]
        )
        inlet_pressure = float(
            inlet_total_pressure_pa or boundary_defaults["inlet_total_pressure_pa"]
        )
        matrix = build_turbine_condition_matrix(
            geometry_case_id,
            design_rotation_speed_rpm=design_speed,
            design_outlet_static_pressure_pa=design_pressure,
            inlet_total_temperature_k=inlet_temperature,
            inlet_total_pressure_pa=inlet_pressure,
            speed_percents=settings.characteristic_speed_percents,
            outlet_pressure_offsets_pa=(
                settings.characteristic_pressure_offsets_pa
            ),
        )
        requested = tuple(
            condition
            for condition in matrix
            if (
                condition.is_design_point and run_cfd_design_point
            )
            or (
                not condition.is_design_point and run_characteristic
            )
        )
        if not requested:
            raise RuntimeError("no turbine CFD conditions are enabled")

        env = read_project_env()
        # EngineAgent owns monitoring in its unified Web UI.  Keep the source
        # pipeline's monitor client as a no-op adapter instead of launching a
        # second HTTP service or browser window.
        env["ENGINE_AGENT_TURBINE_MONITOR_AUTO_START"] = "false"
        env["ENGINE_AGENT_TURBINE_MONITOR_OPEN_BROWSER"] = "false"
        monitor_lifecycle = start_dashboard_lifecycle(
            env,
            machine_type="turbine",
            run_id=normalized_case_id,
            base_dir=Path(settings.runs_root).resolve().parent,
            machine_mondata_executable=settings.cfx_mondata_executable,
            solver_executable=settings.cfx_solver_executable,
            warning_callback=monitor_warnings.append,
        )
        monitor = PipelineMonitor(
            monitor_lifecycle.client,
            machine_type="turbine",
            run_id=normalized_case_id,
            geometry_case_id=geometry_case_id,
            run_root=run_dir,
            warning_callback=monitor_warnings.append,
            on_first_case_start=monitor_lifecycle.open_browser_once,
            run_metadata={"target": target},
        )

        _notify_progress(progress_callback, "cfx_pre_start")
        check_boundary()
        result.cfx_pre = _prepare_cfx_pairs(
            run_dir,
            geometry_case_id,
            requested,
            result.mesh.manifest_path,
            settings,
            resources,
        )
        cfx_by_pair = {
            (item.case_id, item.condition_id): item
            for item in result.cfx_pre.manifest.conditions
        }
        _notify_progress(
            progress_callback,
            "cfx_pre_complete",
            condition_count=len(requested),
        )

        accepted_pool: list[tuple[Any, Any, Path]] = []
        reference_units: dict[str, str | None] | None = None
        condition_rows: list[dict[str, Any]] = []
        for condition in requested:
            try:
                check_boundary()
            except ExecutionCancelled:
                stopped = True
            if stopped:
                item = TurbineConditionResult(
                    condition=condition, execution_status="stopped", message="未启动：后续工况已停止"
                )
                result.conditions.append(item)
                condition_rows.append(_condition_row(item, run_dir))
                continue
            cfx_summary = cfx_by_pair.get(condition.pair_id)
            condition_result = TurbineConditionResult(
                condition=condition,
                cfx_pre=cfx_summary,
            )
            result.conditions.append(condition_result)
            if cfx_summary is None or cfx_summary.status != "completed":
                condition_result.execution_status = "error"
                condition_result.message = "CFX-Pre did not complete"
                execution_errors.append(
                    f"{condition.condition_id}: CFX-Pre did not complete"
                )
                condition_rows.append(_condition_row(condition_result, run_dir))
                continue

            initial = _nearest_initial_field(condition, accepted_pool, run_dir)
            condition_result.initial_field = initial
            solver_paths = _expected_solver_case_paths(
                run_dir, condition, cfx_summary.definition_path
            )
            monitor.register_case(
                condition.condition_id,
                stage="design_point" if condition.is_design_point else "characteristic",
                label=condition.condition_id,
                status="pending",
                paths={
                    "def_file": run_dir / cfx_summary.definition_path,
                    **solver_paths,
                },
                operating_condition=condition.model_dump(mode="json"),
                performance_enabled=True,
            )
            monitor.start_case(
                condition.condition_id,
                message="CFX Solver running",
            )
            _notify_progress(
                progress_callback,
                "solve_start",
                condition_id=condition.condition_id,
                is_design_point=bool(condition.is_design_point),
                out_file=str(solver_paths["out_file"]),
                res_file=str(solver_paths["res_file"]),
                performance_source=str(solver_paths["performance_source"]),
                definition_file=str(run_dir / cfx_summary.definition_path),
            )
            if run_control is not None:
                run_control.activate(condition.condition_id, solver_paths["performance_source"])
            try:
                options = {}
                if run_control is not None:
                    options["process_runner"] = partial(
                        run_external_process,
                        on_poll=run_control.deliver_stop,
                        start_lock=run_control.lock,
                        check_start=run_control.check_start,
                    )
                solver_result, solver_summary = _solve_condition(
                    run_dir, condition, initial, result.cfx_pre.manifest_path, settings, **options
                )
            finally:
                if run_control is not None:
                    run_control.clear_active()
            try:
                check_boundary()
            except ExecutionCancelled:
                stopped = True
            if stopped:
                condition_result.solver = solver_summary
                condition_result.execution_status = "stopped"
                condition_result.message = "当前工况已结束；后续步骤与工况不再启动"
                condition_rows.append(_condition_row(condition_result, run_dir))
                continue
            condition_result.solver = solver_summary
            _notify_progress(
                progress_callback,
                "solve_complete",
                condition_id=condition.condition_id,
                is_design_point=bool(condition.is_design_point),
                status=(
                    "success"
                    if solver_summary is not None
                    and solver_summary.status == "completed"
                    else "error"
                ),
                out_file=str(solver_paths["out_file"]),
                res_file=str(solver_paths["res_file"]),
            )
            try:
                terminal_evidence = publish_final_evidence(
                    out_file=solver_paths["out_file"],
                    res_file=solver_paths["res_file"],
                    output_dir=solver_paths["out_file"].parent,
                    shared_mondata_executable=(
                        env.get("ENGINE_AGENT_TURBINE_MONITOR_CFX_MONDATA_EXE") or None
                    ),
                    machine_mondata_executable=settings.cfx_mondata_executable,
                    solver_executable=settings.cfx_solver_executable,
                    command_timeout_seconds=_positive_env_number(
                        env, "ENGINE_AGENT_TURBINE_MONITOR_COMMAND_TIMEOUT_SECONDS", 30.0
                    ),
                    plot_dpi=int(
                        _positive_env_number(env, "ENGINE_AGENT_TURBINE_MONITOR_PLOT_DPI", 150.0)
                    ),
                    base_dir=Path(settings.runs_root).resolve().parent,
                )
            except Exception as exc:
                terminal_evidence = FinalEvidence(
                    stability="uncertain",
                    warnings=[
                        "terminal evidence publication failed: "
                        + (str(exc) or exc.__class__.__name__)
                    ],
                )
            condition_result.terminal_evidence = terminal_evidence
            condition_result.monitor_records = list(terminal_evidence.monitor_records)
            result.warnings.extend(terminal_evidence.warnings)
            try:
                solver_result = attach_solver_evidence(
                    solver_result,
                    case_id=condition.geometry_case_id,
                    condition_id=condition.condition_id,
                    evidence=terminal_evidence,
                )
            except Exception as exc:
                result.warnings.append(
                    "solver evidence manifest was not updated: "
                    + (str(exc) or exc.__class__.__name__)
                )
            solver_summary = next(
                (
                    item
                    for item in solver_result.manifest.cases
                    if item.pair_id == condition.pair_id
                ),
                solver_summary,
            )
            condition_result.solver = solver_summary
            if solver_summary is None or solver_summary.status != "completed":
                condition_result.execution_status = "error"
                condition_result.message = "Solver did not complete"
                execution_errors.append(
                    f"{condition.condition_id}: Solver did not complete"
                )
                monitor.update_case(
                    condition.condition_id,
                    status="error",
                    message=condition_result.message,
                    paths=solver_paths,
                )
                condition_rows.append(_condition_row(condition_result, run_dir))
                continue

            _notify_progress(
                progress_callback,
                "postprocess_start",
                condition_id=condition.condition_id,
                is_design_point=bool(condition.is_design_point),
            )
            post_result, post_manifest = _postprocess_condition(
                run_dir,
                solver_result.manifest,
                condition,
                settings,
                resources,
            )
            result.postprocess.append(post_result)
            condition_result.postprocess = post_manifest
            _notify_progress(
                progress_callback,
                "postprocess_complete",
                condition_id=condition.condition_id,
                is_design_point=bool(condition.is_design_point),
                status=(
                    "success"
                    if post_manifest is not None and post_manifest.status == "success"
                    else "error"
                ),
            )
            if post_manifest is None or post_manifest.status != "success":
                condition_result.execution_status = "error"
                condition_result.message = "CFD-Post did not complete"
                execution_errors.append(
                    f"{condition.condition_id}: CFD-Post did not complete"
                )
                monitor.update_case(
                    condition.condition_id,
                    status="error",
                    message=condition_result.message,
                    paths=solver_paths,
                )
                condition_rows.append(_condition_row(condition_result, run_dir))
                continue
            ordered_metrics, ordered_units = _ordered_p001_result(post_manifest)
            if any(
                not math.isfinite(float(value))
                for value in ordered_metrics.values()
            ):
                raise RuntimeError("P001 result table contains a non-finite value")
            if reference_units is None:
                reference_units = ordered_units
            elif ordered_units != reference_units:
                raise RuntimeError("P001 result units differ across turbine conditions")

            condition_result.performance = ordered_metrics
            monitor.update_case(
                condition.condition_id,
                status="success",
                message="Solver and CFD-Post completed",
                paths={
                    **solver_paths,
                    "postprocess_file": run_dir / post_manifest.raw_table_path,
                },
                performance=condition_result.performance,
            )
            condition_result.convergence_assessment = (
                assess_turbine_cfd_convergence(
                    condition_result.performance,
                    solver_completed=True,
                    artifacts_complete=True,
                    final_max_rms=terminal_evidence.final_max_rms,
                    monitor_records=terminal_evidence.monitor_records,
                    rms_max=settings.convergence_rms_max,
                    mass_imbalance_rel_max=settings.mass_imbalance_rel_max,
                    trend_window=settings.performance_stability_window,
                    mass_flow_rel_trend_max=settings.mass_flow_rel_trend_max,
                    expansion_ratio_rel_trend_max=(
                        settings.expansion_ratio_rel_trend_max
                    ),
                    efficiency_abs_trend_max=settings.efficiency_abs_trend_max,
                )
            )
            if condition.is_design_point:
                condition_result.target_assessment = assess_turbine_cfd_target(
                    condition_result.performance,
                    target_mass_flow=target["mass_flow"],
                    target_expansion_ratio=target["expansion_ratio"],
                    target_efficiency=target["efficiency"],
                    mass_flow_tolerance=settings.target_mass_flow_tolerance,
                    expansion_ratio_tolerance=(
                        settings.target_expansion_ratio_tolerance
                    ),
                )
            condition_result.accepted = composite_condition_acceptance(
                convergence_passed=(
                    condition_result.convergence_assessment.passed
                ),
                is_design_point=condition.is_design_point,
                target_passed=(
                    condition_result.target_assessment.passed
                    if condition_result.target_assessment is not None
                    else None
                ),
            )
            reasons = [
                assessment.failure_reason
                for assessment in (
                    condition_result.convergence_assessment,
                    condition_result.target_assessment,
                )
                if assessment is not None
                and not assessment.passed
                and assessment.failure_reason
            ]
            condition_result.rejection_reason = "; ".join(reasons) or None
            condition_result.execution_status = "success"
            condition_result.message = (
                "accepted" if condition_result.accepted else "rejected"
            )
            assessment_path = _write_condition_assessment(
                run_dir, condition_result
            )
            monitor.submit_assessment_bundle(
                condition.condition_id,
                assessment={
                    "convergence": condition_result.convergence_assessment,
                    "target": condition_result.target_assessment,
                },
                accepted=condition_result.accepted,
                rejection_reason=condition_result.rejection_reason,
            )
            if condition_result.accepted:
                accepted_pool.append((condition, solver_summary, assessment_path))
            else:
                result.warnings.append(
                    f"{condition.condition_id} rejected: "
                    f"{condition_result.rejection_reason or 'acceptance not met'}"
                )
            condition_rows.append(_condition_row(condition_result, run_dir))

        if run_characteristic:
            outputs = publish_turbine_condition_results(run_dir, condition_rows)
            result.condition_status_csv = outputs.condition_status_path
            result.characteristic_csv = outputs.characteristic.csv_path
            result.characteristic_png = outputs.characteristic.png_path
            accepted_count = outputs.accepted_count
            condition_count = outputs.condition_count
        else:
            result.condition_status_csv = _write_condition_status_only(
                run_context.case_status_path, condition_rows
            )
            accepted_count = sum(bool(row.get("accepted")) for row in condition_rows)
            condition_count = len(condition_rows)
        result.cfd_design_point = next(
            (
                item for item in result.conditions if item.condition.is_design_point
            ),
            None,
        )
        if accepted_count == 0 and not execution_errors:
            result.warnings.append(
                "accepted_count=0; execution completed and empty characteristic "
                "artifacts were retained"
            )
        result.warnings = list(dict.fromkeys([*result.warnings, *monitor_warnings]))
        result.status = "stopped" if stopped else "error" if execution_errors else "success"
        result.message = (
            "turbine pipeline stopped; retained completed conditions and diagnostics"
            if stopped
            else (
                "; ".join(execution_errors)
                if execution_errors
                else ("turbine pipeline completed; " f"accepted={accepted_count}/{condition_count}")
            )
        )
        return result
    except ExecutionCancelled as exc:
        result.status = "stopped"
        result.message = str(exc)
        return result
    except Exception as exc:
        result.status = "error"
        result.message = str(exc) or exc.__class__.__name__
        result.warnings = list(dict.fromkeys([*result.warnings, *monitor_warnings]))
        return result
    finally:
        logger.message(
            f"pipeline finished: status={result.status}; message={result.message}",
            level="INFO" if result.success else "ERROR",
        )
        if monitor is not None:
            try:
                monitor_warnings.extend(
                    _dashboard_sampling_warnings(monitor.snapshot())
                )
            except Exception as exc:
                monitor_warnings.append(
                    "EngineAgent monitor sampling status could not be inspected: "
                    + (str(exc) or exc.__class__.__name__)
                )
            try:
                monitor.final_status = result.status
                monitor.final_message = result.message
                monitor.final_summary = {"warnings": result.warnings}
                monitor.stop()
            except Exception as exc:
                monitor_warnings.append(
                    "EngineAgent monitor run finalization failed: "
                    + (str(exc) or exc.__class__.__name__)
                )
        try:
            if monitor_lifecycle is not None:
                monitor_lifecycle.close()
        except Exception as exc:
            monitor_warnings.append(
                "EngineAgent monitor lifecycle cleanup failed: "
                + (str(exc) or exc.__class__.__name__)
            )
        finally:
            result.warnings = list(
                dict.fromkeys([*result.warnings, *monitor_warnings])
            )


def _dashboard_sampling_warnings(payload: Mapping[str, Any]) -> list[str]:
    snapshot = payload.get("snapshot") if isinstance(payload, Mapping) else None
    if not isinstance(snapshot, Mapping):
        return []
    warnings: list[str] = []
    for run in snapshot.get("runs", []):
        for case in run.get("cases", []):
            performance = case.get("performance") or {}
            status = str(performance.get("status") or "").casefold()
            if status not in {"error", "stale", "disabled"}:
                continue
            identity = case.get("condition_id") or "unknown"
            detail = str(performance.get("error") or "").strip()
            warnings.append(
                f"Dashboard sampling for {identity} ended with {status}"
                + (f": {detail}" if detail else "")
            )
    return warnings


def _reset_formal_case(run_dir: Path) -> None:
    """Clear only managed stage outputs so a same-ID run starts from scratch."""

    root = run_dir.resolve()
    compressor_markers = (
        root / "design" / "selected_candidate_22d.json",
        root / "geometry" / "input" / "selected_params_22d.json",
    )
    if any(path.is_file() for path in compressor_markers):
        raise ValueError(
            f"case_id {root.name!r} already belongs to a compressor run"
        )
    for name in (
        "design",
        "optimization",
        "geometry",
        "cfd",
        "logs",
    ):
        path = root / name
        if path.is_dir():
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError(f"refusing to clear unsafe stage directory: {path}")
            shutil.rmtree(path)


def _preserve_rejected_geometry_evidence(run_context: RunContext) -> None:
    """Keep the failed optimized-shape checks beside the optimization evidence."""

    evidence = {
        "quality_2d.json": "rejected_geometry_quality_2d.json",
        "geometry_stage_manifest.json": "rejected_geometry_stage_manifest.json",
        "geometry_cases.csv": "rejected_geometry_cases.csv",
    }
    for source_name, target_name in evidence.items():
        source = run_context.geometry_dir / source_name
        if source.is_file():
            shutil.copy2(source, run_context.optimization_dir / target_name)


def _reset_geometry_stage(run_context: RunContext) -> None:
    """Clear only this run's rejected geometry before the approved fallback."""

    root = run_context.root.resolve()
    geometry_dir = run_context.geometry_dir
    if geometry_dir.is_dir():
        if geometry_dir.is_symlink() or not geometry_dir.resolve().is_relative_to(root):
            raise ValueError(
                f"refusing to clear unsafe geometry directory: {geometry_dir}"
            )
        shutil.rmtree(geometry_dir)
    run_context.ensure_layout()


def _write_final_parameters_csv(
    path: Path,
    params_66d: list[float],
    target: Mapping[str, float],
) -> Path:
    space = load_parameter_space()
    row = design_table_row("FINAL_66D", params_66d, target=target, space=space)
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=tuple(row), lineterminator="\n")
    writer.writeheader()
    writer.writerow(row)
    atomic_write_text(path, stream.getvalue())
    return path


def _design_condition_defaults(
    settings: PipelineSettings,
    cfx_template: Path,
) -> tuple[float, float]:
    ccl_files = tuple(Path(cfx_template).glob("*.ccl"))
    if len(ccl_files) != 1:
        raise ValueError("C002 must contain exactly one design CCL")
    text = ccl_files[0].read_text(encoding="utf-8-sig")
    speed = settings.design_rotation_speed_rpm or _ccl_scalar(
        text, "BCRotSpeed", {"revmin^-1": 1.0, "rpm": 1.0}
    )
    pressure = settings.design_outlet_static_pressure_pa or _ccl_scalar(
        text, "BCPsOut", {"pa": 1.0, "kpa": 1000.0, "atm": 101325.0}
    )
    return float(speed), float(pressure)


def read_turbine_design_boundary_conditions(
    settings: PipelineSettings,
    cfx_template: str | Path,
) -> dict[str, float]:
    """Read the effective design-point boundary conditions from the active CCL."""

    template = Path(cfx_template)
    ccl_files = tuple(template.glob("*.ccl"))
    if len(ccl_files) != 1:
        raise ValueError("C002 must contain exactly one design CCL")
    text = ccl_files[0].read_text(encoding="utf-8-sig")
    return {
        "inlet_total_temperature_k": _ccl_scalar(text, "BCTtIn", {"k": 1.0}),
        "inlet_total_pressure_pa": _ccl_scalar(
            text, "BCPtIn", {"pa": 1.0, "kpa": 1000.0, "atm": 101325.0}
        ),
        "outlet_static_pressure_pa": float(
            settings.design_outlet_static_pressure_pa
            or _ccl_scalar(
                text, "BCPsOut", {"pa": 1.0, "kpa": 1000.0, "atm": 101325.0}
            )
        ),
        "rotation_speed_rpm": float(
            settings.design_rotation_speed_rpm
            or _ccl_scalar(text, "BCRotSpeed", {"revmin^-1": 1.0, "rpm": 1.0})
        ),
    }


def _ccl_scalar(text: str, name: str, units: Mapping[str, float]) -> float:
    match = re.search(
        rf"(?m)^\s*{re.escape(name)}\s*=\s*"
        r"(?P<value>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)"
        r"\s*\[(?P<unit>[^\]]+)\]",
        text,
    )
    if match is None:
        raise ValueError(f"C002 design expression is missing: {name}")
    token = re.sub(r"\s+", "", match.group("unit").casefold())
    if token not in units:
        raise ValueError(f"unsupported C002 unit for {name}: {match.group('unit')}")
    value = float(match.group("value")) * units[token]
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"C002 design expression is invalid: {name}")
    return value


def _condition_output_relative(condition: Any) -> str:
    if condition.is_design_point:
        return "cfd/solve/design_point"
    return f"cfd/characteristic/cases/{condition.condition_id}"


def _postprocess_output_relative(condition_id: str) -> str:
    if condition_id == "design":
        return "cfd/post"
    return f"cfd/characteristic/cases/{condition_id}"


def _expected_solver_case_paths(
    run_dir: Path,
    condition: Any,
    definition_relative: str,
) -> dict[str, Path]:
    output_dir = run_dir.joinpath(*Path(_condition_output_relative(condition)).parts)
    prefix = f"{Path(definition_relative).stem}_001"
    return {
        "out_file": output_dir / f"{prefix}.out",
        "res_file": output_dir / f"{prefix}.res",
        "performance_source": output_dir / f"{prefix}.dir",
        **expected_evidence_paths(output_dir),
    }


def _ordered_p001_result(
    manifest: Any,
) -> tuple[dict[str, float], dict[str, str | None]]:
    metrics = dict(manifest.metrics)
    units = dict(manifest.units)
    if set(metrics) != set(P001_RESULT_NAMES) or set(units) != set(P001_RESULT_NAMES):
        raise RuntimeError("P001 result names differ from the contract")
    return (
        {name: float(metrics[name]) for name in P001_RESULT_NAMES},
        {name: units[name] for name in P001_RESULT_NAMES},
    )


def _prepare_cfx_pairs(
    run_dir: Path,
    geometry_case_id: str,
    conditions: tuple[Any, ...],
    mesh_manifest_path: Path,
    settings: PipelineSettings,
    resources: Any,
) -> Any:
    if settings.cfx_pre_executable is None:
        raise ValueError("ENGINE_AGENT_TURBINE_CFX_PRE_EXECUTABLE is not configured")
    profile = build_cfx_profile(
        resources.cfx_template,
        package_id=resources.cfx_template_id,
    )
    profile = profile.model_copy(
        update={
            "execution": profile.execution.model_copy(
                update={"timeout_seconds": settings.cfx_pre_timeout_seconds}
            )
        }
    )
    return run_cfx_stage(
        CFXStageRequest(
            executable=settings.cfx_pre_executable,
            batch_root=run_dir,
            inventory_case_ids=(geometry_case_id,),
            source_manifest=mesh_manifest_path,
            pairs=tuple(
                CFXPairRequest(
                    case_id=geometry_case_id,
                    condition_id=condition.condition_id,
                    operating_condition=condition.to_cfx_overrides(
                        minimum_iterations=min(
                            settings.minimum_iterations,
                            settings.maximum_iterations,
                        ),
                        maximum_iterations=settings.maximum_iterations
                    ),
                    output_dir=_condition_output_relative(condition),
                )
                for condition in conditions
            ),
            template_root=resources.cfx_template,
            profile=profile,
            worker_count=settings.cfx_pre_worker_count,
            stage_dir="cfd/mesh/cfx",
        )
    )


def _solve_condition(
    run_dir: Path,
    condition: Any,
    initial_field: SolverInitialField | None,
    cfx_manifest_path: Path,
    settings: PipelineSettings,
    *,
    process_runner=None,
) -> tuple[Any, Any | None]:
    if settings.cfx_solver_executable is None:
        raise ValueError("ENGINE_AGENT_TURBINE_CFX_SOLVER_EXECUTABLE is not configured")
    result = run_cfd_solver_stage(
        SolverStageRequest(
            executable=settings.cfx_solver_executable,
            cfx_stop_executable=settings.cfx_stop_executable,
            run_root=run_dir,
            source_manifest=cfx_manifest_path,
            pairs=(
                SolverPairRequest(
                    case_id=condition.geometry_case_id,
                    condition_id=condition.condition_id,
                    initial_field=initial_field,
                    output_dir=_condition_output_relative(condition),
                ),
            ),
            worker_count=1,
            partition_count=settings.solver_partitions,
            timeout_seconds=settings.solver_timeout_seconds,
        ),
        **({"process_runner": process_runner} if process_runner is not None else {}),
    )
    summary = next(
        (item for item in result.manifest.cases if item.pair_id == condition.pair_id),
        None,
    )
    return result, summary


def _postprocess_condition(
    run_dir: Path,
    solver_manifest: Any,
    condition: Any,
    settings: PipelineSettings,
    resources: Any,
) -> tuple[Any, Any | None]:
    if settings.cfdpost_executable is None:
        raise ValueError("ENGINE_AGENT_TURBINE_CFDPOST_EXECUTABLE is not configured")
    records = postprocess_inputs_from_solver_manifest(run_dir, solver_manifest)
    if sum(item.pair_id == condition.pair_id for item in records) != 1:
        raise ValueError("completed Solver pair has no unique CFD-Post input")
    result = run_postprocess_batch(
        PostprocessBatchRequest(
            run_root=run_dir,
            output_root=run_dir / "cfd" / "post",
            state_file=resources.cfdpost_template,
            cfdpost_executable=settings.cfdpost_executable,
            worker_count=1,
            timeout_seconds=settings.postprocess_timeout_seconds,
            expected_metric_count=len(P001_RESULT_NAMES),
            expected_metric_names=P001_RESULT_NAMES,
            required_metric_names=CORE_RESULT_NAMES,
            pair_output_dirs={
                record.pair_id: _postprocess_output_relative(record.condition_id)
                for record in records
            },
        ),
        records,
    )
    manifest = next(
        (item for item in result.case_manifests if item.pair_id == condition.pair_id),
        None,
    )
    return result, manifest


def _nearest_initial_field(
    target: Any,
    accepted_pool: list[tuple[Any, Any, Path]],
    run_dir: Path,
) -> SolverInitialField | None:
    if not accepted_pool:
        return None
    ranked = sorted(
        enumerate(accepted_pool),
        key=lambda item: (
            0
            if math.isclose(
                item[1][0].speed_percent, target.speed_percent, abs_tol=1e-9
            )
            else 1,
            abs(
                item[1][0].outlet_static_pressure_pa
                - target.outlet_static_pressure_pa
            ),
            item[0],
        ),
    )
    source_condition, summary, evidence_path = ranked[0][1]
    if summary.result_path is None or summary.attempt_id is None:
        return None
    result_path = (run_dir / summary.result_path).resolve()
    if not result_path.is_file() or not result_path.is_relative_to(run_dir.resolve()):
        return None
    return SolverInitialField(
        result_path=result_path.relative_to(run_dir.resolve()).as_posix(),
        source_case_id=source_condition.geometry_case_id,
        source_condition_id=source_condition.condition_id,
        source_attempt_id=summary.attempt_id,
        acceptance_evidence_path=evidence_path.relative_to(run_dir).as_posix(),
    )


def _write_condition_assessment(
    run_dir: Path, result: TurbineConditionResult
) -> Path:
    relative = _condition_output_relative(result.condition)
    path = run_dir.joinpath(*Path(relative).parts) / "assessment.json"
    evidence = result.terminal_evidence
    atomic_write_json(
        path,
        {
            "schema_version": "engine_agent.turbine_assessment.v3",
            "condition_id": result.condition.condition_id,
            "accepted": result.accepted,
            "rejection_reason": result.rejection_reason,
            "convergence": asdict(result.convergence_assessment),
            "target": (
                asdict(result.target_assessment)
                if result.target_assessment is not None
                else None
            ),
            "terminal_evidence": (
                {
                    "convergence_csv": _relative_evidence_path(
                        evidence.convergence_csv, run_dir
                    ),
                    "convergence_png": _relative_evidence_path(
                        evidence.convergence_png, run_dir
                    ),
                    "performance_history_csv": _relative_evidence_path(
                        evidence.performance_history_csv, run_dir
                    ),
                    "performance_history_png": _relative_evidence_path(
                        evidence.performance_history_png, run_dir
                    ),
                    "final_max_rms": evidence.final_max_rms,
                    "mass_imbalance_rel": evidence.mass_imbalance_rel,
                    "stability": _performance_stability_status(result),
                    "warnings": list(evidence.warnings),
                }
                if evidence is not None
                else None
            ),
        },
    )
    return path


def _condition_row(result: TurbineConditionResult, run_dir: Path) -> dict[str, Any]:
    condition = result.condition
    solver = result.solver
    post = result.postprocess
    initial = result.initial_field
    evidence = result.terminal_evidence
    convergence = result.convergence_assessment
    return {
        "condition_id": condition.condition_id,
        "execution_status": result.execution_status,
        "is_design_point": condition.is_design_point,
        "speed_percent": condition.speed_percent,
        "rotation_speed_rpm": condition.rotation_speed_rpm,
        "outlet_pressure_offset_pa": condition.outlet_pressure_offset_pa,
        "outlet_static_pressure_pa": condition.outlet_static_pressure_pa,
        "cfx_pre_status": getattr(result.cfx_pre, "status", "failed"),
        "solver_status": getattr(solver, "status", "failed"),
        "postprocess_status": getattr(post, "status", "failed"),
        "initial_condition_id": getattr(initial, "source_condition_id", "") or "",
        "initial_result_path": getattr(initial, "result_path", "") or "",
        "convergence_passed": bool(
            result.convergence_assessment and result.convergence_assessment.passed
        ),
        "target_passed": (
            result.target_assessment.passed
            if result.target_assessment is not None
            else ""
        ),
        "accepted": result.accepted,
        "rejection_reason": result.rejection_reason or result.message,
        "result_path": getattr(solver, "result_path", "") or "",
        "output_path": getattr(solver, "output_path", "") or "",
        "convergence_csv": _relative_evidence_path(
            getattr(evidence, "convergence_csv", None), run_dir
        ),
        "convergence_png": _relative_evidence_path(
            getattr(evidence, "convergence_png", None), run_dir
        ),
        "performance_history_csv": _relative_evidence_path(
            getattr(evidence, "performance_history_csv", None), run_dir
        ),
        "performance_history_png": _relative_evidence_path(
            getattr(evidence, "performance_history_png", None), run_dir
        ),
        "final_max_rms": (
            convergence.final_max_rms if convergence is not None else ""
        ),
        "mass_imbalance_rel": (
            convergence.mass_imbalance_rel if convergence is not None else ""
        ),
        "performance_stability_status": _performance_stability_status(result),
        "postprocess_path": getattr(post, "raw_table_path", "") or "",
        "mass_flow": result.performance.get("massflow", ""),
        "expansion_ratio": result.performance.get("ExpRatio", ""),
        "efficiency": result.performance.get("isEff", ""),
    }


def _performance_stability_status(result: TurbineConditionResult) -> str:
    evidence = result.terminal_evidence
    if evidence is None or evidence.stability == "uncertain":
        return "uncertain"
    assessment = result.convergence_assessment
    stability = assessment.performance_stability if assessment is not None else None
    if stability is None:
        return "uncertain"
    return "stable" if stability.passed else "unstable"


def _relative_evidence_path(path: Path | None, run_dir: Path) -> str:
    if path is None:
        return ""
    return path.resolve().relative_to(run_dir.resolve()).as_posix()


def _write_condition_status_only(
    path: Path, rows: list[dict[str, Any]]
) -> Path:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=TURBINE_CONDITION_STATUS_FIELDS,
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(
        {
            field: row.get(field, "")
            for field in TURBINE_CONDITION_STATUS_FIELDS
        }
        for row in rows
    )
    atomic_write_text(path, stream.getvalue())
    return path


def _positive_env_number(
    env: Mapping[str, str], key: str, default: float
) -> float:
    raw = env.get(key)
    try:
        value = float(raw) if raw is not None and raw.strip() else float(default)
    except (TypeError, ValueError):
        return float(default)
    return value if math.isfinite(value) and value > 0.0 else float(default)


__all__ = ["TurbinePipelineResult", "run_turbine_pipeline"]
