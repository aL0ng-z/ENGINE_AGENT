"""Component-aware expert for overall, turbine and combustor workspaces."""

from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any, Mapping

from langchain_core.messages import HumanMessage

from engine_agent.engineering.combustion.common import COMBUSTION_SECTOR_COUNT
from engine_agent.engineering.performance.component import (
    project_component_simulation_requirements,
)
from engine_agent.engineering.turbomachinery_postprocess import (
    UnsupportedB2BVariableError,
    is_b2b_postprocess_request,
    parse_b2b_request,
)
from engine_agent.orchestration.domain.intent import (
    COMPONENT_INTENT_PATTERNS as _COMPONENT_INTENT_PATTERNS,
)
from engine_agent.orchestration.domain.intent import (
    DISPLAY_NAMES as _DISPLAY_NAMES,
)
from engine_agent.orchestration.domain.intent import (
    DISPLAY_NAMES_EN as _DISPLAY_NAMES_EN,
)
from engine_agent.orchestration.domain.task_plan import (
    component_task_contract as _component_task_contract_impl,
)
from engine_agent.orchestration.domain.task_plan import (
    normalized_component_tasks as _normalized_component_tasks_impl,
)
from engine_agent.orchestration.parsing.common import (
    NUMBER as _NUMBER,
)
from engine_agent.orchestration.parsing.common import (
    CHINESE_DIGITS as _CHINESE_DIGITS,
)
from engine_agent.orchestration.parsing.common import (
    extract_measurement as _extract_measurement,
)
from engine_agent.orchestration.parsing.common import (
    extract_number as _extract_number,
)
from engine_agent.orchestration.parsing.common import (
    is_rp3_lhv as _is_rp3_lhv,
)
from engine_agent.orchestration.parsing.common import (
    is_scheme_reference_number as _is_scheme_reference_number,
)
from engine_agent.orchestration.parsing.common import (
    negates as _negates,
)
from engine_agent.orchestration.parsing.common import (
    parse_candidate_count_token as _parse_candidate_count_token,
)
from engine_agent.orchestration.parsing.common import (
    parse_small_positive_integer as _parse_small_positive_integer,
)
from engine_agent.orchestration.parsing.common import (
    percent_fraction as _percent_fraction,
)
from engine_agent.orchestration.parsing.quantities import (
    _OVERALL_DEFAULT_TARGET,
)
from engine_agent.orchestration.parsing.quantities import (
    implicit_overall_target_update as _implicit_overall_target_update,
)
from engine_agent.orchestration.parsing.quantities import (
    last_overall_target_field as _last_overall_target_field,
)
from engine_agent.orchestration.parsing.quantities import (
    overall_fuel_type as _overall_fuel_type,
)
from engine_agent.orchestration.parsing.quantities import (
    overall_has_result_request as _overall_has_result_request,
)
from engine_agent.orchestration.parsing.quantities import (
    overall_report_mode as _overall_report_mode,
)
from engine_agent.orchestration.parsing.quantities import (
    overall_target_updates as _overall_target_updates,
)
from engine_agent.orchestration.parsing.quantities import (
    overall_validation_error as _overall_validation_error,
)
from engine_agent.orchestration.parsing.quantities import (
    requested_overall_candidate_count as _requested_overall_candidate_count,
)
from engine_agent.orchestration.parsing.quantities import (
    requested_overall_scheme_indices as _requested_overall_scheme_indices,
)
from engine_agent.orchestration.planning.intent_router import (
    resolve_component_intent as _resolve_component_intent_impl,
)
from engine_agent.orchestration.planning.performance import (
    detect_overall_action as _detect_overall_action_impl,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_candidate_parameter_lines as _combustion_candidate_parameter_lines,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_candidate_parameter_table as _combustion_candidate_parameter_table,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_full_annulus_flows as _combustion_full_annulus_flows,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_hole_rows_text as _combustion_hole_rows_text,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_performance_lines as _combustion_performance_lines,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_performance_table as _combustion_performance_table,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_summary_message as _combustion_summary_message,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_target_lines as _combustion_target_lines,
)
from engine_agent.orchestration.presentation.compressor_results import (
    compressor_summary_message as _compressor_summary_message,
)
from engine_agent.orchestration.presentation.common import (
    result_performance as _result_performance,
)
from engine_agent.orchestration.presentation.action_summary import (
    chat_message as _chat_message,
)
from engine_agent.orchestration.presentation.action_summary import (
    summary_message as _summary_message,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    ARTIFACT_ID as _ARTIFACT_ID,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    artifact_id_from_url as _artifact_id_from_url,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    stage_status as _stage_status,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    compressor_evaluation_performance as _compressor_evaluation_performance,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    component_pipeline_status as _component_pipeline_status,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    component_target_assessment as _component_target_assessment,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    completed_integrated_result_projection as _completed_integrated_result_projection,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    completed_pipeline_state_projection as _completed_pipeline_state_projection,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    pipeline_component_runs as _pipeline_component_runs,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    report_artifact_links as _report_artifact_links,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    whole_pipeline_status as _whole_pipeline_status,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    ACTION_LABELS as _ACTION_LABELS,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    checkpoint_pipeline as _checkpoint_pipeline,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    component_action_label as _component_action_label,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    component_name as _component_name,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    component_stage_workspace_update as _component_stage_workspace_update,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    pipeline_stage_summary as _pipeline_stage_summary,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    pipeline_stage_workspace_update as _pipeline_stage_workspace_update,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    project_performance_by_scheme as _project_performance_by_scheme,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    propagate_overall_requirements as _propagate_overall_requirements,
)
from engine_agent.orchestration.presentation.scheme_selection import (
    combustion_candidate_for_scheme as _combustion_candidate_for_scheme,
)
from engine_agent.orchestration.presentation.scheme_selection import (
    overall_candidate_for_scheme as _overall_candidate_for_scheme,
)
from engine_agent.orchestration.presentation.scheme_selection import (
    overall_capability_result as _overall_capability_result,
)
from engine_agent.orchestration.presentation.scheme_selection import (
    overall_status_result as _overall_status_result,
)
from engine_agent.orchestration.presentation.scheme_selection import (
    overall_stop_result as _overall_stop_result,
)
from engine_agent.orchestration.presentation.scheme_selection import (
    turbine_candidate_for_scheme as _turbine_candidate_for_scheme,
)
from engine_agent.orchestration.presentation.plan_messages import (
    overall_plan_message as _overall_plan_message_impl,
)
from engine_agent.orchestration.presentation.plan_messages import (
    unified_chat_plan_message as _unified_chat_plan_message,
)
from engine_agent.orchestration.parsing.quantities import (
    requested_combustion_candidate_count as _requested_combustion_candidate_count,
)
from engine_agent.orchestration.parsing.quantities import (
    requested_combustion_scheme_indices as _requested_combustion_scheme_indices,
)
from engine_agent.orchestration.parsing.quantities import (
    requested_turbine_candidate_count as _requested_turbine_candidate_count,
)
from engine_agent.orchestration.parsing.quantities import (
    requested_turbine_scheme_index as _requested_turbine_scheme_index,
)
from engine_agent.orchestration.parsing.quantities import (
    turbine_boundary_updates as _turbine_boundary_updates,
)
from engine_agent.orchestration.planning.solver_request import (
    turbine_optimization_options as _turbine_optimization_options,
)
from engine_agent.orchestration.planning.solver_request import (
    DEEP_COMPONENT_ACTIONS as _DEEP_COMPONENT_ACTIONS,
)
from engine_agent.orchestration.planning.solver_request import (
    DEEP_COMPONENT_CAPABILITIES as _DEEP_COMPONENT_CAPABILITIES,
)
from engine_agent.orchestration.planning.whole_engine import (
    WHOLE_ENGINE_STAGE_ACTIONS as _WHOLE_ENGINE_STAGE_ACTIONS,
)
from engine_agent.orchestration.planning.whole_engine import (
    WHOLE_ENGINE_STAGE_ORDER as _WHOLE_ENGINE_STAGE_ORDER,
)
from engine_agent.orchestration.presentation.common import (
    characteristic_summary_message as _characteristic_summary_message,
)
from engine_agent.orchestration.presentation.common import (
    display_number as _display_number,
)
from engine_agent.orchestration.presentation.common import (
    display_percent_fraction as _display_percent_fraction,
)
from engine_agent.orchestration.presentation.common import (
    metrics_lines as _metrics_lines,
)
from engine_agent.orchestration.presentation.common import (
    stress_extrema_table as _stress_extrema_table,
)
from engine_agent.orchestration.presentation.component_results import (
    overall_parameter_lines as _overall_parameter_lines,
)
from engine_agent.orchestration.presentation.component_results import (
    overall_ranking_explanation_lines as _overall_ranking_explanation_lines,
)
from engine_agent.orchestration.presentation.overall_summary import (
    SIMULATION_BOUNDARY_FIELDS as _SIMULATION_BOUNDARY_FIELDS,
)
from engine_agent.orchestration.presentation.overall_summary import (
    SIMULATION_CONTROL_FIELDS as _SIMULATION_CONTROL_FIELDS,
)
from engine_agent.orchestration.presentation.overall_summary import (
    bridge_simulation_requirements as _bridge_simulation_requirements,
)
from engine_agent.orchestration.presentation.overall_summary import (
    component_state_simulation_requirements as _component_state_simulation_requirements,
)
from engine_agent.orchestration.presentation.overall_summary import (
    overall_candidate_summary_lines as _overall_candidate_summary_lines,
)
from engine_agent.orchestration.presentation.overall_summary import (
    overall_component_requirement_lines as _overall_component_requirement_lines,
)
from engine_agent.orchestration.presentation.overall_summary import (
    requested_requirement_components as _requested_requirement_components,
)
from engine_agent.orchestration.presentation.overall_summary import (
    simulation_requirement_lines as _simulation_requirement_lines,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_candidate_performance_lines as _turbine_candidate_performance_lines,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_candidate_performance_table as _turbine_candidate_performance_table,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_performance_lines as _turbine_performance_lines,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_selected_parameter_lines as _turbine_selected_parameter_lines,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_summary_message as _turbine_summary_message_impl,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_target_comparison_lines as _turbine_target_comparison_lines,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_target_lines as _turbine_target_lines,
)
from engine_agent.orchestration.presentation.whole_engine_results import (
    existing_integrated_performance_lines as _existing_integrated_performance_lines,
)
from engine_agent.orchestration.presentation.whole_engine_results import (
    recover_overall_target_from_candidates as _recover_overall_target_from_candidates,
)
from engine_agent.orchestration.presentation.whole_engine_results import (
    whole_engine_performance_lines as _whole_engine_performance_lines,
)
from engine_agent.orchestration.planning.solver_request import (
    requested_optimization_generations as _requested_optimization_generations,
)
from engine_agent.orchestration.planning.solver_request import (
    requested_optimization_population as _requested_optimization_population,
)
from engine_agent.orchestration.planning.solver_request import (
    requested_optimization_tolerance as _requested_optimization_tolerance,
)
from engine_agent.orchestration.planning.solver_request import (
    requested_solver_cores as _requested_solver_cores,
)
from engine_agent.orchestration.planning.solver_request import (
    requested_solver_iterations as _requested_solver_iterations,
)
from engine_agent.orchestration.planning.whole_engine import (
    whole_engine_execution_options as _whole_engine_execution_options,
)
from engine_agent.platform.design_identity import design_task_id_for_execution
from engine_agent.platform.settings import load_settings
from engine_agent.tooling.contracts import ExecutionCancelled

from .shared import callbacks
from .shared.callbacks import _send_task_result, _send_thinking
from .pending_actions import classify_pending_reply
from .state import (
    AgentNames,
    MultiAgentState,
    log_collaboration,
    normalize_planning_mode,
)
from .compressor.planning import (
    BLADE_22D_PARAMS_ORDER,
    create_llm,
    extract_json_from_text,
    parse_task_sequence,
    task_base_type,
    track_llm_call,
)
from .tool_execution import invoke_component_operation, invoke_registered_tool
from engine_agent.orchestration.adapters.langgraph.execution import (
    component_agent_for_action as _component_agent_for_action,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    component_agent_label as _component_agent_label,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    run_whole_engine_pipeline,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    component_task_result_phase as _component_task_result_phase,
)

# Phase 4 re-exports: 旧私有名指向 orchestration 单一实现，签名不变。
_normalized_component_tasks = _normalized_component_tasks_impl
_component_task_contract = _component_task_contract_impl

_RUN_ID = re.compile(r"\br_[0-9a-f]{16}\b")
_ARTIFACT_ID = re.compile(r"(?:/api/artifacts/)?(a_[0-9a-f]{16})\b")
_CHINESE_DIGITS = _CHINESE_DIGITS
_DISPLAY_NAMES = _DISPLAY_NAMES
_DISPLAY_NAMES_EN = _DISPLAY_NAMES_EN

_ACTION_TASK_CONTRACT = {
    "design": ("design", None),
    "evaluate": ("evaluate", None),
    "report": ("evaluate", "report"),
    "optimize": ("optimize", None),
    "visualize": ("visualize", None),
    "simulate": ("simulate", "cfd"),
    "characteristic": ("simulate", "characteristic"),
    "weak_coupling": ("simulate", "weak_coupling"),
    "structural": ("simulate", "structural"),
    "postprocess": ("simulate", "postprocess"),
    "integrated": ("simulate", "integrated"),
    "multi_component": ("simulate", "multi_component"),
    "status": ("simulate", "status"),
    "stop": ("simulate", "stop"),
    "chat": ("chat", None),
}


def _emit_component_task_plan_normalized(
    state: Mapping[str, Any],
    component: str,
    task_ids: list[str],
) -> None:
    """Emit the same normalized-plan event used by the compressor coordinator."""

    callback = callbacks.get_task_result_callback()
    if callback is None:
        return
    payload = {
        "stage": "task_plan_normalized",
        "message": "Task plan normalized" if state.get("language") == "en" else "任务计划已标准化",
        "task_count": len(task_ids),
        "task_ids": list(task_ids),
        "source": "component_planner",
        "component_id": component,
    }
    try:
        callback(payload)
    except Exception as exc:
        print(f"[ComponentPlanner] task_plan_normalized 推送失败: {type(exc).__name__}")


def _announce_component_intent(
    component: str,
    actions: list[str],
    language: str,
) -> None:
    """Use the compressor coordinator's three-step intent announcement format."""

    if component == "performance" and actions == ["integrated"]:
        if language == "en":
            _send_thinking("Analyzing your intent...", "info")
            _send_thinking("Parsing the cross-component task sequence...", "info")
            _send_thinking(
                "Detected a multi-agent workflow: overall → compressor → combustor → "
                "turbine → whole-engine assembly → report",
                "success",
            )
        else:
            _send_thinking("正在分析您的意图...", "info")
            _send_thinking("正在解析跨部件任务序列...", "info")
            _send_thinking(
                "识别到多智能体任务序列：总体 → 压气机 → 燃烧室 → 涡轮 → " "整机装配 → 设计报告",
                "success",
            )
        return

    if component == "performance" and actions == ["multi_component"]:
        if language == "en":
            _send_thinking("Analyzing your intent...", "info")
            _send_thinking("Parsing the requested component task sequence...", "info")
            _send_thinking(
                "Detected a chief-designer cross-component workflow; only the "
                "explicitly requested component stages will run.",
                "success",
            )
        else:
            _send_thinking("正在分析您的意图...", "info")
            _send_thinking("正在解析用户指定的跨部件任务序列...", "info")
            _send_thinking(
                "识别到总师跨部件任务：只调度用户明确点名的部件和阶段。",
                "success",
            )
        return

    if language == "en":
        _send_thinking("Analyzing your intent...", "info")
        _send_thinking("Parsing the task sequence...", "info")
        labels = [_component_action_label(component, action, language) for action in actions]
        if len(labels) == 1:
            _send_thinking(f"Detected one task: {labels[0]}", "success")
        else:
            _send_thinking(
                "Detected a multi-task sequence: " + " → ".join(labels),
                "success",
            )
        return

    _send_thinking("正在分析您的意图...", "info")
    _send_thinking("正在解析任务序列...", "info")
    labels = [_component_action_label(component, action, language) for action in actions]
    if len(labels) == 1:
        _send_thinking(f"识别到单任务：{labels[0]}", "success")
    else:
        _send_thinking(f"识别到多任务序列：{' → '.join(labels)}", "success")


def resolve_component_intent(
    text: str,
    *,
    workspace_component_id: str = "compressor",
    previous_component_id: str | None = None,
    previous_state: Mapping[str, Any] | None = None,
) -> str:
    """Resolve the data scope of one shared-chat turn (delegates to orchestration)."""

    return _resolve_component_intent_impl(
        text,
        workspace_component_id=workspace_component_id,
        previous_component_id=previous_component_id,
        previous_state=previous_state,
        is_b2b_postprocess_request=is_b2b_postprocess_request,
    )


def _has_pending_engineering_interaction(state: Mapping[str, Any]) -> bool:
    """Return whether a short reply must resume an engineering workflow."""

    pending_agent = str(state.get("pending_agent") or "")
    if pending_agent and pending_agent != AgentNames.CHAT_EXPERT:
        return True
    if state.get("pending_cfd_acceptance") or state.get("pending_action"):
        return True
    component_state = state.get("component_state")
    return bool(
        isinstance(component_state, Mapping)
        and component_state.get("pending_simulation_confirmation")
    )


def _combustion_field_image_request(text: str) -> dict[str, str] | None:
    """Recognize read-only requests for an already exported combustor field image."""

    normalized = str(text or "").strip().casefold()
    if not normalized or not re.search(
        r"看看|查看|看一下|看下|展示|显示|打开|给我|云图|等值图|分布图|"
        r"show|display|open|contour|plot",
        normalized,
        re.IGNORECASE,
    ):
        return None
    if re.search(
        r"出口.{0,12}(?:流场|场分布|云图)|(?:流场|场分布|云图).{0,12}出口|"
        r"outlet.{0,20}(?:flow field|field|contour)",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "outlet_surface_fields",
            "artifact_name": "surface_fields.png",
            "label": "燃烧室出口表面流场（静温、表压、速度模和混合分数）",
        }
    if re.search(
        r"出口.{0,12}(?:静温|温度(?:场)?|表压|静压|速度模|速度大小|混合分数)|"
        r"(?:静温|温度(?:场)?|表压|静压|速度模|速度大小|混合分数).{0,12}出口|"
        r"outlet.{0,20}(?:static temperature|pressure|velocity|mixture fraction)",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "outlet_surface_fields",
            "artifact_name": "surface_fields.png",
            "label": "燃烧室出口表面流场（静温、表压、速度模和混合分数）",
        }
    if re.search(
        r"(?:mid|纵向|中间|中心).{0,12}(?:截面|切面)?.{0,12}总温|"
        r"总温.{0,12}(?:mid|纵向|中间|中心|截面|切面)|"
        r"mid.{0,20}total temperature",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "mid_total_temperature",
            "artifact_name": "mid_total_temperature.png",
            "label": "燃烧室纵向 mid 截面总温云图",
        }
    if re.search(r"残差|收敛曲线|residual", normalized, re.IGNORECASE):
        return {
            "key": "residuals",
            "artifact_name": "residuals.png",
            "label": "燃烧室 Fluent 残差历史",
        }
    if re.search(
        r"性能历史|性能曲线|燃烧效率.{0,8}(?:历史|变化|曲线)|performance history",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "performance_history",
            "artifact_name": "performance_history.png",
            "label": "燃烧室 Fluent 性能历史",
        }
    return None


