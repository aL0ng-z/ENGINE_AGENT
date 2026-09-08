"""CFD, structural, and characteristic-line simulation expert."""

from collections.abc import Mapping
from contextvars import copy_context
from copy import deepcopy
from typing import Any, Dict, List, Optional

from langchain_core.messages import AIMessage, HumanMessage

from engine_agent.orchestration.adapters.langgraph.compressor.prompts import (
    get_lang_from_state,
    get_msg,
)
from engine_agent.orchestration.adapters.langgraph.shared.callbacks import _send_task_result
from engine_agent.orchestration.parsing.pending import (
    normalize_cfd_acceptance_decision,
    normalize_pending_action,
)
from engine_agent.orchestration.adapters.langgraph.compressor.planning import (
    _compressor_workspace_update,
    _extract_version_info,
    _handle_next_task,
    clear_followup_state,
    create_llm,
    current_task_instance_id,
    extract_json_from_text,
    get_available_scheme_count,
    get_current_task_context,
    is_followup_response,
    normalize_characteristic_parameters,
    parse_characteristic_parameters,
    store_task_result,
    task_base_type,
    task_display_name,
    track_llm_call,
    trigger_followup_question,
)
from engine_agent.agents.session import get_memory
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    EdgeConditions,
    MultiAgentState,
    log_collaboration,
)
from engine_agent.tooling.adapters.agent_execution import (
    current_execution_settings,
    invoke_component_operation,
    invoke_registered_tool,
)
from engine_agent.platform.paths import validate_run_id
from engine_agent.platform.settings import Settings
from engine_agent.orchestration.parsing.b2b import (
    UnsupportedB2BVariableError,
    is_b2b_postprocess_request,
    parse_b2b_request,
)
from engine_agent.orchestration.adapters.langgraph.compressor.cfd_acceptance import (
    DEFAULT_PERFORMANCE_TOLERANCE,
    assess_cfd_design_targets,
    assess_cfd_solver_convergence,
)

import os
import re


def _published_cfd_outlet_pressure(
    memory: Any,
    task_id: str,
    scheme_index: int,
    version: int,
) -> float | None:
    """Recover outlet pressure from the exact successful published CFD version."""

    current_state = getattr(memory, "current_state", {})
    records = current_state.get("simulation_results", {}) if isinstance(current_state, dict) else {}
    if not isinstance(records, dict):
        return None

    key = f"{task_id}::{scheme_index}::v{version}::cfd"
    record = records.get(key)
    if not isinstance(record, dict):
        return None
    if str(record.get("status", "")).lower() not in {"success", "completed"}:
        return None
    config = record.get("config_used") or record.get("config") or {}
    if not isinstance(config, dict) or isinstance(config.get("outlet_pressure"), bool):
        return None
    try:
        pressure = float(config.get("outlet_pressure"))
    except (TypeError, ValueError):
        return None
    if pressure != pressure or pressure in {float("inf"), float("-inf")}:
        return None
    return pressure


def _resolve_characteristic_snapshot(
    explicit_parameters: Mapping[str, Any],
    session_characteristic: Mapping[str, Any],
    *,
    published_cfd_pressure: float | None,
    session_cfd_pressure: Any,
) -> Dict[str, Any]:
    """Resolve one complete canonical snapshot in the documented priority order."""

    explicit = normalize_characteristic_parameters(dict(explicit_parameters))
    session_config = normalize_characteristic_parameters(dict(session_characteristic))
    base = dict(session_config)
    if "initial_back_pressure" not in explicit:
        if session_config.get("initial_back_pressure") is not None:
            initial_pressure = session_config["initial_back_pressure"]
        elif published_cfd_pressure is not None:
            initial_pressure = published_cfd_pressure
        else:
            try:
                initial_pressure = float(session_cfd_pressure)
            except (TypeError, ValueError):
                initial_pressure = 182496.0
        if 0.0 < float(initial_pressure) < 20.0:
            initial_pressure = round(float(initial_pressure) * 101325.0)
        base["initial_back_pressure"] = initial_pressure
    snapshot = normalize_characteristic_parameters(
        explicit,
        base=base,
        include_defaults=True,
    )
    if "initial_back_pressure" not in snapshot:
        snapshot["initial_back_pressure"] = 182496.0
        snapshot = normalize_characteristic_parameters(
            snapshot,
            include_defaults=True,
        )
    return snapshot


def _characteristic_requested_for_task(
    current_subtype: str | None,
    text: str,
) -> bool:
    """Allow characteristic keywords only when no explicit task subtype exists."""

    if current_subtype is not None:
        return current_subtype == "characteristic"
    return any(
        token in text.lower()
        for token in (
            "特性线",
            "特性图",
            "多转速",
            "性能映射",
            "工况映射",
            "characteristic",
            "performance map",
            "multi-speed",
            "surge",
        )
    )


def _resolve_simulation_max_workers(
    analysis_types: list[str],
    task_count: int,
    settings: Settings,
) -> int:
    """Resolve the process-local worker limit for one simulation batch."""

    if "characteristic" in analysis_types:
        configured = 1
    elif analysis_types == ["cfd"]:
        configured = settings.cfd_max_concurrency
    elif analysis_types == ["structural"]:
        configured = settings.structural_max_concurrency
    else:
        # 旧 checkpoint 或兼容路径可能仍包含混合类型。
        # 使用两者较小值，避免突破任一资源上限。
        configured = min(
            settings.cfd_max_concurrency,
            settings.structural_max_concurrency,
        )

    return max(1, min(configured, task_count))


def _explicit_scheme_indices(
    context: str,
    available_count: int,
    active_schemes: list[int],
) -> list[int]:
    """Resolve schemes for one explicit simulation task without invoking an LLM."""

    requested: list[int] = []
    lowered_context = context.lower()
    if any(token in lowered_context for token in ("所有方案", "全部方案", "all schemes")):
        requested = list(range(1, available_count + 1))
    else:
        for pattern in (
            r"(?:方案|scheme)\s*#?\s*(\d+)",
            r"第\s*(\d+)\s*个",
        ):
            requested.extend(int(match) for match in re.findall(pattern, context, re.IGNORECASE))
    requested = list(dict.fromkeys(index for index in requested if 1 <= index <= available_count))
    if requested:
        return requested
    return [index for index in active_schemes if 1 <= index <= available_count] or [1]


def _has_explicit_scheme_selection(context: str) -> bool:
    lowered = context.lower()
    return any(token in lowered for token in ("所有方案", "全部方案", "all schemes")) or bool(
        re.search(
            r"(?:方案|scheme)\s*#?\s*\d+|第\s*\d+\s*个",
            context,
            re.IGNORECASE,
        )
    )


def _explicit_version_number(context: str) -> int | None:
    matches = re.findall(
        r"(?:\bv\s*|版本\s*)(\d+)|第\s*(\d+)\s*版",
        context,
        re.IGNORECASE,
    )
    versions = [int(first or second) for first, second in matches]
    return versions[-1] if versions else None


def _next_structural_pipeline_task(
    state: MultiAgentState,
    current_task_id: str,
) -> str | None:
    """Return an adjacent unconditional structural task eligible for pipelining."""

    task_queue = state.get("task_queue") or []
    current_index = int(state.get("current_task_index", 0) or 0)
    if (
        current_index >= len(task_queue)
        or task_queue[current_index] != current_task_id
        or (state.get("task_subtypes") or {}).get(current_task_id) != "cfd"
        or current_index + 1 >= len(task_queue)
    ):
        return None

    candidate = task_queue[current_index + 1]
    if (
        task_base_type(candidate) != "simulate"
        or (state.get("task_subtypes") or {}).get(candidate) != "structural"
        or (state.get("task_conditions") or {}).get(candidate)
    ):
        return None
    return candidate


def _simulation_result_passes_pipeline_gate(item: Mapping[str, Any]) -> bool:
    payload = item.get("result")
    analysis_type = str(item.get("analysis_type") or "").strip().lower()
    if (
        analysis_type == "cfd"
        and isinstance(payload, Mapping)
        and payload.get("convergence_gate_blocked") is True
    ):
        return False
    if not (
        _simulation_succeeded(payload)
        or (
            analysis_type == "cfd"
            and _cfd_partial_usable(payload)
            and _cfd_partial_postprocessed(payload)
        )
    ):
        return False
    try:
        validate_run_id(payload.get("run_id"))
    except (AttributeError, ValueError):
        return False
    return True


def _simulation_result_is_recoverable_pipeline_input(
    item: Mapping[str, Any],
) -> bool:
    """Return whether a valid CFD result may proceed only after user override."""

    payload = item.get("result")
    if str(item.get("analysis_type") or "").strip().lower() != "cfd":
        return False
    if not (_simulation_succeeded(payload) or _cfd_partial_usable(payload)):
        return False
    try:
        validate_run_id(payload.get("run_id"))
    except (AttributeError, ValueError):
        return False
    return True


def _pipeline_instance_summary(
    analysis_type: str,
    results: list[dict[str, Any]],
    lang: str,
) -> str:
    labels = {
        "cfd": ("CFD simulation", "CFD仿真"),
        "structural": ("structural verification", "结构强度校核"),
    }
    label = labels[analysis_type][0 if lang == "en" else 1]
    successful = sum(1 for item in results if _simulation_succeeded(item.get("result")))
    partial = sum(
        1 for item in results if analysis_type == "cfd" and _cfd_partial_usable(item.get("result"))
    )
    skipped = sum(
        1
        for item in results
        if str((item.get("result") or {}).get("status", "")).lower() == "skipped"
    )
    awaiting_user = sum(
        1
        for item in results
        if str((item.get("result") or {}).get("status", "")).lower() == "awaiting_user"
    )
    stopped = sum(1 for item in results if _simulation_stopped(item.get("result")))
    failed = len(results) - successful - partial - skipped - awaiting_user - stopped
    if lang == "en":
        return (
            f"{label} batch finished: {successful} succeeded, {partial} usable partial, "
            f"{failed} failed, {skipped} skipped, {stopped} stopped/cancelled, "
            f"{awaiting_user} awaiting user decision."
        )
    return (
        f"{label}批次结束：成功 {successful}，部分可用 {partial}，失败 {failed}，"
        f"跳过 {skipped}，提前结束/取消 {stopped}，等待用户决定 {awaiting_user}。"
    )


def _compressor_structural_detail_lines(
    scheme_index: int,
    result: Mapping[str, Any],
    lang: str,
) -> list[str]:
    nested = result.get("results")
    solve = nested.get("structural_solve") if isinstance(nested, Mapping) else None
    if not isinstance(solve, Mapping):
        return []
    stress = solve.get("stress")
    conditions = solve.get("conditions")
    lines: list[str] = []
    if isinstance(stress, Mapping) and stress:
        unit = str(stress.get("unit") or "solver_raw")
        if lang == "en":
            lines.append(
                f"- Scheme {scheme_index} equivalent stress: max "
                f"{stress.get('max_equivalent')} {unit}, min "
                f"{stress.get('min_equivalent')} {unit}."
            )
        else:
            lines.append(
                f"- 方案{scheme_index}等效应力：最大 {stress.get('max_equivalent')} {unit}，"
                f"最小 {stress.get('min_equivalent')} {unit}。"
            )
        components = stress.get("components")
        if isinstance(components, Mapping):
            rendered = []
            for name in ("Sx", "Sy", "Sz", "Sxy", "Syz", "Sxz", "Seq"):
                values = components.get(name)
                if isinstance(values, Mapping):
                    rendered.append(
                        f"{name} max={values.get('maximum')}, min={values.get('minimum')}"
                    )
            if rendered:
                prefix = "Stress extrema" if lang == "en" else "应力分量极值"
                lines.append(f"  - {prefix}: " + "; ".join(rendered))
        lines.append(
            "  - Solver stress unit is not declared; safety margin was not evaluated."
            if lang == "en"
            else "  - 求解器未声明应力单位，未评估安全裕度。"
        )
    if isinstance(conditions, Mapping) and conditions:
        if lang == "en":
            lines.append(
                f"  - Inputs: {conditions.get('rotation_speed_rpm')} rpm / "
                f"{conditions.get('rotation_speed_rad_s')} rad/s; density "
                f"{conditions.get('density_kg_m3')} kg/m³; Young's modulus "
                f"{conditions.get('youngs_modulus_pa')} Pa; Poisson ratio "
                f"{conditions.get('poisson_ratio')}."
            )
        else:
            lines.append(
                f"  - 结构输入：转速 {conditions.get('rotation_speed_rpm')} rpm / "
                f"{conditions.get('rotation_speed_rad_s')} rad/s；密度 "
                f"{conditions.get('density_kg_m3')} kg/m³；杨氏模量 "
                f"{conditions.get('youngs_modulus_pa')} Pa；泊松比 "
                f"{conditions.get('poisson_ratio')}。"
            )
    return lines


def _simulation_succeeded(result: Any) -> bool:
    """Use the managed-tool success vocabulary consistently."""

    return isinstance(result, Mapping) and (
        result.get("success") is True
        or str(result.get("status", "")).strip().lower() in {"success", "completed"}
    )


def _simulation_stopped(result: Any) -> bool:
    """Normalize cancellation vocabulary without presenting it as a failure."""

    return isinstance(result, Mapping) and str(result.get("status", "")).strip().lower() in {
        "stopped",
        "cancelled",
        "canceled",
    }


def _cfd_partial_usable(result: Any) -> bool:
    """Accept only explicitly usable CFD partial results as downstream inputs."""

    return (
        isinstance(result, Mapping)
        and str(result.get("status", "")).strip().lower() == "partial"
        and result.get("usable") is True
        and result.get("result_file_valid") is True
        and result.get("publish_partial") is True
    )


def _cfd_partial_postprocessed(result: Any) -> bool:
    if not isinstance(result, Mapping):
        return False
    if result.get("postprocessing_succeeded") is True:
        return True
    results = result.get("results")
    post = results.get("post") if isinstance(results, Mapping) else None
    return isinstance(post, Mapping) and str(post.get("status", "")).strip().lower() in {
        "success",
        "completed",
    }


def _simulation_partial_usable(analysis_type: Any, result: Any) -> bool:
    normalized = str(analysis_type or "").strip().lower()
    if normalized == "cfd":
        return _cfd_partial_usable(result)
    if normalized == "characteristic":
        return _characteristic_partial_usable(result)
    return False


