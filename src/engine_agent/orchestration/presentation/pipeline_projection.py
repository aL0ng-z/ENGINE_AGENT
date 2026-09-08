"""整机管线结果投影与状态汇总（PLAN.md Phase 7，从 component_expert 原样下移）。

管线 dict → 可恢复会话 state 的投影、部件目标对照、管线状态汇总与
报告 artifact 链接提取；不调用工具、不写 state（纯投影）。
函数体原样下移；``_stage_status`` 旧语义与
``compatibility.legacy_execution_policy.legacy_stage_status`` 逐字一致
（双份合并留待 Phase 12 兼容层清理，本批不新增第三份实现）。
"""

from __future__ import annotations
from engine_agent.core.provenance import SOURCE_FIELDS

import math
import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from engine_agent.orchestration.planning.whole_engine import WHOLE_ENGINE_STAGE_ORDER

from engine_agent.orchestration.presentation.common import result_performance

ARTIFACT_ID = re.compile(r"(?:/api/artifacts/)?(a_[0-9a-f]{16})\b")


def stage_status(result: Mapping[str, Any]) -> str:
    if result.get("skipped"):
        return "success"
    if result.get("error"):
        return "failed"
    raw_status = str(result.get("status") or result.get("pipeline_status") or "").casefold()
    if raw_status in {"error", "failed", "failure", "cancelled", "stopped"}:
        return "failed"
    if result.get("results_usable") is False:
        return "failed"
    if result.get("publish_partial") or raw_status in {
        "partial",
        "not_converged",
        "completed_with_warnings",
    }:
        return "partial"
    return "success"


def component_task_result_phase(result: Mapping[str, Any]) -> str:
    status = stage_status(result)
    return {"success": "completed", "partial": "partial"}.get(status, "failed")