def _combustion_field_artifact(
    component_state: Mapping[str, Any], artifact_name: str
) -> dict[str, str] | None:
    """Resolve one saved combustor image from the selected simulation result."""

    selected = int(component_state.get("selected_scheme_index") or 1)
    artifact_groups: list[Any] = []
    simulations = component_state.get("simulation_results")
    if isinstance(simulations, list):
        ordered = sorted(
            (item for item in simulations if isinstance(item, Mapping)),
            key=lambda item: int(item.get("scheme_index") or 0) != selected,
        )
        artifact_groups.extend(item.get("artifacts") for item in ordered)
    artifact_groups.append(component_state.get("artifacts"))
    expected = artifact_name.casefold()
    for artifacts in artifact_groups:
        if not isinstance(artifacts, list):
            continue
        for artifact in artifacts:
            if not isinstance(artifact, Mapping):
                continue
            if str(artifact.get("name") or "").casefold() != expected:
                continue
            match = _ARTIFACT_ID.search(
                str(artifact.get("url") or artifact.get("artifact_id") or "")
            )
            if match is None:
                continue
            artifact_id = match.group(1)
            return {
                "artifact_id": artifact_id,
                "image_path": f"/api/artifacts/{artifact_id}",
            }

    run_ids: list[str] = []
    if isinstance(simulations, list):
        for item in simulations:
            if not isinstance(item, Mapping):
                continue
            if int(item.get("scheme_index") or selected) != selected:
                continue
            run_id = item.get("run_id")
            if isinstance(run_id, str) and run_id not in run_ids:
                run_ids.append(run_id)
    current_run_id = component_state.get("simulation_run_id")
    if isinstance(current_run_id, str) and current_run_id not in run_ids:
        run_ids.append(current_run_id)
    for run_id in run_ids:
        try:
            artifact = invoke_component_operation(
                "combustion",
                "resolve_postprocess_artifact",
                run_id,
                artifact_name,
            )
        except (RuntimeError, TypeError, ValueError):
            continue
        if not isinstance(artifact, Mapping):
            continue
        artifact_id = str(artifact.get("artifact_id") or "")
        if _ARTIFACT_ID.fullmatch(artifact_id) is None:
            continue
        return {
            "artifact_id": artifact_id,
            "image_path": f"/api/artifacts/{artifact_id}",
        }
    return None


def _is_explicit_component_execution_request(text: str) -> bool:
    """Recognize commands that create or control engineering work.

    Result questions such as ``方案2的CFD结果`` deliberately do not match.
    """

    normalized = str(text or "").strip().casefold()
    if not normalized:
        return False
    if is_b2b_postprocess_request(normalized):
        return True
    operation_nouns = (
        r"仿真|模拟|求解|cfd|fluent|numeca|cfx|结构(?:强度)?(?:分析)?|应力分析|"
        r"特性线|特性图|characteristic|performance\s+map|优化|optimization|optimize"
    )
    if re.search(operation_nouns, normalized) and not _negates(normalized, operation_nouns):
        result_question = bool(
            re.search(
                r"结果|性能|数据|参数|误差|状态|进度|完成(?:了|没有|吗)?|"
                r"是多少|怎么样|如何|哪个|比较|对比|列出|读取|已有|上次|刚才|"
                r"results?|performance|status|progress|compare|read|existing",
                normalized,
            )
        )
        command = bool(
            re.search(
                r"执行|进行|启动|开始|提交|运行|跑|做|计算|求解|分析|"
                r"请.{0,8}(?:仿真|优化|求解|分析)|帮我.{0,8}(?:仿真|优化|求解|分析)|"
                r"(?:仿真|优化|求解|结构分析|特性线)\s*(?:方案\s*)?\d+|"
                r"run|start|launch|execute|simulate|solve",
                normalized,
            )
        )
        if command or not result_question:
            return True

    visualization_nouns = r"几何|可视化|三维|3d|结构图|示意图|图片|visual"
    if re.search(visualization_nouns, normalized) and not _negates(normalized, visualization_nouns):
        if re.search(
            r"显示|展示|生成|打开|加载|绘制|渲染|预览|做|进行|执行|"
            r"对.{0,12}(?:几何|可视化|三维)|show|display|render|visualize",
            normalized,
        ):
            return True

    if re.search(
        r"生成|创建|重新设计|重新生成|再设计|再生成|再来一批|换一批|"
        r"(?:请|帮我|为我|给我|我要|我想|开始|进行|执行|按照|根据).{0,24}设计|"
        r"(?:给我|需要|要求|想要|要|做)\s*(?:一|两|二|三|四|五|六|七|八|九|十|\d+)\s*(?:个|套).{0,8}(?:设计)?方案|"
        r"设计\s*(?:一个|一套|一批|若干|几个|多个|\d+\s*个|压气机|涡轮|燃烧室|总体|整机)|"
        r"generate|create|redesign|design\s+(?:an?|the|\d+)",
        normalized,
    ) and not _negates(normalized, r"设计|生成|创建|design|generate|create|redesign"):
        return True

    if re.search(r"评估|evaluate|重新预测|re-?predict", normalized) and not _negates(
        normalized, r"评估|evaluate|预测|predict"
    ):
        return bool(
            re.search(
                r"执行|进行|开始|重新|请|帮我|对\s*方案\s*\d+|" r"evaluate|re-?predict",
                normalized,
            )
            and not re.search(r"是多少|怎么样|结果|表格|列出|哪个|比较|对比", normalized)
        )
    return False


def is_unified_chat_query(state: Mapping[str, Any]) -> bool:
    """Classify all read-only/result/knowledge turns into one chat task."""

    text = str(state.get("user_input") or "")
    component = str(state.get("component_id") or "compressor")
    component_state = state.get("component_state")
    if component == "combustion" and _combustion_field_image_request(text):
        return False
    if _is_component_requirement_query(
        text, component_state if isinstance(component_state, Mapping) else None
    ):
        return True
    if str(state.get("pending_agent") or "") == AgentNames.CHAT_EXPERT:
        return True
    if _has_pending_engineering_interaction(state):
        return False
    if component == "performance":
        return _detect_overall_action(
            text, component_state if isinstance(component_state, Mapping) else None
        ) in {"chat", "report", "status"}
    return not _is_explicit_component_execution_request(text)


def component_entry_node(state: MultiAgentState) -> dict[str, Any]:
    """Let the chief designer resolve scope and route to overall/component agents."""

    component_id = resolve_component_intent(
        str(state.get("user_input") or ""),
        workspace_component_id=str(
            state.get("workspace_component_id") or state.get("component_id") or "compressor"
        ),
        previous_component_id=str(state.get("component_id") or "compressor"),
        previous_state=state,
    )
    requirement_query = _is_component_requirement_query(
        str(state.get("user_input") or ""), state.get("component_state")
    )
    routed_state = {
        **state,
        "component_id": component_id,
        "_component_requirement_query": requirement_query,
    }
    unified_chat = is_unified_chat_query(routed_state)
    component_name_en = {
        "compressor": "compressor",
        "performance": "overall engine",
        "turbine": "turbine",
        "combustion": "combustor",
    }[component_id]
    component_name_zh = {
        "compressor": "压气机",
        "performance": "总体",
        "turbine": "涡轮",
        "combustion": "燃烧室",
    }[component_id]
    planning_mode = normalize_planning_mode(state.get("planning_mode"))
    mode_name_en = "deep thinking" if planning_mode == "deep" else "fast"
    mode_name_zh = "深度思考" if planning_mode == "deep" else "快速"
    if state.get("language") == "en":
        routing_message = (
            f"Chief designer routing ({mode_name_en} mode): assigned to the unified chat assistant "
            f"(data scope: {component_name_en})"
            if unified_chat
            else f"Chief designer routing ({mode_name_en} mode): assigned to the "
            f"{component_name_en} agent for task planning"
        )
    else:
        routing_message = (
            f"总师智能体意图识别（{mode_name_zh}模式）：本轮交给统一聊天智能体"
            f"（数据范围：{component_name_zh}）"
            if unified_chat
            else f"总师智能体意图识别（{mode_name_zh}模式）：本轮工程任务路由至"
            f"{component_name_zh}智能体进行任务规划"
        )
    _send_thinking(routing_message, "dispatch")
    return {
        "component_id": component_id,
        "planning_mode": planning_mode,
        "_component_requirement_query": requirement_query,
        "_unified_chat_query": unified_chat,
        "current_agent": (AgentNames.CHAT_EXPERT if unified_chat else AgentNames.COORDINATOR),
    }


def route_from_component_entry(state: MultiAgentState) -> str:
    if state.get("_unified_chat_query"):
        return "chat"
    return "compressor" if state.get("component_id", "compressor") == "compressor" else "component"


def _is_component_requirement_query(text: str, component_state: Mapping[str, Any] | None) -> bool:
    if not isinstance(component_state, Mapping) or not (
        component_state.get("overall_design_requirements")
        or component_state.get("overall_interface_conditions")
        or component_state.get("overall_simulation_boundaries")
    ):
        return False
    normalized = text.casefold()
    if re.search(r"仿真|求解|开始|执行|运行|cfd|fluent|numeca|cfx", normalized) and not _negates(
        normalized, r"仿真|求解|开始|执行|运行|cfd|fluent|numeca|cfx"
    ):
        return False
    if re.search(
        r"哪个设计|哪(?:个|一).*方案|最接近|设计参数|22\s*维|预测性能|"
        r"代理.*性能|实际性能|最终性能|性能结果|设计点结果|"
        r"误差|偏差|相比|比较|对比|排名|排序|表格|"
        r"actual performance|final performance|performance results?|errors?|deviation|compare",
        normalized,
    ):
        return False
    return bool(
        re.search(
            r"设计需求|设计目标|部件目标|进出口|入口条件|出口条件|"
            r"接口条件|边界条件|仿真边界|固定.{0,6}边界|overall requirements?|component targets?|"
            r"inlet|outlet|interface|boundary conditions?",
            normalized,
        )
        and re.search(
            r"什么|多少|如何|怎样|查看|显示|列出|告诉|给我|读取|呢|[？?]|"
            r"what|show|list|tell|read",
            normalized,
        )
    )


def _is_explicit_whole_engine_workflow(text: str) -> bool:
    """Recognize a cross-component workflow that must use the canonical pipeline."""

    normalized = text.casefold()
    if not re.search(
        r"总体|整机|航空发动机|发动机总体|whole[ -]?engine|overall engine",
        normalized,
    ):
        return False
    component_mentions = sum(
        bool(re.search(pattern, normalized, re.IGNORECASE))
        for pattern in (
            r"压气机|压缩机|compressor",
            r"燃烧室|燃烧器|combustor|combustion chamber",
            r"涡轮|透平|turbine",
        )
    )
    if component_mentions < 2:
        return False
    return bool(
        re.search(
            r"从总体开始|根据总体|总体结果|依次|连续执行|完整任务|完整流程|"
            r"全流程|串联|最后.{0,12}整机|"
            r"from overall|based on the overall|in sequence|continuously|"
            r"end[ -]?to[ -]?end|coupled",
            normalized,
        )
        and re.search(
            r"设计|生成|仿真|模拟|求解|几何|可视化|后处理|"
            r"design|generate|simulate|solve|geometry|visual|postprocess",
            normalized,
        )
    )


def _ordered_explicit_components(text: str) -> list[str]:
    """Return explicitly named business components in conversational order."""

    matches: list[tuple[int, str]] = []
    aliases = {
        "performance": r"总体|整机|航空发动机|发动机总体|whole[ -]?engine|overall engine",
        "compressor": r"压气机|压缩机|compressor",
        "combustion": r"燃烧室|燃烧器|combustor|combustion chamber",
        "turbine": r"涡轮|透平|turbine",
    }
    for component, pattern in aliases.items():
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            matches.append((match.start(), component))
    ordered: list[str] = []
    for _, component in sorted(matches):
        if component not in ordered:
            ordered.append(component)
    return ordered


def _is_explicit_multi_component_workflow(text: str) -> bool:
    """Recognize an engineering command spanning multiple named components."""

    components = [
        component for component in _ordered_explicit_components(text) if component != "performance"
    ]
    return len(components) >= 2 and _is_explicit_component_execution_request(text)


def _detect_overall_action(text: str, component_state: Mapping[str, Any] | None = None) -> str:
    """Resolve one safe overall-workspace action (delegates to orchestration)."""

    return _detect_overall_action_impl(
        text,
        component_state,
        is_explicit_whole_engine_workflow=_is_explicit_whole_engine_workflow,
        is_explicit_multi_component_workflow=_is_explicit_multi_component_workflow,
    )


def _deep_component_task_plan(
    component: str,
    text: str,
    component_state: Mapping[str, Any],
    fallback_plan: list[str],
) -> list[str]:
    """Plan one non-compressor engineering turn with one validated LLM call."""

    allowed = _DEEP_COMPONENT_ACTIONS[component]
    candidates = component_state.get("candidates")
    candidate_count = len(candidates) if isinstance(candidates, list) else 0
    prompt = f"""你是 EngineAgent 的统一任务规划器。四个部件使用相同的规划合同，
当前数据范围为 {component}。只规划用户明确要求的动作，不执行工具。

部件能力：{_DEEP_COMPONENT_CAPABILITIES[component]}
允许动作：{', '.join(sorted(allowed))}

当前状态：已有方案数={candidate_count}；当前方案={component_state.get('selected_scheme_index') or 1}；
已有设计={bool(component_state.get('design_params') or candidates)}；
已有CFD={bool(component_state.get('cfd_performance') or component_state.get('cfd_performance_by_scheme'))}。

用户输入：{text}

返回 JSON：
{{"actions": ["按用户要求顺序排列的允许动作"], "reasoning_summary": "一句话规划理由"}}

规则：
1. 多步骤必须全部保留并保持顺序；不要因为动作类型相同而合并不同步骤。
2. “不要/不启动/无需”否定的动作不得进入 actions。
3. 查询已有参数、性能、比较或表格用 report，不得重新设计或评估。
4. 只有用户明确要求仿真、求解或全流程时才可使用 simulate/integrated。
5. 无法可靠判断时返回 chat，不要猜测启动工程任务。"""
    try:
        llm = create_llm(
            temperature=0.1,
            timeout_seconds=120.0,
            max_retries=0,
            max_tokens=1024,
        )
        response = track_llm_call(
            llm,
            [HumanMessage(content=prompt)],
            caller="component_coordinator",
            task_label=f"{component}_task_planning",
        )
        parsed = extract_json_from_text(str(getattr(response, "content", "")))
    except Exception as exc:
        print(f"[ComponentPlanner] 深度规划失败，回退快速规划: {type(exc).__name__}")
        return fallback_plan
    raw_actions = parsed.get("actions") if isinstance(parsed, Mapping) else None
    if not isinstance(raw_actions, list):
        return fallback_plan
    actions: list[str] = []
    for raw_action in raw_actions:
        action = str(raw_action).strip().lower()
        if action in allowed and action not in actions:
            actions.append(action)
    if not actions:
        return fallback_plan
    if len(actions) > 8:
        return fallback_plan
    if any(action in {"stop", "status"} for action in actions):
        return [next(action for action in actions if action in {"stop", "status"})]
    normalized = text.casefold()
    if _negates(normalized, r"仿真|模拟|求解|cfd|fluent|numeca|cfx|全流程"):
        actions = [action for action in actions if action not in {"simulate", "integrated"}]
    if _negates(normalized, r"优化|optimization|optimize"):
        actions = [action for action in actions if action != "optimize"]
    if _negates(normalized, r"设计|生成(?:新)?方案|design"):
        actions = [action for action in actions if action != "design"]
    required_actions = [action for action in fallback_plan if action not in {"chat", "report"}]
    if required_actions and any(action not in actions for action in required_actions):
        return fallback_plan
    if fallback_plan != ["chat"] and actions == ["chat"]:
        return fallback_plan
    if fallback_plan != ["chat"] and any(action not in fallback_plan for action in actions):
        return fallback_plan
    return actions or fallback_plan


def _component_plan_needs_deep_reasoning(text: str, fallback_plan: list[str]) -> bool:
    """Use the LLM only when deterministic component intent remains ambiguous."""

    if fallback_plan == ["chat"]:
        return True
    return bool(
        re.search(
            r"如果|若(?:是|果)?|视.{0,8}(?:结果|情况)|根据.{0,16}(?:结果|性能).{0,16}"
            r"(?:决定|再|是否)|满足.{0,16}(?:才|则)|"
            r"\bif\b|depending on|only if|provided that",
            text,
            re.IGNORECASE,
        )
    )


