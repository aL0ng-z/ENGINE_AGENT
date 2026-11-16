"""燃烧室固定设计点 Fluent 仿真用例（PLAN.md Phase 11B）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from engine_agent.core.provenance import source_metadata
from engine_agent.engineering.combustion.adapters.outbound.process import (
    FluentProcessScope,
    FluentStopped,
)

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionSimulationInput,
)
from engine_agent.engineering.combustion.common import CaseSpec, ProjectPaths
from engine_agent.engineering.combustion.domain.flow_contract import (
    COMPONENT_ID,
    _with_full_annulus_flow_display,
)
from engine_agent.engineering.combustion.fluent_runner import (
    prepare_cases,
    run_case,
)
from engine_agent.engineering.combustion.runtime import CombustionRuntime
from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _simulation_paths(runtime: CombustionRuntime, bundle_dir: Path) -> ProjectPaths:
    return ProjectPaths(
        root=runtime.paths.root,
        assets=runtime.paths.assets,
        geometry_catalog=runtime.paths.geometry_catalog,
        design_point_case=runtime.paths.design_point_case,
        design_point_data=runtime.paths.design_point_data,
        journal_template=runtime.paths.journal_template,
        design_outputs=bundle_dir / "design",
        simulation_outputs=bundle_dir / "simulation",
        output_root=bundle_dir,

    )


def _simulation_handler(
    payload: CombustionSimulationInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    settings = context.metadata.get("settings") or runtime.settings
    defaults = {
        "cores": settings.fluent_solve_cores,
        "iterations": settings.fluent_iterations,
    }
    payload = payload.model_copy(update={
        key: value for key, value in defaults.items() if key not in payload.model_fields_set
    })
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="simulation",
        scheme_index=payload.scheme_index,
        metadata={
            "analysis_type": "cfd",
            "target_task": "combustion_cfd",
            "solver": "Fluent 21.2",
            "cores": payload.cores,
            "maximum_iterations": payload.iterations,
        },
    )
    output_name = f"combustion_{run.run_id[2:]}"
    paths = _simulation_paths(runtime, run.bundle_dir)
    case = CaseSpec(
        case_id=output_name,
        geometry_id=payload.geometry_id,
        mfr_a=payload.air_mass_flow_kg_s,
        mfr_f=payload.fuel_mass_flow_kg_s,
        p0=payload.operating_pressure_pa,
        t_f=payload.fuel_temperature_k,
        t_a=payload.air_temperature_k,
        fuel_lhv=payload.fuel_lower_heating_value_j_kg,
        iterations=payload.iterations,
        out=output_name,
    )
    output_dir = paths.simulation_outputs / output_name
    processes = FluentProcessScope(runtime, run.run_id, context.check_cancelled)
    try:
        processes.check_cancelled()
        context.report(
            type="simulation_started",
            stage="simulation_start",
            progress=10,
            message=f"Fluent 21.2 燃烧室设计点求解已启动（{payload.cores} 核）",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="cfd",
            target_task="combustion_cfd",
        )
        prepared = prepare_cases(
            (case,),
            paths=paths,
            fluent_path=runtime.fluent_executable,
            cores=payload.cores,
        )[0]

        result = run_case(
            prepared,
            root=runtime.paths.root,
            popen_factory=processes.launch,
            check_cancelled=processes.check_cancelled,
            timeout_seconds=settings.fluent_solve_timeout_seconds,
            probe_timeout_seconds=settings.fluent_probe_timeout_seconds,
        )

        summary_path = output_dir / "postprocess" / "summary.json"
        performance_path = output_dir / "postprocess" / "performance.json"
        summary = (
            json.loads(summary_path.read_text(encoding="utf-8-sig"))
            if summary_path.is_file()
            else None
        )
        performance = (
            json.loads(performance_path.read_text(encoding="utf-8-sig"))
            if performance_path.is_file()
            else None
        )
        performance = _with_full_annulus_flow_display(
            performance,
            air_mass_flow_sector_kg_s=payload.air_mass_flow_kg_s,
            fuel_mass_flow_sector_kg_s=payload.fuel_mass_flow_kg_s,
        )
        core_results = all(
            any(path.is_file() and path.stat().st_size > 0 for path in output_dir.glob(pattern))
            for pattern in ("*.cas.h5", "*.dat.h5", "*.plt")
        )
        performance_status = str(result.status.get("performance_status") or "not_reported")
        invalid_reasons = list(result.status.get("performance_invalid_reasons") or [])
        if isinstance(performance, dict):
            performance_status = str(performance.get("performance_status") or performance_status)
            invalid_reasons = list(performance.get("invalid_reasons") or invalid_reasons)
        usable = bool((result.succeeded or core_results) and performance_status == "valid")
        succeeded = bool(result.succeeded and usable)
        diagnostics_available = any(path.is_file() for path in output_dir.rglob("*"))
        stopped = result.status.get("execution_status") == "stopped"
        domain_status = (
            "stopped"
            if stopped
            else "success" if succeeded else ("partial" if diagnostics_available else "error")
        )
        records = publish_component_run(
            run,
            result_name="combustion_simulation",
            domain_status=domain_status,
            include_all_files=True,
            result_metadata={
                **source_metadata("cfd" if performance else "unknown"),
                "execution_status": result.status.get("execution_status"),
                "performance_status": performance_status,
                "performance_invalid_reasons": invalid_reasons,
                "results_usable": usable,
            },
        )
        image_url = artifact_url_for_name(records, "mid_total_temperature.png")
        geometry_url = artifact_url_for_name(records, "geometry_overview.png")
        report_url = artifact_url_for_name(records, "report.html")
        if stopped:
            status = TaskStatus.STOPPED
            message = "燃烧室 Fluent 任务已停止，已生成的诊断与产物已保留。"
        elif succeeded:
            status = TaskStatus.SUCCESS
            message = f"燃烧室 {payload.iterations} 轮以内设计点仿真及后处理完成，" "结果可用。"
        elif usable:
            status = TaskStatus.PARTIAL
            message = "燃烧室求解未完成全部验收步骤，但已生成可用结果，诊断与产物已保留。"
        elif diagnostics_available:
            status = TaskStatus.PARTIAL
            message = "燃烧室性能检查未通过，性能结果不可用；已生成的诊断、图和报告已保留。"
        else:
            status = TaskStatus.ERROR
            message = "燃烧室仿真失败，未形成完整可用结果；诊断产物已保留。"
        context.report(
            type="simulation_complete" if usable else "error",
            stage="simulation_complete" if usable else "simulation_error",
            progress=100 if usable else 0,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url or geometry_url,
            analysis_type="cfd",
            performance=performance or {},
            target_task="combustion_cfd",
        )
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "geometry_id": payload.geometry_id,
                "solver": {
                    "name": "Fluent",
                    "version": "21.2",
                    "cores": payload.cores,
                },
                "iterations_requested": case.iterations,
                "results_usable": usable,
                "performance_status": performance_status,
                "performance_invalid_reasons": invalid_reasons,
                "execution_status": result.status.get("execution_status"),
                "convergence_status": (
                    summary.get("convergence_status")
                    if isinstance(summary, dict)
                    else "not_evaluated"
                ),
                "performance": performance,
                **source_metadata("cfd" if performance else "unknown"),
                "summary": summary,
                "visualization_path": image_url or geometry_url,
                "report_path": report_url,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "temperature": image_url,
                    "geometry": geometry_url,
                    "report": report_url,
                }.items()
                if value
            },
        )
    except FluentStopped as exc:
        run.manager.transition(run.run_id, "cancelled", event_type="cancelled", stage="terminal")
        return TaskResult(
            TaskStatus.STOPPED,
            message="燃烧室任务在启动求解器前已停止。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "execution_status": "stopped",
            },
        )
    except Exception as exc:
        context.report(
            type="error",
            stage="simulation_error",
            progress=0,
            message=f"燃烧室仿真失败：{exc}",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="cfd",
            target_task="combustion_cfd",
        )
        if run.bundle_dir.exists() and any(run.bundle_dir.rglob("*")):
            try:
                records = publish_component_run(
                    run,
                    result_name="combustion_simulation",
                    domain_status="error",
                    include_all_files=True,
                )
                return TaskResult(
                    TaskStatus.ERROR,
                    message=f"燃烧室仿真失败：{exc}",
                    data={
                        "component_id": COMPONENT_ID,
                        "run_id": run.run_id,
                        "error": str(exc),
                        "artifacts": artifact_payload(records),
                    },
                )
            except Exception:
                pass
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"燃烧室仿真失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
    finally:
        processes.close()