def completed_pipeline_state_projection(
    pipeline: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep completed pipeline continuity without duplicating full tool payloads."""

    projected = {
        key: deepcopy(pipeline[key])
        for key in (
            "pipeline_version",
            "pipeline_status",
            "stage_order",
            "stage_task_ids",
            "task_subtypes",
            "current_stage_index",
            "target",
            "target_bridge",
            "solver_policy",
            "component_statuses",
            "component_runs",
            "component_performance",
            "characteristic_executed",
            "weak_coupling_executed",
            "summary_run_id",
            "summary_path",
            "design_report_path",
            "intermediate_results",
        )
        if pipeline.get(key) is not None
    }
    stages = pipeline.get("stages")
    if isinstance(stages, Mapping):
        projected["stages"] = {
            str(stage): {
                key: deepcopy(value)
                for key, value in record.items()
                if key in {"component_id", "tool", "status"}
            }
            | (
                {
                    key: deepcopy(record["result"][key])
                    for key in SOURCE_FIELDS
                    if key in record["result"]
                }
                if isinstance(record.get("result"), Mapping)
                else {}
            )
            | (
                {"run_id": record["result"].get("run_id")}
                if isinstance(record, Mapping)
                and isinstance(record.get("result"), Mapping)
                and record["result"].get("run_id")
                else {}
            )
            for stage, record in stages.items()
            if isinstance(record, Mapping)
        }
    return projected


def completed_integrated_result_projection(
    result: Mapping[str, Any],
) -> dict[str, Any]:
    """Project one finished whole-engine result into resumable session state."""

    projected = {
        key: deepcopy(result[key])
        for key in (
            "component_id",
            "run_id",
            "overall_run_id",
            "pipeline_version",
            "pipeline_status",
            "target",
            "target_bridge",
            "best_design",
            "candidates",
            "candidate_count",
            "valid_candidate_count",
            "design_params",
            "component_statuses",
            "component_runs",
            "component_performance",
            "summary_path",
            "design_report_path",
            "visualization_path",
            "visualization_json_path",
            "results_usable",
            "publish_partial",
            "characteristic_executed",
            "characteristic_results",
            "weak_coupling_executed",
            "weak_coupling",
            "solver_policy",
            "error",
        )
        if result.get(key) is not None
    }
    pipeline = result.get("whole_engine_pipeline")
    if isinstance(pipeline, Mapping):
        projected["whole_engine_pipeline"] = completed_pipeline_state_projection(pipeline)
    return projected


def compressor_evaluation_performance(
    result: Mapping[str, Any] | None,
    fallback: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    performance = result_performance(result)
    if performance:
        return performance
    predictions = result.get("predictions") if isinstance(result, Mapping) else None
    if isinstance(predictions, list) and predictions:
        first = predictions[0]
        if isinstance(first, Mapping) and isinstance(first.get("performance"), Mapping):
            return dict(first["performance"])
    return dict(fallback or {})


def component_target_assessment(
    component: str,
    performance: Mapping[str, Any] | None,
    target: Mapping[str, Any],
    tolerance: float,
) -> dict[str, Any]:
    """Compare one surrogate result with the overall-derived component target."""

    contracts = {
        "compressor": (
            ("MassOut", "MassOut"),
            ("PressRatio", "PressRatio"),
            ("IsEff2", "IsEff2"),
        ),
        "turbine": (
            ("mass_flow_kg_s", "mass_flow"),
            ("expansion_ratio", "expansion_ratio"),
            ("isentropic_efficiency", "efficiency"),
        ),
    }
    metrics: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for target_key, performance_key in contracts[component]:
        try:
            target_value = float(target[target_key])
            actual_value = float((performance or {})[performance_key])
        except (KeyError, TypeError, ValueError):
            missing.append(performance_key)
            continue
        if not math.isfinite(target_value) or not math.isfinite(actual_value) or target_value == 0:
            missing.append(performance_key)
            continue
        relative_error = abs(actual_value - target_value) / abs(target_value)
        metrics[target_key] = {
            "target": target_value,
            "predicted": actual_value,
            "relative_error": relative_error,
            "relative_error_pct": relative_error * 100.0,
            "within_tolerance": relative_error <= tolerance,
        }
    available = not missing and len(metrics) == len(contracts[component])
    maximum_error = (
        max(float(item["relative_error"]) for item in metrics.values()) if metrics else None
    )
    return {
        "component_id": component,
        "tolerance": tolerance,
        "tolerance_pct": tolerance * 100.0,
        "available": available,
        "within_tolerance": bool(
            available and maximum_error is not None and maximum_error <= tolerance
        ),
        "maximum_relative_error": maximum_error,
        "maximum_relative_error_pct": (
            maximum_error * 100.0 if maximum_error is not None else None
        ),
        "metrics": metrics,
        "missing_fields": missing,
    }


def report_artifact_links(*results: Mapping[str, Any] | None) -> dict[str, str]:
    """Collect public result links without copying bulky solver payloads into reports."""

    links: dict[str, str] = {}
    for result in results:
        if not isinstance(result, Mapping):
            continue
        artifacts = result.get("artifacts")
        if isinstance(artifacts, Mapping):
            for name, url in artifacts.items():
                if isinstance(url, str) and url.startswith("/api/artifacts/"):
                    links.setdefault(str(name), url)
        elif isinstance(artifacts, list):
            for item in artifacts:
                if not isinstance(item, Mapping):
                    continue
                url = item.get("url")
                if isinstance(url, str) and url.startswith("/api/artifacts/"):
                    name = str(item.get("name") or item.get("kind") or "artifact")
                    links.setdefault(name, url)
        for key in (
            "visualization_path",
            "visualization_json_path",
            "json_path",
            "image_path",
            "report_path",
            "summary_path",
        ):
            url = result.get(key)
            if isinstance(url, str) and url.startswith("/api/artifacts/"):
                links.setdefault(key, url)
    return links


def pipeline_component_runs(pipeline: Mapping[str, Any], component: str) -> list[str]:
    run_ids: list[str] = []
    stages = pipeline.get("stages")
    if not isinstance(stages, Mapping):
        return run_ids
    for stage in WHOLE_ENGINE_STAGE_ORDER:
        record = stages.get(stage)
        if not isinstance(record, Mapping) or record.get("component_id") != component:
            continue
        result = record.get("result")
        run_id = result.get("run_id") if isinstance(result, Mapping) else None
        if isinstance(run_id, str) and run_id not in run_ids:
            run_ids.append(run_id)
    return run_ids


def component_pipeline_status(pipeline: Mapping[str, Any], component: str) -> str:
    core_stage = {
        "compressor": "compressor.cfd",
        "turbine": "turbine.pipeline",
        "combustion": "combustion.cfd",
    }[component]
    stages = pipeline.get("stages")
    if not isinstance(stages, Mapping):
        return "failed"
    core = stages.get(core_stage)
    if not isinstance(core, Mapping) or core.get("status") == "failed":
        return "failed"
    statuses = [
        str(record.get("status"))
        for name, record in stages.items()
        if str(name).startswith(f"{component}.") and isinstance(record, Mapping)
    ]
    return "success" if statuses and all(value == "success" for value in statuses) else "partial"


def whole_pipeline_status(component_statuses: Mapping[str, str]) -> str:
    values = tuple(component_statuses.values())
    if values and all(value == "success" for value in values):
        return "success"
    if any(value != "failed" for value in values):
        return "partial"
    return "failed"


def artifact_id_from_url(value: Any) -> str | None:
    match = ARTIFACT_ID.search(str(value or ""))
    return match.group(1) if match is not None else None


__all__ = [
    "stage_status",
    "component_task_result_phase",
    "completed_pipeline_state_projection",
    "completed_integrated_result_projection",
    "compressor_evaluation_performance",
    "component_target_assessment",
    "report_artifact_links",
    "pipeline_component_runs",
    "component_pipeline_status",
    "whole_pipeline_status",
    "artifact_id_from_url",
    "ARTIFACT_ID",
]