def _turbine_task_plan(text: str) -> list[str]:
    """Build a deterministic, negation-aware turbine task sequence."""

    normalized = text.casefold()
    if (
        _requested_turbine_scheme_index(text) is not None
        and re.search(r"选择|选中|切换|使用|采用|select|use", normalized)
        and not re.search(
            r"设计点|仿真|模拟|求解|cfd|numeca|cfx|评估|优化|几何|可视化|结构|特性线",
            normalized,
        )
    ):
        return ["report"]
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return ["stop"]
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return ["status"]
    if is_b2b_postprocess_request(text):
        return ["postprocess"]
    if re.search(r"特性线|特性图|characteristic|\bmap\b", normalized) and not _negates(
        normalized, r"特性线|特性图|characteristic|\bmap\b"
    ):
        return ["characteristic"]

    report_query = bool(
        re.search(
            r"设计参数|66\s*维参数|实际性能|最终性能|性能结果|"
            r"预测性能|各个设计|各方案|全部方案|所有方案|表格|"
            r"(?:这个|该|当前|刚才|第.{0,4}个)?方案.{0,8}性能.{0,8}(?:多少|结果|怎么样)|"
            r"actual performance|final performance|design parameters?",
            normalized,
        )
    )
    positions: list[tuple[int, str]] = []

    def add(action: str, pattern: str, *, negated_by: str | None = None) -> None:
        if negated_by and _negates(normalized, negated_by):
            return
        match = re.search(pattern, normalized)
        if match is not None:
            positions.append((match.start(), action))

    add("design", r"设计|生成|design|generate", negated_by=r"设计|生成(?:新)?方案|design")
    add("evaluate", r"评估|性能评估|重新预测|单独预测|evaluate|re-?predict")
    add("optimize", r"优化|optimization|optimize", negated_by=r"优化|optimization|optimize")
    add(
        "visualize",
        r"几何|可视化|预览|三维|3d|visual|展示.{0,6}(?:几何|三维|模型|叶片|叶型)",
    )
    add(
        "simulate",
        r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx",
        negated_by=r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx",
    )
    add(
        "structural",
        r"结构|强度|应力|structural|stress",
        negated_by=r"结构(?:分析)?|强度(?:分析)?|应力(?:分析)?|structural|stress",
    )

    planned_actions = {item for _, item in positions}
    if "simulate" in planned_actions and "design" in planned_actions:
        explicit_design = bool(
            re.search(
                r"重新设计|生成.{0,8}方案|" r"设计(?:一个|新的|涡轮|当前|第?\s*\d+个).{0,8}方案",
                normalized,
            )
        )
        if not explicit_design:
            positions = [(position, item) for position, item in positions if item != "design"]
    if "visualize" in planned_actions and "design" in planned_actions:
        explicit_design = bool(
            re.search(
                r"重新设计|设计.{0,6}(?:涡轮|方案|叶型)|生成.{0,8}(?:设计)?方案",
                normalized,
            )
        )
        if not explicit_design:
            positions = [(position, item) for position, item in positions if item != "design"]
    if "structural" in planned_actions and re.search(
        r"(?:刚才|已有|当前|上述|上次)?.{0,8}仿真(?:结果|任务)", normalized
    ):
        positions = [(position, item) for position, item in positions if item != "simulate"]

    if report_query and not any(action in {"evaluate", "simulate"} for _, action in positions):
        explicit_redesign = bool(
            re.search(
                r"重新设计|生成.{0,8}方案|" r"设计(?:一个|新的|涡轮|当前|第?\s*\d+个).{0,8}方案",
                normalized,
            )
        )
        if explicit_redesign and any(action == "design" for _, action in positions):
            # “生成方案并展示其预测性能/参数”描述的是设计输出，不是对
            # 尚不存在的历史结果发起只读查询。
            pass
        else:
            positions = [(position, item) for position, item in positions if item != "design"]
            positions.append((0, "report"))
    if not positions and re.search(r"方案|目标", normalized):
        positions.append((0, "design"))
    positions.sort(key=lambda item: item[0])
    result: list[str] = []
    for _, action in positions:
        if action not in result:
            result.append(action)
    if (
        "design" in result
        and any(action in result for action in ("visualize", "simulate", "structural"))
        and "evaluate" not in result
    ):
        result.insert(result.index("design") + 1, "evaluate")
    return result or ["chat"]


def _combustion_task_plan(text: str, component_state: Mapping[str, Any] | None = None) -> list[str]:
    """Build a deterministic combustor plan with read-only follow-up semantics."""

    normalized = text.casefold()
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return ["stop"]
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return ["status"]
    if _combustion_field_image_request(text):
        return ["postprocess"]

    report_pattern = (
        r"设计参数|几何参数|参数(?:是多少|呢|列表|明细|详情)?|"
        r"实际性能|最终性能|性能结果|性能(?:是多少|呢|怎么样)|"
        r"燃烧效率|总压损失|温升|(?:空气|燃料|出口|质量)?流量|"
        r"(?:可以|能|可)?(?:看|查看|展示|输出).{0,8}(?:哪些|什么)?(?:流场)?变量|"
        r"(?:哪些|什么)(?:流场)?变量(?:可以|能|可)?.{0,6}(?:看|查看|展示|输出)|"
        r"可视化变量|云图变量|available variables?|what variables|"
        r"几(?:个|套|组)方案|多少(?:个|套|组)?方案|方案(?:数量|数)|"
        r"(?:选择|选中|切换|使用|采用).{0,8}方案|"
        r"方案.{0,8}(?:选择|选中|切换|使用|采用)|"
        r"区别|差异|对比|比较|which scheme|how many schemes|"
        r"design parameters?|actual performance|final performance|compare"
    )
    report_match = re.search(report_pattern, normalized, re.IGNORECASE)
    report_query = report_match is not None
    performance_report = bool(
        re.search(
            r"实际性能|最终性能|性能结果|性能(?:是多少|呢|怎么样)|"
            r"燃烧效率|总压损失|温升|(?:空气|燃料|出口|质量)?流量|"
            r"actual performance|final performance",
            normalized,
            re.IGNORECASE,
        )
    )
    selection_report = bool(
        re.search(
            r"(?:选择|选中|切换|使用|采用).{0,8}方案|" r"方案.{0,8}(?:选择|选中|切换|使用|采用)",
            normalized,
            re.IGNORECASE,
        )
    )
    explicit_design = bool(
        re.search(
            r"(?:生成|创建|给出|给我|提供|再生成|再给|再来|设计)"
            r".{0,18}?(?:燃烧室)?(?:候选|设计)?方案|"
            r"(?:生成|创建|设计)\s*(?:一个|一套|若干|几个|多(?:个|套))?\s*燃烧室",
            normalized,
            re.IGNORECASE,
        )
    ) and not bool(re.search(r"设计参数", normalized))
    visualize_match = re.search(
        r"几何|可视化|预览|三维|3d|visual|展示.{0,8}(?:几何|三维|模型|结构)",
        normalized,
        re.IGNORECASE,
    )
    simulate_match = re.search(
        r"全流程|仿真|模拟|求解|cfd|fluent",
        normalized,
        re.IGNORECASE,
    )
    if simulate_match is not None and _negates(normalized, r"全流程|仿真|模拟|求解|cfd|fluent"):
        simulate_match = None

    positions: list[tuple[int, str]] = []
    if explicit_design:
        match = re.search(r"生成|创建|给出|给我|提供|再生成|再给|再来|设计", normalized)
        positions.append((match.start() if match is not None else 0, "design"))
    if report_query:
        report_position = report_match.start() if report_match is not None else 0
        if selection_report:
            report_position = -1
        elif simulate_match is not None and performance_report:
            report_position = len(normalized) + 1
        positions.append((report_position, "report"))
    if visualize_match is not None:
        positions.append((visualize_match.start(), "visualize"))
    if simulate_match is not None:
        positions.append((simulate_match.start(), "simulate"))
    if re.search(r"评估|evaluate", normalized, re.IGNORECASE) and not positions:
        return ["report"]
    if not positions:
        return (
            ["report"]
            if (component_state or {}).get("candidates")
            and re.search(r"方案|这个|当前|它|这些", normalized)
            else ["chat"]
        )
    positions.sort(key=lambda item: item[0])
    result: list[str] = []
    for _, action in positions:
        if action not in result:
            result.append(action)
    if "design" in result:
        result = ["design", *(item for item in result if item != "design")]
    return result


def _compressor_cross_component_plan(text: str) -> list[str]:
    """Project the canonical compressor planner into cross-component actions."""

    normalized = parse_task_sequence(text, None, None)
    tasks = list(normalized.get("tasks") or [])
    subtypes = normalized.get("task_subtypes")
    subtypes = subtypes if isinstance(subtypes, Mapping) else {}
    actions: list[str] = []
    for task_id in tasks:
        task_id = str(task_id)
        task_type = task_base_type(task_id)
        subtype = str(subtypes.get(task_id) or "")
        action = (
            subtype
            if task_type == "simulate"
            and subtype in {"structural", "characteristic", "postprocess"}
            else "simulate" if task_type == "simulate" else task_type
        )
        if action != "chat" and action not in actions:
            actions.append(action)
    return actions


def _cross_component_stage_plan(text: str) -> list[dict[str, str]]:
    """Build an ordered chief-designer plan for explicitly named components."""

    raw_clauses = re.split(
        r"(?:然后|接着|随后|之后|最后|；|;|\bthen\b|\bnext\b|\bafterwards\b)",
        text,
        flags=re.IGNORECASE,
    )
    clauses = [clause.strip(" ，,。\t\r\n") for clause in raw_clauses if clause.strip()]
    stages: list[dict[str, str]] = []
    last_components: list[str] = []
    for clause in clauses:
        planning_clause = re.split(
            r"(?:不要|不做|不运行|不执行|不启动|无需|不需要|别|禁止|"
            r"\bdo\s+not\b|\bdon't\b|\bwithout\b)",
            clause,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" ，,。\t\r\n")
        if not planning_clause:
            continue
        components = [
            component
            for component in _ordered_explicit_components(planning_clause)
            if component != "performance"
        ]
        if components:
            last_components = components
        elif last_components:
            components = list(last_components)
        else:
            continue
        for component in components:
            if component == "compressor":
                actions = _compressor_cross_component_plan(planning_clause)
            elif component == "combustion":
                actions = _combustion_task_plan(planning_clause, {})
            else:
                actions = _turbine_task_plan(planning_clause)
            for action in actions:
                if action in {
                    "design",
                    "evaluate",
                    "optimize",
                    "visualize",
                    "simulate",
                    "structural",
                    "characteristic",
                    "postprocess",
                    "report",
                    "status",
                    "stop",
                }:
                    stages.append(
                        {
                            "component_id": component,
                            "action": action,
                            "request_text": planning_clause,
                        }
                    )

    normalized = text.casefold()
    filtered: list[dict[str, str]] = []
    for stage in stages:
        action = stage["action"]
        if action == "simulate" and (
            _negates(normalized, r"仿真|模拟|求解|cfd|fluent|numeca|cfx|simulation|solve")
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:cfd|simulation|solve|fluent|numeca|cfx)",
                normalized,
            )
        ):
            continue
        if action == "structural" and (
            _negates(normalized, r"结构(?:强度)?|强度|应力|structural|strength|stress")
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}" r"(?:structural|strength|stress)",
                normalized,
            )
        ):
            continue
        if action == "characteristic" and (
            _negates(normalized, r"特性线|特性图|characteristic|performance\s+map")
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:characteristic|performance\s+map)",
                normalized,
            )
        ):
            continue
        if action == "visualize" and (
            _negates(
                normalized,
                r"几何(?:可视化)?|可视化|预览|三维|3d|visual(?:ization|ize)?|geometry",
            )
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:geometry|visual(?:ization|ize)?|3d)",
                normalized,
            )
        ):
            continue
        filtered.append(stage)
    return filtered


_TURBINE_BOUNDARY_FIELDS = (
    "inlet_total_temperature_k",
    "inlet_total_pressure_pa",
    "outlet_static_pressure_pa",
    "rotation_speed_rpm",
)


def _turbine_boundary_confirmation_message(
    target: Mapping[str, Any],
    boundaries: Mapping[str, Any],
    component_state: Mapping[str, Any],
    task_plan: list[str],
    controls: Mapping[str, Any] | None = None,
) -> str:
    scheme = int(component_state.get("selected_scheme_index") or 1)
    optimization = "是" if "optimize" in task_plan else "否"
    cores = int((controls or {}).get("cores") or 40)
    return (
        "⚠️ **涡轮设计点仿真边界条件确认**\n\n"
        f"当前方案：方案{scheme}\n\n"
        "设计目标（用于方案生成与性能校核）：\n"
        f"- 流量：{float(target['mass_flow_kg_s']):.6g} kg/s\n"
        f"- 总压膨胀比：{float(target['expansion_ratio']):.6g}\n"
        f"- 等熵效率：{float(target['isentropic_efficiency']) * 100:.4f}%\n\n"
        "CFX设计点求解边界：\n"
        f"- 入口总温：{float(boundaries['inlet_total_temperature_k']):.6f} K\n"
        f"- 入口总压：{float(boundaries['inlet_total_pressure_pa']):.6f} Pa\n"
        f"- 出口平均静压：{float(boundaries['outlet_static_pressure_pa']):.6f} Pa\n"
        f"- 转速：{float(boundaries['rotation_speed_rpm']):.6f} rpm\n"
        f"- 求解配置：{cores}核\n"
        f"- 本次是否先优化：{optimization}\n"
        "- 特性线：不执行\n\n"
        "请回复“确认”开始；如需修改，请按 K、Pa、rpm 给出，例如："
        "“入口总温改为1130 K，出口静压改为73500 Pa”。回复“取消”则不启动仿真。"
    )


_COMBUSTION_FIXED_CONDITION_DEFAULTS = {
    "air_mass_flow_kg_s": 0.17,
    "fuel_mass_flow_kg_s": 0.0032,
    "operating_pressure_pa": 183559.0,
    "fuel_temperature_k": 700.0,
    "air_temperature_k": 424.0,
    "fuel_lower_heating_value_j_kg": 43_200_000.0,
}


def _combustion_simulation_conditions(
    component_state: Mapping[str, Any], text: str
) -> dict[str, Any]:
    """Build the fixed combustor design-point inputs without discarding overall LHV."""

    inherited = component_state.get("overall_fixed_cfd")
    conditions = dict(inherited) if isinstance(inherited, Mapping) else {}
    for key, value in _COMBUSTION_FIXED_CONDITION_DEFAULTS.items():
        conditions.setdefault(key, value)
    confirmed = component_state.get("confirmed_simulation_boundaries")
    if isinstance(confirmed, Mapping):
        for key in _COMBUSTION_FIXED_CONDITION_DEFAULTS:
            if confirmed.get(key) is not None:
                conditions[key] = float(confirmed[key])
    default_iterations = int(conditions.get("iterations") or 10)
    default_cores = int(conditions.get("cores") or 24)
    confirmed_controls = component_state.get("confirmed_simulation_controls")
    controls = confirmed_controls if isinstance(confirmed_controls, Mapping) else {}
    conditions["iterations"] = int(
        controls.get("iterations") or _requested_solver_iterations(text, default=default_iterations)
    )
    conditions["cores"] = int(
        controls.get("cores") or _requested_solver_cores(text, default=default_cores)
    )
    return conditions


def _combustion_boundary_confirmation_message(
    target: Mapping[str, Any],
    conditions: Mapping[str, Any],
    component_state: Mapping[str, Any],
) -> str:
    scheme = int(component_state.get("selected_scheme_index") or 1)
    return (
        "⚠️ **燃烧室固定设计点仿真边界条件确认**\n\n"
        f"当前方案：方案{scheme}\n\n"
        "设计目标（用于方案生成与结果校核）：\n"
        f"- 燃烧效率：{float(target['efficiency_target']) * 100:.4f}%\n"
        f"- 总压损失目标：{float(target['pressure_loss_target_pct']):.6g}%\n"
        f"- 温升目标：{float(target['temperature_rise_target_k']):.6g} K\n"
        f"- 全环空气流量目标：{float(target['air_mass_flow_kg_s']):.6g} kg/s\n\n"
        "Fluent 固定设计点求解边界：\n"
        f"- 1/5 扇区空气质量流量：{float(conditions['air_mass_flow_kg_s']):.6g} kg/s\n"
        f"- 1/5 扇区燃料质量流量：{float(conditions['fuel_mass_flow_kg_s']):.6g} kg/s\n"
        f"- 折算全环空气质量流量：{float(conditions['air_mass_flow_kg_s']) * COMBUSTION_SECTOR_COUNT:.6g} kg/s\n"
        f"- 折算全环燃料质量流量：{float(conditions['fuel_mass_flow_kg_s']) * COMBUSTION_SECTOR_COUNT:.6g} kg/s\n"
        f"- 操作压力：{float(conditions['operating_pressure_pa']):.6f} Pa\n"
        f"- 燃料入口温度：{float(conditions['fuel_temperature_k']):.6f} K\n"
        f"- 空气入口温度：{float(conditions['air_temperature_k']):.6f} K\n"
        f"- 燃料低热值：{float(conditions['fuel_lower_heating_value_j_kg']):.6g} J/kg\n"
        f"- 求解配置：{int(conditions['cores'])}核\n"
        "- 边界来源：总体全环空气流量按 5 个相同扇区分配后送入 Fluent；燃料低热值继承当前总体方案。\n\n"
        "请回复“确认”开始；回复“取消”则不启动 Fluent。"
    )


def _is_affirmative_confirmation(text: str) -> bool:
    return classify_pending_reply(text) == "confirm" or text.strip().casefold() in {
        "确定",
        "正确",
        "y",
    }


def _is_negative_confirmation(text: str) -> bool:
    return classify_pending_reply(text) == "reject" or text.strip().casefold() in {
        "不正确",
        "不对",
        "n",
    }


def _updated_target(
    component: str,
    text: str,
    previous: Mapping[str, Any],
) -> dict[str, Any]:
    target = dict(previous.get("target") or {})
    if component == "performance":
        if "fuel_type" not in target and _is_rp3_lhv(target.get("fuel_lower_heating_value_kj_kg")):
            target["fuel_type"] = "RP3"
        target = _recover_overall_target_from_candidates(previous, target)
        overall_action = _detect_overall_action(text, previous)
        fields = _overall_target_updates(text) if overall_action in {"design", "integrated"} else {}
        if not fields and overall_action in {"design", "integrated"}:
            fields = _implicit_overall_target_update(text, previous)
        defaults = _OVERALL_DEFAULT_TARGET
    elif component == "turbine":
        fields = {
            "mass_flow_kg_s": _extract_number(text, ("质量流量", "流量", "mass flow", "massflow")),
            "expansion_ratio": _extract_number(
                text, ("总压膨胀比", "膨胀比", "压比", "expansion ratio")
            ),
            "isentropic_efficiency": _percent_fraction(
                _extract_number(text, ("等熵效率", "效率", "efficiency"))
            ),
        }
        defaults = {
            "mass_flow_kg_s": 0.8628,
            "expansion_ratio": 2.073,
            "isentropic_efficiency": 0.8743,
        }
    else:
        fields = {
            "efficiency_target": _percent_fraction(
                _extract_number(text, ("燃烧效率", "效率", "efficiency"))
            ),
            "pressure_loss_target_pct": _extract_number(
                text, ("总压损失", "压力损失", "压损", "pressure loss")
            ),
            "temperature_rise_target_k": _extract_number(text, ("温升", "temperature rise")),
            "air_mass_flow_kg_s": _extract_number(
                text, ("空气质量流量", "空气流量", "air mass flow")
            ),
        }
        defaults = {
            "efficiency_target": 0.98,
            "pressure_loss_target_pct": 5.0,
            "temperature_rise_target_k": 900.0,
            "air_mass_flow_kg_s": 0.17,
        }
    for key, default in defaults.items():
        value = fields.get(key)
        target[key] = value if value is not None else target.get(key, default)
    if component == "performance":
        target = {key: target[key] for key in defaults}
    return target