def _characteristic_line_counts(result: Any) -> tuple[int, int, int, int]:
    if not isinstance(result, Mapping):
        return 0, 0, 0, 0

    def _count(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return max(0, value)
        if isinstance(value, (list, tuple, set, dict)):
            return len(value)
        return None

    successful = _count(result.get("successful_lines"))
    if successful is None:
        successful = _count(result.get("successful_speeds"))
    partial = _count(result.get("partial_lines"))
    if partial is None:
        partial = _count(result.get("partial_speeds"))
    failed = _count(result.get("failed_lines"))
    if failed is None:
        failed = _count(result.get("failed_speeds"))
    cancelled = _count(result.get("cancelled_lines"))
    if cancelled is None:
        cancelled = _count(result.get("cancelled_speeds"))
    speed_results = result.get("speed_results")
    if isinstance(speed_results, Mapping):
        inferred_success = 0
        inferred_partial = 0
        inferred_failed = 0
        inferred_cancelled = 0
        for value in speed_results.values():
            if not isinstance(value, Mapping):
                inferred_failed += 1
                continue
            status = str(value.get("status", "")).strip().lower()
            if status in {"cancelled", "canceled", "stopped"}:
                inferred_cancelled += 1
            elif status == "partial" or (
                value.get("usable") is True and status not in {"success", "completed"}
            ):
                inferred_partial += 1
            elif value.get("success") is True or status in {"success", "completed"}:
                inferred_success += 1
            else:
                inferred_failed += 1
        if successful is None or partial is None:
            # 旧结果曾把 partial 线计入 successful；逐线状态存在时以它为准。
            successful = inferred_success
        if partial is None:
            partial = inferred_partial
        if failed is None:
            failed = inferred_failed
        if cancelled is None:
            cancelled = inferred_cancelled
        if inferred_cancelled:
            # 旧结果曾把未启动的 cancelled 线计入 failed。
            failed = inferred_failed
    return successful or 0, partial or 0, failed or 0, cancelled or 0


def _characteristic_partial_usable(result: Any) -> bool:
    if not isinstance(result, Mapping):
        return False
    if str(result.get("status", "")).strip().lower() != "partial":
        return False
    successful, partial, _failed, _cancelled = _characteristic_line_counts(result)
    if successful > 0 or partial > 0:
        return True
    try:
        return int(result.get("actual_points") or 0) > 0
    except (TypeError, ValueError):
        return False


def _extract_cfd_performance(
    result: Mapping[str, Any],
    *,
    design_task_id: str | None = None,
    scheme_index: int | None = None,
    design_version: int | None = None,
) -> Mapping[str, Any]:
    """Prefer structured values, then resolve only a run-bound trusted Artifact."""

    direct = result.get("performance")
    if isinstance(direct, Mapping):
        return direct
    results = result.get("results")
    post = results.get("post") if isinstance(results, Mapping) else None
    embedded = post.get("performance") if isinstance(post, Mapping) else None
    if isinstance(embedded, Mapping):
        return embedded
    performance_reference = post.get("performance_file") if isinstance(post, Mapping) else None
    raw_run_id = result.get("run_id")
    try:
        run_id = validate_run_id(raw_run_id) if raw_run_id is not None else None
    except ValueError:
        return {}
    if run_id is None and (not design_task_id or scheme_index is None or design_version is None):
        return {}
    try:
        return invoke_component_operation(
            "compressor",
            "resolve_cfd_performance",
            run_id=run_id,
            artifact_reference=performance_reference,
            design_task_id=design_task_id,
            scheme_index=scheme_index,
            design_version=design_version,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"[SimulationExpert] CFD 性能 Artifact 解析失败: {exc}")
        return {}


def _assess_cfd_pipeline_result(
    item: dict[str, Any],
    state: MultiAgentState,
) -> dict[str, Any]:
    """Combine managed-run integrity with the configured engineering target gate."""

    payload = item.get("result")
    result = payload if isinstance(payload, Mapping) else {}
    if _simulation_stopped(result) and not _cfd_partial_usable(result):
        assessment = {
            "applicable": False,
            "passed": False,
            "pipeline_gate_passed": False,
            "operational_passed": False,
            "recoverable": False,
            "awaiting_user": False,
            "skipped": True,
            "upstream_status": "cancelled",
            "reasons": ["CFD 已提前结束且结果不可用，跳过设计目标验收"],
            "pipeline_reasons": ["CFD 结果不可用"],
            "solver_convergence": assess_cfd_solver_convergence(result),
            "scheme_index": item.get("scheme_index"),
            "design_version": item.get("version"),
        }
        if isinstance(payload, dict):
            payload["design_target_acceptance"] = assessment
        state.setdefault("cfd_acceptance_by_scheme", {})[str(item.get("scheme_index"))] = assessment
        return assessment

    targets = state.get("performance_targets")
    target_source = targets if isinstance(targets, Mapping) else {}
    operational_passed = _simulation_result_passes_pipeline_gate(item)
    recoverable = _simulation_result_is_recoverable_pipeline_input(item)
    if result.get("convergence_gate_blocked") is True:
        operational_reasons = ["CFD 结果可用，但收敛状态未确认"]
    elif _cfd_partial_usable(result) and not _cfd_partial_postprocessed(result):
        operational_reasons = ["CFD 结果文件可用，但后处理尚未成功"]
    else:
        operational_reasons = ["CFD 任务未通过状态或运行身份校验"]
    config = state.get("optimization_config")
    optimization_config = config if isinstance(config, Mapping) else {}
    assessment = assess_cfd_design_targets(
        result,
        performance=_extract_cfd_performance(
            result,
            design_task_id=(
                item.get("task_id") or result.get("task_id") or state.get("active_task_id")
            ),
            scheme_index=item.get("scheme_index"),
            design_version=item.get("version"),
        ),
        targets=target_source,
        MassOut_tolerance=target_source.get(
            "MassOut_tolerance",
            optimization_config.get(
                "MassOut_tolerance",
                DEFAULT_PERFORMANCE_TOLERANCE,
            ),
        ),
        PressRatio_tolerance=target_source.get(
            "PressRatio_tolerance",
            optimization_config.get(
                "PressRatio_tolerance",
                DEFAULT_PERFORMANCE_TOLERANCE,
            ),
        ),
    )
    assessment["operational_passed"] = operational_passed
    assessment["pipeline_gate_passed"] = bool(assessment["passed"] and operational_passed)
    assessment["pipeline_reasons"] = []
    if not operational_passed:
        assessment["pipeline_reasons"] = operational_reasons

    assessment["recoverable"] = recoverable
    assessment["awaiting_user"] = bool(recoverable and not assessment["pipeline_gate_passed"])
    assessment["scheme_index"] = item.get("scheme_index")
    assessment["design_version"] = item.get("version")
    if isinstance(payload, dict):
        payload["design_target_acceptance"] = assessment
    state.setdefault("cfd_acceptance_by_scheme", {})[str(item.get("scheme_index"))] = assessment
    return assessment


def _next_unused_task_id(base: str, used: set[str]) -> str:
    if base not in used:
        used.add(base)
        return base
    ordinal = 2
    while f"{base}_{ordinal}" in used:
        ordinal += 1
    task_id = f"{base}_{ordinal}"
    used.add(task_id)
    return task_id


def _scheme_selection_text(scheme_indices: list[int], lang: str) -> str:
    if lang == "en":
        return " and ".join(f"scheme {index}" for index in scheme_indices)
    return "、".join(f"方案{index}" for index in scheme_indices)


def _format_metric(value: Any, digits: int) -> str:
    return "N/A" if not isinstance(value, (int, float)) else f"{value:.{digits}f}"


def _format_cfd_acceptance_question(
    assessments: list[dict[str, Any]],
    lang: str,
) -> str:
    lines = []
    if lang == "en":
        lines.append(
            "⚠️ CFD completed, but the following schemes did not pass the "
            "performance check or the enabled solver-convergence gate, so their "
            "structural checks were not started:"
        )
    else:
        lines.append(
            "⚠️ CFD 已结束，但以下方案未通过 CFD 性能校核或已启用的求解收敛门控，"
            "对应结构强度校核尚未启动："
        )
    for assessment in assessments:
        scheme_index = assessment.get("scheme_index")
        checks = assessment.get("checks") or {}
        reasons = assessment.get("reasons") or []
        pipeline_reasons = assessment.get("pipeline_reasons") or []
        if lang == "en":
            lines.append(f"\n- Scheme {scheme_index}:")
        else:
            lines.append(f"\n- 方案{scheme_index}：")
        convergence = assessment.get("solver_convergence") or {}
        convergence_status = convergence.get("status", "unknown")
        lines.append(
            "  - "
            + ("CFD Solver Convergence" if lang == "en" else "CFD 求解收敛")
            + ": "
            + (
                "✓"
                if convergence_status == "converged"
                else "✗" if convergence_status == "not_converged" else "未知"
            )
        )
        performance_status = (
            "N/A" if not assessment.get("applicable") else "✓" if assessment.get("passed") else "✗"
        )
        lines.append(
            "  - "
            + ("CFD Performance Check" if lang == "en" else "CFD 性能校核")
            + f": {performance_status}"
        )
        flow = checks.get("MassOut")
        if isinstance(flow, Mapping):
            lines.append(
                "  - "
                + ("Flow" if lang == "en" else "流量")
                + ": "
                + _format_metric(flow.get("actual"), 4)
                + " / "
                + ("target " if lang == "en" else "目标 ")
                + _format_metric(flow.get("target"), 4)
                + ", "
                + ("relative error " if lang == "en" else "相对误差 ")
                + _format_metric(
                    (
                        float(flow.get("relative_error")) * 100
                        if isinstance(flow.get("relative_error"), (int, float))
                        else None
                    ),
                    2,
                )
                + "% ≤ "
                + _format_metric(
                    (
                        float(flow.get("tolerance")) * 100
                        if isinstance(flow.get("tolerance"), (int, float))
                        else None
                    ),
                    2,
                )
                + "%"
                + f" {'✓' if flow.get('passed') else '✗'}"
            )
        pressure = checks.get("PressRatio")
        if isinstance(pressure, Mapping):
            lines.append(
                "  - "
                + ("Total pressure ratio" if lang == "en" else "总压比")
                + ": "
                + _format_metric(pressure.get("actual"), 5)
                + " / "
                + ("target " if lang == "en" else "目标 ")
                + _format_metric(pressure.get("target"), 5)
                + ", "
                + ("relative error " if lang == "en" else "相对误差 ")
                + _format_metric(
                    (
                        float(pressure.get("relative_error")) * 100
                        if isinstance(pressure.get("relative_error"), (int, float))
                        else None
                    ),
                    2,
                )
                + "% ≤ "
                + _format_metric(
                    (
                        float(pressure.get("tolerance")) * 100
                        if isinstance(pressure.get("tolerance"), (int, float))
                        else None
                    ),
                    2,
                )
                + "%"
                + f" {'✓' if pressure.get('passed') else '✗'}"
            )
        IsEff2 = checks.get("IsEff2")
        if isinstance(IsEff2, Mapping):
            lines.append(
                "  - "
                + ("Isentropic efficiency" if lang == "en" else "等熵效率")
                + ": "
                + _format_metric(IsEff2.get("actual"), 5)
                + " ≥ "
                + _format_metric(IsEff2.get("target"), 5)
                + f" {'✓' if IsEff2.get('passed') else '✗'}"
            )
        if reasons:
            lines.append(
                "  - "
                + ("Performance reason: " if lang == "en" else "性能未通过项：")
                + "；".join(str(reason) for reason in reasons)
            )
        if pipeline_reasons:
            lines.append(
                "  - "
                + ("Pipeline reason: " if lang == "en" else "流程门控原因：")
                + "；".join(str(reason) for reason in pipeline_reasons)
            )
    if lang == "en":
        lines.extend(
            [
                "",
                "Reply **continue structural verification** to run structural "
                "checks despite the current gate result, or **continue optimization** "
                "to optimize these schemes and then rerun CFD acceptance. Reply "
                "**cancel** to stop.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "请选择后续动作：",
                "1. 回复 **继续强度校核**：接受本次性能校核/求解收敛门控结果，"
                "仍执行这些方案的强度校核；",
                "2. 回复 **继续优化方案**：继续优化这些方案，随后重新执行 CFD 性能校核，"
                "达标后再自动进入强度校核；",
                "3. 回复 **取消**：终止后续任务。",
            ]
        )
    return "\n".join(lines)


def _build_cfd_acceptance_decision(
    state: MultiAgentState,
    pipeline_structural_task_id: str,
    assessments: list[dict[str, Any]],
    lang: str,
) -> dict[str, Any]:
    """Build durable structural-override and re-optimization continuations."""

    scheme_indices = sorted(
        {
            int(assessment["scheme_index"])
            for assessment in assessments
            if isinstance(assessment.get("scheme_index"), int)
        }
    )
    queue = list(state.get("task_queue") or [])
    current_index = int(state.get("current_task_index", 0) or 0)
    if current_index + 1 >= len(queue) or queue[current_index + 1] != pipeline_structural_task_id:
        raise ValueError("CFD 性能校核决策缺少相邻结构任务")
    tail = queue[current_index + 2 :]
    existing_contexts = state.get("task_contexts") or {}
    existing_subtypes = state.get("task_subtypes") or {}
    existing_conditions = state.get("task_conditions") or {}
    used = set(queue) | set((state.get("task_results") or {}).keys())
    selection = _scheme_selection_text(scheme_indices, lang)

    structural_id = _next_unused_task_id("simulate", used)
    structural_context = (
        f"Run structural verification for {selection}; the user explicitly "
        "overrides the failed CFD design-target acceptance."
        if lang == "en"
        else f"对{selection}执行结构强度校核；用户明确选择忽略本次 CFD 性能校核或求解收敛门控结果"
    )
    structural_action = normalize_pending_action(
        {
            "kind": "execute_task_plan",
            "task_queue": [structural_id, *tail],
            "task_contexts": {
                structural_id: structural_context,
                **{
                    task_id: existing_contexts[task_id]
                    for task_id in tail
                    if task_id in existing_contexts
                },
            },
            "task_subtypes": {
                structural_id: "structural",
                **{
                    task_id: existing_subtypes[task_id]
                    for task_id in tail
                    if task_id in existing_subtypes
                },
            },
            "task_conditions": {
                structural_id: None,
                **{task_id: existing_conditions.get(task_id) for task_id in tail},
            },
            "selected_scheme_indices": scheme_indices,
            "source_turn_id": state.get("turn_id"),
        }
    )

    optimize_id = _next_unused_task_id("optimize", used)
    cfd_id = _next_unused_task_id("simulate", used)
    optimized_structural_id = _next_unused_task_id("simulate", used)
    config = state.get("optimization_config")
    algorithm = str(config.get("algorithm", "")).upper() if isinstance(config, Mapping) else ""
    optimize_context = (
        f"Continue optimizing {selection} with the existing {algorithm or 'configured'} "
        "algorithm, design targets, and tolerances."
        if lang == "en"
        else f"使用既有{algorithm or '配置'}算法、设计目标和容差继续优化{selection}"
    )
    cfd_context = (
        f"Run complete CFD post-processing for the latest optimized {selection} "
        "and check the design targets."
        if lang == "en"
        else f"对最新优化后的{selection}重新执行完整 CFD 仿真、后处理及设计目标验收"
    )
    optimized_structural_context = (
        f"Run structural verification for the same latest optimized {selection} "
        "after CFD acceptance."
        if lang == "en"
        else f"对同一批最新优化后的{selection}在 CFD 性能校核通过后执行结构强度校核"
    )
    optimize_action = normalize_pending_action(
        {
            "kind": "execute_task_plan",
            "task_queue": [
                optimize_id,
                cfd_id,
                optimized_structural_id,
                *tail,
            ],
            "task_contexts": {
                optimize_id: optimize_context,
                cfd_id: cfd_context,
                optimized_structural_id: optimized_structural_context,
                **{
                    task_id: existing_contexts[task_id]
                    for task_id in tail
                    if task_id in existing_contexts
                },
            },
            "task_subtypes": {
                cfd_id: "cfd",
                optimized_structural_id: "structural",
                **{
                    task_id: existing_subtypes[task_id]
                    for task_id in tail
                    if task_id in existing_subtypes
                },
            },
            "task_conditions": {
                optimize_id: None,
                cfd_id: None,
                optimized_structural_id: None,
                **{task_id: existing_conditions.get(task_id) for task_id in tail},
            },
            "selected_scheme_indices": scheme_indices,
            "source_turn_id": state.get("turn_id"),
        }
    )
    if structural_action is None or optimize_action is None:
        raise ValueError("CFD 性能校核待确认计划无法标准化")
    decision = normalize_cfd_acceptance_decision(
        {
            "kind": "cfd_acceptance_decision",
            "scheme_indices": scheme_indices,
            "structural_action": structural_action,
            "optimize_action": optimize_action,
            "question": _format_cfd_acceptance_question(assessments, lang),
        }
    )
    if decision is None:
        raise ValueError("CFD 性能校核待确认决策无法标准化")
    return decision


def _local_result_file(value: Any) -> str | None:
    """Accept only internal/local compatibility files, never public artifact URLs."""

    if not isinstance(value, (str, os.PathLike)):
        return None
    raw = os.fspath(value)
    if raw.startswith(("/api/", "http://", "https://", "artifact-")):
        return None
    candidate = os.path.abspath(raw)
    return candidate if os.path.isfile(candidate) else None


def _local_result_directory(value: Any) -> str | None:
    if not isinstance(value, (str, os.PathLike)):
        return None
    raw = os.fspath(value)
    if raw.startswith(("/api/", "http://", "https://", "artifact-")):
        return None
    candidate = os.path.abspath(raw)
    return candidate if os.path.isdir(candidate) else None


def _characteristic_plot(
    speed_result: Any,
    *,
    allow_partial: bool = False,
) -> str | None:
    """Return a complete plot, or an explicitly usable partial plot on fallback."""

    if not isinstance(speed_result, Mapping):
        return None
    status = str(speed_result.get("status") or "").strip().lower()
    complete = speed_result.get("success") is True or status in {
        "success",
        "completed",
    }
    usable_partial = allow_partial and speed_result.get("usable") is True and status == "partial"
    if not complete and not usable_partial:
        return None
    plot_file = speed_result.get("plot_file")
    if not isinstance(plot_file, str) or not plot_file.strip():
        return None
    return plot_file


def _speed_fraction(value: Any) -> float | None:
    try:
        fraction = float(value)
    except (TypeError, ValueError):
        return None
    return fraction


def _select_characteristic_representative(result: Any) -> str | None:
    """Select merged, complete design/first, then usable partial speed plots."""

    if not isinstance(result, Mapping):
        return None
    merged = result.get("multi_speed_plot")
    if isinstance(merged, str) and merged.strip():
        return merged

    speed_results = result.get("speed_results")
    if not isinstance(speed_results, Mapping):
        return None
    items = list(speed_results.items())
    for speed, speed_result in items:
        fraction = _speed_fraction(speed)
        if fraction is not None and abs(fraction - 1.0) <= 1e-12:
            selected = _characteristic_plot(speed_result)
            if selected is not None:
                return selected
    for _speed, speed_result in items:
        selected = _characteristic_plot(speed_result)
        if selected is not None:
            return selected
    for speed, speed_result in items:
        fraction = _speed_fraction(speed)
        if fraction is not None and abs(fraction - 1.0) <= 1e-12:
            selected = _characteristic_plot(speed_result, allow_partial=True)
            if selected is not None:
                return selected
    for _speed, speed_result in items:
        selected = _characteristic_plot(speed_result, allow_partial=True)
        if selected is not None:
            return selected
    return None


def _characteristic_presentations(all_results: Any) -> list[dict[str, Any]]:
    """Project at most one deterministic characteristic image per scheme."""

    if not isinstance(all_results, list):
        return []
    candidates: list[tuple[int, int, str]] = []
    for item in all_results:
        if not isinstance(item, Mapping) or item.get("analysis_type") != "characteristic":
            continue
        scheme = item.get("scheme_index")
        if isinstance(scheme, bool) or not isinstance(scheme, int) or scheme < 1:
            continue
        image_path = _select_characteristic_representative(item.get("result"))
        if image_path is None:
            continue
        raw_version = item.get("version")
        version = (
            raw_version if isinstance(raw_version, int) and not isinstance(raw_version, bool) else 0
        )
        candidates.append((scheme, version, image_path))

    presentations: list[dict[str, Any]] = []
    seen_schemes: set[int] = set()
    for scheme, _version, image_path in sorted(
        candidates,
        key=lambda candidate: (candidate[0], -candidate[1], candidate[2]),
    ):
        if scheme in seen_schemes:
            continue
        seen_schemes.add(scheme)
        presentations.append(
            {
                "scheme": scheme,
                "image_path": image_path,
                "json_path": None,
                "type": "characteristic",
            }
        )
    return presentations


def _apply_characteristic_presentations(
    state: MultiAgentState,
    all_results: Any,
) -> list[dict[str, Any]]:
    """Write the shared Web presentation fields only when a plot exists."""

    presentations = _characteristic_presentations(all_results)
    if presentations:
        state["visualization_path"] = presentations[0]["image_path"]
        state["visualization_json_path"] = None
        state["_visualization_all_schemes"] = presentations
    return presentations


def _characteristic_plot_warnings(all_results: Any) -> list[tuple[int, str]]:
    """Collect plotting warnings in stable scheme/version/result order."""

    if not isinstance(all_results, list):
        return []
    collected: list[tuple[int, int, int, str]] = []
    for item in all_results:
        if not isinstance(item, Mapping) or item.get("analysis_type") != "characteristic":
            continue
        scheme = item.get("scheme_index")
        if isinstance(scheme, bool) or not isinstance(scheme, int) or scheme < 1:
            continue
        version = item.get("version")
        safe_version = version if isinstance(version, int) and not isinstance(version, bool) else 0
        result = item.get("result")
        warnings = result.get("plot_warnings") if isinstance(result, Mapping) else None
        if not isinstance(warnings, list):
            continue
        for index, warning in enumerate(warnings):
            if isinstance(warning, str) and warning.strip():
                collected.append((scheme, safe_version, index, warning.strip()))
    collected.sort(key=lambda item: (item[0], -item[1], item[2], item[3]))
    return [(scheme, warning) for scheme, _version, _index, warning in collected]


def _resolve_cfd_target(user_input: str, proposed_target: str | None) -> str:
    """保留显式提前终止请求，其余 CFD 请求默认执行完整流程。"""
    text = " ".join(str(user_input or "").strip().lower().split())
    if any(
        keyword in text
        for keyword in (
            "仅求解",
            "只求解",
            "只做求解",
            "到求解为止",
            "不要后处理",
            "无需后处理",
            "solve only",
            "without post-processing",
        )
    ):
        return "solve"
    if any(
        keyword in text
        for keyword in (
            "仅后处理",
            "只后处理",
            "不要可视化",
            "无需可视化",
            "不做可视化",
            "post only",
            "post-processing only",
            "without visualization",
        )
    ):
        return "post"
    if proposed_target == "geometry" and any(keyword in text for keyword in ("几何", "geometry")):
        return "geometry"
    if proposed_target == "mesh_pre" and any(
        keyword in text for keyword in ("网格", "前处理", "mesh")
    ):
        return "mesh_pre"
    if proposed_target == "post" and any(
        keyword in text for keyword in ("后处理", "post-processing", "post processing")
    ):
        return "post"
    return "cfd_visualization"


def _simulation_expert_node_body(state: MultiAgentState) -> MultiAgentState:
    """
    CFD仿真专家Agent - 智能规划与执行CFD仿真任务链

    核心能力:
    1. 解析用户请求的目标任务和方案号
    2. 检测方案当前的文件状态
    3. 调用LLM智能规划执行路径
    4. 按序执行任务，实时推送进度
    5. 支持提前结束（同次求解不可恢复）

    任务链：几何生成 → 前处理 → 求解（可提前结束）→ 后处理 → 仿真可视化
    """

    current_task_id = current_task_instance_id(state, "simulate")
    current_subtype = (state.get("task_subtypes") or {}).get(current_task_id)
    current_task_label = task_display_name(state, current_task_id)

    print(f"\n{'=' * 60}")
    print(f"[SimulationExpert] 开始处理{current_task_label}任务...")
    print(f"{'=' * 60}")

    try:
        prefetched_result = (state.get("task_results") or {}).get(current_task_id)
        if (
            current_subtype == "structural"
            and isinstance(prefetched_result, dict)
            and prefetched_result.get("_pipeline_prefetched") is True
        ):
            prefetched_result["_pipeline_prefetched"] = False
            prefetched_result["_pipeline_consumed"] = True
            response_msg = str(prefetched_result.get("summary") or "结构强度流水线结果已就绪。")
            state["final_result"] = response_msg
            print(
                f"[SimulationExpert] 结构任务 {current_task_id} 使用 CFD 阶段预取结果，"
                "不重复调用求解器"
            )
            if state.get("task_mode") == "sequential":
                return _handle_next_task(
                    state,
                    current_task_id,
                    response_msg,
                    phase=str(prefetched_result.get("phase") or "failed"),
                )
            state.setdefault("messages", []).append(AIMessage(content=response_msg))
            state["next_action"] = EdgeConditions.TO_END
            return state

        user_input = state.get("user_input", "")
        followup_specs = None
        characteristic_explicit_parameters: Dict[str, Any] | None = None
        explicit_simulation_instance = current_subtype in {
            "cfd",
            "structural",
            "characteristic",
            "postprocess",
        }
        pipeline_structural_task_id = (
            _next_structural_pipeline_task(state, current_task_id)
            if current_subtype == "cfd"
            else None
        )

        # ==================== 检查是否是恢复状态（反问回答）====================
        is_followup_answer = is_followup_response(state, AgentNames.SIMULATION_EXPERT)

        # 获取仿真任务专属的参数子句
        simulate_context = get_current_task_context(state, current_task_id)

        # ==================== 处理"求解后是否继续"的反问回答 ====================
        if is_followup_answer and state.get("_sim_followup_context"):
            ctx = state["_sim_followup_context"]
            answer = user_input.strip().lower()
            clear_followup_state(state)
            state["_sim_followup_context"] = None

            print(f"[SimulationExpert] 用户回答求解后续: {answer}")

            # 解析用户选择
            want_viz = False
            want_post_only = False
            want_done = False

            if answer in ["1", "可视化", "流场可视化", "visualization"]:
                want_viz = True
            elif answer in ["2", "仅后处理", "post only", "后处理"]:
                want_post_only = True
            elif answer in ["3", "不需要", "不用", "done", "no", "不", "够了"]:
                want_done = True
            else:
                # 尝试关键词匹配
                if any(kw in answer for kw in ["可视化", "visualization", "流场", "3d"]):
                    want_viz = True
                elif any(kw in answer for kw in ["后处理", "post", "导出"]):
                    want_post_only = True
                elif any(kw in answer for kw in ["不", "no", "够", "done", "不需要", "不用"]):
                    want_done = True
                else:
                    want_viz = True  # 默认执行完整流程

            if want_done:
                lang = get_lang_from_state(state)
                done_msg = "✅ " + (
                    "Simulation completed. No further processing."
                    if lang == "en"
                    else "仿真已完成，无需后续处理。"
                )
                state["final_result"] = done_msg
                state["messages"].append(AIMessage(content=done_msg))
                state["next_action"] = EdgeConditions.TO_END
                return state

            # 用户要继续：保留每一项的方案、版本、分析类型，禁止二次 LLM
            # 把历史版本改写为当前版本或产生错误的方案×分析类型笛卡尔积。
            result_items = ctx.get("all_results") or []
            followup_specs = []
            for item in result_items:
                analysis_type = item.get("analysis_type", "cfd")
                scheme_idx = item.get("scheme_index")
                version = item.get("version")
                if (
                    analysis_type in {"cfd", "structural"}
                    and isinstance(scheme_idx, int)
                    and isinstance(version, int)
                    and version > 0
                ):
                    if analysis_type == "cfd":
                        target = "cfd_visualization" if want_viz else "post"
                    elif want_viz:
                        target = "structural_visualization"
                    else:
                        continue
                    followup_specs.append(
                        {
                            "scheme_index": scheme_idx,
                            "version": version,
                            "analysis_type": analysis_type,
                            "target_task": target,
                        }
                    )

            clauses = []
            for spec in followup_specs:
                target_label = {
                    "post": "CFD后处理",
                    "cfd_visualization": "CFD后处理和流场可视化",
                    "structural_visualization": "结构强度可视化",
                }[spec["target_task"]]
                clauses.append(f"对方案{spec['scheme_index']} v{spec['version']}执行{target_label}")

            if not clauses:
                done_msg = "✅ " + (
                    "No applicable follow-up step."
                    if get_lang_from_state(state) == "en"
                    else "没有适用的后续步骤。"
                )
                state["final_result"] = done_msg
                state["messages"].append(AIMessage(content=done_msg))
                state["next_action"] = EdgeConditions.TO_END
                return state

            input_for_extraction = "，并且".join(clauses)
            print(f"[SimulationExpert] 重构输入: {input_for_extraction}")
            # 清除 followup 标记，以正常流程继续
            is_followup_answer = False

        if is_followup_answer:
            input_for_extraction = user_input
            print(
                f"[SimulationExpert] 【反问回答】使用当前用户输入: {user_input[:50] if user_input else '(空)'}..."
            )
        elif simulate_context:
            input_for_extraction = simulate_context
            print(f"[SimulationExpert] 【任务分离】使用仿真专属子句: {simulate_context[:60]}...")
        else:
            original_input = state.get("original_user_input")
            input_for_extraction = original_input if original_input else user_input
            print(
                f"[SimulationExpert] 使用用户输入: {input_for_extraction[:50] if input_for_extraction else '(空)'}..."
            )

        memory = get_memory()
        raw_task_parameters = (state.get("task_parameters") or {}).get(current_task_id, {})
        characteristic_followup = state.get("_characteristic_followup_context")
        supplied_parameters = (
            characteristic_followup.get("parameters", {})
            if is_followup_answer and isinstance(characteristic_followup, dict)
            else raw_task_parameters
        )
        characteristic_semantic = _characteristic_requested_for_task(
            current_subtype,
            input_for_extraction or "",
        )
        parsed_characteristic = (
            parse_characteristic_parameters(
                input_for_extraction or "",
                supplied_parameters,
            )
            if characteristic_semantic
            else {}
        )
        if current_subtype == "characteristic" or parsed_characteristic.get("mode"):
            current_subtype = "characteristic"
            state.setdefault("task_subtypes", {})[current_task_id] = "characteristic"
            explicit_simulation_instance = True
            characteristic_explicit_parameters = parsed_characteristic
            state.setdefault("task_parameters", {})[current_task_id] = deepcopy(
                parsed_characteristic
            )

            if (
                parsed_characteristic.get("mode") == "map"
                and "speed_fractions" not in parsed_characteristic
            ):
                try:
                    session_speeds = normalize_characteristic_parameters(
                        memory.get_simulation_config("characteristic")
                    ).get("speed_fractions", [])
                except ValueError:
                    session_speeds = []
                if len(session_speeds) >= 2:
                    parsed_characteristic["speed_fractions"] = session_speeds
                    state["task_parameters"][current_task_id] = deepcopy(parsed_characteristic)
                else:
                    state["_characteristic_followup_context"] = {
                        "task_id": current_task_id,
                        "parameters": deepcopy(parsed_characteristic),
                    }
                    question = (
                        "Please provide the speed set or range for the characteristic map, "
                        "for example 70%, 80%, 90%, 100%, or 70%–100%."
                        if get_lang_from_state(state) == "en"
                        else "请提供特性图的转速集合或范围，例如 70%、80%、90%、100%，"
                        "或 70%～100%。收到转速前不会启动求解器。"
                    )
                    return trigger_followup_question(
                        state,
                        AgentNames.SIMULATION_EXPERT,
                        question,
                        "特性图缺少转速集合",
                    )

            if isinstance(characteristic_followup, dict):
                state["_characteristic_followup_context"] = None
                clear_followup_state(state)

        # ==================== 检查是否有设计方案 ====================
        design_params = state.get("design_params")
        stored_design = state.get("task_results", {}).get("design")

        if not design_params and stored_design:
            design_params = stored_design
            state["design_params"] = stored_design

        active_ref = state.get("active_design_ref") or {}
        task_id = (
            (design_params or {}).get("task_id")
            or active_ref.get("design_task_id")
            or memory.get_active_task_id()
        )
        selected_optimization_output = state.get("selected_optimization_output")
        if not isinstance(selected_optimization_output, dict):
            selected_optimization_output = memory.current_state.get("selected_optimization_output")
        if not isinstance(selected_optimization_output, dict):
            selected_optimization_output = {}

        is_postprocess_request = current_subtype == "postprocess" or is_b2b_postprocess_request(
            input_for_extraction or ""
        )

        if not design_params or (not task_id and not is_postprocess_request):
            # 没有设计方案，提示用户
            question = f"""⚠️ **{current_task_label}需要叶片设计方案**

当前没有可用的设计方案。请先执行设计任务生成叶片方案，然后再进行{current_task_label}。

示例：
- "设计一个流量16 kg/s、效率0.87、压比1.6的叶片"
- "生成5个设计方案"

设计完成后，您可以对指定方案进行仿真分析。"""

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.SIMULATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        # ==================== 获取可用方案数量 ====================
        available_count = get_available_scheme_count(design_params)
        print(f"[SimulationExpert] 可用方案数量: {available_count}")

        active_schemes = list(state.get("selected_scheme_indices") or [])
        selected_optimization_scheme = selected_optimization_output.get("scheme_index")
        if (
            type(selected_optimization_scheme) is int
            and 1 <= selected_optimization_scheme <= available_count
        ):
            active_schemes = [selected_optimization_scheme]
        if not active_schemes:
            active_schemes = [
                int(item["scheme_index"])
                for item in active_ref.get("schemes", [])
                if isinstance(item, dict) and type(item.get("scheme_index")) is int
            ]

        # 指定叶高二维云图是“读取已有结果”的独立后处理动作。该分支必须
        # 位于状态检查和 LLM 仿真规划之前，防止误触发几何、网格或求解器。
        if is_postprocess_request:
            try:
                b2b_request = parse_b2b_request(input_for_extraction or "")
            except (UnsupportedB2BVariableError, ValueError) as exc:
                response_msg = f"无法生成二维叶高云图：{exc}"
                state["error_message"] = response_msg
                state["final_result"] = response_msg
                state.setdefault("messages", []).append(AIMessage(content=response_msg))
                state["next_action"] = EdgeConditions.TO_END
                return state
            if b2b_request is None:
                response_msg = "未识别要提取的叶高云图变量或叶高位置。"
                state["error_message"] = response_msg
                state["final_result"] = response_msg
                state.setdefault("messages", []).append(AIMessage(content=response_msg))
                state["next_action"] = EdgeConditions.TO_END
                return state

            requested_schemes = _explicit_scheme_indices(
                input_for_extraction or "",
                available_count,
                active_schemes,
            )
            explicit_version = _explicit_version_number(input_for_extraction or "")
            results: list[dict[str, Any]] = []
            failures: list[str] = []
            for scheme_index in requested_schemes:
                version = explicit_version or (
                    memory.get_current_scheme_version(task_id, scheme_index)
                    if task_id
                    else (state.get("component_state") or {}).get("design_version")
                )
                version = max(1, int(version or 1))
                try:
                    rendered = invoke_component_operation(
                        "compressor",
                        "render_b2b_contour",
                        task_id=task_id,
                        scheme_index=scheme_index,
                        version=version,
                        variable_keys=[item.key for item in b2b_request.variables],
                        spans=list(b2b_request.spans),
                        source_text=input_for_extraction or "",
                        source_run_id=(
                            (state.get("component_state") or {}).get("cfd_simulation_run_id")
                            or (state.get("component_state") or {}).get("simulation_run_id")
                        ),
                    )
                except Exception as exc:
                    failures.append(f"方案{scheme_index} v{version}：{exc}")
                    continue
                if isinstance(rendered, Mapping):
                    results.append(dict(rendered))

            if not results:
                response_msg = "二维叶高云图生成失败：" + (
                    "；".join(failures) or "没有可用的已发布CFD结果"
                )
                state["error_message"] = response_msg
                state["final_result"] = response_msg
                state.setdefault("messages", []).append(AIMessage(content=response_msg))
                state["next_action"] = EdgeConditions.TO_END
                return state

            all_images = [
                dict(image)
                for result in results
                for image in (result.get("images") or [])
                if isinstance(image, Mapping)
            ]
            first_image = next(
                (str(image.get("image_path")) for image in all_images if image.get("image_path")),
                None,
            )
            lines = [f"已从现有压气机CFD结果生成 {len(all_images)} 张二维叶高云图。"]
            for image in all_images:
                lines.append(
                    f"- 方案{int(image.get('scheme_index') or 1)} v"
                    f"{int(image.get('version') or 1)} · "
                    f"{float(image.get('span') or 0.5) * 100:g}%叶高 · "
                    f"{image.get('label_zh') or image.get('variable_key')}"
                )
            lines.append("- 本次只运行CFX-Post，没有启动NUMECA、CFX-Pre或CFX求解器。")
            if failures:
                lines.append("- 未完成：" + "；".join(failures))
            response_msg = "\n".join(lines)
            state["final_result"] = response_msg
            state["visualization_path"] = first_image
            state["_visualization_all_schemes"] = [
                {
                    "scheme": int(image.get("scheme_index") or 1),
                    "type": "b2b_contour",
                    "image_path": image.get("image_path"),
                    "run_id": next(
                        (
                            result.get("run_id")
                            for result in results
                            if image in (result.get("images") or [])
                        ),
                        None,
                    ),
                }
                for image in all_images
            ]
            state["run_id"] = results[-1].get("run_id")
            state["selected_scheme_indices"] = requested_schemes
            state.setdefault("task_results", {})[current_task_id] = {
                "subtype": "postprocess",
                "results": results,
                "images": all_images,
                "solver_started": False,
            }
            state["last_task"] = "simulate"
            if state.get("task_mode") == "sequential":
                return _handle_next_task(
                    state,
                    current_task_id,
                    response_msg,
                    image_path=first_image,
                )
            memory.add_assistant_message(response_msg, turn_id=state.get("turn_id"))
            state.setdefault("messages", []).append(AIMessage(content=response_msg))
            state["next_action"] = EdgeConditions.TO_END
            log_collaboration(
                state,
                AgentNames.SIMULATION_EXPERT,
                "user",
                "从已有CFD结果完成二维叶高流场后处理",
                details={
                    "schemes": requested_schemes,
                    "image_count": len(all_images),
                    "solver_started": False,
                },
            )
            return state

        # ==================== 使用LLM解析用户意图 ====================
        # 求解后的继续操作已包含精确方案/版本，不需要构造 LLM 客户端。
        llm = None
        status_description = ""
        if not explicit_simulation_instance:
            status_scheme = active_schemes[0] if active_schemes else 1
            status_version = (
                int(selected_optimization_output["version"])
                if selected_optimization_output.get("scheme_index") == status_scheme
                and type(selected_optimization_output.get("version")) is int
                else memory.get_current_scheme_version(task_id, status_scheme)
            )
            status_csv_path = invoke_component_operation(
                "compressor",
                "resolve_design_version_csv",
                task_id,
                status_scheme,
                status_version,
                legacy_reference=memory.get_scheme_csv_path(task_id, status_scheme, status_version),
            )

            # 旧 checkpoint 未提供 subtype 时保留状态分类与 LLM 兼容路径。
            status_result = invoke_registered_tool(
                "compressor",
                "cfd_status_check_tool",
                {
                    "scheme_index": status_scheme,
                    "csv_path": os.fspath(status_csv_path),
                    "task_id": task_id,
                    "version": status_version,
                },
                state=state,
            )
            if status_result.get("status") != "success":
                raise RuntimeError(status_result.get("message", "CFD 状态检查失败"))
            status = status_result.get("cfd_status", {})
            if status:
                available = bool(status.get("available", status.get("has_cfd_result", False)))
                run_status = status.get("run_status") or (
                    "available" if available else "not_available"
                )
                status_description = (
                    f"当前目标方案状态：方案{status_scheme} v{status_version}，"
                    f"CFD结果{'可用' if available else '不可用'}，运行状态={run_status}。\n"
                )

        # LLM分析用户意图
        analysis_prompt = f"""# 你的身份

你是**仿真分析智能体**，负责分析用户的仿真需求并规划执行路径。

# 系统说明

本系统支持两种类型的分析流程：

## 1. CFD仿真分析（流场分析）
- **几何生成** (geometry): 从设计参数生成geomTurbo几何文件
- **网格前处理** (mesh_pre): 使用NUMECA生成网格，使用CFX-Pre生成求解定义文件
- **CFD求解** (solve): 执行CFX求解器，可实时监控收敛
- **后处理** (post): 导出流场数据和性能指标
- **仿真可视化** (cfd_visualization): 交互式3D流场可视化

用途：分析叶片的流动特性，如压力分布、温度分布、马赫数、效率等气动性能。

## 2. 结构强度分析（应力分析）
- **几何生成** (geometry): 从设计参数生成geomTurbo几何文件（与CFD共用）
- **结构强度求解** (structural_solve): 运行结构强度求解器，计算应力和变形
- **强度可视化** (structural_visualization): 交互式3D应力可视化

用途：分析叶片在离心力作用下的应力分布、变形情况，评估结构安全性。

# 当前状态

可用设计方案数: {available_count}
{status_description}

# 用户输入

{input_for_extraction}

# 你的任务

分析用户输入，判断用户需要的是：
1. CFD仿真分析（流场分析）、结构强度分析（应力分析）、还是特性线计算（性能映射）
2. 用户想对哪个方案进行分析（方案号）
3. 用户的目标任务是什么（分析的终点）

# 返回格式

返回JSON：
{{
    "analysis_types": ["cfd"] 或 ["structural"] 或 ["characteristic"] 或 ["cfd", "structural"] 等组合，
    "scheme_indices": [方案号列表，如 [1] 或 [1, 2, 3]],
    "target_tasks": {{"cfd": "cfd_visualization", "structural": "structural_visualization", "characteristic": "characteristic_line"}}，
    "reason": "你的分析理由"
}}

**必须返回有效的JSON格式！**

# 理解用户意图

请仔细阅读用户输入，理解他们真正想要的：

1. **分析类型**：用户想做什么类型的分析？
   - 只涉及流动、CFD、压力分布、温度、马赫数、气动性能 → ["cfd"]
   - 只涉及强度、应力、结构、变形、离心力、载荷 → ["structural"]
   - 涉及特性线、喘振裕度、稳定裕度、多转速、工况映射、堵塞、失速 → ["characteristic"]
   - **同时**涉及两种（如"仿真可视化和结构强度可视化"）→ ["cfd", "structural"]
   - "仿真"、"仿真可视化"、"仿真分析"（未提及结构强度或特性线）默认是 ["cfd"]
   - 不确定时默认 ["cfd"]

2. **方案选择**：用户想分析哪些方案？
   - "方案1" → [1]
   - "方案1和方案2" 或 "对两个方案" → [1, 2]
   - "所有方案" → 返回所有可用方案号
   - 未指定时默认 [1]

3. **目标任务**：用户希望执行到哪一步？
   - CFD: geometry, mesh_pre, solve, post, cfd_visualization
   - 结构强度: geometry, structural_solve, structural_visualization
   - 特性线: characteristic_line（只有一步，自动完成完整特性线计算）
   - **重要**：根据用户意图精确判断目标步骤：
     - "运行CFD"/"仿真验证"/"CFD验证"/"校验性能"/"simulate" → target_task="cfd_visualization"（完整流程）
     - "仅求解"/"只求解"/"不要后处理" → target_task="solve"
     - "仿真可视化"/"流场可视化"/"流场分析" → target_task="cfd_visualization"（完整流程含后处理和可视化）
     - "仅后处理"/"不要可视化" → target_task="post"
     - "特性线"/"特性线计算"/"喘振裕度" → target_task="characteristic_line"
   - CFD默认执行完整流程到 cfd_visualization；只有用户明确要求阶段终点时才提前停止"""

        if explicit_simulation_instance:
            requested_schemes = _explicit_scheme_indices(
                input_for_extraction or "",
                available_count,
                active_schemes,
            )
            if pipeline_structural_task_id:
                structural_context = (state.get("task_contexts") or {}).get(
                    pipeline_structural_task_id,
                    "",
                )
                structural_schemes = (
                    _explicit_scheme_indices(
                        structural_context,
                        available_count,
                        active_schemes,
                    )
                    if _has_explicit_scheme_selection(structural_context)
                    else requested_schemes
                )
                cfd_version = _explicit_version_number(input_for_extraction or "")
                structural_version = _explicit_version_number(structural_context)
                if set(structural_schemes) != set(requested_schemes) or (
                    structural_version is not None and structural_version != cfd_version
                ):
                    print(
                        "[SimulationExpert] CFD/结构任务的方案或显式版本不一致，" "保留原有分批顺序"
                    )
                    pipeline_structural_task_id = None
            target = (
                "structural_visualization"
                if current_subtype == "structural"
                else (
                    "characteristic_line"
                    if current_subtype == "characteristic"
                    else "cfd_visualization"
                )
            )
            result = {
                "analysis_types": [current_subtype],
                "scheme_indices": requested_schemes,
                "target_tasks": {current_subtype: target},
                "reason": f"任务实例 {current_task_id} 已显式指定 {current_subtype}",
            }
        elif followup_specs:
            result = {
                "analysis_types": list(
                    dict.fromkeys(spec["analysis_type"] for spec in followup_specs)
                ),
                "scheme_indices": list(
                    dict.fromkeys(spec["scheme_index"] for spec in followup_specs)
                ),
                "target_tasks": {
                    spec["analysis_type"]: spec["target_task"] for spec in followup_specs
                },
                "reason": "使用已保存的求解结果版本继续后处理",
            }
        else:
            llm = create_llm(temperature=0.1)
            response = track_llm_call(
                llm,
                [HumanMessage(content=analysis_prompt)],
                "simulation_expert",
                "sim_intent_analysis",
            )
            result = extract_json_from_text(response.content)

        if not result:
            # LLM解析失败，使用默认值
            print(f"[SimulationExpert] LLM解析失败，使用默认值")
            result = {
                "analysis_type": "cfd",
                "scheme_indices": [1],
                "target_task": "cfd_visualization",
                "reason": "LLM解析失败，使用默认配置（完整CFD流程）",
            }

        # 兼容处理：支持新格式 analysis_types（列表）和旧格式 analysis_type（字符串）
        analysis_types = result.get("analysis_types") or result.get("analysis_type", "cfd")

        # 标准化为列表格式
        if isinstance(analysis_types, str):
            # 旧格式或单个类型
            if analysis_types == "both":
                analysis_types = ["cfd", "structural"]
            elif analysis_types in ["cfd", "structural", "characteristic"]:
                analysis_types = [analysis_types]
            else:
                print(
                    f"[SimulationExpert] 警告: 无效的分析类型 '{analysis_types}'，自动转换为 ['cfd']"
                )
                analysis_types = ["cfd"]
        elif isinstance(analysis_types, list):
            # 过滤无效类型
            valid_types = []
            for analysis_type in analysis_types[:3]:
                if (
                    analysis_type in ["cfd", "structural", "characteristic"]
                    and analysis_type not in valid_types
                ):
                    valid_types.append(analysis_type)
            if not valid_types:
                print(
                    f"[SimulationExpert] 警告: 分析类型列表无效 {analysis_types}，自动转换为 ['cfd']"
                )
                analysis_types = ["cfd"]
            else:
                analysis_types = valid_types
        else:
            analysis_types = ["cfd"]

        # 兼容处理：支持 scheme_index（单个）和 scheme_indices（列表）两种格式
        scheme_indices = result.get("scheme_indices") or result.get("scheme_index")
        if scheme_indices is None:
            scheme_indices = [1]
        elif isinstance(scheme_indices, int):
            scheme_indices = [scheme_indices]
        elif not isinstance(scheme_indices, list):
            scheme_indices = [1]
        scheme_indices = [
            idx for idx in scheme_indices if isinstance(idx, int) and not isinstance(idx, bool)
        ]
        scheme_indices = list(dict.fromkeys(scheme_indices))[: min(20, max(available_count, 1))]
        if not scheme_indices:
            scheme_indices = [1]
        explicit_scheme = bool(
            re.search(
                r"(?:方案|scheme)\s*#?\s*\d+|第\s*\d+\s*个",
                input_for_extraction or "",
                re.IGNORECASE,
            )
        ) or any(
            token in (input_for_extraction or "").lower()
            for token in ("所有方案", "全部方案", "all schemes")
        )
        if not explicit_scheme and active_schemes:
            scheme_indices = [
                index for index in active_schemes if 1 <= index <= available_count
            ] or scheme_indices
            print(f"[SimulationExpert] 承接活动设计方案: {scheme_indices}")

        # 处理 target_tasks（新格式支持每种分析类型有各自的目标）
        target_tasks = result.get("target_tasks", {})
        if not target_tasks or not isinstance(target_tasks, dict):
            # 旧格式兼容
            old_target = result.get("target_task", "")
            target_tasks = {}
            for atype in analysis_types:
                if atype == "cfd":
                    target_tasks["cfd"] = (
                        old_target
                        if old_target
                        in {"geometry", "mesh_pre", "solve", "post", "cfd_visualization"}
                        else "cfd_visualization"
                    )
                elif atype == "structural":
                    if old_target and "structural" in old_target:
                        target_tasks["structural"] = old_target
                    else:
                        target_tasks["structural"] = "structural_solve"
                else:
                    target_tasks["characteristic"] = "characteristic_line"

        # 确保每种分析类型都有对应的目标任务
        allowed_targets = {
            "cfd": {"geometry", "mesh_pre", "solve", "post", "cfd_visualization"},
            "structural": {"geometry", "structural_solve", "structural_visualization"},
            "characteristic": {"characteristic_line"},
        }
        default_targets = {
            "cfd": "cfd_visualization",
            "structural": "structural_solve",
            "characteristic": "characteristic_line",
        }
        for atype in analysis_types:
            target = target_tasks.get(atype)
            if target not in allowed_targets[atype]:
                target_tasks[atype] = default_targets[atype]
        if "cfd" in analysis_types and not followup_specs:
            target_tasks["cfd"] = _resolve_cfd_target(input_for_extraction, target_tasks.get("cfd"))
        target_tasks = {atype: target_tasks[atype] for atype in analysis_types}

        if followup_specs:
            analysis_types = list(dict.fromkeys(spec["analysis_type"] for spec in followup_specs))
            scheme_indices = list(dict.fromkeys(spec["scheme_index"] for spec in followup_specs))
            target_tasks = {spec["analysis_type"]: spec["target_task"] for spec in followup_specs}
        elif pipeline_structural_task_id:
            analysis_types = ["cfd", "structural"]
            target_tasks = {
                "cfd": target_tasks["cfd"],
                "structural": "structural_visualization",
            }

        print(
            f"[SimulationExpert] 解析结果: 分析类型={analysis_types}, 方案{scheme_indices}, 目标任务: {target_tasks}"
        )
        print(f"[SimulationExpert] 分析理由: {result.get('reason', '无')}")

        # 验证方案索引列表
        invalid_indices = [idx for idx in scheme_indices if idx < 1 or idx > available_count]
        if invalid_indices:
            question = f"""⚠️ **方案索引无效**

您请求的方案{invalid_indices}不存在。当前可用方案范围: 1 - {available_count}

请指定有效的方案进行仿真，例如：
- "对方案1进行CFD仿真"
- "对方案1和方案2进行仿真可视化"
"""
            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.SIMULATION_EXPERT
            state["messages"].append(AIMessage(content=question))
            return state

        # 过滤出有效的方案索引
        valid_scheme_indices = [idx for idx in scheme_indices if 1 <= idx <= available_count]

        # ✅ 成功解析，清除反问状态
        clear_followup_state(state)

        # ==================== 保存仿真状态 ====================
        state["simulation_scheme_indices"] = valid_scheme_indices  # 支持多方案
        state["simulation_target_tasks"] = target_tasks  # 新格式：每种分析类型的目标
        state["simulation_analysis_types"] = analysis_types  # 新格式：分析类型列表

        # ==================== 获取基础信息 ====================
        # task_id 已在入口处通过安全活动引用确定。

        # ==================== 多方案 × 多分析类型 并行处理（max_workers=2）====================
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import threading

        all_results = []
        held_cfd_assessments: list[dict[str, Any]] = []
        total_schemes = len(valid_scheme_indices)
        total_analysis_types = len(analysis_types)

        # 在主线程中预先提取版本信息和配置（这些需要访问LLM，不适合放在子线程）
        cfd_config = memory.get_simulation_config("cfd")
        structural_config = memory.get_simulation_config("structural")
        characteristic_session: Dict[str, Any] = {}
        if "characteristic" in analysis_types:
            explicit_parameters = (
                characteristic_explicit_parameters
                if characteristic_explicit_parameters is not None
                else parse_characteristic_parameters(input_for_extraction or "")
            )
            if (
                explicit_parameters.get("mode") == "map"
                and "speed_fractions" not in explicit_parameters
            ):
                raise ValueError("特性图缺少 speed_fractions，禁止启动求解器")
            characteristic_explicit_parameters = explicit_parameters
            characteristic_session = memory.get_simulation_config("characteristic")
        lang = get_lang_from_state(state)
        task_index_for_sse = state.get("current_task_index", 0) + 1
        total_tasks_for_sse = len(state.get("task_queue", [1]))

        # 显式实例不用 LLM：直接识别常见 vN/版本N 表达。
        if explicit_simulation_instance:
            version_matches = re.findall(
                r"(?:\bv\s*|版本\s*)(\d+)|第\s*(\d+)\s*版",
                input_for_extraction or "",
                re.IGNORECASE,
            )
            explicit_versions = [int(first or second) for first, second in version_matches]
            all_version_info = (
                {scheme_index: [explicit_versions[-1]] for scheme_index in valid_scheme_indices}
                if explicit_versions
                else {}
            )
        else:
            # Follow-up 使用已持久化的精确版本；旧请求才交给 LLM 提取版本。
            all_version_info = (
                None
                if followup_specs
                else _extract_version_info(input_for_extraction, llm, valid_scheme_indices)
            )

        active_design_versions = {
            int(item["scheme_index"]): int(item["design_version"])
            for item in active_ref.get("schemes", [])
            if isinstance(item, dict)
            and type(item.get("scheme_index")) is int
            and type(item.get("design_version")) is int
            and item["design_version"] > 0
        }

        pipeline_structural_requests: dict[int, dict[str, Any]] = {}
        if followup_specs:
            task_requests = list(followup_specs)
        elif pipeline_structural_task_id:
            task_requests = [
                {
                    "scheme_index": scheme_index,
                    "analysis_type": "cfd",
                    "target_task": target_tasks["cfd"],
                    "version": None,
                    "task_instance_id": current_task_id,
                    "task_index_for_sse": task_index_for_sse,
                }
                for scheme_index in valid_scheme_indices
            ]
            pipeline_structural_requests = {
                scheme_index: {
                    "scheme_index": scheme_index,
                    "analysis_type": "structural",
                    "target_task": target_tasks["structural"],
                    "version": None,
                    "task_instance_id": pipeline_structural_task_id,
                    "task_index_for_sse": task_index_for_sse + 1,
                }
                for scheme_index in valid_scheme_indices
            }
        else:
            task_requests = [
                {
                    "scheme_index": scheme_index,
                    "analysis_type": analysis_type,
                    "target_task": target_tasks.get(analysis_type),
                    "version": None,
                    "task_instance_id": current_task_id,
                    "task_index_for_sse": task_index_for_sse,
                }
                for scheme_index in valid_scheme_indices
                for analysis_type in analysis_types
            ]
        total_tasks_count = len(task_requests) + len(pipeline_structural_requests)
        settings = current_execution_settings()

        def _prepare_sim_task_param(
            task_request: dict[str, Any],
            task_order: int,
        ) -> dict[str, Any]:
            """Resolve one task only when its dependency is ready."""

            scheme_index = task_request["scheme_index"]
            current_analysis_type = task_request["analysis_type"]

            version = 1
            user_specified_version = task_request.get("version")

            _default_targets = {
                "cfd": "cfd_visualization",
                "structural": "structural_visualization",
                "characteristic": "characteristic_line",
            }
            current_target_task = task_request.get("target_task") or target_tasks.get(
                current_analysis_type,
                _default_targets.get(current_analysis_type, "cfd_visualization"),
            )

            # 版本识别
            if (
                user_specified_version is None
                and all_version_info
                and scheme_index in all_version_info
            ):
                specified_versions = all_version_info[scheme_index]
                if isinstance(specified_versions, list) and specified_versions:
                    user_specified_version = specified_versions[0]
                else:
                    user_specified_version = specified_versions

            if task_id:
                if user_specified_version:
                    version = user_specified_version
                elif (
                    selected_optimization_output.get("scheme_index") == scheme_index
                    and type(selected_optimization_output.get("version")) is int
                ):
                    version = int(selected_optimization_output["version"])
                elif scheme_index in active_design_versions:
                    version = active_design_versions[scheme_index]
                else:
                    version = memory.get_current_scheme_version(task_id, scheme_index)

            resolved_characteristic_snapshot = None
            if current_analysis_type == "characteristic":
                if characteristic_explicit_parameters is None:
                    raise RuntimeError("特性任务缺少显式参数上下文")
                source_identity = invoke_component_operation(
                    "compressor",
                    "resolve_published_cfd_source_identity",
                    task_id,
                    scheme_index,
                    version,
                )
                published_pressure = None
                if isinstance(source_identity, Mapping):
                    candidate = source_identity.get("outlet_pressure")
                    if not isinstance(candidate, bool):
                        try:
                            parsed_pressure = float(candidate)
                        except (TypeError, ValueError):
                            parsed_pressure = float("nan")
                        if parsed_pressure == parsed_pressure and parsed_pressure not in {
                            float("inf"),
                            float("-inf"),
                        }:
                            published_pressure = parsed_pressure
                if published_pressure is None:
                    published_pressure = _published_cfd_outlet_pressure(
                        memory,
                        task_id,
                        scheme_index,
                        version,
                    )
                resolved_characteristic_snapshot = _resolve_characteristic_snapshot(
                    characteristic_explicit_parameters,
                    characteristic_session,
                    published_cfd_pressure=published_pressure,
                    session_cfd_pressure=cfd_config.get(
                        "outlet_pressure",
                        1.8010919,
                    ),
                )

            # 检查是否需要重新计算
            force_recalculate = False
            original_version = version
            preflight_error = None

            if current_analysis_type == "structural" and memory.needs_recalculation(
                "structural", task_id, scheme_index
            ):
                force_recalculate = True
                new_version = memory.create_simulation_version(
                    task_id=task_id,
                    scheme_index=scheme_index,
                    analysis_type="structural",
                    config_used=structural_config,
                    reason="结构强度参数变更",
                )
                if new_version and new_version > version:
                    version = new_version
                else:
                    preflight_error = "结构参数变更后的新版本创建失败，已中止仿真"
            elif current_analysis_type == "cfd" and memory.needs_recalculation(
                "cfd", task_id, scheme_index
            ):
                force_recalculate = True
                new_version = memory.create_simulation_version(
                    task_id=task_id,
                    scheme_index=scheme_index,
                    analysis_type="cfd",
                    config_used=cfd_config,
                    reason="CFD参数变更",
                )
                if new_version and new_version > version:
                    version = new_version
                else:
                    preflight_error = "CFD参数变更后的新版本创建失败，已中止仿真"
            elif current_analysis_type == "characteristic" and memory.needs_recalculation(
                "characteristic", task_id, scheme_index
            ):
                # 特性参数只使同一设计版本的特性结果失效，不创建新的设计版本。
                force_recalculate = True

            # 设计参数文件只能由组件按 task/scheme/version 解析。
            current_csv_path = None
            if task_id and version and preflight_error is None:
                try:
                    current_csv_path = os.fspath(
                        invoke_component_operation(
                            "compressor",
                            "resolve_design_version_csv",
                            task_id,
                            scheme_index,
                            version,
                            legacy_reference=memory.get_scheme_csv_path(
                                task_id, scheme_index, version
                            ),
                        )
                    )
                except (OSError, RuntimeError, TypeError, ValueError) as exc:
                    preflight_error = (
                        f"方案{scheme_index} v{version} 的设计引用无效，禁止回退到其他方案: {exc}"
                    )

            return {
                "task_id": task_id,
                "scheme_index": scheme_index,
                "version": version,
                "original_version": original_version,
                "analysis_type": current_analysis_type,
                "target_task": current_target_task,
                "csv_path": current_csv_path,
                "force_recalculate": force_recalculate,
                "task_order": task_order,
                "preflight_error": preflight_error,
                "characteristic_config": (
                    deepcopy(resolved_characteristic_snapshot)
                    if current_analysis_type == "characteristic"
                    and resolved_characteristic_snapshot is not None
                    else None
                ),
                "task_instance_id": task_request.get(
                    "task_instance_id",
                    current_task_id,
                ),
                "task_index_for_sse": task_request.get(
                    "task_index_for_sse",
                    task_index_for_sse,
                ),
            }

        # 结构参数在对应 CFD 通过后再解析，避免失败方案提前创建结构版本。
        sim_task_params = [
            _prepare_sim_task_param(task_request, task_order)
            for task_order, task_request in enumerate(task_requests, 1)
        ]
        if "characteristic" in analysis_types:
            per_scheme_snapshots = {
                (f"{task_id}::{item['scheme_index']}::" f"v{item['version']}"): deepcopy(
                    item["characteristic_config"]
                )
                for item in sim_task_params
                if item.get("analysis_type") == "characteristic"
                and isinstance(item.get("characteristic_config"), dict)
            }
            state.setdefault("characteristic_config_by_scheme", {})[
                current_task_id
            ] = per_scheme_snapshots

        # ==================== 定义单任务执行函数 ====================
        _parallel_results_lock = threading.Lock()
        _completed_count = [0]  # 用列表实现线程安全的计数器

        def _run_single_sim_task(params):
            """在线程中执行单个仿真任务"""
            scheme_index = params["scheme_index"]
            version = params["version"]
            current_analysis_type = params["analysis_type"]
            current_target_task = params["target_task"]
            current_csv_path = params["csv_path"]
            force_recalculate = params["force_recalculate"]
            task_order = params["task_order"]
            event_task_id = params.get("task_instance_id", current_task_id)
            event_task_index = params.get("task_index_for_sse", task_index_for_sse)

            analysis_label = {
                "cfd": "CFD仿真",
                "structural": "结构强度分析",
                "characteristic": "特性线计算",
            }.get(current_analysis_type, "CFD仿真")
            print(
                f"\n[SimulationExpert] ========== [并行] 方案{scheme_index} - {analysis_label} ({task_order}/{total_tasks_count}) =========="
            )

            if params.get("preflight_error"):
                sim_result = {
                    "status": "error",
                    "completed_steps": [],
                    "results": {},
                    "message": params["preflight_error"],
                }
            elif current_analysis_type == "structural":
                _send_task_result(
                    task="simulate",
                    result=get_msg(
                        "sim_start_structural",
                        lang,
                        scheme=scheme_index,
                        version=version,
                        order=task_order,
                        total=total_tasks_count,
                    ),
                    task_index=event_task_index,
                    total_tasks=total_tasks_for_sse,
                    phase="started",
                    task_id=event_task_id,
                    task_type="simulate",
                    subtype=current_analysis_type,
                    component_id="compressor",
                )

                rotation_speed = (
                    structural_config.get("rotation_speed") if structural_config else None
                )
                density = structural_config.get("density") if structural_config else None
                youngs_modulus = (
                    structural_config.get("youngs_modulus") if structural_config else None
                )
                poisson_ratio = (
                    structural_config.get("poisson_ratio") if structural_config else None
                )

                sim_result = invoke_registered_tool(
                    "compressor",
                    "structural_simulation_tool",
                    {
                        "csv_path": current_csv_path,
                        "scheme_index": scheme_index,
                        "target_task": current_target_task,
                        "task_id": task_id,
                        "version": version,
                        "rotation_speed": rotation_speed,
                        "density": density,
                        "youngs_modulus": youngs_modulus,
                        "poisson_ratio": poisson_ratio,
                        "force_recalculate": force_recalculate,
                    },
                    state=state,
                )

                sim_succeeded = _simulation_succeeded(sim_result)
                if force_recalculate and sim_succeeded:
                    with _parallel_results_lock:
                        memory.clear_recalculation_flag("structural", task_id, scheme_index)
            elif current_analysis_type == "characteristic":
                _send_task_result(
                    task="simulate",
                    result=f"🔄 开始特性线计算：方案{scheme_index} v{version} ({task_order}/{total_tasks_count})",
                    task_index=event_task_index,
                    total_tasks=total_tasks_for_sse,
                    phase="started",
                    task_id=event_task_id,
                    task_type="simulate",
                    subtype=current_analysis_type,
                    component_id="compressor",
                )

                char_config = deepcopy(params.get("characteristic_config") or {})
                if not char_config:
                    raise RuntimeError("特性计算参数快照缺失")

                sim_result = invoke_registered_tool(
                    "compressor",
                    "characteristic_line_tool",
                    {
                        "scheme_index": scheme_index,
                        "csv_path": current_csv_path,
                        "task_id": task_id,
                        "version": version,
                        **char_config,
                    },
                    state=state,
                )
                sim_succeeded = _simulation_succeeded(sim_result)
                if force_recalculate and sim_succeeded:
                    with _parallel_results_lock:
                        memory.clear_recalculation_flag(
                            "characteristic",
                            task_id,
                            scheme_index,
                        )

            else:
                # 为并行 CFD 分配独立监控端口。旧基址 5001 会让方案 2
                # 占用主应用的 5002 端口，因此改用可配置的安全端口段。
                monitor_port_base = int(
                    settings.environment_value("ENGINE_AGENT_CFD_MONITOR_PORT_BASE", "5100")
                    or "5100"
                )
                web_port = monitor_port_base + (scheme_index - 1)
                if not 1024 <= web_port <= 65535:
                    raise ValueError(f"CFD 监控端口超出有效范围: {web_port}")

                _send_task_result(
                    task="simulate",
                    result=get_msg(
                        "sim_start_cfd",
                        lang,
                        scheme=scheme_index,
                        version=version,
                        order=task_order,
                        total=total_tasks_count,
                    ),
                    task_index=event_task_index,
                    total_tasks=total_tasks_for_sse,
                    phase="started",
                    task_id=event_task_id,
                    task_type="simulate",
                    subtype=current_analysis_type,
                    component_id="compressor",
                )

                sim_result = invoke_registered_tool(
                    "compressor",
                    "cfd_simulation_tool",
                    {
                        "csv_path": current_csv_path,
                        "scheme_index": scheme_index,
                        "target_task": current_target_task,
                        "task_id": task_id,
                        "version": version,
                        "outlet_pressure": (
                            cfd_config.get("outlet_pressure", 1.8010919)
                            if cfd_config
                            else 1.8010919
                        ),
                        "partition": int(
                            cfd_config.get("partitions", settings.cfx_solve_partitions)
                        ),
                        "max_iterations": int(
                            cfd_config.get("max_iterations", settings.cfx_max_iterations)
                        ),
                        "enable_web_monitor": True,
                        "force_recalculate": force_recalculate,
                        "web_port": web_port,
                        "target_mass_flow": (
                            (state.get("performance_targets") or {}).get("MassOut")
                        ),
                        "target_pressure_ratio": (
                            (state.get("performance_targets") or {}).get("PressRatio")
                        ),
                        "target_efficiency": (
                            (state.get("performance_targets") or {}).get("IsEff2")
                        ),
                        "performance_projection_seed": (f"{task_id}:{scheme_index}:{version}"),
                    },
                    state=state,
                )

                sim_succeeded = _simulation_succeeded(sim_result)
                if force_recalculate and sim_succeeded:
                    with _parallel_results_lock:
                        memory.clear_recalculation_flag("cfd", task_id, scheme_index)

            if explicit_simulation_instance and isinstance(sim_result, dict):
                sim_succeeded = _simulation_succeeded(sim_result)
                usable_partial = _simulation_partial_usable(
                    current_analysis_type,
                    sim_result,
                )
                if sim_succeeded or usable_partial:
                    try:
                        validate_run_id(sim_result.get("run_id"))
                    except ValueError:
                        sim_result = {
                            **sim_result,
                            "status": "error",
                            "success": False,
                            "message": (
                                f"任务实例 {event_task_id} 未返回合法 run_id，" "不得标记完成"
                            ),
                        }

            # 更新完成计数
            with _parallel_results_lock:
                _completed_count[0] += 1
                print(
                    f"[SimulationExpert] [并行] 方案{scheme_index} {analysis_label} 完成 ({_completed_count[0]}/{total_tasks_count})"
                )

            return {
                "task_id": task_id,
                "scheme_index": scheme_index,
                "version": version,
                "analysis_type": current_analysis_type,
                "target_task": current_target_task,
                "result": sim_result,
                "original_version": params["original_version"],
                "force_recalculate": force_recalculate,
                "config_used": (
                    deepcopy(params.get("characteristic_config"))
                    if current_analysis_type == "characteristic"
                    else None
                ),
            }

        def _execution_error_result(params, exc):
            print(
                f"[SimulationExpert] [并行] 方案{params['scheme_index']} "
                f"{params['analysis_type']} 异常: {exc}"
            )
            return {
                "task_id": task_id,
                "scheme_index": params["scheme_index"],
                "version": params["version"],
                "analysis_type": params["analysis_type"],
                "target_task": params["target_task"],
                "result": {
                    "status": "error",
                    "completed_steps": [],
                    "results": {},
                    "message": f"并行执行异常: {str(exc)}",
                },
                "original_version": params["original_version"],
                "force_recalculate": params["force_recalculate"],
            }

        def _future_result_or_error(future, params):
            try:
                return future.result()
            except Exception as exc:
                import traceback

                traceback.print_exc()
                return _execution_error_result(params, exc)

        def _blocked_structural_result(cfd_result, assessment):
            scheme_index = cfd_result["scheme_index"]
            request = pipeline_structural_requests[scheme_index]
            awaiting_user = bool(assessment.get("awaiting_user"))
            if awaiting_user:
                message = (
                    f"方案{scheme_index} CFD 未通过性能校核或已启用的求解收敛门控，"
                    "结构强度校核尚未启动，正在等待用户选择"
                )
                status = "awaiting_user"
                decision = "wait"
            else:
                message = f"方案{scheme_index} CFD 未通过完成校验，" "仅跳过该方案的结构强度校核"
                status = "skipped"
                decision = "skip"
            _send_task_result(
                task="simulate",
                result=message,
                task_index=request["task_index_for_sse"],
                total_tasks=total_tasks_for_sse,
                task_id=request["task_instance_id"],
                task_type="simulate",
                subtype="structural",
                decision=decision,
                phase="waiting" if awaiting_user else "skipped",
                component_id="compressor",
                workspace_update=_compressor_workspace_update(state),
            )
            return {
                "scheme_index": scheme_index,
                "version": cfd_result["version"],
                "analysis_type": "structural",
                "target_task": request["target_task"],
                "result": {
                    "status": status,
                    "success": False,
                    "completed_steps": [],
                    "results": {},
                    "message": message,
                    "cfd_design_target_acceptance": assessment,
                },
                "original_version": cfd_result["version"],
                "force_recalculate": False,
            }

        def _prepare_pipeline_structural_param(cfd_result):
            scheme_index = cfd_result["scheme_index"]
            request = dict(pipeline_structural_requests[scheme_index])
            request["version"] = cfd_result["version"]
            structural_order = len(task_requests) + valid_scheme_indices.index(scheme_index) + 1
            return _prepare_sim_task_param(request, structural_order)

        # ==================== 并行执行 ====================
        # 多转速特性线按线串行；单线内部失速端与堵塞端最多并行两个配置化 CFX 工况。
        # CFD/结构仿真分别使用请求绑定的 Settings 并发上限。
        if pipeline_structural_requests and len(sim_task_params) == 1:
            print("[SimulationExpert] 单方案 CFD→结构流水线，直接顺序执行")
            cfd_result = _run_single_sim_task(sim_task_params[0])
            all_results.append(cfd_result)
            assessment = _assess_cfd_pipeline_result(cfd_result, state)
            if assessment["pipeline_gate_passed"]:
                structural_param = _prepare_pipeline_structural_param(cfd_result)
                all_results.append(_run_single_sim_task(structural_param))
            else:
                if assessment.get("awaiting_user"):
                    held_cfd_assessments.append(assessment)
                all_results.append(_blocked_structural_result(cfd_result, assessment))
        elif pipeline_structural_requests:
            cfd_max_workers = _resolve_simulation_max_workers(
                ["cfd"],
                len(sim_task_params),
                settings,
            )
            structural_max_workers = _resolve_simulation_max_workers(
                ["structural"],
                len(pipeline_structural_requests),
                settings,
            )
            print(
                "[SimulationExpert] 按方案流水线启动: "
                f"{len(sim_task_params)} 个 CFD + "
                f"{len(pipeline_structural_requests)} 个结构任务, "
                f"cfd_max_workers={cfd_max_workers}, "
                f"structural_max_workers={structural_max_workers}"
            )
            _send_task_result(
                task="simulate",
                result=(
                    f"{'Per-scheme CFD-to-structural pipeline started' if lang == 'en' else '按方案 CFD→结构流水线启动'}: "
                    f"CFD {'max concurrency' if lang == 'en' else '最大并发'} = {cfd_max_workers}, "
                    f"{'structural max concurrency' if lang == 'en' else '结构最大并发'} = {structural_max_workers}"
                ),
                task_index=task_index_for_sse,
                total_tasks=total_tasks_for_sse,
                phase="started",
                task_id=current_task_id,
                task_type="simulate",
                subtype="cfd",
                component_id="compressor",
            )

            structural_future_to_params = {}
            with (
                ThreadPoolExecutor(max_workers=cfd_max_workers) as cfd_executor,
                ThreadPoolExecutor(max_workers=structural_max_workers) as structural_executor,
            ):
                cfd_future_to_params = {
                    cfd_executor.submit(
                        copy_context().run,
                        _run_single_sim_task,
                        params,
                    ): params
                    for params in sim_task_params
                }
                for future in as_completed(cfd_future_to_params):
                    params = cfd_future_to_params[future]
                    cfd_result = _future_result_or_error(future, params)
                    all_results.append(cfd_result)
                    assessment = _assess_cfd_pipeline_result(cfd_result, state)
                    if assessment["pipeline_gate_passed"]:
                        try:
                            structural_param = _prepare_pipeline_structural_param(cfd_result)
                        except Exception as exc:
                            import traceback

                            traceback.print_exc()
                            structural_param = {
                                "scheme_index": cfd_result["scheme_index"],
                                "version": cfd_result["version"],
                                "original_version": cfd_result["version"],
                                "analysis_type": "structural",
                                "target_task": pipeline_structural_requests[
                                    cfd_result["scheme_index"]
                                ]["target_task"],
                                "force_recalculate": False,
                            }
                            all_results.append(_execution_error_result(structural_param, exc))
                            continue
                        structural_future = structural_executor.submit(
                            copy_context().run,
                            _run_single_sim_task,
                            structural_param,
                        )
                        structural_future_to_params[structural_future] = structural_param
                    else:
                        if assessment.get("awaiting_user"):
                            held_cfd_assessments.append(assessment)
                        all_results.append(_blocked_structural_result(cfd_result, assessment))

                for future in as_completed(structural_future_to_params):
                    params = structural_future_to_params[future]
                    all_results.append(_future_result_or_error(future, params))

            print(
                "[SimulationExpert] 按方案流水线执行完毕: "
                f"{len(all_results)}/{total_tasks_count} 个任务返回结果"
            )
        elif total_tasks_count <= 1:
            # 只有1个任务，直接串行执行，无需线程池开销
            print(f"[SimulationExpert] 单任务模式，直接执行")
            all_results.append(_run_single_sim_task(sim_task_params[0]))
        else:
            max_parallel_simulations = _resolve_simulation_max_workers(
                analysis_types,
                total_tasks_count,
                settings,
            )
            print(
                f"[SimulationExpert] 并行模式启动: {total_tasks_count} 个任务, max_workers={max_parallel_simulations}"
            )
            _send_task_result(
                task="simulate",
                result=f"{'Parallel simulation started' if lang == 'en' else '并行仿真启动'}: "
                f"{total_tasks_count} {'tasks' if lang == 'en' else '个任务'}, "
                f"{'max concurrency' if lang == 'en' else '最大并发'} = {max_parallel_simulations}",
                task_index=task_index_for_sse,
                total_tasks=total_tasks_for_sse,
                phase="started",
                task_id=current_task_id,
                task_type="simulate",
                subtype=current_subtype,
                component_id="compressor",
            )

            with ThreadPoolExecutor(max_workers=max_parallel_simulations) as executor:
                future_to_params = {
                    executor.submit(copy_context().run, _run_single_sim_task, params): params
                    for params in sim_task_params
                }
                for future in as_completed(future_to_params):
                    params = future_to_params[future]
                    all_results.append(_future_result_or_error(future, params))

            print(
                f"[SimulationExpert] 并行执行完毕: {len(all_results)}/{total_tasks_count} 个任务返回结果"
            )

        # ==================== 汇总所有结果 ====================
        lang = get_lang_from_state(state)

        # 根据分析类型生成任务名称
        if len(analysis_types) > 1:
            # ★ 根据实际分析类型组合生成正确的名称
            atype_labels_zh = {"cfd": "CFD", "structural": "结构强度", "characteristic": "特性线"}
            atype_labels_en = {
                "cfd": "CFD",
                "structural": "Structural",
                "characteristic": "Characteristic",
            }
            labels = atype_labels_en if lang == "en" else atype_labels_zh
            combined = " + ".join(labels.get(t, t) for t in analysis_types)
            task_name_key = "sim_complete_both"
            task_name_display = combined
        elif analysis_types[0] == "structural":
            task_name_key = "sim_complete_structural"
            task_name_display = "Structural Analysis" if lang == "en" else "结构强度分析"
        elif analysis_types[0] == "characteristic":
            task_name_key = "sim_complete_characteristic"
            task_name_display = "Characteristic Line" if lang == "en" else "特性线计算"
        else:
            task_name_key = "sim_complete_cfd"
            task_name_display = "CFD Simulation" if lang == "en" else "CFD仿真"

        # 步骤名称映射（根据语言）
        step_names_zh = {
            "geometry": "几何生成",
            "mesh_pre": "网格前处理",
            "solve": "CFD求解",
            "post": "后处理",
            "cfd_visualization": "仿真可视化",
            "structural_solve": "结构强度求解",
            "structural_visualization": "强度可视化",
            "characteristic_line": "特性线计算",
        }
        step_names_en = {
            "geometry": "Geometry",
            "mesh_pre": "Mesh Pre-processing",
            "solve": "CFD Solving",
            "post": "Post-processing",
            "cfd_visualization": "CFD Visualization",
            "structural_solve": "Structural Solving",
            "structural_visualization": "Stress Visualization",
            "characteristic_line": "Characteristic Line",
        }
        step_names_all = step_names_en if lang == "en" else step_names_zh

        # 分析类型标签
        atype_labels = {
            "cfd": "CFD",
            "structural": get_msg("sim_type_structural", lang),
            "characteristic": "特性线" if lang != "en" else "Characteristic",
        }

        success_count = sum(1 for item in all_results if _simulation_succeeded(item.get("result")))
        usable_partial_count = sum(
            1
            for item in all_results
            if _simulation_partial_usable(
                item.get("analysis_type"),
                item.get("result"),
            )
        )
        stopped_count = sum(1 for item in all_results if _simulation_stopped(item.get("result")))
        skipped_count = sum(
            1
            for item in all_results
            if str((item.get("result") or {}).get("status", "")).lower() == "skipped"
        )
        waiting_count = sum(
            1
            for item in all_results
            if str((item.get("result") or {}).get("status", "")).lower() == "awaiting_user"
        )
        usable_count = success_count + usable_partial_count
        total_count = len(all_results)
        structural_detail_lines = [
            line
            for item in all_results
            if item.get("analysis_type") == "structural"
            for line in _compressor_structural_detail_lines(
                int(item.get("scheme_index") or 1),
                item.get("result") or {},
                lang,
            )
        ]
        failed_count = max(
            0,
            total_count
            - success_count
            - usable_partial_count
            - stopped_count
            - skipped_count
            - waiting_count,
        )
        presentation_warnings = []
        presentation_states = []
        for item in all_results:
            payload = item.get("result", {})
            presentation = payload.get("presentation")
            if isinstance(presentation, dict):
                presentation_states.append(str(presentation.get("status") or ""))
                if presentation.get("status") not in {"", "ready"}:
                    presentation_warnings.append(
                        (
                            item.get("scheme_index", 1),
                            item.get("analysis_type", "cfd"),
                            presentation.get("message") or "Viewer 暂不可用，可稍后从仿真卡片重试",
                        )
                    )
            for warning in payload.get("warnings") or []:
                entry = (
                    item.get("scheme_index", 1),
                    item.get("analysis_type", "cfd"),
                    str(warning),
                )
                if entry not in presentation_warnings:
                    presentation_warnings.append(entry)
        _apply_characteristic_presentations(state, all_results)
        plot_warnings = _characteristic_plot_warnings(all_results)

        if success_count == total_count:
            # 全部成功
            result_parts = []
            for r in all_results:
                scheme_idx = r["scheme_index"]
                ver = r["version"]
                atype = r.get("analysis_type", "cfd")
                atype_label = atype_labels.get(atype, atype)
                completed_steps = r["result"].get("completed_steps", [])
                completed_names = [step_names_all.get(s, s) for s in completed_steps]
                ver_str = f" v{ver}" if ver and ver > 1 else ""
                scheme_label = (
                    get_msg("scheme_n", lang, n=scheme_idx)
                    .replace("Scheme ", "")
                    .replace("方案", "")
                )
                if lang == "en":
                    result_parts.append(
                        f"- **Scheme {scheme_idx}{ver_str}** ({atype_label}): {' → '.join(completed_names)}"
                    )
                else:
                    result_parts.append(
                        f"- **方案{scheme_idx}{ver_str}**（{atype_label}）：{' → '.join(completed_names)}"
                    )

            response_msg = get_msg(task_name_key, lang, n=total_count) + "\n\n"
            response_msg += get_msg("sim_results_label", lang) + "\n"
            response_msg += chr(10).join(result_parts) + "\n\n"
            if structural_detail_lines:
                response_msg += chr(10).join(structural_detail_lines) + "\n\n"
            visualization_completed = any(
                step in {"cfd_visualization", "structural_visualization"}
                for result_item in all_results
                for step in result_item["result"].get("completed_steps", [])
            )
            visualization_ready = (
                any(status == "ready" for status in presentation_states)
                if presentation_states
                else visualization_completed
            )
            if visualization_ready:
                response_msg += get_msg("sim_view_interactive_hint", lang)

            # ==================== 引导用户：求解完成后询问是否继续后处理/可视化 ====================
            # 如果目标只到 solve，询问用户是否需要继续执行后处理和流场可视化
            all_targets = [r.get("target_task", "") for r in all_results]
            stopped_at_solve = all(t in ("solve", "structural_solve") for t in all_targets)

            if stopped_at_solve and success_count > 0:
                # 求解完成，引导用户
                has_cfd_result = any(r.get("analysis_type", "cfd") == "cfd" for r in all_results)
                has_structural_result = any(
                    r.get("analysis_type") == "structural" for r in all_results
                )
                if lang == "en":
                    followup = "\n\n---\n\n💡 **Solver completed successfully.** Would you like to proceed further?\n"
                    visualization_label = " + ".join(
                        filter(
                            None,
                            [
                                (
                                    "CFD post-processing and flow visualization"
                                    if has_cfd_result
                                    else ""
                                ),
                                "structural visualization" if has_structural_result else "",
                            ],
                        )
                    )
                    followup += f"1. **{visualization_label}**\n"
                    if has_cfd_result:
                        followup += "2. **CFD post-processing only** — Export performance metrics without visualization\n"
                    followup += "3. **Done** — No further processing needed\n\n"
                    followup += "Reply with 1, 2, 3, or describe what you need."
                else:
                    followup = "\n\n---\n\n💡 **求解已完成。** 是否需要继续执行后续步骤？\n"
                    visualization_label = " + ".join(
                        filter(
                            None,
                            [
                                "CFD后处理与流场可视化" if has_cfd_result else "",
                                "结构强度可视化" if has_structural_result else "",
                            ],
                        )
                    )
                    followup += f"1. **{visualization_label}**\n"
                    if has_cfd_result:
                        followup += "2. **仅CFD后处理** — 导出性能指标，不做可视化\n"
                    followup += "3. **不需要** — 求解结果已足够\n\n"
                    followup += "回复 1、2、3 或描述您的需求。"

                response_msg += followup
                state["final_result"] = response_msg

                # 设置反问状态，等待用户回答
                state["waiting_for_user"] = True
                state["user_question"] = followup
                state["pending_agent"] = AgentNames.SIMULATION_EXPERT
                state["next_action"] = EdgeConditions.TO_END

                # 保存仿真上下文，供用户回答后恢复
                state["_sim_followup_context"] = {
                    "analysis_types": analysis_types,
                    "scheme_indices": valid_scheme_indices,
                    "all_results": [
                        {
                            "scheme_index": r["scheme_index"],
                            "version": r["version"],
                            "analysis_type": r.get("analysis_type", "cfd"),
                        }
                        for r in all_results
                    ],
                }

                # 不在此处提前返回：先执行下方性能提取与 record_simulation_task，
                # 确保用户选择“完成”或关闭页面后求解记录仍已持久化。

            state["final_result"] = response_msg
        else:
            # 部分成功或全部失败
            result_parts = []
            for r in all_results:
                scheme_idx = r["scheme_index"]
                atype = r.get("analysis_type", "cfd")
                atype_label = atype_labels.get(atype, atype)
                status = r["result"]["status"]
                if _simulation_succeeded(r["result"]):
                    if lang == "en":
                        result_parts.append(f"- Scheme {scheme_idx} ({atype_label}): ✅ Success")
                    else:
                        result_parts.append(f"- 方案{scheme_idx}（{atype_label}）：✅ 成功")
                elif atype == "cfd" and _cfd_partial_usable(r["result"]):
                    if lang == "en":
                        result_parts.append(
                            f"- Scheme {scheme_idx} ({atype_label}): "
                            "⚠️ Ended early with usable results"
                        )
                    else:
                        result_parts.append(
                            f"- 方案{scheme_idx}（{atype_label}）：" "⚠️ 已提前结束，结果可用"
                        )
                elif atype == "characteristic" and _characteristic_partial_usable(r["result"]):
                    (
                        successful_lines,
                        partial_lines,
                        failed_lines,
                        cancelled_lines,
                    ) = _characteristic_line_counts(r["result"])
                    if lang == "en":
                        result_parts.append(
                            f"- Scheme {scheme_idx} ({atype_label}): ⚠️ Partial — "
                            f"{successful_lines} complete speed line(s), "
                            f"{partial_lines} partial speed line(s), "
                            f"{cancelled_lines} cancelled speed line(s), "
                            f"{failed_lines} failed speed line(s)"
                        )
                    else:
                        result_parts.append(
                            f"- 方案{scheme_idx}（{atype_label}）：⚠️ 部分完成"
                            f"（完整转速线 {successful_lines}，部分转速线 {partial_lines}，"
                            f"取消转速线 {cancelled_lines}，"
                            f"失败转速线 {failed_lines}）"
                        )
                elif status == "awaiting_user":
                    if lang == "en":
                        result_parts.append(
                            f"- Scheme {scheme_idx} ({atype_label}): " "⏳ Waiting for user choice"
                        )
                    else:
                        result_parts.append(f"- 方案{scheme_idx}（{atype_label}）：⏳ 等待用户选择")
                elif status == "skipped":
                    if lang == "en":
                        result_parts.append(
                            f"- Scheme {scheme_idx} ({atype_label}): "
                            "⏭️ Skipped because the upstream result is unavailable"
                        )
                    else:
                        result_parts.append(
                            f"- 方案{scheme_idx}（{atype_label}）：" "⏭️ 上游结果不可用，已跳过"
                        )
                elif _simulation_stopped(r["result"]):
                    if lang == "en":
                        result_parts.append(
                            f"- Scheme {scheme_idx} ({atype_label}): "
                            "⏹️ Ended early/cancelled without usable results"
                        )
                    else:
                        result_parts.append(
                            f"- 方案{scheme_idx}（{atype_label}）："
                            "⏹️ 已提前结束/取消，结果不可用"
                        )
                else:
                    error_msg = r["result"].get("message", get_msg("unknown_error", lang))
                    if lang == "en":
                        result_parts.append(
                            f"- Scheme {scheme_idx} ({atype_label}): ❌ Failed - {error_msg}"
                        )
                    else:
                        result_parts.append(
                            f"- 方案{scheme_idx}（{atype_label}）：❌ 失败 - {error_msg}"
                        )

            task_result_title = (
                get_msg(task_name_key, lang, n=total_count)
                .replace("✅ ", "")
                .replace("Completed", "Results")
                .replace("完成", "结果")
            )
            summary_icon = (
                "⚠️"
                if usable_count > 0 or waiting_count > 0 or skipped_count > 0
                else "⏹️" if stopped_count > 0 else "❌"
            )
            response_msg = (
                f"{summary_icon} {task_result_title} "
                f"（完整成功 {success_count}，部分可用 {usable_partial_count}，"
                f"等待 {waiting_count}，跳过 {skipped_count}，"
                f"提前结束/取消 {stopped_count}，失败 {failed_count}，"
                f"总计 {total_count}）\n\n"
                if lang != "en"
                else f"{summary_icon} {task_result_title} "
                f"(full success {success_count}, usable partial "
                f"{usable_partial_count}, waiting {waiting_count}, "
                f"skipped {skipped_count}, stopped/cancelled {stopped_count}, "
                f"failed {failed_count}, "
                f"total {total_count})\n\n"
            )
            response_msg += chr(10).join(result_parts)
            if structural_detail_lines:
                response_msg += "\n\n" + chr(10).join(structural_detail_lines)

            if usable_count == 0 and failed_count > 0:
                state["error_message"] = get_msg("sim_task_failed", lang, n=failed_count)
            else:
                # 部分成功是可用结果，不应被错误节点覆盖成 HTTP 422。
                state["error_message"] = None
            state["final_result"] = response_msg

        if presentation_warnings:
            warning_title = "Visualization warnings" if lang == "en" else "可视化提示"
            warning_lines = []
            for scheme, analysis_type, warning in presentation_warnings:
                label = atype_labels.get(analysis_type, analysis_type)
                warning_lines.append(
                    f"- Scheme {scheme} ({label}): {warning}"
                    if lang == "en"
                    else f"- 方案{scheme}（{label}）：{warning}"
                )
            response_msg += f"\n\n⚠️ **{warning_title}：**\n" + "\n".join(warning_lines)
            state["final_result"] = response_msg

        if plot_warnings:
            warning_title = "Plot warnings" if lang == "en" else "绘图提示"
            warning_colon = ":" if lang == "en" else "："
            warning_lines = [
                (f"- Scheme {scheme}: {warning}" if lang == "en" else f"- 方案{scheme}：{warning}")
                for scheme, warning in plot_warnings
            ]
            response_msg += f"\n\n⚠️ **{warning_title}{warning_colon}**\n" + "\n".join(
                warning_lines
            )
            state["final_result"] = response_msg

        # ==================== 提取并存储 CFD 后处理性能数据到记忆 ====================
        # 新结果优先携带结构化有限数；旧结果只允许通过受信 Artifact 按需兼容读取。
        memory = get_memory()
        for r in all_results:
            sim_result_data = r.get("result", {})
            if r.get("analysis_type", "cfd") != "cfd" or not isinstance(sim_result_data, Mapping):
                continue
            performance = dict(
                _extract_cfd_performance(
                    sim_result_data,
                    design_task_id=task_id,
                    scheme_index=r["scheme_index"],
                    design_version=r["version"],
                )
            )
            if not performance:
                continue
            scheme_idx = r["scheme_index"]
            ver = r["version"]
            cfd_perf_key = f"cfd_performance::{task_id}::scheme{scheme_idx}_v{ver}"
            memory.current_state[cfd_perf_key] = performance
            perf_summary = (
                f"\n\n📊 **CFD 物理验证性能指标（方案{scheme_idx} v{ver}）：**\n"
                f"- 流量：{_format_metric(performance.get('MassOut'), 4)} kg/s\n"
                f"- 总压比：{_format_metric(performance.get('PressRatio'), 4)}\n"
                f"- 等熵效率：{_format_metric(performance.get('IsEff2'), 4)}"
            )
            response_msg += perf_summary
            print(f"[SimulationExpert] 已记录结构化 CFD 性能数据: 方案{scheme_idx} v{ver}")

        # ==================== 提取并存储结构强度指标到记忆 ====================
        # 读取 应力计算结果.dat：7个应力分量（Sx,Sy,Sz,Sxy,Syz,Sxz,Seq）的最大/最小值
        # 文件格式：第1-2行表头，第3-9行为 ID max min（ID=7 即 Seq/Smises 等效应力）
        stress_component_names = {
            1: "Sx",
            2: "Sy",
            3: "Sz",
            4: "Sxy",
            5: "Syz",
            6: "Sxz",
            7: "Seq(Smises)",
        }

        for r in all_results:
            if r.get("analysis_type") != "structural":
                continue
            sim_result_data = r.get("result", {})
            solve_data = sim_result_data.get("results", {}).get("structural_solve", {})

            # 查找 应力计算结果.dat
            stress_file = _local_result_file(solve_data.get("stress_result_file"))
            if not stress_file:
                output_dir = _local_result_directory(solve_data.get("output_dir"))
                if output_dir:
                    candidate = os.path.join(output_dir, "应力计算结果.dat")
                    stress_file = _local_result_file(candidate)

            if not stress_file:
                continue

            try:
                # 读取文件（尝试多种编码）
                raw_bytes = open(stress_file, "rb").read()
                stress_text = None
                for enc in ["gb18030", "gbk", "utf-8", "latin-1"]:
                    try:
                        stress_text = raw_bytes.decode(enc)
                        break
                    except (UnicodeDecodeError, ValueError):
                        continue
                if not stress_text:
                    stress_text = raw_bytes.decode("latin-1")

                lines = [l.strip() for l in stress_text.strip().split("\n") if l.strip()]

                # 解析数据行（跳过前2行表头）
                stress_stats = {}
                for line in lines[2:]:
                    parts = line.split()
                    if len(parts) >= 3:
                        try:
                            comp_id = int(parts[0])
                            val_max = float(parts[1])
                            val_min = float(parts[2])
                            comp_name = stress_component_names.get(comp_id, f"S{comp_id}")
                            stress_stats[comp_name] = {"max": val_max, "min": val_min}
                        except (ValueError, IndexError):
                            continue

                if stress_stats:
                    scheme_idx = r["scheme_index"]
                    ver = r["version"]

                    # 存入记忆
                    struct_key = f"structural_stress::{task_id}::" f"scheme{scheme_idx}_v{ver}"
                    memory.current_state[struct_key] = stress_stats

                    # 构建表格摘要
                    lang = get_lang_from_state(state)
                    if lang == "en":
                        stress_summary = f"\n\n🔧 **Structural Stress Results (Scheme {scheme_idx} v{ver}):**\n\n"
                        stress_summary += "| Component | Max (Pa) | Min (Pa) |\n"
                    else:
                        stress_summary = f"\n\n🔧 **结构强度指标（方案{scheme_idx} v{ver}）：**\n\n"
                        stress_summary += "| 应力分量 | 最大值 (Pa) | 最小值 (Pa) |\n"
                    stress_summary += "|:---:|:---:|:---:|\n"
                    for comp_name, stats in stress_stats.items():
                        stress_summary += (
                            f"| {comp_name} | {stats['max']:.3e} | {stats['min']:.3e} |\n"
                        )

                    # Seq（等效应力）特别标记
                    seq_data = stress_stats.get("Seq(Smises)")
                    if seq_data:
                        smises_max = seq_data["max"]
                        memory.current_state[
                            f"smises_max::{task_id}::scheme{scheme_idx}_v{ver}"
                        ] = smises_max
                        if lang == "en":
                            stress_summary += f"\n> 💡 **Equivalent stress Seq(Smises) max = {smises_max:.3e} Pa** — compare with material yield strength to assess safety margin."
                        else:
                            stress_summary += f"\n> 💡 **等效应力 Seq(Smises) 最大值 = {smises_max:.3e} Pa**，可与材料屈服强度比较以判断安全裕度。"

                    response_msg += stress_summary
                    print(
                        f"[SimulationExpert] 已从 应力计算结果.dat 提取 {len(stress_stats)} 个应力分量"
                    )

            except Exception as e:
                print(f"[SimulationExpert] 提取结构强度指标失败: {e}")

        # ==================== 调用 record_simulation_task 写入 simulation_results ====================
        # 让 memory.current_state["simulation_results"] 有数据，供 Chat LLM 上下文引用
        for r in all_results:
            scheme_idx = r["scheme_index"]
            ver = r["version"]
            atype = r.get("analysis_type", "cfd")
            sim_result_data = r.get("result", {})

            # 提取已完成的步骤
            completed_steps = []
            results_dict = sim_result_data.get("results", {})
            for step_name, step_data in results_dict.items():
                if isinstance(step_data, dict) and step_data.get("status") == "success":
                    completed_steps.append(step_name)
            # 特性线工具直接返回 completed_steps 而非 results dict
            if not completed_steps and sim_result_data.get("completed_steps"):
                completed_steps = sim_result_data["completed_steps"]

            # 提取性能数据
            perf_data = None
            if atype == "cfd":
                structured_performance = _extract_cfd_performance(
                    sim_result_data,
                    design_task_id=task_id,
                    scheme_index=scheme_idx,
                    design_version=ver,
                )
                if structured_performance:
                    perf_data = dict(structured_performance)
                cfd_perf_key = f"cfd_performance::{task_id}::scheme{scheme_idx}_v{ver}"
                remembered = memory.current_state.get(cfd_perf_key)
                if not perf_data and isinstance(remembered, Mapping):
                    perf_data = dict(remembered)
            elif atype == "structural":
                struct_key = f"structural_stress::{task_id}::scheme{scheme_idx}_v{ver}"
                if struct_key in memory.current_state:
                    perf_data = memory.current_state[struct_key]
            elif atype == "characteristic":
                raw_speed = sim_result_data.get("speed_results") or {}
                perf_data = {
                    "surge_margin": sim_result_data.get("surge_margin"),
                    "speed_results_summary": {
                        str(k): {"num_points": v.get("num_points", 0) if isinstance(v, dict) else 0}
                        for k, v in raw_speed.items()
                    },
                    "multi_speed_plot": sim_result_data.get("multi_speed_plot"),
                    "multi_speed_csv": sim_result_data.get("multi_speed_csv"),
                }

            # CFD/结构 Viewer 只投影目录 Artifact ID，不把服务端路径写入会话。
            viz_reference = None
            viz_url = None
            viz_data = results_dict.get("cfd_visualization") or results_dict.get(
                "structural_visualization"
            )
            if isinstance(viz_data, dict):
                viz_reference = viz_data.get("artifact_id")
                viz_url = viz_data.get("visualization_url")
            # 特性线的可视化路径是多转速特性线图
            if atype == "characteristic" and not viz_reference:
                viz_reference = sim_result_data.get("multi_speed_plot")

            if atype == "characteristic":
                # 特性线使用专用记录方法
                try:
                    char_config = deepcopy(r.get("config_used") or {})
                    memory.record_characteristic_task(
                        scheme_index=scheme_idx,
                        status=sim_result_data.get("status", "unknown"),
                        config_used=char_config,
                        speed_results=sim_result_data.get("speed_results"),
                        surge_margin=sim_result_data.get("surge_margin"),
                        multi_speed_plot=sim_result_data.get("multi_speed_plot"),
                        multi_speed_csv=sim_result_data.get("multi_speed_csv"),
                        task_id=task_id,
                        version=ver,
                        turn_id=state.get("turn_id"),
                    )
                    print(f"[SimulationExpert] 已记录特性线任务到 memory: 方案{scheme_idx} v{ver}")
                except Exception as e:
                    print(f"[SimulationExpert] 记录特性线任务失败: {e}")
            else:
                try:
                    try:
                        simulation_run_id = validate_run_id(sim_result_data.get("run_id"))
                    except (AttributeError, ValueError):
                        simulation_run_id = None
                    memory.record_simulation_task(
                        scheme_index=scheme_idx,
                        analysis_type=atype,
                        target_task=r.get("target_task", ""),
                        completed_steps=completed_steps,
                        status=sim_result_data.get("status", "unknown"),
                        config_used=sim_result_data.get("config", {}),
                        task_id=task_id,
                        version=ver,
                        performance_data=perf_data,
                        visualization_path=viz_reference,
                        visualization_url=viz_url,
                        run_id=simulation_run_id,
                        turn_id=state.get("turn_id"),
                    )
                    print(
                        f"[SimulationExpert] 已记录仿真任务到 memory: 方案{scheme_idx} v{ver} {atype}"
                    )
                except Exception as e:
                    print(f"[SimulationExpert] 记录仿真任务失败: {e}")

        if state.get("cfd_acceptance_by_scheme"):
            memory.current_state["cfd_acceptance_by_scheme"] = dict(
                state["cfd_acceptance_by_scheme"]
            )

        if held_cfd_assessments and pipeline_structural_task_id:
            pending_decision = _build_cfd_acceptance_decision(
                state,
                pipeline_structural_task_id,
                held_cfd_assessments,
                lang,
            )
            decision_question = pending_decision["question"]
            response_msg = response_msg.rstrip() + "\n\n" + decision_question
            state["pending_cfd_acceptance"] = pending_decision
            state["pending_action"] = None
            state["selected_scheme_indices"] = list(pending_decision["scheme_indices"])
            state["waiting_for_user"] = True
            state["user_question"] = response_msg
            state["pending_agent"] = AgentNames.COORDINATOR

        # 更新 final_result 以包含性能数据
        state["final_result"] = response_msg

        # 存储结果
        def _build_instance_envelope(
            task_instance_id: str,
            subtype: str,
            items: list[dict[str, Any]],
            summary: str,
        ) -> tuple[dict[str, Any], bool]:
            runs = []
            successful_items = 0
            usable_partial_items = 0
            stopped_items = 0
            for item in items:
                payload = item.get("result", {})
                if _simulation_succeeded(payload):
                    successful_items += 1
                elif _simulation_partial_usable(subtype, payload):
                    usable_partial_items += 1
                elif _simulation_stopped(payload):
                    stopped_items += 1
                try:
                    run_id = validate_run_id(payload.get("run_id"))
                except ValueError:
                    continue
                runs.append(
                    {
                        "run_id": run_id,
                        "subtype": subtype,
                        "scheme_index": item.get("scheme_index"),
                        "design_version": item.get("version"),
                        "status": payload.get("status", "unknown"),
                    }
                )
            skipped_items = sum(
                1
                for item in items
                if str((item.get("result") or {}).get("status", "")).lower() == "skipped"
            )
            waiting_items = sum(
                1
                for item in items
                if str((item.get("result") or {}).get("status", "")).lower() == "awaiting_user"
            )
            completed = bool(items) and successful_items == len(items) and len(runs) == len(items)
            status = (
                "success"
                if completed
                else (
                    "cancelled"
                    if stopped_items == len(items)
                    else (
                        "skipped"
                        if skipped_items == len(items)
                        else (
                            "waiting"
                            if waiting_items == len(items)
                            else (
                                "partial" if successful_items or usable_partial_items else "error"
                            )
                        )
                    )
                )
            )
            phase = {
                "success": "completed",
                "partial": "partial",
                "waiting": "waiting",
                "skipped": "skipped",
                "cancelled": "cancelled",
                "error": "failed",
            }[status]
            envelope = {
                "task_id": task_instance_id,
                "task_type": "simulate",
                "subtype": subtype,
                "status": status,
                "phase": phase,
                "runs": runs,
                "summary": summary,
            }
            if subtype in {"cfd", "characteristic"}:
                envelope["usable_partial_items"] = usable_partial_items
                envelope["stopped_items"] = stopped_items
            return envelope, completed

        pipeline_current_summary = response_msg
        current_instance_envelope: Mapping[str, Any] | None = None
        if explicit_simulation_instance:
            if pipeline_structural_task_id:
                cfd_results = [item for item in all_results if item.get("analysis_type") == "cfd"]
                structural_results = [
                    item for item in all_results if item.get("analysis_type") == "structural"
                ]
                cfd_summary = _pipeline_instance_summary("cfd", cfd_results, lang)
                structural_summary = _pipeline_instance_summary(
                    "structural",
                    structural_results,
                    lang,
                )
                cfd_envelope, instance_completed = _build_instance_envelope(
                    current_task_id,
                    "cfd",
                    cfd_results,
                    cfd_summary,
                )
                cfd_envelope["design_target_acceptance"] = {
                    str(item["scheme_index"]): item["result"]["design_target_acceptance"]
                    for item in cfd_results
                    if isinstance(item.get("result"), Mapping)
                    and isinstance(
                        item["result"].get("design_target_acceptance"),
                        Mapping,
                    )
                }
                structural_envelope, _structural_completed = _build_instance_envelope(
                    pipeline_structural_task_id,
                    "structural",
                    structural_results,
                    structural_summary,
                )
                structural_envelope["_pipeline_prefetched"] = True
                structural_envelope["skipped_schemes"] = [
                    item["scheme_index"]
                    for item in structural_results
                    if str((item.get("result") or {}).get("status", "")).lower() == "skipped"
                ]
                structural_envelope["awaiting_user_schemes"] = [
                    item["scheme_index"]
                    for item in structural_results
                    if str((item.get("result") or {}).get("status", "")).lower() == "awaiting_user"
                ]
                task_results = state.setdefault("task_results", {})
                task_results[current_task_id] = cfd_envelope
                task_results[pipeline_structural_task_id] = structural_envelope
                pipeline_current_summary = cfd_summary
                current_instance_envelope = cfd_envelope
            else:
                current_results = [
                    item for item in all_results if item.get("analysis_type") == current_subtype
                ]
                envelope, instance_completed = _build_instance_envelope(
                    current_task_id,
                    current_subtype,
                    current_results,
                    response_msg,
                )
                state.setdefault("task_results", {})[current_task_id] = envelope
                current_instance_envelope = envelope
        else:
            instance_completed = True
            store_task_result(state, "simulate")

        # 记录到对话记忆
        memory.add_assistant_message(response_msg, turn_id=state.get("turn_id"))

        def _send_current_instance_terminal() -> None:
            if not isinstance(current_instance_envelope, Mapping):
                return
            _send_task_result(
                task="simulate",
                result=pipeline_current_summary,
                task_index=task_index_for_sse,
                total_tasks=total_tasks_for_sse,
                task_id=current_task_id,
                task_type="simulate",
                subtype=current_subtype,
                phase=str(current_instance_envelope.get("phase") or "failed"),
                component_id="compressor",
                workspace_update=_compressor_workspace_update(state),
            )

        if state.get("waiting_for_user"):
            _send_current_instance_terminal()
            if not state.get("messages") or state["messages"][-1].content != response_msg:
                state["messages"].append(AIMessage(content=response_msg))
            state["next_action"] = EdgeConditions.TO_END
            log_collaboration(
                state,
                AgentNames.SIMULATION_EXPERT,
                "user",
                "求解完成，询问用户是否继续后处理/可视化",
            )
            return state

        # 检查多任务序列
        if state.get("task_mode") == "sequential":
            if pipeline_structural_task_id:
                return _handle_next_task(
                    state,
                    current_task_id,
                    pipeline_current_summary,
                    phase=str(cfd_envelope.get("phase") or "failed"),
                )
            if instance_completed:
                return _handle_next_task(state, current_task_id, response_msg)
            _send_current_instance_terminal()
            state["next_action"] = EdgeConditions.TO_END
            return state

        if explicit_simulation_instance:
            _send_current_instance_terminal()
        state["messages"].append(AIMessage(content=response_msg))
        state["next_action"] = EdgeConditions.TO_END

        # 记录协作日志
        if not instance_completed:
            action_msg = (
                f"Simulation instance {current_task_id} failed"
                if lang == "en"
                else f"仿真实例 {current_task_id} 未完成"
            )
        elif lang == "en":
            schemes_str = ", ".join([f"Scheme {idx}" for idx in valid_scheme_indices])
            action_msg = f"Completed {task_name_display} ({schemes_str})"
        else:
            schemes_str = ", ".join([f"方案{idx}" for idx in valid_scheme_indices])
            action_msg = f"完成{task_name_display}（{schemes_str}）"
        log_collaboration(
            state,
            from_agent=AgentNames.SIMULATION_EXPERT,
            to_agent="user",
            action=action_msg,
            details={
                "analysis_types": analysis_types,
                "target_tasks": target_tasks,
                "schemes": valid_scheme_indices,
                "success_count": success_count,
                "usable_partial_count": usable_partial_count,
            },
        )

        return state

    except Exception as e:
        import traceback

        traceback.print_exc()

        error_msg = f"❌ {current_task_label}处理出错：{str(e)}"
        state["error_message"] = error_msg
        state["final_result"] = error_msg
        state["messages"].append(AIMessage(content=error_msg))
        state["next_action"] = EdgeConditions.TO_END

    return state


__all__ = [
    "simulation_expert_node",
]


def simulation_expert_node(state: MultiAgentState) -> MultiAgentState:
    from .execution import execute_expert_stage

    return execute_expert_stage(state, _simulation_expert_node_body, "simulate")
