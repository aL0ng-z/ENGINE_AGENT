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
from engine_agent.orchestration.adapters.langgraph.execution import (
    compressor_cross_target as _compressor_cross_target,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    run_cross_compressor_action as _run_cross_compressor_action_impl,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    run_cross_component_workflow as _run_cross_component_workflow_impl,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    selected_compressor_params as _selected_compressor_params,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    _TURBINE_BOUNDARY_FIELDS as _TURBINE_BOUNDARY_FIELDS,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    combustion_field_image_request as _combustion_field_image_request,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    combustion_existing_report as _combustion_existing_report_impl,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    combustion_field_artifact as _combustion_field_artifact_impl,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    combustion_requested_candidates as _combustion_requested_candidates,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    combustion_simulation_conditions as _combustion_simulation_conditions,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    overall_existing_report as _overall_existing_report_impl,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    select_turbine_scheme as _select_turbine_scheme,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    tool_request as _tool_request_impl,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    turbine_existing_report as _turbine_existing_report,
)
from engine_agent.orchestration.adapters.langgraph.execution import (
    whole_engine_geometry_payload as _whole_engine_geometry_payload,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    detect_overall_action as _detect_overall_action,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    has_pending_engineering_interaction as _has_pending_engineering_interaction,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    is_component_requirement_query as _is_component_requirement_query,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    is_explicit_component_execution_request as _is_explicit_component_execution_request,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    is_explicit_multi_component_workflow as _is_explicit_multi_component_workflow,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    is_explicit_whole_engine_workflow as _is_explicit_whole_engine_workflow,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    is_unified_chat_query as is_unified_chat_query,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    resolve_component_intent as resolve_component_intent,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    route_from_component_entry as route_from_component_entry,
)
from engine_agent.orchestration.planning.cross_component import (
    ordered_explicit_components as _ordered_explicit_components,
)
from engine_agent.orchestration.planning.combustion import (
    combustion_task_plan as _combustion_task_plan_impl,
)
from engine_agent.orchestration.planning.compressor import (
    compressor_cross_component_plan as _compressor_cross_component_plan_impl,
)
from engine_agent.orchestration.planning.turbine import (
    turbine_task_plan as _turbine_task_plan,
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


# resolve_component_intent / is_unified_chat_query / route_from_component_entry /
# _has_pending_engineering_interaction / _is_explicit_component_execution_request /
# _is_component_requirement_query / _is_explicit_whole_engine_workflow /
# _ordered_explicit_components / _is_explicit_multi_component_workflow /
# _detect_overall_action 已迁至 orchestration/adapters/langgraph/routing.py，
# 上方 re-import 保持旧公开/私有名（component_entry_node 与测试仍引用）。


# _turbine_task_plan 已迁至 orchestration/planning/turbine.py（上方 re-import 保持旧私有名）。


def _combustion_task_plan(text: str, component_state: Mapping[str, Any] | None = None) -> list[str]:
    """Facade：燃烧室任务计划（combustion_field_image_request 经注入）。"""

    return _combustion_task_plan_impl(
        text,
        component_state,
        combustion_field_image_request=_combustion_field_image_request,
    )


def _compressor_cross_component_plan(text: str) -> list[str]:
    """Facade：压气机跨部件任务计划（parse_task_sequence/task_base_type 经注入）。"""

    return _compressor_cross_component_plan_impl(
        text,
        parse_task_sequence=parse_task_sequence,
        task_base_type=task_base_type,
    )


# _TURBINE_BOUNDARY_FIELDS 已迁至 orchestration/adapters/langgraph/execution.py，
# 上方 re-import 保持旧私有名（component_expert_node 仍引用）。


# _combustion_simulation_conditions 已迁至
# orchestration/adapters/langgraph/execution.py，上方 re-import 保持旧私有名。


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


# _run_id 已迁至 orchestration/adapters/langgraph/execution.py（tool_request 内部使用）。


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


# _require_design / _select_turbine_scheme / _turbine_existing_report /
# _activate_combustion_scheme / _combustion_requested_candidates /
# _combustion_existing_report / _set_active_overall_scheme 已迁至
# orchestration/adapters/langgraph/execution.py；_select_turbine_scheme、
# _turbine_existing_report、_combustion_requested_candidates 由上方 re-import
# 提供（component_expert_node / 测试仍引用）。


def _combustion_existing_report(text: str, component_state: dict[str, Any]) -> dict[str, Any]:
    """Facade：燃烧室已有结果只读查询（invoke_operation 经模块级名称注入）。"""

    return _combustion_existing_report_impl(
        text, component_state, invoke_operation=invoke_component_operation
    )


def _combustion_field_artifact(
    component_state: Mapping[str, Any], artifact_name: str
) -> dict[str, str] | None:
    """Facade：从已保存燃烧室仿真结果解析单张云图（invoke_operation 经注入）。"""

    return _combustion_field_artifact_impl(
        component_state, artifact_name, invoke_operation=invoke_component_operation
    )


def _overall_existing_report(
    text: str, component_state: dict[str, Any], language: str = "zh"
) -> dict[str, Any]:
    """Facade：总体已有结果只读查询（invoke_operation 经模块级名称注入）。"""

    return _overall_existing_report_impl(
        text,
        component_state,
        language,
        invoke_operation=invoke_component_operation,
    )


# _workspace_state / _whole_engine_geometry_payload 已迁至
# orchestration/adapters/langgraph/execution.py（tool_request 内部使用）。


# _compressor_cross_target / _selected_compressor_params 已迁至
# orchestration/adapters/langgraph/execution.py，上方 re-import 保持旧私有名。


def _run_cross_compressor_action(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    state: MultiAgentState,
) -> tuple[dict[str, Any], dict[str, float]]:
    """Facade：跨部件压气机阶段执行（依赖经模块级名称注入，monkeypatch 合同保留）。"""

    return _run_cross_compressor_action_impl(
        action,
        text,
        component_state,
        state,
        invoke=_invoke,
        invoke_operation=invoke_component_operation,
    )


def _run_cross_component_workflow(
    state: MultiAgentState,
    performance_state: Mapping[str, Any],
    request_text: str,
) -> dict[str, Any]:
    """Facade：跨部件动态任务编排（依赖经模块级名称注入，monkeypatch 合同保留）。"""

    return _run_cross_component_workflow_impl(
        state,
        performance_state,
        request_text,
        send_thinking=_send_thinking,
        send_task_result=_send_task_result,
        child_node=component_expert_node,
        stage_plan=_cross_component_stage_plan,
        run_compressor_action=_run_cross_compressor_action,
    )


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
    """Facade：单部件/总体正式工具分派（依赖经模块级名称注入，monkeypatch 合同保留）。"""

    return _tool_request_impl(
        component,
        action,
        text,
        target,
        component_state,
        state,
        language=language,
        invoke=_invoke,
        invoke_operation=invoke_component_operation,
        run_whole_engine=_run_whole_engine_pipeline,
        run_cross_component=_run_cross_component_workflow,
    )


def _turbine_summary_message(action: str, result: Mapping[str, Any]) -> str:
    """Wrapper preserving the legacy fallback to _summary_message for unhandled actions."""
    return _turbine_summary_message_impl(
        action,
        result,
        fallback_summary=_summary_message("turbine", action, result, _skip_turbine=True),
    )


# 节点与节点编排已迁至 orchestration/adapters/langgraph/nodes.py；以下为薄
# wrapper / re-import，依赖经模块级名称注入，monkeypatch 合同保留。
from engine_agent.orchestration.adapters.langgraph import nodes as _nodes


def component_entry_node(state: MultiAgentState) -> dict[str, Any]:
    return _nodes.component_entry_node(state, send_thinking=_send_thinking)


def component_requirement_node(state: MultiAgentState) -> dict[str, Any]:
    return _nodes.component_requirement_node(state, send_thinking=_send_thinking)


def component_expert_node(state: MultiAgentState) -> dict[str, Any]:
    return _nodes.component_expert_node(
        state,
        tool_request=_tool_request,
        invoke_operation=invoke_component_operation,
        send_thinking=_send_thinking,
        send_task_result=_send_task_result,
        run_cross_component=_run_cross_component_workflow,
        deep_component_task_plan=_deep_component_task_plan,
    )


def unified_chat_expert_node(state: MultiAgentState) -> dict[str, Any]:
    return _nodes.unified_chat_expert_node(
        state,
        send_thinking=_send_thinking,
        send_task_result=_send_task_result,
        tool_request=_tool_request,
        invoke_operation=invoke_component_operation,
        run_cross_component=_run_cross_component_workflow,
        deep_component_task_plan=_deep_component_task_plan,
    )


_unified_chat_report_action = _nodes._unified_chat_report_action
_updated_target = _nodes._updated_target
_detect_action = _nodes._detect_action
_emit_component_task_plan_normalized = _nodes._emit_component_task_plan_normalized


def _deep_component_task_plan(
    component: str,
    text: str,
    component_state: Mapping[str, Any],
    fallback_plan: list[str],
) -> list[str]:
    """Facade：深度任务计划（LLM 依赖经模块级名称注入，monkeypatch 合同保留）。"""

    return _nodes._deep_component_task_plan(
        component,
        text,
        component_state,
        fallback_plan,
        create_llm=create_llm,
        track_llm_call=track_llm_call,
        extract_json_from_text=extract_json_from_text,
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
    return _nodes._announce_component_plan(
        component,
        action,
        text,
        component_state,
        task_plan=task_plan,
        language=language,
        planning_mode=planning_mode,
        send_thinking=_send_thinking,
        overall_plan_message=_overall_plan_message,
        cross_component_plan=_cross_component_stage_plan,
    )


def _cross_component_stage_plan(text: str) -> list[dict[str, str]]:
    return _nodes._cross_component_stage_plan(text)


__all__ = [
    "component_entry_node",
    "component_expert_node",
    "component_requirement_node",
    "is_unified_chat_query",
    "resolve_component_intent",
    "route_from_component_entry",
    "unified_chat_expert_node",
]