def _detect_action(
    component: str,
    text: str,
    component_state: Mapping[str, Any] | None = None,
) -> str:
    if component == "performance":
        return _detect_overall_action(text, component_state)
    if component == "combustion":
        return _combustion_task_plan(text, component_state)[0]
    normalized = text.casefold()
    if component == "turbine" and is_b2b_postprocess_request(text):
        return "postprocess"
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return "stop"
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return "status"
    if (
        component == "turbine"
        and re.search(r"结构|强度|应力|structural|stress", normalized)
        and not _negates(
            normalized,
            r"结构(?:分析)?|强度(?:分析)?|应力(?:分析)?|structural|stress",
        )
    ):
        return "structural"
    if (
        component == "turbine"
        and re.search(r"特性线|特性图|characteristic|map", normalized)
        and not _negates(normalized, r"特性线|特性图|characteristic|map")
    ):
        return "characteristic"
    if re.search(r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx", normalized) and not _negates(
        normalized, r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx"
    ):
        return "simulate"
    if re.search(r"优化|optimization|optimize", normalized) and not _negates(
        normalized, r"优化|optimization|optimize"
    ):
        return "optimize"
    if re.search(
        r"几何|可视化|预览|三维|3d|visual|" r"展示.{0,6}(?:几何|三维|模型|图片|叶片|叶型|结构)",
        normalized,
    ):
        return "visualize"
    if re.search(r"评估|预测性能|性能预测|evaluate|predict", normalized):
        return "evaluate"
    if re.search(r"设计|生成|方案|目标|design|generate", normalized):
        return "design"
    return "chat"


def _overall_plan_message(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    language: str = "zh",
) -> str | None:
    """Wrapper preserving the legacy signature with the local cross-component planner."""
    return _overall_plan_message_impl(
        action,
        text,
        component_state,
        cross_component_plan=_cross_component_stage_plan,
        language=language,
    )


def _announce_component_plan(
    component: str,
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    *,
    task_plan: list[str] | None = None,
    language: str = "zh",
    planning_mode: str = "deep",
) -> None:
    tasks = list(task_plan or [action])
    if not tasks:
        return

    if component == "performance" and tasks in (["integrated"], ["multi_component"]):
        message = _overall_plan_message(
            tasks[0],
            text,
            component_state,
            language,
        )
        if message:
            mode_label = (
                ("Deep thinking" if planning_mode == "deep" else "Fast")
                if language == "en"
                else ("深度思考" if planning_mode == "deep" else "快速")
            )
            message += (
                f"\n\n> Planning mode: **{mode_label}**"
                if language == "en"
                else f"\n\n> 规划模式：**{mode_label}**"
            )
            _send_thinking(message, "plan")
        return

    notes: list[str] = []
    if component == "performance" and "design" in tasks:
        count = _requested_overall_candidate_count(text)
        notes.append(
            (
                f"Generate {10 if count is None else count} overall candidates, calculate every "
                "design point and rank them; no GA/PSO optimizer is started"
            )
            if language == "en"
            else (
                f"生成 {10 if count is None else count} 个总体候选方案，逐方案计算设计点性能并排序；"
                "不启动 GA、PSO 优化器"
            )
        )
    if component == "performance" and "report" in tasks:
        notes.append(
            "Read saved results only; do not regenerate candidates or create an engineering run"
            if language == "en"
            else "只读取已有总体结果，不重新生成方案或创建工程运行"
        )
    if component == "performance" and "integrated" in tasks:
        notes.append(
            "Overall → compressor → combustor → turbine → whole-engine summary"
            if language == "en"
            else "总体 → 压气机 → 燃烧室 → 涡轮 → 整机性能汇总"
        )
    if component == "turbine" and "simulate" in tasks:
        notes.extend(
            [
                (
                    f"CFD uses {_requested_solver_cores(text, default=40)} cores"
                    if language == "en"
                    else f"CFD 使用{_requested_solver_cores(text, default=40)}核"
                ),
                (
                    (
                        "Optimization runs only when it is explicitly included in this plan"
                        if "optimize" in tasks
                        else "The current scheme is used directly; optimization is not started automatically"
                    )
                    if language == "en"
                    else (
                        "仅在本计划明确包含优化时执行优化"
                        if "optimize" in tasks
                        else "直接使用当前方案，不自动优化"
                    )
                ),
            ]
        )
    if component == "turbine" and "postprocess" in tasks:
        notes.append(
            "Read the saved .res only; do not start NUMECA or CFX"
            if language == "en"
            else "只读取已有 .res，不启动 NUMECA 或 CFX 求解器"
        )
    if component == "combustion" and "design" in tasks:
        requested_count = _requested_combustion_candidate_count(text)
        notes.append(
            f"Generate {requested_count or 1} distinct candidate schemes"
            if language == "en"
            else f"本次生成 {requested_count or 1} 个互不重复候选方案"
        )
    if component == "combustion" and "simulate" in tasks:
        notes.append(
            (
                "Use the fixed design point with "
                f"{_requested_solver_cores(text, default=24)} cores"
            )
            if language == "en"
            else ("仿真采用固定设计点，" f"{_requested_solver_cores(text, default=24)}核")
        )

    if len(tasks) == 1:
        task = tasks[0]
        agent_label = _component_agent_label(component, task, language)
        task_label = _component_action_label(component, task, language)
        if language == "en":
            message = (
                "📋 **Task plan**\n\n"
                f"I will use the **{agent_label}** to complete the “{task_label}” task."
            )
        else:
            message = "📋 **任务规划**\n\n" f"我将使用 **{agent_label}** 完成「{task_label}」任务。"
    else:
        circled_digits = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
        workflow = []
        for index, task in enumerate(tasks):
            number = circled_digits[index] if index < len(circled_digits) else str(index + 1)
            workflow.append(
                f"{number} **{_component_agent_label(component, task, language)}**"
                f"（{_component_action_label(component, task, language)}）"
            )
        if language == "en":
            message = (
                "📋 **Task plan — Multi-step workflow detected**\n\n"
                "**Execution route:**\n" + "  →  ".join(workflow)
            )
        else:
            message = "📋 **任务规划** — 检测到多步骤工作流\n\n" "**执行路线：**\n" + "  →  ".join(
                workflow
            )
    if notes:
        separator = "; " if language == "en" else "；"
        message += (
            "\n\n> " + separator.join(notes) + "."
            if language == "en"
            else "\n\n> " + separator.join(notes) + "。"
        )
    mode_label = (
        ("Deep thinking" if planning_mode == "deep" else "Fast")
        if language == "en"
        else ("深度思考" if planning_mode == "deep" else "快速")
    )
    message += (
        f"\n\n> Planning mode: **{mode_label}**"
        if language == "en"
        else f"\n\n> 规划模式：**{mode_label}**"
    )
    _send_thinking(message, "plan")


def _run_id(text: str, state: Mapping[str, Any]) -> str | None:
    match = _RUN_ID.search(text)
    if match is not None:
        return match.group(0)
    return state.get("simulation_run_id") or state.get("last_run_id")


def _invoke(
    component: str,
    tool: str,
    payload: Mapping[str, Any],
    state: MultiAgentState,
) -> dict[str, Any]:
    result = invoke_registered_tool(component, tool, payload, state=state)
    if not isinstance(result, Mapping):
        return {"result": result}
    return dict(result)


def _run_whole_engine_pipeline(
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    request_text: str = "",
) -> dict[str, Any]:
    """Delegate to the langgraph-adapter pipeline; callbacks resolve module globals."""
    return run_whole_engine_pipeline(
        target,
        component_state,
        state,
        request_text=request_text,
        invoke=_invoke,
        invoke_operation=invoke_component_operation,
        send_thinking=_send_thinking,
        send_task_result=_send_task_result,
        emit_task_plan=_emit_component_task_plan_normalized,
    )


def _require_design(
    component: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
) -> dict[str, Any]:
    if component == "turbine":
        if component_state.get("params_66d"):
            return {}
        selected_index = int(component_state.get("selected_scheme_index") or 1)
        selected = _turbine_candidate_for_scheme(component_state, selected_index)
        selected_params = selected.get("params_66d") if isinstance(selected, Mapping) else None
        if isinstance(selected_params, list) and len(selected_params) == 66:
            component_state["params_66d"] = list(selected_params)
            component_state["design_params"] = deepcopy(selected.get("design_params") or {})
            performance = selected.get("performance")
            if isinstance(performance, Mapping):
                component_state["predicted_performance"] = deepcopy(dict(performance))
                component_state["performance"] = deepcopy(dict(performance))
            return {}
    if component == "combustion" and component_state.get("geometry_id"):
        return {}
    if component == "turbine":
        result = _invoke(
            component,
            "turbine_design_tool",
            {
                **target,
                "candidate_count": 10,
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": 42,
            },
            state,
        )
        component_state.update(result)
        if result.get("error"):
            return result
    elif component == "combustion":
        result = _invoke(component, "combustion_design_tool", target, state)
        component_state.update(result)
        if result.get("error"):
            return result
    return {}


def _select_turbine_scheme(text: str, component_state: dict[str, Any]) -> dict[str, Any] | None:
    requested = _requested_turbine_scheme_index(text)
    if requested is None:
        return None
    candidate = _turbine_candidate_for_scheme(component_state, requested)
    if candidate is None:
        available = len(component_state.get("candidates") or [])
        return {"error": f"当前涡轮设计共有 {available} 个可用方案，找不到方案{requested}。"}
    params = candidate.get("params_66d")
    if not isinstance(params, list) or len(params) != 66:
        return {"error": f"方案{requested}缺少有效的66维参数。"}
    previous_selection = int(component_state.get("selected_scheme_index") or 1)
    if requested != previous_selection:
        component_state.pop("cfd_performance", None)
        component_state.pop("simulation_run_id", None)
        component_state.pop("error", None)
    for item in component_state.get("candidates") or []:
        if isinstance(item, dict):
            item_scheme = item.get("scheme_index", item.get("rank"))
            item["selected"] = item_scheme == requested
    component_state.update(
        {
            "selected_scheme_index": requested,
            "params_66d": list(params),
            "design_params": deepcopy(candidate.get("design_params") or {}),
            "predicted_performance": deepcopy(candidate.get("performance") or {}),
            "performance": deepcopy(candidate.get("performance") or {}),
        }
    )
    return candidate


def _turbine_existing_report(text: str, component_state: dict[str, Any]) -> dict[str, Any]:
    selected = _select_turbine_scheme(text, component_state)
    if isinstance(selected, Mapping) and selected.get("error"):
        return dict(selected)
    if not component_state.get("params_66d"):
        return {"error": "当前会话还没有涡轮设计方案，请先生成方案。"}
    scheme_index = int(component_state.get("selected_scheme_index") or 1)
    predicted = component_state.get("predicted_performance")
    cfd = component_state.get("cfd_performance")
    if not isinstance(cfd, Mapping) and component_state.get("simulation_run_id"):
        restored_performance = component_state.get("performance")
        if isinstance(restored_performance, Mapping) and any(
            key in restored_performance for key in ("massflow", "ExpRatio", "isEff")
        ):
            cfd = restored_performance
    return {
        "report_only": True,
        "include_parameters": bool(re.search(r"设计参数|66\s*维参数|parameters?", text, re.I)),
        "include_candidates": bool(
            re.search(
                r"候选|所有|全部|各个|各方案|多方案|比较|对比|排序|最接近|哪个|"
                r"(?:\d+|一|两|二|三|四|五|六|七|八|九|十)\s*个涡轮方案",
                text,
            )
        ),
        "table_requested": bool(re.search(r"表格|table", text, re.I)),
        "include_target_comparison": bool(
            re.search(
                r"设计目标|目标.*(?:误差|偏差|相比|比较|对比)|"
                r"误差|偏差|相比|比较|对比|"
                r"target|errors?|deviation|compare",
                text,
                re.I,
            )
        ),
        "run_id": component_state.get("simulation_run_id")
        or component_state.get("last_design_run_id")
        or component_state.get("last_run_id"),
        "selected_scheme_index": scheme_index,
        "target": deepcopy(component_state.get("target") or {}),
        "params_66d": deepcopy(component_state.get("params_66d")),
        "design_params": deepcopy(component_state.get("design_params") or {}),
        "predicted_performance": deepcopy(predicted) if isinstance(predicted, Mapping) else None,
        "cfd_performance": deepcopy(cfd) if isinstance(cfd, Mapping) else None,
        "candidates": deepcopy(component_state.get("candidates") or []),
    }


