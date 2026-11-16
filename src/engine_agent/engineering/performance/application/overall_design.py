"""总体方案生成用例（PLAN.md Phase 11A）。

``_design_handler`` 及其候选投影辅助（``_read_ranked``/``_public_candidate``
等）从 ``component.py`` 原样下移；调用模型生成/设计点/排序，经
component_runtime 发布产物。
"""

from __future__ import annotations

import csv
import secrets
import json
import math
from pathlib import Path
import shutil
from typing import Any, Mapping

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.performance.adapters.inbound.tool_specs import (
    OverallDesignInput,
)
from engine_agent.engineering.performance.calculate_design_points import (
    calculate_design_points,
)
from engine_agent.engineering.performance.domain.target import (
    COMPONENT_ID,
    _FUEL_LOWER_HEATING_VALUE_KJ_KG,
    derive_component_targets,
    project_component_simulation_requirements,
)
from engine_agent.engineering.performance.generate_schemes import generate_schemes
from engine_agent.engineering.performance.model_adapter import (
    CONDITION_NAMES,
    DESIGN_NAMES,
    PERFORMANCE_NAMES,
)
from engine_agent.engineering.performance.runtime import PerformanceRuntime
from engine_agent.engineering.performance.sort_schemes import sort_schemes
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _read_ranked(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _public_station(value: Any) -> dict[str, float]:
    if not isinstance(value, Mapping):
        return {}
    projected: dict[str, float] = {}
    for source, target in (
        ("mfr", "mass_flow_kg_s"),
        ("mfr_cor", "corrected_mass_flow_kg_s"),
        ("tt", "total_temperature_k"),
        ("pt", "total_pressure_pa"),
        ("ts", "static_temperature_k"),
        ("ps", "static_pressure_pa"),
        ("ma", "mach"),
    ):
        raw = value.get(source)
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            projected[target] = number
    return projected


def _component_interfaces(result: Any) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    ports = result.get("port_and_bleed")
    performance = result.get("component_perf")
    if not isinstance(ports, Mapping):
        return {}
    performance = performance if isinstance(performance, Mapping) else {}
    interfaces: dict[str, Any] = {}
    definitions = {
        "compressor": ("port_ex_intake", "port_ex_comp", "Compressor"),
        "combustion": ("port_ex_comp", "port_ex_burner", None),
        "turbine": ("port_ex_burner", "port_ex_turbine", "Turbine"),
    }
    for component, (inlet_key, outlet_key, speed_key) in definitions.items():
        inlet = _public_station(ports.get(inlet_key))
        outlet = _public_station(ports.get(outlet_key))
        if not inlet and not outlet:
            continue
        item: dict[str, Any] = {
            "source": "overall_thermodynamic_design_point",
            "inlet": inlet,
            "outlet": outlet,
        }
        speed_data = performance.get(speed_key) if speed_key else None
        if isinstance(speed_data, Mapping):
            try:
                speed = float(speed_data.get("rs_phy"))
            except (TypeError, ValueError):
                speed = math.nan
            if math.isfinite(speed):
                item["rotation_speed_rpm"] = speed
        interfaces[component] = item
    return interfaces


def _candidate_interfaces(run_dir: Path, row: Mapping[str, str]) -> dict[str, Any]:
    relative = str(row.get("design_detail_path") or "").strip()
    if not relative:
        return {}
    root = run_dir.resolve()
    detail_path = (root / relative).resolve()
    if root != detail_path and root not in detail_path.parents:
        return {}
    try:
        detail = json.loads(detail_path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return _component_interfaces(detail.get("result"))


def _public_candidate(row: Mapping[str, str], *, run_dir: Path | None = None) -> dict[str, Any]:
    design = {name: float(row[name]) for name in DESIGN_NAMES}
    performance = {
        name: float(row[name]) for name in PERFORMANCE_NAMES if row.get(name) not in (None, "")
    }
    target = {name: float(row[name]) for name in CONDITION_NAMES}
    target["fuel_type"] = "RP3"
    candidate = {
        "candidate_id": int(row["candidate_id"]),
        "rank": int(row["rank"]) if row.get("rank") else None,
        "selected": row.get("selected_for_offdesign") == "true",
        "design_status": row.get("design_status"),
        "design_converged": row.get("design_converged") == "true",
        "target": target,
        "design_params": design,
        "performance": performance,
        "thrust_error_relative": (
            float(row["thrust_error_relative"]) if row.get("thrust_error_relative") else None
        ),
        "compressor_inlet_actual_mass_flow_kg_s": (
            float(row["calculated_Compressor_mfr_in"])
            if row.get("calculated_Compressor_mfr_in")
            else None
        ),
        "compressor_mass_flow_error_relative": (
            float(row["compressor_mfr_in_error_relative"])
            if row.get("compressor_mfr_in_error_relative")
            else None
        ),
        "burner_exit_total_temperature_generated_k": design["Burner_tt_ex"],
        "burner_temperature_within_training_bounds": (
            row.get("burner_tt_ex_within_training_bounds") == "true"
        ),
        "two_target_relative_error_sum": (
            float(row["two_target_relative_error_sum"])
            if row.get("two_target_relative_error_sum")
            else None
        ),
        "ranking_score": float(row["ranking_score"]) if row.get("ranking_score") else None,
    }
    if run_dir is not None:
        interfaces = _candidate_interfaces(run_dir, row)
        if interfaces:
            candidate["component_interfaces"] = interfaces
    return candidate


def _design_handler(
    payload: OverallDesignInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    settings = context.metadata.get("settings") or runtime.settings
    defaults = {
        "candidate_count": settings.overall_design_candidate_count,
        "top_k": settings.overall_design_top_k,
        "batch_size": settings.overall_design_batch_size,
        "sampling_steps": settings.overall_design_sampling_steps,
    }
    payload = payload.model_copy(update={
        key: value for key, value in defaults.items() if key not in payload.model_fields_set
    })
    if "seed" not in payload.model_fields_set:
        payload = payload.model_copy(update={"seed": secrets.randbits(32)})
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="design",
        metadata={"target_type": "overall_engine"},
    )
    fuel_lower_heating_value_kj_kg = _FUEL_LOWER_HEATING_VALUE_KJ_KG[payload.fuel_type]
    target = [
        payload.altitude_m,
        payload.mach,
        fuel_lower_heating_value_kj_kg,
        payload.target_thrust_n,
        payload.compressor_inlet_actual_mass_flow_kg_s,
    ]
    try:
        context.report(
            type="progress",
            stage="overall_generation",
            progress=10,
            message="正在生成总体候选方案",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        generated_candidate_count = max(payload.batch_size, payload.candidate_count)
        generate_schemes(
            target,
            n_schemes=generated_candidate_count,
            run_dir=run.bundle_dir,
            seed=payload.seed,
            device=payload.device,
            steps=payload.sampling_steps,
            checkpoint_path=runtime.settings.overall_model_path,
        )
        context.report(
            type="progress",
            stage="overall_evaluation",
            progress=45,
            message="正在计算总体设计点",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        calculate_design_points(run.bundle_dir)
        sort_schemes(run.bundle_dir, top_k=min(payload.top_k, payload.candidate_count))
        ranked_all = [
            _public_candidate(row, run_dir=run.bundle_dir)
            for row in _read_ranked(run.bundle_dir / "ranked_schemes.csv")
        ]
        ranked = ranked_all[: payload.candidate_count]
        valid = [item for item in ranked if item["rank"] is not None]
        for candidate in valid:
            candidate["target_bridge"] = derive_component_targets(candidate)
            candidate["target_bridge"]["combustion_fixed_cfd"].update(
                cores=settings.fluent_solve_cores, iterations=settings.fluent_iterations
            )
            bridge = candidate["target_bridge"]
            bridge["component_simulation_controls"] = project_component_simulation_requirements(
                bridge["component_interfaces"], bridge["combustion_fixed_cfd"]
            )["controls"]
            candidate["input_refs"] = {
                "overall_run_id": run.run_id,
                "candidate_id": candidate["candidate_id"],
            }
        (run.bundle_dir / "candidate_targets.json").write_text(
            json.dumps(valid, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        shutil.copy2(runtime.image_path, run.bundle_dir / "engine_cutaway.png")
        records = publish_component_run(
            run,
            result_name="overall_design",
            domain_status="success" if valid else "partial",
            explicit_files={
                "generated_schemes.csv": "overall_candidates",
                "design_summary.csv": "overall_design_summary",
                "ranked_schemes.csv": "overall_ranked_schemes",
                "pareto_front.png": "overall_pareto_plot",
                "engine_cutaway.png": "overall_engine_image",
                "candidate_targets.json": "overall_candidate_targets",
            },
            logical_directories={"design_details": "overall_design_details"},
        )
        image_url = artifact_url_for_name(records, "engine_cutaway.png")
        plot_url = artifact_url_for_name(records, "pareto_front.png")
        status = TaskStatus.SUCCESS if valid else TaskStatus.PARTIAL
        message = (
            f"总体方案设计完成，共获得 {len(valid)} 个有效设计点。"
            if valid
            else "总体候选方案已生成，但本批设计点未形成收敛解；结果已保留供检查。"
        )
        context.report(
            type="progress",
            stage="overall_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
        )
        best = valid[0] if valid else (ranked[0] if ranked else None)
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": {
                    "altitude_m": payload.altitude_m,
                    "mach": payload.mach,
                    "fuel_type": payload.fuel_type,
                    "fuel_lower_heating_value_kj_kg": fuel_lower_heating_value_kj_kg,
                    "target_thrust_n": payload.target_thrust_n,
                    "compressor_inlet_actual_mass_flow_kg_s": (
                        payload.compressor_inlet_actual_mass_flow_kg_s
                    ),
                },
                "candidates": ranked,
                "candidate_count": len(ranked),
                "generated_candidate_count": generated_candidate_count,
                "valid_candidate_count": len(valid),
                "selected_candidate_count": sum(
                    1 for item in ranked if item.get("selected") is True
                ),
                "best_design": best,
                "selected_candidate_id": best["candidate_id"] if valid else None,
                "target_bridge": best["target_bridge"] if valid else None,
                "input_refs": best["input_refs"] if valid else {},
                "design_params": best["design_params"] if best else None,
                "visualization_path": image_url,
                "pareto_plot_path": plot_url,
                "artifacts": artifact_payload(records),
                "publish_partial": not bool(valid),
                "_config": {
                    "candidate_count": payload.candidate_count,
                    "batch_size": generated_candidate_count,
                    "sampling_steps": payload.sampling_steps,
                    "top_k": min(payload.top_k, payload.candidate_count),
                },
            },
            artifacts={
                key: value
                for key, value in {
                    "engine_image": image_url,
                    "pareto_plot": plot_url,
                }.items()
                if value is not None
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"总体方案设计失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def load_candidate_facts(context, input_refs):
    """明确旧候选可从已发布产物恢复，不依赖工作区最后一次总体设计。"""
    run_id = input_refs.get("overall_run_id")
    candidate_id = input_refs.get("candidate_id")
    if not run_id or candidate_id is None:
        return []
    manager = context.metadata["run_manager"]
    repository = manager.repository
    run = repository.get_run(run_id)
    if (
        not run
        or run.get("session_id") != context.session_id
        or run.get("kind") != "performance_design"
        or run.get("status") not in {"succeeded", "recovered"}
    ):
        raise ValueError("总体来源必须是当前会话已发布的总体设计")
    artifacts = repository.list_artifacts(run_id=run_id)
    record = next(
        (item for item in artifacts if item.get("name") == "candidate_targets.json"), None
    )
    if record is not None:
        candidates = json.loads(manager.verify_artifact_record(record).read_text(encoding="utf-8"))
    else:
        record = next(
            (item for item in artifacts if item.get("name") == "ranked_schemes.csv"), None
        )
        if record is None:
            raise ValueError("总体来源缺少已发布的候选数据")
        path = manager.verify_artifact_record(record)
        candidates = [_public_candidate(row, run_dir=path.parent) for row in _read_ranked(path)]
    candidate = next(
        (
            item
            for item in candidates
            if item.get("candidate_id") == candidate_id and item.get("rank") is not None
        ),
        None,
    )
    if candidate is None:
        raise ValueError("指定总体候选不存在或无有效结果")
    if not candidate.get("target_bridge"):
        candidate["target_bridge"] = derive_component_targets(candidate)
    return [
        {
            "component": COMPONENT_ID,
            "tool": "overall_design_tool",
            "status": "success",
            "data": {"run_id": run_id, "candidates": [candidate]},
        }
    ]
