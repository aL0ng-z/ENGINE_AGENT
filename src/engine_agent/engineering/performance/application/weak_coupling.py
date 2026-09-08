"""总体 0D 弱耦合用例（PLAN.md Phase 11A）。"""

from __future__ import annotations
from engine_agent.core.provenance import source_metadata

from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Mapping

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.performance.adapters.inbound.tool_specs import (
    OverallWeakCouplingInput,
)
from engine_agent.engineering.performance.domain.target import COMPONENT_ID
from engine_agent.engineering.performance.runtime import PerformanceRuntime
from engine_agent.engineering.performance.weak_coupling import (
    calculate_wp100_weak_coupling,
)
from engine_agent.platform.run_manager import RunManager
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _load_overall_design_result(
    manager: RunManager,
    *,
    session_id: str,
    overall_run_id: str,
    candidate_id: int,
) -> tuple[dict[str, Any], Path]:
    source_run = manager.repository.get_run(overall_run_id)
    if source_run is None:
        raise ValueError("总体设计运行不存在或已被清理")
    if source_run.get("session_id") != session_id:
        raise ValueError("总体设计运行不属于当前会话")
    if source_run.get("kind") != "performance_design":
        raise ValueError("指定运行不是总体设计运行")
    if source_run.get("status") not in {"succeeded", "recovered"}:
        raise ValueError("总体设计运行尚未成功发布")

    filename = f"candidate_{candidate_id:04d}.json"
    candidates: list[Path] = []
    for artifact in manager.repository.list_artifacts(run_id=overall_run_id):
        if artifact.get("session_id") != session_id or artifact.get("status") not in {
            "ready",
            "published",
            "available",
        }:
            continue
        try:
            verified = manager.verify_artifact_record(artifact)
        except (OSError, RuntimeError, ValueError):
            continue
        if verified.is_dir():
            candidates.extend(
                (
                    verified / filename,
                    verified / "design_details" / filename,
                    verified / "design" / "details" / filename,
                )
            )
        elif verified.name == filename:
            candidates.append(verified)

    for detail_path in candidates:
        if not detail_path.is_file() or detail_path.is_symlink():
            continue
        detail = json.loads(detail_path.read_text(encoding="utf-8"))
        if (
            not isinstance(detail, Mapping)
            or int(detail.get("candidate_id") or 0) != candidate_id
            or detail.get("status") != "success"
        ):
            continue
        result = detail.get("result")
        if isinstance(result, Mapping) and {"ref_params", "ind_vars"} <= result.keys():
            return deepcopy(dict(result)), detail_path
    raise ValueError(f"总体方案 {candidate_id} 缺少可复用的收敛设计点结果")


def _weak_coupling_handler(
    payload: OverallWeakCouplingInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    del runtime
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="weak_coupling",
        metadata={
            "source_overall_run_id": payload.overall_run_id,
            "source_candidate_id": payload.candidate_id,
            "model_mode": "weak_coupling_cfd_maps",
        },
    )
    try:
        manager = context.metadata.get("run_manager")
        if not isinstance(manager, RunManager):
            raise RuntimeError("弱耦合计算需要应用 RunManager")
        context.report(
            type="simulation_started",
            stage="weak_coupling_start",
            progress=5,
            message="正在读取总体最优方案和压气机/涡轮 100% 转速特性",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="weak_coupling",
        )
        design_result, detail_path = _load_overall_design_result(
            manager,
            session_id=context.session_id,
            overall_run_id=payload.overall_run_id,
            candidate_id=payload.candidate_id,
        )
        context.check_cancelled()
        context.report(
            type="simulation_progress",
            stage="weak_coupling_solve",
            progress=55,
            message="正在执行总体 0D 弱耦合平衡求解",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="weak_coupling",
        )
        outputs = calculate_wp100_weak_coupling(
            design_result,
            (payload.altitude_m, payload.mach, payload.shaft_speed_rpm),
            run.bundle_dir,
            control_steps=payload.control_steps,
        )
        records = publish_component_run(
            run,
            result_name="overall_weak_coupling",
            domain_status=outputs.status,
            explicit_files={
                outputs.summary_csv.name: "overall_weak_coupling_summary",
                outputs.result_json.name: "overall_weak_coupling_result",
                outputs.history_json.name: "overall_weak_coupling_history",
            },
        )
        summary_url = artifact_url_for_name(records, outputs.summary_csv.name)
        result_url = artifact_url_for_name(records, outputs.result_json.name)
        history_url = artifact_url_for_name(records, outputs.history_json.name)
        status = TaskStatus.SUCCESS if outputs.results_usable else TaskStatus.PARTIAL
        message = (
            "总体弱耦合计算完成，已得到匹配后的整机性能。"
            if outputs.results_usable
            else "总体弱耦合求解未完全收敛，诊断和中间结果已保留。"
        )
        context.report(
            type="simulation_complete",
            stage="weak_coupling_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="weak_coupling",
            performance=dict(outputs.performance),
        )
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "overall_run_id": payload.overall_run_id,
                "candidate_id": payload.candidate_id,
                "condition": {
                    "altitude_m": payload.altitude_m,
                    "mach": payload.mach,
                    "shaft_speed_rpm": payload.shaft_speed_rpm,
                },
                "control_steps": payload.control_steps,
                "status": outputs.status,
                "converged": outputs.converged,
                "results_usable": outputs.results_usable,
                "performance": dict(outputs.performance),
                **source_metadata(
                    "reduced_order_model",
                    reference={
                        "name": "WP100 0D model",
                        "maps": ["CompMap_WP100", "TurbMap_WP100"],
                    },
                ),
                "compressor_inlet_mass_flow_kg_s": (outputs.compressor_inlet_mass_flow_kg_s),
                "error_total": outputs.error_total,
                "profile": dict(outputs.profile),
                "source_design_detail": detail_path.name,
                "summary_path": summary_url,
                "result_path": result_url,
                "history_path": history_url,
                "weak_coupling_executed": True,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "summary": summary_url,
                    "result": result_url,
                    "history": history_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"总体弱耦合计算失败：{exc}",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "results_usable": False,
                "error": str(exc),
            },
        )