def _activate_combustion_scheme(
    component_state: dict[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidate = _combustion_candidate_for_scheme(component_state, scheme_index)
    if candidate is None:
        return None
    previous = int(component_state.get("selected_scheme_index") or 1)
    for item in component_state.get("candidates") or []:
        if isinstance(item, dict):
            item_scheme = item.get("scheme_index", item.get("rank"))
            item["selected"] = item_scheme == scheme_index
    component_state.update(
        {
            "selected_scheme_index": scheme_index,
            "geometry_id": candidate.get("geometry_id"),
            "design_params": deepcopy(candidate.get("design_params") or {}),
        }
    )
    performance_by_scheme = component_state.get("cfd_performance_by_scheme")
    saved_performance = (
        performance_by_scheme.get(str(scheme_index))
        if isinstance(performance_by_scheme, Mapping)
        else None
    )
    if isinstance(saved_performance, Mapping):
        component_state["cfd_performance"] = deepcopy(dict(saved_performance))
    elif scheme_index != previous:
        component_state.pop("cfd_performance", None)
        component_state.pop("simulation_run_id", None)
        component_state.pop("error", None)
    return candidate


def _combustion_requested_candidates(
    text: str,
    component_state: dict[str, Any],
    *,
    activate_single: bool = True,
) -> tuple[list[dict[str, Any]], str | None]:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return [], "当前会话还没有燃烧室设计方案，请先生成方案。"
    normalized = text.casefold()
    requested = _requested_combustion_scheme_indices(text)
    if re.search(r"所有|全部|每个|各个|这些方案|均|all|every|each", normalized):
        requested = [
            int(item.get("scheme_index", item.get("rank")))
            for item in candidates
            if isinstance(item, Mapping) and item.get("scheme_index", item.get("rank")) is not None
        ]
    if not requested:
        requested = [int(component_state.get("selected_scheme_index") or 1)]
    resolved: list[dict[str, Any]] = []
    missing: list[int] = []
    for scheme_index in requested:
        candidate = _combustion_candidate_for_scheme(component_state, scheme_index)
        if candidate is None:
            missing.append(scheme_index)
        else:
            resolved.append(candidate)
    if missing:
        return [], (f"当前燃烧室设计共有 {len(candidates)} 个方案，找不到方案{missing[0]}。")
    if activate_single and len(resolved) == 1:
        scheme_index = int(resolved[0].get("scheme_index", resolved[0].get("rank")) or 1)
        _activate_combustion_scheme(component_state, scheme_index)
    return resolved, None


def _combustion_existing_report(text: str, component_state: dict[str, Any]) -> dict[str, Any]:
    normalized = text.casefold()
    field_request = _combustion_field_image_request(text)
    if field_request is not None:
        artifact = _combustion_field_artifact(component_state, field_request["artifact_name"])
        if artifact is None:
            return {
                "error": (
                    f"当前会话没有可读取的{field_request['label']}。"
                    "请先完成一次燃烧室设计点 Fluent 仿真及后处理。"
                ),
                "report_only": True,
                "solver_started": False,
            }
        image = {
            **artifact,
            "type": "chat_only",
            "display_target": "chat_only",
            "label": field_request["label"],
        }
        history = [
            dict(item)
            for item in component_state.get("chat_image_history") or []
            if isinstance(item, Mapping)
        ]
        history = [item for item in history if item.get("artifact_id") != artifact["artifact_id"]]
        history.append(image)
        return {
            "report_only": True,
            "mode": "field_image",
            "run_id": component_state.get("simulation_run_id")
            or component_state.get("last_run_id"),
            "requested_field": field_request["key"],
            "requested_field_label": field_request["label"],
            "requested_artifact_name": field_request["artifact_name"],
            "solver_started": False,
            "visualization_path": artifact["image_path"],
            "visualization_all_schemes": [image],
            "_visualization_all_schemes": [image],
            "chat_image_history": history,
        }
    variable_query = bool(
        re.search(
            r"(?:可以|能|可)?(?:看|查看|展示|输出).{0,8}(?:哪些|什么)?(?:流场)?变量|"
            r"(?:哪些|什么)(?:流场)?变量(?:可以|能|可)?.{0,6}(?:看|查看|展示|输出)|"
            r"可视化变量|云图变量|available variables?|what variables",
            normalized,
            re.IGNORECASE,
        )
    )
    if variable_query:
        return {
            "report_only": True,
            "mode": "variables",
            "run_id": component_state.get("simulation_run_id")
            or component_state.get("last_run_id"),
        }
    requested, error = _combustion_requested_candidates(text, component_state)
    if error:
        return {"error": error, "report_only": True}
    include_performance = bool(
        re.search(
            r"实际性能|最终性能|性能结果|性能(?:是多少|呢|怎么样)|"
            r"燃烧效率|总压损失|温升|(?:空气|燃料|出口|质量)?流量|"
            r"actual performance|final performance",
            normalized,
            re.IGNORECASE,
        )
    )
    mode = "summary"
    if re.search(r"区别|差异|对比|比较|compare", normalized):
        mode = "compare"
    elif re.search(r"设计参数|几何参数|参数|parameters?", normalized):
        mode = "parameters"
    elif re.search(
        r"实际性能|最终性能|性能|评估|燃烧效率|总压损失|温升|"
        r"(?:空气|燃料|出口|质量)?流量|performance|evaluate",
        normalized,
    ):
        mode = "performance"
    elif re.search(r"选择|选中|切换|使用|采用|select|use", normalized):
        mode = "select"
    elif re.search(r"几个方案|多少(?:个|套|组)?方案|方案(?:数量|数)|how many", normalized):
        mode = "count"
    if mode == "parameters" and re.search(r"性能|performance", normalized, re.IGNORECASE):
        include_performance = True
    selected_scheme = int(component_state.get("selected_scheme_index") or 1)
    performance_by_scheme = component_state.get("cfd_performance_by_scheme")
    return {
        "report_only": True,
        "mode": mode,
        "table_requested": bool(re.search(r"表格|table", normalized, re.IGNORECASE)),
        "include_performance": include_performance,
        "run_id": component_state.get("simulation_run_id")
        or component_state.get("last_design_run_id")
        or component_state.get("last_run_id"),
        "selected_scheme_index": selected_scheme,
        "candidate_count": len(component_state.get("candidates") or []),
        "reported_candidates": deepcopy(requested),
        "candidates": deepcopy(component_state.get("candidates") or []),
        "targets": deepcopy(component_state.get("target") or {}),
        "design_params": deepcopy(component_state.get("design_params") or {}),
        "cfd_performance": deepcopy(component_state.get("cfd_performance")),
        "cfd_performance_by_scheme": (
            deepcopy(dict(performance_by_scheme))
            if isinstance(performance_by_scheme, Mapping)
            else {}
        ),
    }


def _set_active_overall_scheme(
    component_state: dict[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidate = _overall_candidate_for_scheme(component_state, scheme_index)
    if candidate is None:
        return None
    for item in component_state.get("candidates") or []:
        if isinstance(item, dict):
            item["active"] = item.get("rank") == scheme_index
    component_state.update(
        {
            "selected_scheme_index": scheme_index,
            "active_design": deepcopy(candidate),
            "design_params": deepcopy(candidate.get("design_params") or {}),
            "performance": deepcopy(candidate.get("performance") or {}),
        }
    )
    try:
        component_state["target_bridge"] = invoke_component_operation(
            "performance", "derive_component_targets", candidate
        )
    except Exception:
        # Older saved candidates may not carry full design-point station data.
        # Selection itself remains valid; the existing bridge is retained.
        pass
    return candidate


def _overall_existing_report(
    text: str, component_state: dict[str, Any], language: str = "zh"
) -> dict[str, Any]:
    mode = _overall_report_mode(text)
    requested = _requested_overall_scheme_indices(text)
    component_performance = component_state.get("component_performance")
    if (
        component_state.get("latest_overall_result_type") == "integrated"
        and mode == "performance"
        and not requested
        and isinstance(component_performance, Mapping)
        and component_performance
    ):
        return {
            "status": "success",
            "report_only": True,
            "integrated_report": True,
            "run_id": component_state.get("last_run_id") or component_state.get("run_id"),
            "target": deepcopy(component_state.get("target") or {}),
            "solver_policy": deepcopy(component_state.get("solver_policy") or {}),
            "whole_engine_pipeline": deepcopy(component_state.get("whole_engine_pipeline") or {}),
            "component_performance": deepcopy(component_performance),
            "pipeline_status": component_state.get("pipeline_status"),
        }

    candidates = component_state.get("candidates")
    if isinstance(candidates, list) and candidates:
        copied_candidates = deepcopy(candidates)
        valid_candidates = [
            item
            for item in copied_candidates
            if isinstance(item, Mapping) and item.get("rank") is not None
        ]
        valid_candidates.sort(key=lambda item: int(item.get("rank") or 10**9))
        available = {int(item["rank"]): item for item in valid_candidates}
        selected_index = int(component_state.get("selected_scheme_index") or 1)
        normalized = text.casefold()
        if not requested and re.search(r"上一个方案|previous scheme", normalized):
            requested = [selected_index - 1]
        elif not requested and re.search(r"下一个方案|next scheme", normalized):
            requested = [selected_index + 1]

        missing = [index for index in requested if index not in available]
        if missing:
            return {
                "error": (
                    f"The current overall design has {len(valid_candidates)} valid schemes; "
                    f"scheme {missing[0]} does not exist."
                    if language == "en"
                    else (
                        f"当前总体设计共有 {len(valid_candidates)} 个有效方案，"
                        f"找不到方案{missing[0]}。"
                    )
                ),
                "report_only": True,
            }

        selection_changed = False
        focus_markers = bool(
            re.search(
                r"只看|选择|选中|切换|使用|采用|设为当前|这个方案|该方案|当前方案|它的|"
                r"only|select|use|this scheme|current scheme|its ",
                normalized,
            )
        )
        if len(requested) == 1 and (focus_markers or mode in {"select", "parameters"}):
            previous_index = selected_index
            selected_index = requested[0]
            selected = _set_active_overall_scheme(component_state, selected_index)
            selection_changed = selected is not None and selected_index != previous_index

        show_all = bool(
            re.search(
                r"所有|全部|每个|各个|这些方案|所有方案|有哪些方案|"
                r"几个方案|多少个方案|方案数量|方案列表|"
                r"all|every|each|these schemes|list schemes|how many schemes",
                normalized,
            )
        )
        if requested:
            reported_candidates = [available[index] for index in requested]
        elif mode in {"compare", "explain"} or show_all:
            reported_candidates = valid_candidates
        else:
            active = available.get(selected_index) or available.get(1)
            reported_candidates = [active] if active is not None else valid_candidates

        best = component_state.get("best_design")
        if not isinstance(best, Mapping):
            best = next(
                (
                    item
                    for item in copied_candidates
                    if isinstance(item, Mapping) and item.get("rank") == 1
                ),
                copied_candidates[0],
            )
        active_candidate = available.get(selected_index) or (
            reported_candidates[0] if reported_candidates else best
        )
        for item in copied_candidates:
            if isinstance(item, dict):
                item["active"] = item.get("rank") == selected_index
        performance = (
            active_candidate.get("performance") if isinstance(active_candidate, Mapping) else None
        )
        return {
            "status": "success",
            "report_only": True,
            "run_id": component_state.get("last_design_run_id")
            or component_state.get("last_run_id")
            or component_state.get("run_id"),
            "target": deepcopy(component_state.get("target") or {}),
            "candidates": copied_candidates,
            "candidate_count": len(copied_candidates),
            "valid_candidate_count": sum(
                1
                for item in copied_candidates
                if isinstance(item, Mapping) and item.get("rank") is not None
            ),
            "best_design": deepcopy(best),
            "active_design": deepcopy(active_candidate),
            "selected_scheme_index": selected_index,
            "selection_changed": selection_changed,
            "report_mode": mode,
            "reported_candidates": deepcopy(reported_candidates),
            "requested_scheme_indices": list(requested),
            "include_parameters": mode in {"parameters", "select"},
            "explain_ranking": mode in {"compare", "explain"},
            "include_requirements": bool(
                re.search(
                    r"设计需求|设计目标|部件目标|进出口|边界条件|仿真边界|接口条件|"
                    r"requirements?|component targets?|inlet|outlet|boundar|interface",
                    text,
                    re.IGNORECASE,
                )
            )
            or mode == "select",
            "design_params": (
                deepcopy(active_candidate.get("design_params"))
                if isinstance(active_candidate, Mapping)
                else None
            ),
            "performance": deepcopy(performance) if isinstance(performance, Mapping) else None,
            "target_bridge": deepcopy(component_state.get("target_bridge") or {}),
        }

    if isinstance(component_performance, Mapping) and component_performance:
        return {
            "status": "success",
            "report_only": True,
            "integrated_report": True,
            "run_id": component_state.get("last_run_id") or component_state.get("run_id"),
            "target": deepcopy(component_state.get("target") or {}),
            "solver_policy": deepcopy(component_state.get("solver_policy") or {}),
            "whole_engine_pipeline": deepcopy(component_state.get("whole_engine_pipeline") or {}),
            "component_performance": deepcopy(component_performance),
            "pipeline_status": component_state.get("pipeline_status"),
        }

    return {
        "error": (
            "There is no overall design result in this workspace. Generate an overall scheme first."
            if language == "en"
            else "当前总体工作区还没有可查询的设计结果，请先生成总体方案。"
        ),
        "report_only": True,
    }


def _workspace_state(
    state: Mapping[str, Any], component: str
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    workspaces = state.get("component_workspaces")
    workspace = (
        workspaces.get(component)
        if isinstance(workspaces, Mapping) and isinstance(workspaces.get(component), Mapping)
        else {}
    )
    nested = workspace.get("component_state")
    component_state = nested if isinstance(nested, Mapping) else workspace
    return workspace, component_state


def _whole_engine_geometry_payload(
    overall_state: Mapping[str, Any], state: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Return strict current-scheme assembly inputs and UI-ready diagnostics."""

    overall_run_id = overall_state.get("last_design_run_id") or overall_state.get("overall_run_id")
    overall_scheme_index = int(overall_state.get("selected_scheme_index") or 1)
    readiness: dict[str, Any] = {
        "overall_run_id": overall_run_id,
        "overall_scheme_index": overall_scheme_index,
        "ready": False,
        "components": {},
    }
    if not isinstance(overall_run_id, str) or _RUN_ID.fullmatch(overall_run_id) is None:
        readiness["message"] = "请先完成并选择一个总体设计方案。"
        return None, readiness

    artifact_ids: dict[str, str] = {}
    image_artifact_ids: dict[str, str] = {}
    provenance_payload: dict[str, Any] = {}
    labels = {"compressor": "压气机", "combustion": "燃烧室", "turbine": "涡轮"}
    for component in ("compressor", "combustion", "turbine"):
        workspace, child_state = _workspace_state(state, component)
        provenance = workspace.get("geometry_provenance")
        if not isinstance(provenance, Mapping):
            provenance = child_state.get("geometry_provenance")
        source = child_state.get("overall_requirement_source")
        status = {"label": labels[component], "ready": False}
        readiness["components"][component] = status
        if not isinstance(source, Mapping) or (
            source.get("overall_run_id") != overall_run_id
            or int(source.get("overall_scheme_index") or 0) != overall_scheme_index
        ):
            status["reason"] = "尚未继承当前总体方案的设计需求"
            continue
        if not isinstance(provenance, Mapping):
            status["reason"] = "尚未生成当前部件几何"
            continue
        if (
            provenance.get("overall_run_id") != overall_run_id
            or int(provenance.get("overall_scheme_index") or 0) != overall_scheme_index
        ):
            status["reason"] = "几何来自旧总体方案，需要重新生成"
            continue

        current_scheme = int(
            child_state.get("selected_scheme_index")
            or (workspace.get("selected_scheme_indices") or [1])[0]
            or 1
        )
        geometry_scheme = int(provenance.get("component_scheme_index") or 0)
        if component == "compressor":
            active_ref = workspace.get("active_design_ref")
            active_ref = active_ref if isinstance(active_ref, Mapping) else {}
            active_task = active_ref.get("design_task_id")
            active_schemes = active_ref.get("schemes")
            exact_ref = (
                next(
                    (
                        item
                        for item in active_schemes
                        if isinstance(item, Mapping)
                        and int(item.get("scheme_index") or 0) == geometry_scheme
                        and int(item.get("design_version") or item.get("version") or 0)
                        == int(provenance.get("design_version") or 0)
                    ),
                    None,
                )
                if isinstance(active_schemes, list)
                else None
            )
            if (
                active_task != provenance.get("design_task_id")
                or exact_ref is None
                or geometry_scheme not in list(workspace.get("selected_scheme_indices") or [])
            ):
                status["reason"] = "当前压气机设计版本已变化，需要重新生成几何"
                continue
        else:
            if geometry_scheme != current_scheme:
                status["reason"] = "当前部件方案已切换，需要重新生成几何"
                continue
            current_design_run = child_state.get("last_design_run_id")
            if current_design_run != provenance.get("component_design_run_id"):
                status["reason"] = "当前部件已重新设计，需要重新生成几何"
                continue
            if component == "combustion":
                candidate = _combustion_candidate_for_scheme(child_state, current_scheme)
                geometry_id = (
                    candidate.get("geometry_id")
                    if isinstance(candidate, Mapping)
                    else child_state.get("geometry_id")
                )
                if geometry_id != provenance.get("geometry_id"):
                    status["reason"] = "当前燃烧室几何方案已变化，需要重新生成几何"
                    continue

        artifact_id = _artifact_id_from_url(provenance.get("visualization_json_path"))
        if artifact_id is None:
            status["reason"] = "交互几何产物不可用，请重新生成几何"
            continue
        image_artifact_id = _artifact_id_from_url(provenance.get("visualization_path"))
        if image_artifact_id is None:
            status["reason"] = "静态几何预览不可用，请重新生成几何"
            continue
        artifact_ids[component] = artifact_id
        image_artifact_ids[component] = image_artifact_id
        provenance_payload[component] = dict(provenance)
        status.update(
            {
                "ready": True,
                "scheme_index": geometry_scheme,
                "geometry_run_id": provenance.get("geometry_run_id"),
            }
        )

    missing = [item["label"] for item in readiness["components"].values() if not item["ready"]]
    if missing:
        readiness["message"] = "请先完成当前方案的" + "、".join(missing) + "几何生成。"
        return None, readiness
    readiness["ready"] = True
    readiness["message"] = "压气机、燃烧室和涡轮当前方案几何均已就绪。"
    return {
        "overall_run_id": overall_run_id,
        "overall_scheme_index": overall_scheme_index,
        "compressor_json_artifact_id": artifact_ids["compressor"],
        "combustion_json_artifact_id": artifact_ids["combustion"],
        "turbine_json_artifact_id": artifact_ids["turbine"],
        "compressor_image_artifact_id": image_artifact_ids["compressor"],
        "combustion_image_artifact_id": image_artifact_ids["combustion"],
        "turbine_image_artifact_id": image_artifact_ids["turbine"],
        "component_provenance": provenance_payload,
    }, readiness


def _component_geometry_provenance(
    component: str,
    component_state: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    action: str,
) -> dict[str, Any] | None:
    json_path = result.get("visualization_json_path")
    if _artifact_id_from_url(json_path) is None:
        return None
    source = component_state.get("overall_requirement_source")
    if not isinstance(source, Mapping):
        return None
    scheme_index = int(
        result.get("selected_scheme_index") or component_state.get("selected_scheme_index") or 1
    )
    design_run_id = (
        result.get("run_id") if action == "design" else component_state.get("last_design_run_id")
    )
    provenance = {
        "component_id": component,
        "overall_run_id": source.get("overall_run_id"),
        "overall_scheme_index": int(source.get("overall_scheme_index") or 1),
        "component_design_run_id": design_run_id,
        "component_scheme_index": scheme_index,
        "geometry_run_id": result.get("run_id"),
        "visualization_path": result.get("visualization_path"),
        "visualization_json_path": json_path,
    }
    if component == "combustion":
        provenance["geometry_id"] = result.get("geometry_id")
    return provenance


def _invalidate_saved_whole_engine_geometry(
    workspaces: dict[str, Any],
) -> dict[str, Any]:
    performance_workspace = workspaces.get("performance")
    if not isinstance(performance_workspace, Mapping):
        return workspaces
    updated_workspace = deepcopy(dict(performance_workspace))
    updated_workspace.pop("visualization_path", None)
    updated_workspace.pop("visualization_json_path", None)
    performance_state = updated_workspace.get("component_state")
    if isinstance(performance_state, Mapping):
        updated_state = deepcopy(dict(performance_state))
        updated_state.pop("visualization_path", None)
        updated_state.pop("visualization_json_path", None)
        updated_state.pop("geometry_readiness", None)
        updated_workspace["component_state"] = updated_state
    workspaces["performance"] = updated_workspace
    return workspaces


def _compressor_cross_target(text: str, component_state: Mapping[str, Any]) -> dict[str, float]:
    target = dict(component_state.get("target") or {})
    fields = {
        "MassOut": _extract_number(text, ("质量流量", "流量", "mass flow", "massout")),
        "PressRatio": _extract_number(text, ("总压比", "压比", "pressure ratio", "pressratio")),
        "IsEff2": _percent_fraction(
            _extract_number(text, ("等熵效率", "效率", "efficiency", "iseff2"))
        ),
    }
    defaults = {
        "MassOut": 0.8799570202827454,
        "PressRatio": 4.643700122833252,
        "IsEff2": 0.7538959980010986,
    }
    for key, default in defaults.items():
        value = fields.get(key)
        target[key] = float(value if value is not None else target.get(key, default))
    return target


def _selected_compressor_params(component_state: Mapping[str, Any]) -> list[float] | None:
    params = component_state.get("params_22d")
    if isinstance(params, list) and len(params) == 22:
        return [float(value) for value in params]
    candidates = component_state.get("candidates")
    if isinstance(candidates, list):
        selected = next(
            (item for item in candidates if isinstance(item, Mapping) and item.get("selected")),
            None,
        )
        if selected is None:
            selected = next((item for item in candidates if isinstance(item, Mapping)), None)
        candidate_params = selected.get("params_22d") if isinstance(selected, Mapping) else None
        if isinstance(candidate_params, list) and len(candidate_params) == 22:
            return [float(value) for value in candidate_params]
    return None


def _run_cross_compressor_action(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    state: MultiAgentState,
) -> tuple[dict[str, Any], dict[str, float]]:
    target = _compressor_cross_target(text, component_state)
    if action == "design":
        count = _requested_turbine_candidate_count(text) or 1
        task_id = design_task_id_for_execution(str(state.get("execution_id") or ""), 1)
        return (
            _invoke(
                "compressor",
                "blade_design_tool",
                {
                    **target,
                    "top_k": min(max(int(count), 1), 20),
                    "batch_size": 200,
                    "timesteps": 200,
                    "design_task_id": task_id,
                    "random_seed": 42,
                },
                state,
            ),
            target,
        )
    params = _selected_compressor_params(component_state)
    if params is None:
        return ({"error": "当前压气机工作区没有可用的22维设计方案，请先执行设计。"}, target)
    if action == "evaluate":
        return (
            _invoke(
                "compressor",
                "blade_performance_evaluation_tool",
                {"params_22d": [params]},
                state,
            ),
            target,
        )
    if action == "visualize":
        return (
            _invoke("compressor", "blade_visualization_tool", {"params_22d": params}, state),
            target,
        )
    if action == "report":
        performance = component_state.get("cfd_performance") or component_state.get(
            "predicted_performance"
        )
        return (
            {
                "run_id": component_state.get("last_run_id"),
                "params_22d": params,
                "performance": deepcopy(performance) if isinstance(performance, Mapping) else None,
                "report_only": True,
                "no_new_run": True,
            },
            target,
        )
    if action in {"simulate", "structural"}:
        task_id = component_state.get("design_task_id")
        if not isinstance(task_id, str):
            return ({"error": "当前压气机方案缺少受管理的设计任务编号。"}, target)
        design_csv = invoke_component_operation(
            "compressor", "resolve_design_version_csv", task_id, 1, 1
        )
        if action == "structural":
            payload = {
                "csv_path": str(design_csv),
                "scheme_index": 1,
                "target_task": "structural_visualization",
                "task_id": task_id,
                "version": 1,
                "rotation_speed": float(
                    (component_state.get("overall_simulation_boundaries") or {}).get(
                        "rotation_speed_rpm", 61000.0
                    )
                ),
                "force_recalculate": False,
            }
            return (_invoke("compressor", "structural_simulation_tool", payload, state), target)
        boundaries = component_state.get("overall_simulation_boundaries")
        boundaries = boundaries if isinstance(boundaries, Mapping) else {}
        outlet_pressure = float(boundaries.get("outlet_static_pressure_pa") or 182496.0)
        payload = {
            "csv_path": str(design_csv),
            "scheme_index": 1,
            "target_task": "cfd_visualization",
            "task_id": task_id,
            "version": 1,
            "outlet_pressure": outlet_pressure / 101325.0,
            "partition": _requested_solver_cores(text, default=30),
            "max_iterations": _requested_solver_iterations(text, default=30),
            "enable_web_monitor": True,
            "force_recalculate": False,
            "web_port": 5100,
            "target_mass_flow": target["MassOut"],
            "target_pressure_ratio": target["PressRatio"],
            "target_efficiency": target["IsEff2"],
            "performance_projection_seed": f"{task_id}:1:1",
        }
        return (_invoke("compressor", "cfd_simulation_tool", payload, state), target)
    return ({"error": f"跨部件流程暂不支持压气机动作：{action}。"}, target)


def _run_cross_component_workflow(
    state: MultiAgentState,
    performance_state: Mapping[str, Any],
    request_text: str,
) -> dict[str, Any]:
    plan = _cross_component_stage_plan(request_text)
    if not plan:
        return {
            "error": "没有从请求中解析出可执行的跨部件阶段。",
            "results_usable": False,
        }
    solver_actions = {"simulate", "structural", "characteristic"}
    if any(stage["action"] in solver_actions for stage in plan) and not bool(
        state.get("full_access_mode")
    ):
        return {
            "error": "跨部件任务包含求解器阶段。请开启完全访问模式后重新提交，或分部件确认边界条件。",
            "results_usable": False,
            "requires_full_access": True,
        }

    actions = [stage["action"] for stage in plan]
    task_ids, task_subtypes, _ = _normalized_component_tasks(actions)
    state["task_queue"] = task_ids
    state["task_subtypes"] = task_subtypes
    intermediate: list[dict[str, Any]] = []
    stage_records: list[dict[str, Any]] = []
    failed = False
    language = "en" if state.get("language") == "en" else "zh"

    for index, (stage, task_id) in enumerate(zip(plan, task_ids, strict=True), start=1):
        component = stage["component_id"]
        action = stage["action"]
        task_type, subtype = _component_task_contract(action)
        expert = _component_agent_for_action(action)
        state.update(
            {
                "component_id": component,
                "current_task_index": index - 1,
                "current_agent": AgentNames.COORDINATOR,
                "target_agent": expert,
            }
        )
        label = _component_action_label(component, action, language)
        log_collaboration(
            state,
            AgentNames.COORDINATOR,
            expert,
            f"分派跨部件阶段 {index}/{len(plan)}：{label}",
            {"component_id": component, "component_action": action, "task_id": task_id},
        )
        _send_thinking(
            f"正在执行跨部件阶段 {index}/{len(plan)}："
            f"{_component_agent_label(component, action, language)} · {label}",
            "dispatch",
        )

        workspaces = deepcopy(state.get("component_workspaces") or {})
        workspace = workspaces.get(component)
        workspace = deepcopy(dict(workspace)) if isinstance(workspace, Mapping) else {}
        child_state = workspace.get("component_state")
        child_state = deepcopy(dict(child_state)) if isinstance(child_state, Mapping) else {}

        if component == "compressor":
            result, target = _run_cross_compressor_action(
                action, stage["request_text"], child_state, state
            )
            mini_pipeline = {
                "target_bridge": {"compressor": target},
                "target": dict(performance_state.get("target") or {}),
            }
            stage_name = {
                "design": "compressor.design",
                "evaluate": "compressor.evaluation",
                "visualize": "compressor.visualization",
                "simulate": "compressor.cfd",
                "structural": "compressor.structural",
            }.get(action)
            if stage_name is not None:
                workspace_update = _pipeline_stage_workspace_update(
                    state,
                    mini_pipeline,
                    stage=stage_name,
                    component="compressor",
                    result=result,
                )
            else:
                child_state.update(result)
                child_state["target"] = target
                workspace_update = _component_stage_workspace_update(state, component, child_state)
            summary = _summary_message(component, action, result, language=language)
            run_id = result.get("run_id")
            image_path = (
                result.get("visualization_path")
                or result.get("image_path")
                or result.get("plot_path")
            )
            json_path = result.get("visualization_json_path") or result.get("json_path")
            error = result.get("error")
        else:
            routed = {
                **state,
                "component_id": component,
                "component_state": child_state,
                "user_input": stage["request_text"],
                "_forced_component_action": action,
                "_suppress_component_plan": True,
                "component_workspaces": workspaces,
            }
            child_result = component_expert_node(routed)
            state["component_workspaces"] = deepcopy(
                child_result.get("component_workspaces") or workspaces
            )
            updated_child = child_result.get("component_state")
            updated_child = (
                deepcopy(dict(updated_child)) if isinstance(updated_child, Mapping) else child_state
            )
            workspace_update = _component_stage_workspace_update(state, component, updated_child)
            summary = str(child_result.get("final_result") or "")
            run_id = child_result.get("run_id") or updated_child.get("last_run_id")
            image_path = child_result.get("visualization_path")
            json_path = child_result.get("visualization_json_path")
            error = child_result.get("error_message")

        phase = "failed" if error else "completed"
        _send_task_result(
            task=action if action == "structural" else task_type,
            result=summary,
            task_index=index,
            total_tasks=len(plan),
            image_path=image_path,
            json_path=json_path,
            phase=phase,
            task_id=task_id,
            task_type=task_type,
            subtype=subtype,
            run_id=run_id,
            component_id=component,
            workspace_update=workspace_update,
        )
        intermediate.append(
            {
                "task": action if action == "structural" else task_type,
                "task_id": task_id,
                "task_type": task_type,
                "subtype": subtype,
                "component_id": component,
                "component_action": action,
                "result": summary,
                "phase": phase,
                "run_id": run_id,
            }
        )
        stage_records.append(
            {
                "component_id": component,
                "action": action,
                "task_id": task_id,
                "phase": phase,
                "run_id": run_id,
            }
        )
        state["current_task_index"] = index
        state["current_agent"] = expert
        log_collaboration(
            state,
            expert,
            AgentNames.COORDINATOR,
            f"返回跨部件阶段 {index}/{len(plan)}：{label}",
            {"component_id": component, "component_action": action, "phase": phase},
        )
        if error:
            failed = True
            _send_thinking(
                f"总师决策：{_component_name(component, language)}阶段失败，停止依赖于该结果的后续跨部件任务。",
                "warning",
            )
            break
        next_hint = (
            f"继续调度下一阶段 {index + 1}/{len(plan)}。"
            if index < len(plan)
            else "全部跨部件阶段已完成。"
        )
        _send_thinking(
            f"总师决策：{_component_name(component, language)}阶段结果已接收并同步到工作区；{next_hint}",
            "success",
        )

    state["component_id"] = "performance"
    completed = len(stage_records)
    summary = (
        f"跨部件动态任务编排{'失败' if failed else '完成'}："
        f"已执行 {completed}/{len(plan)} 个阶段。"
    )
    return {
        "run_id": next(
            (item.get("run_id") for item in reversed(stage_records) if item.get("run_id")),
            None,
        ),
        "multi_component_workflow": {
            "task_queue": task_ids,
            "task_subtypes": task_subtypes,
            "stage_plan": plan,
            "stages": stage_records,
            "intermediate_results": intermediate,
            "status": "failed" if failed else "success",
        },
        "summary": summary,
        "results_usable": not failed,
        "error": summary if failed else None,
    }


def _tool_request(
    component: str,
    action: str,
    text: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    language: str = "zh",
) -> dict[str, Any]:
    if component == "performance":
        if action == "integrated":
            return _run_whole_engine_pipeline(
                target,
                component_state,
                state,
                request_text=text,
            )
        if action == "multi_component":
            return _run_cross_component_workflow(state, component_state, request_text=text)
        if action in {"report", "evaluate"}:
            return _overall_existing_report(text, component_state, language)
        if action == "status":
            return _overall_status_result(component_state)
        if action == "stop":
            return _overall_stop_result(component_state)
        if action in {"optimize", "simulate"}:
            return _overall_capability_result(action)
        if action == "visualize":
            component_state.pop("visualization_path", None)
            component_state.pop("visualization_json_path", None)
            payload, readiness = _whole_engine_geometry_payload(component_state, state)
            if payload is None:
                return {
                    "error": readiness["message"],
                    "geometry_readiness": readiness,
                    "no_new_run": True,
                }
            result = _invoke(component, "overall_visualization_tool", payload, state)
            result["geometry_readiness"] = readiness
            return result
        if action != "design":
            return {
                "error": (
                    f"Unsupported overall action: {action}."
                    if language == "en"
                    else f"暂未识别要执行的总体操作：{action}。"
                ),
                "no_new_run": True,
            }
        requested_count = _requested_overall_candidate_count(text)
        candidate_count = 10 if requested_count is None else requested_count
        validation_error = _overall_validation_error(target, candidate_count, language)
        if validation_error:
            return {"error": validation_error, "validation_error": True}
        generation_sequence = int(component_state.get("generation_sequence") or 0) + 1
        generation_seed = 20260829 + generation_sequence
        result = _invoke(
            component,
            "overall_design_tool",
            {
                **target,
                "candidate_count": candidate_count,
                "top_k": min(candidate_count, 20),
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": generation_seed,
            },
            state,
        )
        result["generation_sequence"] = generation_sequence
        result["generation_seed"] = generation_seed
        result["request_include_parameters"] = bool(
            re.search(r"设计参数|循环参数|design parameters?|cycle parameters?", text, re.I)
        )
        candidates = result.get("candidates")
        if isinstance(candidates, list):
            for item in candidates:
                if isinstance(item, dict):
                    item["active"] = item.get("rank") == 1
            active = next(
                (
                    item
                    for item in candidates
                    if isinstance(item, Mapping) and item.get("rank") == 1
                ),
                None,
            )
            if isinstance(active, Mapping):
                result["selected_scheme_index"] = 1
                result["active_design"] = deepcopy(active)
                result["design_params"] = deepcopy(active.get("design_params") or {})
                result["performance"] = deepcopy(active.get("performance") or {})
                try:
                    result["target_bridge"] = invoke_component_operation(
                        "performance", "derive_component_targets", active
                    )
                except Exception as exc:
                    result["target_bridge_warning"] = str(exc)
        return result

    if component == "combustion":
        if action in {"visualize", "simulate"}:
            prepared = _require_design(component, target, component_state, state)
            if prepared.get("error"):
                return prepared
        if action == "design":
            requested_count = _requested_combustion_candidate_count(text)
            candidate_count = 1 if requested_count is None else requested_count
            if candidate_count < 1 or candidate_count > 10:
                return {
                    "error": "燃烧室候选方案数量必须在 1–10 之间。",
                    "validation_error": True,
                }
            return _invoke(
                component,
                "combustion_design_tool",
                {**target, "candidate_count": candidate_count},
                state,
            )
        if action in {"report", "postprocess"}:
            return _combustion_existing_report(text, component_state)
        if action == "visualize":
            requested, error = _combustion_requested_candidates(text, component_state)
            if error:
                return {"error": error}
            visualizations: list[dict[str, Any]] = []
            successful_results: list[dict[str, Any]] = []
            failures: list[str] = []
            for candidate in requested:
                scheme_index = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
                geometry_id = str(candidate.get("geometry_id") or "")
                rendered = _invoke(
                    component,
                    "combustion_visualization_tool",
                    {
                        "geometry_id": geometry_id,
                        "scheme_index": scheme_index,
                    },
                    state,
                )
                if rendered.get("error"):
                    failures.append(f"方案{scheme_index}：{rendered['error']}")
                    continue
                rendered["scheme_index"] = scheme_index
                successful_results.append(rendered)
                visualizations.append(
                    {
                        "scheme": scheme_index,
                        "type": "visualization",
                        "image_path": rendered.get("visualization_path"),
                        "json_path": rendered.get("visualization_json_path"),
                        "run_id": rendered.get("run_id"),
                    }
                )
            if not successful_results:
                return {"error": "；".join(failures) or "燃烧室几何可视化失败。"}
            selected_scheme = int(component_state.get("selected_scheme_index") or 1)
            selected_result = next(
                (
                    item
                    for item in successful_results
                    if int(item.get("scheme_index") or 0) == selected_scheme
                ),
                successful_results[0],
            )
            active_candidate = _combustion_candidate_for_scheme(component_state, selected_scheme)
            return {
                **selected_result,
                "geometry_id": (
                    active_candidate.get("geometry_id")
                    if isinstance(active_candidate, Mapping)
                    else component_state.get("geometry_id")
                ),
                "selected_scheme_index": selected_scheme,
                "visualized_scheme_indices": [item["scheme"] for item in visualizations],
                "visualization_all_schemes": visualizations,
                "_visualization_all_schemes": visualizations,
                "visualization_failures": failures,
                "run_ids": [item.get("run_id") for item in successful_results],
            }
        if action == "simulate":
            confirmed_indices = component_state.pop("confirmed_simulation_scheme_indices", None)
            if isinstance(confirmed_indices, list) and confirmed_indices:
                requested = []
                for scheme_index in confirmed_indices:
                    candidate = _combustion_candidate_for_scheme(component_state, int(scheme_index))
                    if candidate is None:
                        return {"error": f"找不到燃烧室方案{scheme_index}。"}
                    requested.append(candidate)
            else:
                requested, error = _combustion_requested_candidates(text, component_state)
                if error:
                    return {"error": error}
            fixed_conditions = _combustion_simulation_conditions(component_state, text)
            simulation_results: list[dict[str, Any]] = []
            performance_by_scheme: dict[str, Any] = {}
            for candidate in requested:
                scheme_index = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
                simulation = {
                    **fixed_conditions,
                    "geometry_id": str(candidate.get("geometry_id") or ""),
                    "scheme_index": scheme_index,
                    "iterations": int(fixed_conditions["iterations"]),
                    "cores": int(fixed_conditions["cores"]),
                }
                simulated = _invoke(component, "combustion_simulation_tool", simulation, state)
                simulated["scheme_index"] = scheme_index
                simulation_results.append(simulated)
                performance = simulated.get("performance")
                if isinstance(performance, Mapping):
                    performance_by_scheme[str(scheme_index)] = deepcopy(dict(performance))
            successful = [item for item in simulation_results if not item.get("error")]
            if not successful:
                return {
                    "error": "所有燃烧室设计点仿真均失败。",
                    "simulation_results": simulation_results,
                }
            selected_scheme = int(component_state.get("selected_scheme_index") or 1)
            selected_result = next(
                (
                    item
                    for item in successful
                    if int(item.get("scheme_index") or 0) == selected_scheme
                ),
                successful[0],
            )
            selected_was_simulated = any(
                int(item.get("scheme_index") or 0) == selected_scheme for item in successful
            )
            active_candidate = _combustion_candidate_for_scheme(component_state, selected_scheme)
            response = {
                **selected_result,
                "geometry_id": (
                    active_candidate.get("geometry_id")
                    if isinstance(active_candidate, Mapping)
                    else component_state.get("geometry_id")
                ),
                "selected_scheme_index": selected_scheme,
                "simulation_results": simulation_results,
                "simulated_scheme_indices": [
                    int(item.get("scheme_index") or 0) for item in successful
                ],
                "cfd_performance_by_scheme": performance_by_scheme,
                "fixed_design_point": fixed_conditions,
                "run_ids": [item.get("run_id") for item in successful],
            }
            if not selected_was_simulated:
                response.pop("performance", None)
                response.pop("summary", None)
            return response
        if action in {"stop", "status"}:
            selected_run = _run_id(text, component_state)
            if selected_run is None:
                return {"error": "当前工作区还没有可查询的燃烧室仿真任务。"}
            tool = (
                "combustion_solve_stop_tool" if action == "stop" else "combustion_status_check_tool"
            )
            return _invoke(component, tool, {"run_id": selected_run}, state)
        return {"error": "燃烧室当前不提供结构强度或独立优化工具。"}

    # Turbine
    if action == "postprocess":
        try:
            request = parse_b2b_request(text)
        except UnsupportedB2BVariableError as exc:
            return {"error": str(exc), "solver_started": False}
        except ValueError as exc:
            return {"error": str(exc), "solver_started": False}
        if request is None:
            return {"error": "未识别要绘制的叶高云图变量。", "solver_started": False}
        explicit_run = _RUN_ID.search(text)
        source_run_id = (
            explicit_run.group(0)
            if explicit_run is not None
            else component_state.get("simulation_run_id")
        )
        if not isinstance(source_run_id, str):
            return {
                "error": "当前涡轮工作区没有可用的设计点CFD结果，请先完成一次涡轮仿真。",
                "solver_started": False,
            }
        postprocess_result = dict(
            invoke_component_operation(
                "turbine",
                "render_b2b_contour",
                source_run_id=source_run_id,
                variable_keys=[item.key for item in request.variables],
                spans=list(request.spans),
                source_text=text,
            )
        )
        images = postprocess_result.get("images")
        if isinstance(images, list):
            presentations = [
                {
                    **dict(image),
                    "type": "b2b_contour",
                    "display_target": "chat_only",
                }
                for image in images
                if isinstance(image, Mapping) and image.get("image_path")
            ]
            if presentations:
                postprocess_result["visualization_all_schemes"] = presentations
                postprocess_result["_visualization_all_schemes"] = presentations
        return postprocess_result
    if action == "design":
        candidate_count = _requested_turbine_candidate_count(text) or 10
        return _invoke(
            component,
            "turbine_design_tool",
            {
                **target,
                "candidate_count": candidate_count,
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": 42,
            },
            state,
        )
    if action == "report":
        return _turbine_existing_report(text, component_state)
    if action in {"evaluate", "optimize", "visualize"}:
        prepared = _require_design(component, target, component_state, state)
        if prepared.get("error"):
            return prepared
        selected = _select_turbine_scheme(text, component_state)
        if isinstance(selected, Mapping) and selected.get("error"):
            return dict(selected)
        params = component_state["params_66d"]
        if action == "evaluate":
            return _invoke(
                component,
                "turbine_performance_evaluation_tool",
                {"params_66d": params},
                state,
            )
        if action == "optimize":
            optimization_options = _turbine_optimization_options(text)
            return _invoke(
                component,
                "turbine_optimization_tool",
                {
                    **target,
                    "params_66d": params,
                    **optimization_options,
                    "seed": 42,
                },
                state,
            )
        selected_scheme = int(component_state.get("selected_scheme_index") or 1)
        explicit_scheme = _requested_turbine_scheme_index(text)
        requested_count = _requested_turbine_candidate_count(text)
        candidates = component_state.get("candidates")
        visualize_all = explicit_scheme is None and (
            requested_count is not None or bool(re.search(r"全部|所有|每个|各个|各方案", text))
        )
        requested_candidates: list[Mapping[str, Any]] = []
        if visualize_all and isinstance(candidates, list):
            limit = requested_count or len(candidates)
            requested_candidates = [
                candidate for candidate in candidates[:limit] if isinstance(candidate, Mapping)
            ]
        if not requested_candidates:
            candidate = _turbine_candidate_for_scheme(
                component_state, explicit_scheme or selected_scheme
            )
            requested_candidates = [
                (
                    candidate
                    if isinstance(candidate, Mapping)
                    else {
                        "scheme_index": selected_scheme,
                        "params_66d": params,
                    }
                )
            ]

        rendered_results: list[dict[str, Any]] = []
        visualization_entries: list[dict[str, Any]] = []
        failures: list[str] = []
        for candidate in requested_candidates:
            scheme_index = int(
                candidate.get("scheme_index", candidate.get("rank")) or selected_scheme
            )
            candidate_params = candidate.get("params_66d")
            if not isinstance(candidate_params, list) or len(candidate_params) != 66:
                failures.append(f"方案{scheme_index}：缺少有效的66维参数")
                continue
            rendered = _invoke(
                component,
                "turbine_visualization_tool",
                {
                    **target,
                    "params_66d": candidate_params,
                    "scheme_index": scheme_index,
                    "seed": 42,
                },
                state,
            )
            if rendered.get("error"):
                failures.append(f"方案{scheme_index}：{rendered['error']}")
                continue
            rendered["scheme_index"] = scheme_index
            rendered_results.append(rendered)
            entries = rendered.get("visualization_all_schemes")
            if isinstance(entries, list):
                visualization_entries.extend(
                    deepcopy(entry) for entry in entries if isinstance(entry, Mapping)
                )
            else:
                visualization_entries.append(
                    {
                        "scheme": scheme_index,
                        "type": "visualization",
                        "image_path": rendered.get("visualization_path"),
                        "json_path": rendered.get("visualization_json_path"),
                        "run_id": rendered.get("run_id"),
                    }
                )
        if not rendered_results:
            return {"error": "；".join(failures) or "涡轮几何可视化失败。"}
        selected_result = next(
            (
                rendered
                for rendered in rendered_results
                if int(rendered.get("scheme_index") or 0) == selected_scheme
            ),
            rendered_results[0],
        )
        return {
            **selected_result,
            "selected_scheme_index": selected_scheme,
            "visualized_scheme_indices": [
                int(rendered.get("scheme_index") or 0) for rendered in rendered_results
            ],
            "visualization_all_schemes": visualization_entries,
            "_visualization_all_schemes": visualization_entries,
            "visualization_failures": failures,
            "run_ids": [rendered.get("run_id") for rendered in rendered_results],
        }
    if action in {"simulate", "characteristic"}:
        prepared = _require_design(component, target, component_state, state)
        if prepared.get("error"):
            return prepared
        selected = _select_turbine_scheme(text, component_state)
        if isinstance(selected, Mapping) and selected.get("error"):
            return dict(selected)
        tool = (
            "turbine_characteristic_line_tool"
            if action == "characteristic"
            else "turbine_simulation_tool"
        )
        payload = {
            **target,
            "seed": 42,
            "run_optimization": False,
            "optimization_algorithm": "pso",
            "optimization_population_size": 40,
            "optimization_generations": 30,
            "cores": int(
                (
                    component_state.get("confirmed_simulation_controls")
                    if isinstance(component_state.get("confirmed_simulation_controls"), Mapping)
                    else {}
                ).get("cores")
                or _requested_solver_cores(text, default=40)
            ),
            "maximum_iterations": int(
                (
                    component_state.get("confirmed_simulation_controls")
                    if isinstance(component_state.get("confirmed_simulation_controls"), Mapping)
                    else {}
                ).get("maximum_iterations")
                or _requested_solver_iterations(text, default=30)
            ),
        }
        if component_state.get("params_66d"):
            payload["params_66d"] = component_state["params_66d"]
        confirmed_boundaries = component_state.get("confirmed_simulation_boundaries")
        if isinstance(confirmed_boundaries, Mapping):
            payload.update(
                {
                    key: float(confirmed_boundaries[key])
                    for key in _TURBINE_BOUNDARY_FIELDS
                    if confirmed_boundaries.get(key) is not None
                }
            )
        return _invoke(
            component,
            tool,
            payload,
            state,
        )
    if action in {"stop", "status", "structural"}:
        explicit_run = _RUN_ID.search(text)
        selected_run = (
            explicit_run.group(0)
            if explicit_run is not None
            else component_state.get("simulation_run_id")
        )
        if selected_run is None:
            return {"error": "当前工作区还没有可用于该操作的涡轮仿真任务。"}
        tool = {
            "stop": "turbine_solve_stop_tool",
            "status": "turbine_status_check_tool",
            "structural": "turbine_structural_simulation_tool",
        }[action]
        return _invoke(component, tool, {"run_id": selected_run}, state)
    return {"error": "暂未识别要执行的涡轮工程操作。"}


def _turbine_summary_message(action: str, result: Mapping[str, Any]) -> str:
    """Wrapper preserving the legacy fallback to _summary_message for unhandled actions."""
    return _turbine_summary_message_impl(
        action,
        result,
        fallback_summary=_summary_message("turbine", action, result, _skip_turbine=True),
    )


def component_requirement_node(state: MultiAgentState) -> dict[str, Any]:
    """Answer an upstream overall-to-component contract query without rerunning tools."""

    component = str(state.get("component_id") or "compressor")
    component_state = deepcopy(state.get("component_state") or {})
    target = component_state.get("overall_design_requirements")
    target = target if isinstance(target, Mapping) else component_state.get("target")
    target = target if isinstance(target, Mapping) else {}
    boundary, controls, boundary_source = _component_state_simulation_requirements(
        component,
        component_state,
    )
    source = component_state.get("overall_requirement_source")
    source = source if isinstance(source, Mapping) else {}
    language = "en" if state.get("language") == "en" else "zh"
    display_name = {
        "compressor": ("压气机", "Compressor"),
        "turbine": ("涡轮", "Turbine"),
        "combustion": ("燃烧室", "Combustor"),
    }.get(component, (component, component))
    name = display_name[1] if language == "en" else display_name[0]
    target_definitions = {
        "compressor": (
            ("MassOut", "流量", "mass flow", "kg/s", False),
            ("PressRatio", "总压比", "total pressure ratio", "", False),
            ("IsEff2", "等熵效率", "isentropic efficiency", "", True),
        ),
        "turbine": (
            ("mass_flow_kg_s", "流量", "mass flow", "kg/s", False),
            ("expansion_ratio", "总压膨胀比", "expansion ratio", "", False),
            ("isentropic_efficiency", "等熵效率", "isentropic efficiency", "", True),
        ),
        "combustion": (
            ("efficiency_target", "燃烧效率", "combustion efficiency", "", True),
            ("pressure_loss_target_pct", "总压损失目标", "pressure-loss target", "%", False),
            ("temperature_rise_target_k", "温升目标", "temperature-rise target", "K", False),
            ("air_mass_flow_kg_s", "全环空气流量", "full-annulus air mass flow", "kg/s", False),
        ),
    }.get(component, ())
    lines = [
        (
            f"{name} requirements inherited from the current overall scheme (read-only; no redesign):"
            if language == "en"
            else f"{name}从当前总体方案继承的设计需求如下（只读查询，未重新设计）："
        )
    ]
    for key, zh_label, en_label, unit, percent in target_definitions:
        if target.get(key) is None:
            continue
        value = (
            _display_percent_fraction(target.get(key))
            if percent
            else f"{_display_number(target.get(key))} {unit}".strip()
        )
        lines.append(f"- {en_label if language == 'en' else zh_label}：{value}")
    lines.append(
        "\nSolver inputs required by this component:"
        if language == "en"
        else "\n该部件实际需要的仿真输入："
    )
    lines.extend(
        _simulation_requirement_lines(
            component,
            boundary,
            controls,
            boundary_source,
            language,
        )
    )
    scheme = source.get("overall_scheme_index")
    run_id = source.get("overall_run_id")
    if scheme is not None:
        lines.append(
            f"\n- Source overall scheme: {scheme}"
            if language == "en"
            else f"\n- 来源总体方案：方案{scheme}"
        )
    if run_id:
        lines.append(
            f"- Source overall run: `{run_id}`"
            if language == "en"
            else f"- 来源总体运行：`{run_id}`"
        )
    lines.append(
        "- These are planned solver inputs, not component CFD validation results; "
        "no solver was started."
        if language == "en"
        else "- 以上是计划采用的求解输入，不是部件 CFD 校核结果；本次查询未启动求解器。"
    )
    if not state.get("_suppress_component_plan"):
        _send_thinking(
            (
                f"Read the saved overall requirements for the {name}; no engineering program was started."
                if language == "en"
                else f"读取{name}已保存的总体派生需求；未启动工程程序。"
            ),
            "plan",
        )
    return {
        "current_agent": AgentNames.CHAT_EXPERT,
        "target_agent": AgentNames.CHAT_EXPERT,
        "intent": "chat",
        "component_state": component_state,
        "performance_targets": deepcopy(dict(target)),
        "design_params": state.get("design_params"),
        "active_design_ref": state.get("active_design_ref"),
        "selected_scheme_indices": deepcopy(state.get("selected_scheme_indices") or []),
        "performance_by_scheme": deepcopy(state.get("performance_by_scheme") or {}),
        "task_queue": ["read_overall_requirements"],
        "current_task_index": 1,
        "last_task": "read_overall_requirements",
        "error_message": None,
        "final_result": "\n".join(lines),
        "next_action": "to_end",
    }


def _unified_chat_report_action(
    component: str,
    text: str,
    component_state: Mapping[str, Any],
) -> str:
    """Choose a safe structured reader inside the single chat task."""

    normalized = text.casefold()
    if component == "performance":
        action = _detect_overall_action(text, component_state)
        return action if action in {"report", "status"} else "chat"
    if component == "turbine":
        plan = _turbine_task_plan(text)
        if "report" in plan or (
            component_state.get("candidates")
            and re.search(
                r"方案|参数|性能|结果|目标|比较|对比|哪个|多少|当前|这个|它|"
                r"scheme|parameters?|performance|results?|compare",
                normalized,
            )
        ):
            return "report"
        return "chat"
    if component == "combustion":
        plan = _combustion_task_plan(text, component_state)
        return "report" if "report" in plan else "chat"
    return "chat"


def unified_chat_expert_node(state: MultiAgentState) -> dict[str, Any]:
    """Answer every non-engineering turn through one shared chat task."""

    component = str(state.get("component_id") or "compressor")
    language = "en" if state.get("language") == "en" else "zh"
    planning_mode = normalize_planning_mode(state.get("planning_mode"))
    _send_thinking(_unified_chat_plan_message(component, language, planning_mode), "plan")
    routed_state = dict(state)
    routed_state["_suppress_component_plan"] = True
    routed_state["_organize_structured_answer"] = True

    if state.get("_component_requirement_query"):
        result = component_requirement_node(routed_state)
    elif component == "compressor":
        # Imported lazily to keep the component router independent of the
        # compressor chat implementation during module initialization.
        from .shared.chat import chat_expert_node

        result = dict(chat_expert_node(routed_state))
    else:
        component_state = state.get("component_state")
        component_state = component_state if isinstance(component_state, Mapping) else {}
        action = _unified_chat_report_action(
            component, str(state.get("user_input") or ""), component_state
        )
        if action == "chat":
            from .shared.chat import chat_expert_node

            result = dict(chat_expert_node(routed_state))
        else:
            routed_state["_forced_component_action"] = action
            result = component_expert_node(routed_state)
            structured = result.get("final_result")
            if isinstance(structured, str) and structured:
                from .shared.chat import organize_structured_chat_answer

                result["final_result"] = organize_structured_chat_answer(
                    str(state.get("user_input") or ""),
                    structured,
                    routed_state,
                )

    result["current_agent"] = AgentNames.CHAT_EXPERT
    result["intent"] = "chat"
    result["planning_mode"] = planning_mode
    result["task_queue"] = ["chat"]
    result["current_task_index"] = 1
    result["last_task"] = "chat"
    return result


def _component_collaboration_action(
    task_type: str,
    *,
    returning: bool,
    language: str,
) -> str:
    if language == "en":
        task_label = {
            "design": "design",
            "evaluate": "evaluation",
            "optimize": "optimization",
            "visualize": "visualization",
            "simulate": "physics validation",
            "chat": "chat",
        }.get(task_type, task_type)
        return f"Returning {task_label} result" if returning else f"Dispatching {task_label} task"
    labels = {
        "design": "设计",
        "evaluate": "评估",
        "optimize": "优化",
        "visualize": "可视化",
        "simulate": "仿真",
        "chat": "对话",
    }
    label = labels.get(task_type, task_type)
    return f"返回{label}结果" if returning else f"分派{label}任务"


def _component_workflow_completion_message(
    component: str,
    completed_actions: list[str],
    *,
    language: str,
    failed: bool,
) -> str:
    labels = [_component_action_label(component, action, language) for action in completed_actions]
    route = " → ".join(labels)
    if language == "en":
        if failed:
            return (
                "⚠️ **The task sequence ended early**\n\n"
                f"Executed: {route}. The detailed result for each step is shown above."
            )
        return (
            "✅ **All tasks are complete**\n\n"
            f"Completed {len(labels)} tasks: {route}.\n\n"
            "The detailed result for each step is shown above."
        )
    if failed:
        return "⚠️ **任务序列提前结束**\n\n" f"已执行：{route}。各步骤详细结果已在上方显示。"
    return (
        "✅ **所有任务已完成**\n\n"
        f"已完成 {len(labels)} 个任务：{route}。\n\n"
        "各步骤详细结果已在上方显示。"
    )


def component_expert_node(state: MultiAgentState) -> dict[str, Any]:
    """Route one selected non-compressor workspace to its formal registered tools."""

    component = str(state.get("component_id") or "")
    if component not in _DISPLAY_NAMES:
        return {
            "current_agent": AgentNames.COORDINATOR,
            "intent": "unknown",
            "error_message": f"不支持的工作区部件：{component}",
            "final_result": f"不支持的工作区部件：{component}",
        }
    text = str(state.get("user_input") or "").strip()
    language = "en" if state.get("language") == "en" else "zh"
    explicit_planning_mode = state.get("planning_mode")
    planning_mode = normalize_planning_mode(state.get("planning_mode"))
    state["planning_mode"] = planning_mode
    full_access_mode = bool(state.get("full_access_mode", False))
    component_state = deepcopy(state.get("component_state") or {})
    target = _updated_target(component, text, component_state)
    # Use a recovered/updated target in this answer, not only after persistence.
    component_state["target"] = deepcopy(target)
    if component == "performance":
        last_target_field = _last_overall_target_field(text)
        if last_target_field is not None:
            component_state["last_target_field"] = last_target_field
    confirmation_granted = False
    pending_confirmation = (
        component_state.get("pending_simulation_confirmation")
        if component in {"turbine", "combustion"}
        else None
    )
    if isinstance(pending_confirmation, Mapping):
        pending_plan = list(pending_confirmation.get("task_plan") or ["simulate"])
        pending_target = dict(pending_confirmation.get("target") or target)
        pending_boundaries = dict(pending_confirmation.get("boundaries") or {})
        pending_controls = dict(pending_confirmation.get("controls") or {})
        pending_scheme_indices = list(pending_confirmation.get("scheme_indices") or [])
        boundary_updates = _turbine_boundary_updates(text) if component == "turbine" else {}
        if _is_affirmative_confirmation(text):
            target = pending_target
            task_plan = pending_plan
            component_state["confirmed_simulation_boundaries"] = pending_boundaries
            component_state["confirmed_simulation_controls"] = pending_controls
            if component == "combustion" and pending_scheme_indices:
                component_state["confirmed_simulation_scheme_indices"] = pending_scheme_indices
            component_state.pop("pending_simulation_confirmation", None)
            confirmation_granted = True
        elif _is_negative_confirmation(text):
            component_state.pop("pending_simulation_confirmation", None)
            pending_task_ids, pending_subtypes, _ = _normalized_component_tasks(pending_plan)
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": pending_target},
                "task_queue": pending_task_ids,
                "task_subtypes": pending_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": False,
                "final_result": (
                    "已取消涡轮设计点仿真，没有启动NUMECA或CFX。"
                    if component == "turbine"
                    else "已取消燃烧室设计点仿真，没有启动 Fluent。"
                ),
                "next_action": "to_end",
            }
        else:
            if boundary_updates:
                pending_boundaries.update(boundary_updates)
                pending_confirmation = {
                    **dict(pending_confirmation),
                    "boundaries": pending_boundaries,
                }
                component_state["pending_simulation_confirmation"] = pending_confirmation
            question = (
                _turbine_boundary_confirmation_message(
                    pending_target,
                    pending_boundaries,
                    component_state,
                    pending_plan,
                    pending_controls,
                )
                if component == "turbine"
                else _combustion_boundary_confirmation_message(
                    pending_target, pending_boundaries, component_state
                )
            )
            pending_task_ids, pending_subtypes, _ = _normalized_component_tasks(pending_plan)
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": pending_target},
                "task_queue": pending_task_ids,
                "task_subtypes": pending_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": True,
                "user_question": question,
                "pending_agent": AgentNames.SIMULATION_EXPERT,
                "final_result": None,
                "next_action": "to_end",
            }
    else:
        forced_action = str(state.get("_forced_component_action") or "")
        if forced_action:
            task_plan = [forced_action]
        else:
            fast_plan = (
                _turbine_task_plan(text)
                if component == "turbine"
                else (
                    _combustion_task_plan(text, component_state)
                    if component == "combustion"
                    else [_detect_action(component, text, component_state)]
                )
            )
            task_plan = (
                _deep_component_task_plan(
                    component,
                    text,
                    component_state,
                    fast_plan,
                )
                if explicit_planning_mode == "deep"
                and _component_plan_needs_deep_reasoning(text, fast_plan)
                and not (
                    component == "performance"
                    and fast_plan == ["integrated"]
                    and _is_explicit_whole_engine_workflow(text)
                )
                else fast_plan
            )
    action = task_plan[0] if task_plan else _detect_action(component, text, component_state)
    if action == "chat":
        return {
            "current_agent": AgentNames.CHAT_EXPERT,
            "target_agent": AgentNames.CHAT_EXPERT,
            "intent": "chat",
            "component_state": {**component_state, "target": target},
            "final_result": _chat_message(
                component,
                text,
                component_state,
                language,
            ),
            "next_action": "to_end",
        }
    if component == "performance" and action == "multi_component":
        stage_plan = _cross_component_stage_plan(text)
        stage_actions = [stage["action"] for stage in stage_plan]
        normalized_tasks, task_subtypes, _ = _normalized_component_tasks(stage_actions)
        state["component_id"] = component
        state["task_queue"] = normalized_tasks
        state["task_subtypes"] = task_subtypes
        state["current_task_index"] = 0
        state["current_agent"] = AgentNames.COORDINATOR
        state["target_agent"] = AgentNames.COORDINATOR
        if not state.get("_suppress_component_plan"):
            _announce_component_intent(component, [action], language)
            _emit_component_task_plan_normalized(state, component, normalized_tasks)
            _announce_component_plan(
                component,
                action,
                text,
                component_state,
                task_plan=[action],
                language=language,
                planning_mode=planning_mode,
            )
        workflow_result = _run_cross_component_workflow(
            state,
            component_state,
            request_text=text,
        )
        workflow = workflow_result.get("multi_component_workflow")
        workflow = workflow if isinstance(workflow, Mapping) else {}
        intermediate = workflow.get("intermediate_results")
        intermediate = deepcopy(intermediate) if isinstance(intermediate, list) else []
        completed = len(workflow.get("stages") or [])
        error = workflow_result.get("error")
        component_state.update(workflow_result)
        component_state["target"] = deepcopy(target)
        component_state["last_action"] = action
        component_state["multi_component_workflow"] = deepcopy(dict(workflow))
        final_message = str(
            workflow_result.get("summary")
            or (
                "跨部件动态任务已完成。"
                if language != "en"
                else "The cross-component workflow is complete."
            )
        )
        if intermediate:
            stage_summaries = [
                str(item.get("result") or "")
                for item in intermediate
                if isinstance(item, Mapping) and item.get("result")
            ]
            if stage_summaries:
                final_message = "\n\n".join([final_message, *stage_summaries])
        return {
            "planning_mode": planning_mode,
            "current_agent": AgentNames.COORDINATOR,
            "target_agent": AgentNames.COORDINATOR,
            "intent": "simulate",
            "component_state": component_state,
            "component_workspaces": deepcopy(state.get("component_workspaces") or {}),
            "performance_targets": target,
            "task_results": deepcopy(state.get("task_results") or {}),
            "task_queue": list(workflow.get("task_queue") or normalized_tasks),
            "task_subtypes": dict(workflow.get("task_subtypes") or task_subtypes),
            "current_task_index": completed,
            "last_task": action,
            "run_id": workflow_result.get("run_id"),
            "error_message": str(error) if error else None,
            "collaboration_log": deepcopy(state.get("collaboration_log") or []),
            "_component_intermediate_results": intermediate,
            "final_result": final_message,
            "next_action": "to_end",
        }
    execution_plan = task_plan or [action]
    normalized_tasks, task_subtypes, _ = _normalized_component_tasks(execution_plan)
    state["component_id"] = component
    state["task_queue"] = normalized_tasks
    state["task_subtypes"] = task_subtypes
    state["current_task_index"] = 0
    state["current_agent"] = AgentNames.COORDINATOR
    state["target_agent"] = AgentNames.COORDINATOR
    if not state.get("_suppress_component_plan"):
        _announce_component_intent(component, execution_plan, language)
        _emit_component_task_plan_normalized(state, component, normalized_tasks)
        _announce_component_plan(
            component,
            action,
            text,
            component_state,
            task_plan=execution_plan,
            language=language,
            planning_mode=planning_mode,
        )
    if component == "turbine" and "simulate" in execution_plan and not confirmation_granted:
        selected = _select_turbine_scheme(text, component_state)
        if isinstance(selected, Mapping) and selected.get("error"):
            message = str(selected["error"])
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "error_message": message,
                "final_result": message,
                "next_action": "to_end",
            }
        inherited_boundaries = component_state.get("overall_simulation_boundaries")
        if isinstance(inherited_boundaries, Mapping) and all(
            inherited_boundaries.get(key) is not None for key in _TURBINE_BOUNDARY_FIELDS
        ):
            boundaries = {key: float(inherited_boundaries[key]) for key in _TURBINE_BOUNDARY_FIELDS}
        else:
            try:
                boundaries = dict(
                    invoke_component_operation("turbine", "read_design_boundary_conditions")
                )
            except Exception as exc:
                message = f"无法读取涡轮设计点边界条件，已阻止仿真启动：{exc}"
                return {
                    "current_agent": AgentNames.SIMULATION_EXPERT,
                    "target_agent": AgentNames.SIMULATION_EXPERT,
                    "intent": "simulate",
                    "component_state": {**component_state, "target": target},
                    "task_queue": normalized_tasks,
                    "task_subtypes": task_subtypes,
                    "current_task_index": 0,
                    "last_task": "simulate",
                    "error_message": message,
                    "final_result": message,
                    "next_action": "to_end",
                }
        pending = {
            "task_plan": execution_plan,
            "target": deepcopy(target),
            "boundaries": boundaries,
            "controls": {
                "cores": _requested_solver_cores(text, default=40),
                "maximum_iterations": _requested_solver_iterations(text, default=30),
            },
            "request_text": text,
        }
        if full_access_mode:
            component_state["confirmed_simulation_boundaries"] = deepcopy(boundaries)
            component_state["confirmed_simulation_controls"] = deepcopy(pending["controls"])
            component_state.pop("pending_simulation_confirmation", None)
            confirmation_granted = True
        else:
            component_state["pending_simulation_confirmation"] = pending
            question = _turbine_boundary_confirmation_message(
                target,
                boundaries,
                component_state,
                execution_plan,
                pending["controls"],
            )
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": True,
                "user_question": question,
                "pending_agent": AgentNames.SIMULATION_EXPERT,
                "final_result": None,
                "next_action": "to_end",
            }
    if component == "combustion" and "simulate" in execution_plan and not confirmation_granted:
        requested, error = _combustion_requested_candidates(text, component_state)
        if error:
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "error_message": error,
                "final_result": error,
                "next_action": "to_end",
            }
        conditions = _combustion_simulation_conditions(component_state, text)
        pending = {
            "task_plan": execution_plan,
            "target": deepcopy(target),
            "boundaries": conditions,
            "controls": {
                "iterations": int(conditions["iterations"]),
                "cores": int(conditions["cores"]),
            },
            "scheme_indices": [
                int(candidate.get("scheme_index", candidate.get("rank")) or 1)
                for candidate in requested
            ],
            "request_text": text,
        }
        if full_access_mode:
            component_state["confirmed_simulation_boundaries"] = deepcopy(conditions)
            component_state["confirmed_simulation_controls"] = deepcopy(pending["controls"])
            component_state["confirmed_simulation_scheme_indices"] = list(pending["scheme_indices"])
            component_state.pop("pending_simulation_confirmation", None)
            confirmation_granted = True
        else:
            component_state["pending_simulation_confirmation"] = pending
            question = _combustion_boundary_confirmation_message(
                target, conditions, component_state
            )
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": True,
                "user_question": question,
                "pending_agent": AgentNames.SIMULATION_EXPERT,
                "final_result": None,
                "next_action": "to_end",
            }
    task_results = deepcopy(state.get("task_results") or {})
    summaries: list[str] = []
    intermediate_results: list[dict[str, Any]] = []
    result: dict[str, Any] = {}
    completed_actions: list[str] = []
    last_agent = AgentNames.COORDINATOR
    for step_index, planned_action in enumerate(execution_plan, start=1):
        task_id = normalized_tasks[step_index - 1]
        task_type, subtype = _component_task_contract(planned_action)
        expert_agent = _component_agent_for_action(planned_action)
        last_agent = expert_agent
        state["current_task_index"] = step_index - 1
        state["current_agent"] = AgentNames.COORDINATOR
        state["target_agent"] = expert_agent
        dispatch_action = _component_collaboration_action(
            task_type,
            returning=False,
            language=language,
        )
        expose_internal_dispatch = not state.get("_suppress_component_plan") and not (
            component == "performance" and planned_action == "integrated"
        )
        if expose_internal_dispatch:
            log_collaboration(
                state,
                AgentNames.COORDINATOR,
                expert_agent,
                dispatch_action,
                {
                    "component_id": component,
                    "component_action": planned_action,
                    "task_id": task_id,
                    "task_type": task_type,
                    "subtype": subtype,
                },
            )
        if language == "en":
            dispatch_message = (
                f"Dispatching task {step_index}/{len(execution_plan)} to the "
                f"{_component_agent_label(component, planned_action, language)}: "
                f"{_component_action_label(component, planned_action, language)}"
            )
        else:
            dispatch_message = (
                f"正在分派任务 {step_index}/{len(execution_plan)} 给"
                f"{_component_agent_label(component, planned_action, language)}："
                f"{_component_action_label(component, planned_action, language)}"
            )
        if expose_internal_dispatch:
            _send_thinking(dispatch_message, "dispatch")
        state["current_agent"] = expert_agent
        try:
            step_result = _tool_request(
                component,
                planned_action,
                text,
                target,
                component_state,
                state,
                language=language,
            )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            step_result = {"error": str(exc)}
        result = dict(step_result)
        if not result.get("error"):
            component_state.pop("error", None)
        if planned_action in {"design", "optimize"}:
            component_state.pop("geometry_provenance", None)
            component_state.pop("visualization_path", None)
            component_state.pop("visualization_json_path", None)
            component_state.pop("geometry_readiness", None)
            if component != "performance":
                component_state.pop("_visualization_all_schemes", None)
                component_state.pop("visualization_all_schemes", None)
        if component == "turbine" and component_state.get("selected_scheme_index"):
            result.setdefault("selected_scheme_index", component_state["selected_scheme_index"])
        if component == "performance" and planned_action == "integrated":
            state_result = _completed_integrated_result_projection(result)
            task_results[planned_action] = deepcopy(state_result)
            component_state.update(state_result)
        else:
            task_results[planned_action] = result
            component_state.update(result)
        component_state["target"] = target
        component_state["last_action"] = planned_action
        if planned_action in {"design", "optimize"}:
            component_state.pop("cfd_performance", None)
            component_state.pop("simulation_run_id", None)
            if component == "combustion":
                component_state.pop("cfd_performance_by_scheme", None)
        if planned_action in {"simulate", "characteristic"}:
            confirmed_boundaries = component_state.pop("confirmed_simulation_boundaries", None)
            if isinstance(confirmed_boundaries, Mapping):
                component_state["last_simulation_boundaries"] = deepcopy(dict(confirmed_boundaries))
            confirmed_controls = component_state.pop("confirmed_simulation_controls", None)
            if isinstance(confirmed_controls, Mapping):
                component_state["last_simulation_controls"] = deepcopy(dict(confirmed_controls))
        run_id = result.get("run_id")
        if run_id:
            component_state["last_run_id"] = run_id
            if planned_action == "design":
                component_state["last_design_run_id"] = run_id
            if planned_action in {"simulate", "characteristic"}:
                component_state["simulation_run_id"] = run_id
                performance = result.get("performance")
                if isinstance(performance, Mapping):
                    component_state["cfd_performance"] = deepcopy(dict(performance))
        if component == "turbine":
            if planned_action == "design":
                component_state.setdefault("selected_scheme_index", 1)
            if planned_action in {"design", "evaluate", "optimize"}:
                predicted = result.get("predicted_performance") or result.get("performance")
                if isinstance(predicted, Mapping):
                    component_state["predicted_performance"] = deepcopy(dict(predicted))
        elif component == "combustion":
            if planned_action == "design":
                component_state.setdefault("selected_scheme_index", 1)
            if planned_action == "simulate":
                by_scheme = result.get("cfd_performance_by_scheme")
                if isinstance(by_scheme, Mapping):
                    existing = component_state.get("cfd_performance_by_scheme")
                    merged_performance = (
                        deepcopy(dict(existing)) if isinstance(existing, Mapping) else {}
                    )
                    merged_performance.update(deepcopy(dict(by_scheme)))
                    component_state["cfd_performance_by_scheme"] = merged_performance
        if not result.get("error") and (
            planned_action == "visualize"
            or (component == "combustion" and planned_action == "design")
        ):
            provenance = _component_geometry_provenance(
                component,
                component_state,
                result,
                action=planned_action,
            )
            if provenance is not None:
                component_state["geometry_provenance"] = provenance
        completed_actions.append(planned_action)
        step_summary = _summary_message(
            component,
            planned_action,
            result,
            language=language,
        )
        summaries.append(step_summary)
        phase = _component_task_result_phase(result)
        intermediate_results.append(
            {
                "task": task_type,
                "task_id": task_id,
                "task_type": task_type,
                "subtype": subtype,
                "component_id": component,
                "component_action": planned_action,
                "result": step_summary,
                "phase": phase,
            }
        )
        workspace_update = _component_stage_workspace_update(
            state,
            component,
            component_state,
        )
        if len(execution_plan) > 1:
            _send_task_result(
                task=task_type,
                result=step_summary,
                task_index=step_index,
                total_tasks=len(execution_plan),
                image_path=(
                    result.get("visualization_path")
                    or result.get("result_image_path")
                    or result.get("plot_path")
                ),
                json_path=result.get("visualization_json_path"),
                phase=phase,
                task_id=task_id,
                task_type=task_type,
                subtype=subtype,
                run_id=result.get("run_id"),
                component_id=component,
                workspace_update=workspace_update,
            )
        state["current_task_index"] = step_index
        return_action = _component_collaboration_action(
            task_type,
            returning=True,
            language=language,
        )
        if expose_internal_dispatch:
            log_collaboration(
                state,
                expert_agent,
                AgentNames.COORDINATOR,
                return_action,
                {
                    "component_id": component,
                    "component_action": planned_action,
                    "task_id": task_id,
                    "task_type": task_type,
                    "subtype": subtype,
                    "phase": phase,
                    "run_id": result.get("run_id"),
                },
            )
        if result.get("error"):
            break

    action = completed_actions[-1] if completed_actions else action
    merged = dict(component_state)
    if component == "performance" and action in {"design", "integrated"}:
        merged["latest_overall_result_type"] = action
    intent = {
        "design": "design",
        "evaluate": "evaluate",
        "optimize": "optimize",
        "visualize": "visualize",
        "report": "evaluate",
        "status": "status",
        "stop": "stop",
        "simulate": "simulate",
        "postprocess": "simulate",
        "integrated": "simulate",
    }.get(action, "simulate")
    error = str(result.get("error")) if result.get("error") else None
    selected_scheme_index = (
        int(merged.get("selected_scheme_index") or 1)
        if component == "performance" and merged.get("candidates")
        else None
    )
    active_design_ref = None
    if selected_scheme_index is not None:
        design_run_id = merged.get("last_design_run_id") or merged.get("run_id")
        if design_run_id:
            active_design_ref = {
                "component_id": "performance",
                "run_id": design_run_id,
                "scheme_index": selected_scheme_index,
            }
    component_workspaces = deepcopy(state.get("component_workspaces") or {})
    if component == "performance":
        component_workspaces = _propagate_overall_requirements(state, merged)
    elif component in {"compressor", "combustion", "turbine"} and any(
        item in {"design", "optimize", "visualize"} for item in completed_actions
    ):
        component_workspaces = _invalidate_saved_whole_engine_geometry(component_workspaces)
    if len(execution_plan) > 1:
        completion = _component_workflow_completion_message(
            component,
            completed_actions,
            language=language,
            failed=bool(error),
        )
        final_message = "\n\n".join([completion, *summaries])
    else:
        final_message = summaries[0] if summaries else ""
    returned_task_queue = normalized_tasks
    returned_task_subtypes = task_subtypes
    returned_task_index = len(completed_actions)
    returned_intermediate_results = (
        deepcopy(intermediate_results) if len(execution_plan) > 1 else []
    )
    if component == "performance" and action == "integrated":
        pipeline_state = result.get("whole_engine_pipeline")
        if isinstance(pipeline_state, Mapping):
            pipeline_tasks = pipeline_state.get("stage_task_ids")
            if isinstance(pipeline_tasks, Mapping):
                returned_task_queue = [
                    str(pipeline_tasks[stage])
                    for stage in pipeline_state.get("stage_order") or []
                    if stage in pipeline_tasks
                ]
            pipeline_subtypes = pipeline_state.get("task_subtypes")
            if isinstance(pipeline_subtypes, Mapping):
                returned_task_subtypes = dict(pipeline_subtypes)
            pipeline_intermediate = pipeline_state.get("intermediate_results")
            if isinstance(pipeline_intermediate, list):
                returned_intermediate_results = deepcopy(pipeline_intermediate)
            returned_task_index = len(returned_task_queue)
    return {
        "planning_mode": planning_mode,
        "current_agent": last_agent,
        "target_agent": last_agent,
        "intent": intent,
        "component_state": merged,
        "component_workspaces": component_workspaces,
        "performance_targets": target,
        "design_params": merged.get("design_params"),
        "active_design_ref": active_design_ref,
        "selected_scheme_indices": (
            [selected_scheme_index] if selected_scheme_index is not None else []
        ),
        "evaluation_results": merged.get("performance") or merged.get("summary"),
        "performance_by_scheme": _project_performance_by_scheme(
            component,
            merged,
            (
                state.get("performance_by_scheme")
                if isinstance(state.get("performance_by_scheme"), Mapping)
                else None
            ),
        ),
        "visualization_path": merged.get("visualization_path") or merged.get("result_image_path"),
        "visualization_json_path": merged.get("visualization_json_path"),
        "_visualization_all_schemes": deepcopy(
            merged.get("_visualization_all_schemes") or merged.get("visualization_all_schemes")
        ),
        "task_results": task_results,
        "task_queue": returned_task_queue,
        "task_subtypes": returned_task_subtypes,
        "current_task_index": returned_task_index,
        "last_task": action,
        "run_id": merged.get("last_run_id"),
        "error_message": error,
        "collaboration_log": deepcopy(state.get("collaboration_log") or []),
        "_component_intermediate_results": returned_intermediate_results,
        "final_result": final_message,
        "next_action": "to_end",
    }


__all__ = [
    "component_entry_node",
    "component_expert_node",
    "component_requirement_node",
    "is_unified_chat_query",
    "resolve_component_intent",
    "route_from_component_entry",
    "unified_chat_expert_node",
]
