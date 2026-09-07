"""LangGraph 适配器内的整机管线执行绑定（PLAN.md Phase 7，从 component_expert 原样下移）。

阶段调度（``pipeline_call``）、阶段记录（``record_pipeline_stage``）与整机管线
（``run_whole_engine_pipeline``）的函数体原样迁移，仅重命名引用已迁移符号。
工具调用（``invoke``）、组件操作（``invoke_operation``）、thinking/task_result
回调与计划事件（``emit_task_plan``）经参数注入：旧 facade
``agents/component_expert.py`` 的 wrapper 在调用时传入模块级名称，
``monkeypatch`` 替换继续生效。``_TASK_AGENT``/``_AGENT_ROLE_LABELS`` 角色标签
与 ``AgentNames`` 同包迁移。本模块不导入 ``engine_agent.agents``
（tests/unit/orchestration/test_langgraph_execution.py 锁定）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any

from engine_agent.engineering.compressor.contracts.blade import (
    BLADE_22D_PARAM_NAMES as BLADE_22D_PARAMS_ORDER,
)
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    MultiAgentState,
    log_collaboration,
)
from engine_agent.orchestration.domain.task_plan import (
    component_task_contract,
    normalized_component_tasks,
)
from engine_agent.orchestration.planning.whole_engine import (
    WHOLE_ENGINE_STAGE_ACTIONS,
    WHOLE_ENGINE_STAGE_ORDER,
    whole_engine_execution_options,
)
from engine_agent.orchestration.presentation.common import result_performance
from engine_agent.orchestration.presentation.pipeline_projection import (
    artifact_id_from_url,
    component_pipeline_status,
    component_task_result_phase,
    component_target_assessment,
    compressor_evaluation_performance,
    pipeline_component_runs,
    report_artifact_links,
    stage_status,
    whole_pipeline_status,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    checkpoint_pipeline,
    component_action_label,
    component_name,
    pipeline_stage_summary,
    pipeline_stage_workspace_update,
    propagate_overall_requirements,
)
from engine_agent.platform.design_identity import design_task_id_for_execution
from engine_agent.platform.settings import load_settings
from engine_agent.tooling.contracts import ExecutionCancelled

_TASK_AGENT = {
    "design": AgentNames.DESIGN_EXPERT,
    "evaluate": AgentNames.EVALUATION_EXPERT,
    "optimize": AgentNames.OPTIMIZATION_EXPERT,
    "visualize": AgentNames.VISUALIZATION_EXPERT,
    "simulate": AgentNames.SIMULATION_EXPERT,
    "chat": AgentNames.CHAT_EXPERT,
}
_AGENT_ROLE_LABELS = {
    "zh": {
        AgentNames.COORDINATOR: "任务规划智能体",
        AgentNames.DESIGN_EXPERT: "设计专家",
        AgentNames.EVALUATION_EXPERT: "性能评估专家",
        AgentNames.OPTIMIZATION_EXPERT: "优化专家",
        AgentNames.VISUALIZATION_EXPERT: "可视化专家",
        AgentNames.SIMULATION_EXPERT: "物理验证专家",
        AgentNames.CHAT_EXPERT: "知识综合专家",
    },
    "en": {
        AgentNames.COORDINATOR: "planning agent",
        AgentNames.DESIGN_EXPERT: "design expert",
        AgentNames.EVALUATION_EXPERT: "evaluation expert",
        AgentNames.OPTIMIZATION_EXPERT: "optimization expert",
        AgentNames.VISUALIZATION_EXPERT: "visualization expert",
        AgentNames.SIMULATION_EXPERT: "physics-validation expert",
        AgentNames.CHAT_EXPERT: "knowledge expert",
    },
}


def component_agent_for_action(action: str) -> str:
    task_type, _ = component_task_contract(action)
    return _TASK_AGENT.get(task_type, AgentNames.CHAT_EXPERT)


def component_agent_label(component: str, action: str, language: str = "zh") -> str:
    agent = component_agent_for_action(action)
    role = _AGENT_ROLE_LABELS[language].get(agent, agent)
    separator = " · "
    return f"{component_name(component, language)}{separator}{role}"


def record_pipeline_stage(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
    pipeline: dict[str, Any],
    *,
    stage: str,
    component: str,
    tool: str,
    result: Mapping[str, Any],
    send_task_result: Callable[..., None],
    send_thinking: Callable[..., None],
) -> dict[str, Any]:
    normalized = dict(result)
    pipeline.setdefault("stages", {})[stage] = {
        "component_id": component,
        "tool": tool,
        "status": stage_status(normalized),
        "result": normalized,
    }
    workspace_update = pipeline_stage_workspace_update(
        state,
        pipeline,
        stage=stage,
        component=component,
        result=normalized,
    )
    checkpoint_pipeline(state, component_state, pipeline)
    stage_order = list(pipeline.get("stage_order") or WHOLE_ENGINE_STAGE_ORDER)
    stage_index = stage_order.index(stage) + 1 if stage in stage_order else len(stage_order)
    task_ids = pipeline.get("stage_task_ids")
    task_ids = task_ids if isinstance(task_ids, Mapping) else {}
    task_subtypes = pipeline.get("task_subtypes")
    task_subtypes = task_subtypes if isinstance(task_subtypes, Mapping) else {}
    task_id = str(task_ids.get(stage) or stage.replace(".", "_"))
    action = WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    task_type, subtype = component_task_contract(action)
    phase = "skipped" if normalized.get("skipped") else component_task_result_phase(normalized)
    summary_result = normalized
    if stage == "compressor.evaluation":
        design_record = pipeline.get("stages", {}).get("compressor.design")
        design_result = (
            design_record.get("result")
            if isinstance(design_record, Mapping)
            and isinstance(design_record.get("result"), Mapping)
            else {}
        )
        summary_result = dict(normalized)
        if isinstance(design_result.get("target_performance"), Mapping):
            summary_result.setdefault("target_performance", design_result["target_performance"])
        designs = design_result.get("designs")
        if isinstance(designs, list) and designs and isinstance(designs[0], Mapping):
            selected_design = designs[0]
            predictions = summary_result.get("predictions")
            if isinstance(predictions, list) and predictions:
                enriched_predictions: list[Any] = []
                for index, prediction in enumerate(predictions):
                    if not isinstance(prediction, Mapping):
                        enriched_predictions.append(prediction)
                        continue
                    row = dict(prediction)
                    source = designs[index] if index < len(designs) else selected_design
                    if isinstance(source, Mapping):
                        for key in (
                            "rank",
                            "feasible",
                            "MassOut_relative_error",
                            "PressRatio_relative_error",
                            "IsEff2_target_met",
                        ):
                            if source.get(key) is not None:
                                row.setdefault(key, source[key])
                    enriched_predictions.append(row)
                summary_result["predictions"] = enriched_predictions
            summary_result.setdefault("scheme_index", int(selected_design.get("rank") or 1))
    stage_summary = pipeline_stage_summary(stage, component, summary_result)
    pipeline.setdefault("intermediate_results", []).append(
        {
            "task": action if action in {"structural", "report"} else task_type,
            "task_id": task_id,
            "task_type": task_type,
            "subtype": str(task_subtypes.get(task_id) or subtype or "") or None,
            "component_id": component,
            "component_action": action,
            "result": stage_summary,
            "phase": phase,
            "run_id": normalized.get("run_id"),
        }
    )
    send_task_result(
        task=action if action in {"structural", "report"} else task_type,
        result=stage_summary,
        task_index=stage_index,
        total_tasks=len(stage_order),
        image_path=(
            normalized.get("visualization_path")
            or normalized.get("image_path")
            or normalized.get("result_image_path")
            or normalized.get("plot_path")
        ),
        json_path=(normalized.get("visualization_json_path") or normalized.get("json_path")),
        phase=phase,
        task_id=task_id,
        task_type=task_type,
        subtype=str(task_subtypes.get(task_id) or subtype or "") or None,
        run_id=normalized.get("run_id"),
        component_id=component,
        workspace_update=workspace_update,
    )
    next_stage = stage_order[stage_index] if stage_index < len(stage_order) else None
    component_label = component_name(component)
    if phase in {"completed", "partial"}:
        decision = f"总师决策：{component_label}当前阶段结果已接收并同步到工作区；" + (
            f"继续调度下一阶段 `{next_stage}`。" if next_stage else "全部计划阶段已执行完毕。"
        )
        send_thinking(decision, "success" if phase == "completed" else "warning")
    else:
        decision = (
            f"总师决策：{component_label}当前阶段{('已跳过' if phase == 'skipped' else '失败')}，"
            "已保留诊断并按依赖关系继续处理剩余流程。"
        )
        send_thinking(decision, "warning")
    return normalized


def pipeline_call(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
    pipeline: dict[str, Any],
    *,
    stage: str,
    component: str,
    tool: str,
    payload: Mapping[str, Any],
    invoke: Callable[..., Any],
    send_thinking: Callable[..., None],
    send_task_result: Callable[..., None],
) -> dict[str, Any]:
    stage_order = list(pipeline.get("stage_order") or WHOLE_ENGINE_STAGE_ORDER)
    stage_index = stage_order.index(stage) + 1 if stage in stage_order else len(stage_order)
    action = WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    expert_agent = component_agent_for_action(action)
    original_component = state.get("component_id")
    state["component_id"] = component
    state["current_task_index"] = max(stage_index - 1, 0)
    label = component_action_label(component, action)
    log_collaboration(
        state,
        AgentNames.COORDINATOR,
        expert_agent,
        f"分派阶段 {stage_index}/{len(stage_order)}：{label}",
        {"component_id": component, "pipeline_stage": stage},
    )
    send_thinking(
        f"正在执行阶段 {stage_index}/{len(stage_order)}："
        f"{component_agent_label(component, action)} · {label}",
        "dispatch",
    )
    try:
        result = invoke(component, tool, payload, state)
    except ExecutionCancelled:
        raise
    except Exception as exc:
        result = {"error": str(exc), "exception_type": type(exc).__name__}
    try:
        recorded = record_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage=stage,
            component=component,
            tool=tool,
            result=result,
        )
        log_collaboration(
            state,
            expert_agent,
            AgentNames.COORDINATOR,
            f"返回阶段 {stage_index}/{len(stage_order)}：{label}",
            {
                "component_id": component,
                "pipeline_stage": stage,
                "status": stage_status(recorded),
                "run_id": recorded.get("run_id"),
            },
        )
        return recorded
    finally:
        state["component_id"] = original_component


def skipped_pipeline_stage(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
    pipeline: dict[str, Any],
    *,
    stage: str,
    component: str,
    tool: str,
    reason: str,
    send_task_result: Callable[..., None],
    send_thinking: Callable[..., None],
) -> dict[str, Any]:
    return record_pipeline_stage(
        state,
        component_state,
        pipeline,
        send_task_result=send_task_result,
        send_thinking=send_thinking,
        stage=stage,
        component=component,
        tool=tool,
        result={"error": reason, "skipped": True},
    )


def run_whole_engine_pipeline(
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    request_text: str = "",
    invoke: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    send_thinking: Callable[..., None],
    send_task_result: Callable[..., None],
    emit_task_plan: Callable[..., None],
) -> dict[str, Any]:
    options = whole_engine_execution_options(request_text)
    requested_cores = options["requested_cores"]
    requested_iterations = options["requested_iterations"]
    structural_enabled = bool(options["structural_enabled"])
    optimization_enabled = bool(options["optimization_enabled"])
    characteristic_enabled = bool(options["characteristic_enabled"])
    weak_coupling_enabled = bool(options["weak_coupling_enabled"])
    stage_order = [
        stage
        for stage in WHOLE_ENGINE_STAGE_ORDER
        if (structural_enabled or not stage.endswith(".structural"))
        and (characteristic_enabled or not stage.endswith(".characteristic"))
        and (weak_coupling_enabled or stage != "overall.weak_coupling")
        and (
            optimization_enabled
            or stage
            not in {
                "compressor.optimization",
                "compressor.optimized_evaluation",
                "turbine.optimization",
                "turbine.optimized_evaluation",
            }
        )
    ]
    stage_actions = [WHOLE_ENGINE_STAGE_ACTIONS[stage] for stage in stage_order]
    stage_task_ids, stage_task_subtypes, _ = normalized_component_tasks(stage_actions)
    stage_task_id_map = dict(zip(stage_order, stage_task_ids, strict=True))
    state["task_queue"] = list(stage_task_ids)
    state["task_subtypes"] = dict(stage_task_subtypes)
    state["current_task_index"] = 0
    emit_task_plan(
        state,
        "performance",
        stage_task_ids,
    )
    compressor_default_iterations = load_settings().cfx_max_iterations
    pipeline: dict[str, Any] = {
        "pipeline_version": "whole-engine-pipeline-v1",
        "stage_order": stage_order,
        "stage_task_ids": stage_task_id_map,
        "task_subtypes": dict(stage_task_subtypes),
        "target": dict(target),
        "stages": {},
        "characteristic_executed": False,
        "weak_coupling_executed": False,
        "solver_policy": {
            "overall_candidate_count": options["overall_candidate_count"],
            "component_candidate_count": options["component_candidate_count"],
            "compressor": {
                "cores": requested_cores or 20,
                "maximum_iterations": (requested_iterations or compressor_default_iterations),
            },
            "turbine": {
                "cores": requested_cores or 40,
                "maximum_iterations": requested_iterations or 30,
            },
            "combustion": {
                "cores": requested_cores or 24,
                "iterations": requested_iterations or 50,
            },
            "conditional_optimization": {
                "enabled": optimization_enabled,
                "target_source": "overall_selected_design",
                "relative_error_tolerance": options["optimization_tolerance"],
                "population_size": options["optimization_population_size"],
                "generations": options["optimization_generations"],
                "compressor_algorithm": "ga",
                "turbine_algorithm": "pso",
            },
            "structural_enabled": structural_enabled,
            "characteristic_requested": characteristic_enabled,
            "characteristic_speed_fraction": 1.0,
            "characteristic_source": "precomputed_cfd_characteristic_map",
            "weak_coupling_requested": weak_coupling_enabled,
            "commercial_solver_license_precheck": False,
            "real_characteristic_line": False,
        },
    }
    overall = pipeline_call(
        state,
        component_state,
        pipeline,
        invoke=invoke,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        stage="overall.design",
        component="performance",
        tool="overall_design_tool",
        payload={
            **target,
            "candidate_count": options["overall_candidate_count"],
            "top_k": min(int(options["overall_candidate_count"]), 20),
            "batch_size": 200,
            "sampling_steps": 200,
            "seed": 20260830,
        },
    )
    best = overall.get("best_design")
    if overall.get("error") or not isinstance(best, Mapping):
        return {
            "component_id": "performance",
            "pipeline_version": pipeline["pipeline_version"],
            "pipeline_status": "failed",
            "error": overall.get("error") or "总体设计没有形成可传递的最佳方案。",
            "whole_engine_pipeline": pipeline,
            "results_usable": False,
            "characteristic_executed": False,
        }

    try:
        bridge = invoke_operation("performance", "derive_component_targets", best)
    except Exception as exc:
        return {
            "component_id": "performance",
            "pipeline_version": pipeline["pipeline_version"],
            "pipeline_status": "failed",
            "error": f"总体—部件目标桥接失败：{exc}",
            "whole_engine_pipeline": pipeline,
            "results_usable": False,
            "characteristic_executed": False,
        }
    pipeline["target_bridge"] = bridge
    performance_workspace = (state.get("component_workspaces") or {}).get("performance") or {}
    performance_child = (
        performance_workspace.get("component_state")
        if isinstance(performance_workspace, Mapping)
        else {}
    )
    propagated_overall_state = {
        **(deepcopy(dict(performance_child)) if isinstance(performance_child, Mapping) else {}),
        "target_bridge": deepcopy(dict(bridge)),
        "last_design_run_id": overall.get("run_id"),
        "overall_run_id": overall.get("run_id"),
        "selected_scheme_index": int(best.get("rank") or 1),
    }
    state["component_workspaces"] = propagate_overall_requirements(
        state,
        propagated_overall_state,
    )
    checkpoint_pipeline(state, component_state, pipeline)
    simulation_boundaries = bridge.get("component_simulation_boundaries")
    simulation_boundaries = (
        simulation_boundaries if isinstance(simulation_boundaries, Mapping) else {}
    )
    compressor_boundaries = simulation_boundaries.get("compressor")
    compressor_boundaries = (
        compressor_boundaries if isinstance(compressor_boundaries, Mapping) else {}
    )
    turbine_boundaries = simulation_boundaries.get("turbine")
    turbine_boundaries = turbine_boundaries if isinstance(turbine_boundaries, Mapping) else {}

    compressor_target = dict(bridge["compressor"])
    compressor_design_task_id = design_task_id_for_execution(
        str(state.get("execution_id") or ""),
        1,
    )
    compressor_design = pipeline_call(
        state,
        component_state,
        pipeline,
        invoke=invoke,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        stage="compressor.design",
        component="compressor",
        tool="blade_design_tool",
        payload={
            **compressor_target,
            "top_k": options["component_candidate_count"],
            "batch_size": 200,
            "timesteps": 200,
            "design_task_id": compressor_design_task_id,
            "random_seed": 42,
        },
    )
    compressor_designs = compressor_design.get("designs")
    active_compressor_task_id = compressor_design.get("task_id") or compressor_design_task_id
    selected_compressor = (
        compressor_designs[0]
        if isinstance(compressor_designs, list)
        and compressor_designs
        and isinstance(compressor_designs[0], Mapping)
        else None
    )
    compressor_design_version = 1
    compressor_optimization: dict[str, Any] = {}
    compressor_optimized_evaluation: dict[str, Any] = {}
    compressor_characteristic: dict[str, Any] = {}
    if selected_compressor is None or compressor_design.get("error"):
        reason = compressor_design.get("error") or "压气机设计未返回 22 维方案。"
        compressor_evaluation = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="compressor.evaluation",
            component="compressor",
            tool="blade_performance_evaluation_tool",
            reason=reason,
        )
        if optimization_enabled:
            compressor_optimization = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="compressor.optimization",
                component="compressor",
                tool="blade_optimization_tool",
                reason=reason,
            )
            compressor_optimized_evaluation = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="compressor.optimized_evaluation",
                component="compressor",
                tool="blade_performance_evaluation_tool",
                reason=reason,
            )
        compressor_visualization = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="compressor.visualization",
            component="compressor",
            tool="blade_visualization_tool",
            reason=reason,
        )
        compressor_cfd = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="compressor.cfd",
            component="compressor",
            tool="cfd_simulation_tool",
            reason=reason,
        )
        if characteristic_enabled:
            compressor_characteristic = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="compressor.characteristic",
                component="compressor",
                tool="characteristic_line_tool",
                reason=reason,
            )
        if structural_enabled:
            skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="compressor.structural",
                component="compressor",
                tool="structural_simulation_tool",
                reason=reason,
            )
    else:
        params_22d = list(selected_compressor["params_22d"])
        compressor_evaluation = pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="compressor.evaluation",
            component="compressor",
            tool="blade_performance_evaluation_tool",
            payload={"params_22d": [params_22d]},
        )
        initial_compressor_performance = compressor_evaluation_performance(
            compressor_evaluation,
            (
                selected_compressor.get("predicted_performance")
                if isinstance(selected_compressor, Mapping)
                else None
            ),
        )
        compressor_assessment = component_target_assessment(
            "compressor",
            initial_compressor_performance,
            compressor_target,
            float(options["optimization_tolerance"]),
        )
        if optimization_enabled:
            if not compressor_assessment["available"]:
                reason = "压气机代理性能字段不完整，无法执行总体目标误差门控。"
                compressor_optimization = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="compressor.optimization",
                    component="compressor",
                    tool="blade_optimization_tool",
                    reason=reason,
                )
                compressor_optimized_evaluation = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="compressor.optimized_evaluation",
                    component="compressor",
                    tool="blade_performance_evaluation_tool",
                    reason=reason,
                )
            elif compressor_assessment["within_tolerance"]:
                reason = (
                    "压气机当前最佳方案已满足总体目标 "
                    f"{float(options['optimization_tolerance']) * 100:g}% 误差要求，无需优化。"
                )
                compressor_optimization = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="compressor.optimization",
                    component="compressor",
                    tool="blade_optimization_tool",
                    reason=reason,
                )
                compressor_optimized_evaluation = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="compressor.optimized_evaluation",
                    component="compressor",
                    tool="blade_performance_evaluation_tool",
                    reason=reason,
                )
            else:
                compressor_optimization = pipeline_call(
                    state,
                    component_state,
                    pipeline,
                    invoke=invoke,
                    send_thinking=send_thinking,
                    send_task_result=send_task_result,
                    stage="compressor.optimization",
                    component="compressor",
                    tool="blade_optimization_tool",
                    payload={
                        "params_22d": params_22d,
                        "initial_performance": initial_compressor_performance,
                        "optimization_config": {
                            "constraint_mode": "soft",
                            "MassOut_target": "equal",
                            "MassOut_value": compressor_target["MassOut"],
                            "MassOut_tolerance": options["optimization_tolerance"],
                            "PressRatio_target": "equal",
                            "PressRatio_value": compressor_target["PressRatio"],
                            "PressRatio_tolerance": options["optimization_tolerance"],
                            "IsEff2_target": "equal",
                            "IsEff2_value": compressor_target["IsEff2"],
                            "IsEff2_tolerance": options["optimization_tolerance"],
                            "primary_objective": "IsEff2",
                        },
                        "max_generations": options["optimization_generations"],
                        "population_size": options["optimization_population_size"],
                        "algorithm": "ga",
                        "design_task_id": active_compressor_task_id,
                        "scheme_index": 1,
                        "design_version": 1,
                        "task_id": active_compressor_task_id,
                    },
                )
                optimized_params = compressor_optimization.get("optimized_design")
                if (
                    not compressor_optimization.get("error")
                    and isinstance(optimized_params, list)
                    and len(optimized_params) == 22
                ):
                    try:
                        invoke_operation(
                            "compressor",
                            "write_versioned_scheme_csv",
                            active_compressor_task_id,
                            1,
                            2,
                            optimized_params,
                        )
                        compressor_design_version = 2
                        params_22d = list(optimized_params)
                        compressor_optimization.update(
                            {
                                "params_22d": list(optimized_params),
                                "predicted_performance": deepcopy(
                                    compressor_optimization.get("optimized_performance") or {}
                                ),
                                "design_version": 2,
                                "scheme_index": 1,
                                "optimization_triggered": True,
                                "target_assessment_before": compressor_assessment,
                                "population_size": options["optimization_population_size"],
                                "generations": options["optimization_generations"],
                            }
                        )
                        pipeline["stages"]["compressor.optimization"]["result"] = deepcopy(
                            compressor_optimization
                        )
                        pipeline_stage_workspace_update(
                            state,
                            pipeline,
                            stage="compressor.optimization",
                            component="compressor",
                            result=compressor_optimization,
                        )
                    except Exception as exc:
                        compressor_optimization = {
                            **compressor_optimization,
                            "error": f"压气机优化版本保存失败：{exc}",
                        }
                        pipeline["stages"]["compressor.optimization"] = {
                            **pipeline["stages"]["compressor.optimization"],
                            "status": "failed",
                            "result": deepcopy(compressor_optimization),
                        }
                        checkpoint_pipeline(state, component_state, pipeline)
                if compressor_design_version == 2:
                    compressor_optimized_evaluation = pipeline_call(
                        state,
                        component_state,
                        pipeline,
                        invoke=invoke,
                        send_thinking=send_thinking,
                        send_task_result=send_task_result,
                        stage="compressor.optimized_evaluation",
                        component="compressor",
                        tool="blade_performance_evaluation_tool",
                        payload={"params_22d": [params_22d]},
                    )
                    optimized_performance = compressor_evaluation_performance(
                        compressor_optimized_evaluation,
                        compressor_optimization.get("optimized_performance"),
                    )
                    compressor_optimization["target_assessment_after"] = (
                        component_target_assessment(
                            "compressor",
                            optimized_performance,
                            compressor_target,
                            float(options["optimization_tolerance"]),
                        )
                    )
                    compressor_after = compressor_optimization["target_assessment_after"]
                    if not compressor_after.get("within_tolerance"):
                        compressor_optimization["publish_partial"] = True
                        compressor_optimization["warning"] = (
                            "压气机优化已完成，但代理模型结果仍未满足总体目标误差要求。"
                        )
                    pipeline["stages"]["compressor.optimization"]["result"] = deepcopy(
                        compressor_optimization
                    )
                    pipeline["stages"]["compressor.optimization"]["status"] = stage_status(
                        compressor_optimization
                    )
                    pipeline_stage_workspace_update(
                        state,
                        pipeline,
                        stage="compressor.optimization",
                        component="compressor",
                        result=compressor_optimization,
                    )
                else:
                    compressor_optimized_evaluation = skipped_pipeline_stage(
                        state,
                        component_state,
                        pipeline,
                        send_task_result=send_task_result,
                        send_thinking=send_thinking,
                        stage="compressor.optimized_evaluation",
                        component="compressor",
                        tool="blade_performance_evaluation_tool",
                        reason=compressor_optimization.get("error") or "压气机优化未形成可用设计。",
                    )
        compressor_visualization = pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="compressor.visualization",
            component="compressor",
            tool="blade_visualization_tool",
            payload={"params_22d": params_22d},
        )
        design_task_id = active_compressor_task_id
        try:
            if not isinstance(design_task_id, str):
                raise ValueError("压气机设计任务 ID 缺失")
            design_csv = invoke_operation(
                "compressor",
                "resolve_design_version_csv",
                design_task_id,
                1,
                compressor_design_version,
            )
            compressor_cfd = pipeline_call(
                state,
                component_state,
                pipeline,
                invoke=invoke,
                send_thinking=send_thinking,
                send_task_result=send_task_result,
                stage="compressor.cfd",
                component="compressor",
                tool="cfd_simulation_tool",
                payload={
                    "csv_path": str(design_csv),
                    "scheme_index": 1,
                    "target_task": "cfd_visualization",
                    "task_id": design_task_id,
                    "version": compressor_design_version,
                    "outlet_pressure": (
                        float(compressor_boundaries["outlet_static_pressure_pa"]) / 101325.0
                        if compressor_boundaries.get("outlet_static_pressure_pa") is not None
                        else 1.8010919
                    ),
                    "partition": requested_cores,
                    "max_iterations": requested_iterations,
                    "enable_web_monitor": True,
                    "force_recalculate": False,
                    "web_port": 5001,
                    "target_mass_flow": compressor_target.get("MassOut"),
                    "target_pressure_ratio": compressor_target.get("PressRatio"),
                    "target_efficiency": compressor_target.get("IsEff2"),
                    "performance_projection_seed": (
                        f"{design_task_id}:1:{compressor_design_version}"
                    ),
                },
            )
            if characteristic_enabled:
                if stage_status(compressor_cfd) != "failed":
                    compressor_characteristic = pipeline_call(
                        state,
                        component_state,
                        pipeline,
                        invoke=invoke,
                        send_thinking=send_thinking,
                        send_task_result=send_task_result,
                        stage="compressor.characteristic",
                        component="compressor",
                        tool="characteristic_line_tool",
                        payload={
                            "scheme_index": 1,
                            "task_id": design_task_id,
                            "version": compressor_design_version,
                            "speed_fractions": [1.0],
                            "design_speed_rpm": 61000.0,
                            "generate_plots": True,
                            "reference_map_only": True,
                        },
                    )
                else:
                    compressor_characteristic = skipped_pipeline_stage(
                        state,
                        component_state,
                        pipeline,
                        send_task_result=send_task_result,
                        send_thinking=send_thinking,
                        stage="compressor.characteristic",
                        component="compressor",
                        tool="characteristic_line_tool",
                        reason="压气机设计点 CFD 未形成可用结果。",
                    )
            if structural_enabled:
                pipeline_call(
                    state,
                    component_state,
                    pipeline,
                    invoke=invoke,
                    send_thinking=send_thinking,
                    send_task_result=send_task_result,
                    stage="compressor.structural",
                    component="compressor",
                    tool="structural_simulation_tool",
                    payload={
                        "csv_path": str(design_csv),
                        "scheme_index": 1,
                        "target_task": "structural_visualization",
                        "task_id": design_task_id,
                        "version": compressor_design_version,
                        "rotation_speed": 61000.0,
                        "force_recalculate": False,
                    },
                )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            compressor_cfd = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="compressor.cfd",
                component="compressor",
                tool="cfd_simulation_tool",
                reason=f"压气机版本化设计解析失败：{exc}",
            )
            if characteristic_enabled:
                compressor_characteristic = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="compressor.characteristic",
                    component="compressor",
                    tool="characteristic_line_tool",
                    reason=f"压气机版本化设计解析失败：{exc}",
                )
            if structural_enabled:
                skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="compressor.structural",
                    component="compressor",
                    tool="structural_simulation_tool",
                    reason=f"压气机版本化设计解析失败：{exc}",
                )

    combustion_target = dict(bridge["combustion"])
    combustion_design = pipeline_call(
        state,
        component_state,
        pipeline,
        invoke=invoke,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        stage="combustion.design",
        component="combustion",
        tool="combustion_design_tool",
        payload={
            **combustion_target,
            "candidate_count": options["component_candidate_count"],
            "seed": 42,
        },
    )
    geometry_id = combustion_design.get("geometry_id")
    if isinstance(geometry_id, str) and not combustion_design.get("error"):
        combustion_visualization = pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="combustion.visualization",
            component="combustion",
            tool="combustion_visualization_tool",
            payload={"geometry_id": geometry_id, "scheme_index": 1},
        )
        combustion_cfd = pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="combustion.cfd",
            component="combustion",
            tool="combustion_simulation_tool",
            payload={
                "geometry_id": geometry_id,
                **dict(bridge["combustion_fixed_cfd"]),
                "cores": requested_cores or int(bridge["combustion_fixed_cfd"].get("cores") or 24),
                "iterations": requested_iterations
                or int(bridge["combustion_fixed_cfd"].get("iterations") or 10),
            },
        )
    else:
        combustion_visualization = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="combustion.visualization",
            component="combustion",
            tool="combustion_visualization_tool",
            reason=combustion_design.get("error") or "燃烧室设计未返回几何方案。",
        )
        combustion_cfd = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="combustion.cfd",
            component="combustion",
            tool="combustion_simulation_tool",
            reason=combustion_design.get("error") or "燃烧室设计未返回几何方案。",
        )

    turbine_target = dict(bridge["turbine"])
    turbine_design = pipeline_call(
        state,
        component_state,
        pipeline,
        invoke=invoke,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        stage="turbine.design",
        component="turbine",
        tool="turbine_design_tool",
        payload={
            **turbine_target,
            "candidate_count": options["component_candidate_count"],
            "batch_size": 200,
            "sampling_steps": 200,
            "seed": 42,
        },
    )
    turbine_params = turbine_design.get("params_66d")
    turbine_optimization: dict[str, Any] = {}
    turbine_optimized_evaluation: dict[str, Any] = {}
    turbine_characteristic: dict[str, Any] = {}
    if isinstance(turbine_params, list) and len(turbine_params) == 66:
        turbine_evaluation = pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="turbine.evaluation",
            component="turbine",
            tool="turbine_performance_evaluation_tool",
            payload={"params_66d": turbine_params},
        )
        initial_turbine_performance = result_performance(turbine_evaluation)
        if not initial_turbine_performance:
            initial_turbine_performance = dict(turbine_design.get("predicted_performance") or {})
        turbine_assessment = component_target_assessment(
            "turbine",
            initial_turbine_performance,
            turbine_target,
            float(options["optimization_tolerance"]),
        )
        if optimization_enabled:
            if not turbine_assessment["available"]:
                reason = "涡轮代理性能字段不完整，无法执行总体目标误差门控。"
                turbine_optimization = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="turbine.optimization",
                    component="turbine",
                    tool="turbine_optimization_tool",
                    reason=reason,
                )
                turbine_optimized_evaluation = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="turbine.optimized_evaluation",
                    component="turbine",
                    tool="turbine_performance_evaluation_tool",
                    reason=reason,
                )
            elif turbine_assessment["within_tolerance"]:
                reason = (
                    "涡轮当前最佳方案已满足总体目标 "
                    f"{float(options['optimization_tolerance']) * 100:g}% 误差要求，无需优化。"
                )
                turbine_optimization = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="turbine.optimization",
                    component="turbine",
                    tool="turbine_optimization_tool",
                    reason=reason,
                )
                turbine_optimized_evaluation = skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    send_task_result=send_task_result,
                    send_thinking=send_thinking,
                    stage="turbine.optimized_evaluation",
                    component="turbine",
                    tool="turbine_performance_evaluation_tool",
                    reason=reason,
                )
            else:
                turbine_optimization = pipeline_call(
                    state,
                    component_state,
                    pipeline,
                    invoke=invoke,
                    send_thinking=send_thinking,
                    send_task_result=send_task_result,
                    stage="turbine.optimization",
                    component="turbine",
                    tool="turbine_optimization_tool",
                    payload={
                        **turbine_target,
                        "params_66d": turbine_params,
                        "algorithm": "pso",
                        "population_size": options["optimization_population_size"],
                        "generations": options["optimization_generations"],
                        "relative_error_tolerance": options["optimization_tolerance"],
                        "seed": 42,
                    },
                )
                optimized_turbine_params = turbine_optimization.get("params_66d")
                if (
                    not turbine_optimization.get("error")
                    and isinstance(optimized_turbine_params, list)
                    and len(optimized_turbine_params) == 66
                ):
                    turbine_params = list(optimized_turbine_params)
                    turbine_optimization.update(
                        {
                            "optimization_triggered": True,
                            "target_assessment_before": turbine_assessment,
                            "population_size": options["optimization_population_size"],
                            "generations": options["optimization_generations"],
                        }
                    )
                    pipeline["stages"]["turbine.optimization"]["result"] = deepcopy(
                        turbine_optimization
                    )
                    pipeline_stage_workspace_update(
                        state,
                        pipeline,
                        stage="turbine.optimization",
                        component="turbine",
                        result=turbine_optimization,
                    )
                    turbine_optimized_evaluation = pipeline_call(
                        state,
                        component_state,
                        pipeline,
                        invoke=invoke,
                        send_thinking=send_thinking,
                        send_task_result=send_task_result,
                        stage="turbine.optimized_evaluation",
                        component="turbine",
                        tool="turbine_performance_evaluation_tool",
                        payload={"params_66d": turbine_params},
                    )
                    optimized_turbine_performance = result_performance(
                        turbine_optimized_evaluation
                    ) or result_performance(turbine_optimization)
                    turbine_optimization["target_assessment_after"] = component_target_assessment(
                        "turbine",
                        optimized_turbine_performance,
                        turbine_target,
                        float(options["optimization_tolerance"]),
                    )
                    turbine_after = turbine_optimization["target_assessment_after"]
                    if not turbine_after.get("within_tolerance"):
                        turbine_optimization["publish_partial"] = True
                        turbine_optimization["warning"] = (
                            "涡轮优化已完成，但代理模型结果仍未满足总体目标误差要求。"
                        )
                    pipeline["stages"]["turbine.optimization"]["result"] = deepcopy(
                        turbine_optimization
                    )
                    pipeline["stages"]["turbine.optimization"]["status"] = stage_status(
                        turbine_optimization
                    )
                    pipeline_stage_workspace_update(
                        state,
                        pipeline,
                        stage="turbine.optimization",
                        component="turbine",
                        result=turbine_optimization,
                    )
                else:
                    turbine_optimized_evaluation = skipped_pipeline_stage(
                        state,
                        component_state,
                        pipeline,
                        send_task_result=send_task_result,
                        send_thinking=send_thinking,
                        stage="turbine.optimized_evaluation",
                        component="turbine",
                        tool="turbine_performance_evaluation_tool",
                        reason=turbine_optimization.get("error") or "涡轮优化未形成可用设计。",
                    )
        turbine_visualization = pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="turbine.visualization",
            component="turbine",
            tool="turbine_visualization_tool",
            payload={
                **turbine_target,
                "params_66d": turbine_params,
                "scheme_index": 1,
                "seed": 42,
            },
        )
    else:
        turbine_evaluation = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="turbine.evaluation",
            component="turbine",
            tool="turbine_performance_evaluation_tool",
            reason=turbine_design.get("error") or "涡轮设计未返回 66 维方案。",
        )
        if optimization_enabled:
            reason = turbine_design.get("error") or "涡轮设计未返回 66 维方案。"
            turbine_optimization = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="turbine.optimization",
                component="turbine",
                tool="turbine_optimization_tool",
                reason=reason,
            )
            turbine_optimized_evaluation = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="turbine.optimized_evaluation",
                component="turbine",
                tool="turbine_performance_evaluation_tool",
                reason=reason,
            )
        turbine_visualization = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="turbine.visualization",
            component="turbine",
            tool="turbine_visualization_tool",
            reason=turbine_design.get("error") or "涡轮设计未返回 66 维方案。",
        )
    turbine_pipeline = pipeline_call(
        state,
        component_state,
        pipeline,
        invoke=invoke,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        stage="turbine.pipeline",
        component="turbine",
        tool="turbine_simulation_tool",
        payload={
            **turbine_target,
            **dict(turbine_boundaries),
            "seed": 42,
            "run_optimization": False,
            "optimization_algorithm": "pso",
            "optimization_population_size": options["optimization_population_size"],
            "optimization_generations": options["optimization_generations"],
            "params_66d": (
                turbine_params
                if isinstance(turbine_params, list) and len(turbine_params) == 66
                else None
            ),
            "cores": requested_cores or 40,
            "maximum_iterations": requested_iterations or 30,
        },
    )
    turbine_run_id = turbine_pipeline.get("run_id")
    if characteristic_enabled:
        if stage_status(turbine_pipeline) != "failed":
            turbine_characteristic = pipeline_call(
                state,
                component_state,
                pipeline,
                invoke=invoke,
                send_thinking=send_thinking,
                send_task_result=send_task_result,
                stage="turbine.characteristic",
                component="turbine",
                tool="turbine_characteristic_line_tool",
                payload={
                    **turbine_target,
                    "params_66d": (
                        turbine_params
                        if isinstance(turbine_params, list) and len(turbine_params) == 66
                        else None
                    ),
                    "cores": requested_cores or 40,
                    "maximum_iterations": requested_iterations or 30,
                    "rotation_speed_rpm": 61000.0,
                    "reference_map_only": True,
                },
            )
        else:
            turbine_characteristic = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="turbine.characteristic",
                component="turbine",
                tool="turbine_characteristic_line_tool",
                reason=turbine_pipeline.get("error") or "涡轮设计点 CFD 未形成可用结果。",
            )
    if (
        structural_enabled
        and isinstance(turbine_run_id, str)
        and stage_status(turbine_pipeline) != "failed"
    ):
        pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="turbine.structural",
            component="turbine",
            tool="turbine_structural_simulation_tool",
            payload={"run_id": turbine_run_id},
        )
    elif structural_enabled:
        skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="turbine.structural",
            component="turbine",
            tool="turbine_structural_simulation_tool",
            reason=turbine_pipeline.get("error") or "涡轮 CFD 未形成可用于结构求解的结果。",
        )

    weak_coupling: dict[str, Any] = {}
    if weak_coupling_enabled:
        characteristic_ready = all(
            bool(result.get("characteristic_executed")) and stage_status(result) == "success"
            for result in (compressor_characteristic, turbine_characteristic)
        )
        if characteristic_ready:
            weak_coupling = pipeline_call(
                state,
                component_state,
                pipeline,
                invoke=invoke,
                send_thinking=send_thinking,
                send_task_result=send_task_result,
                stage="overall.weak_coupling",
                component="performance",
                tool="overall_weak_coupling_tool",
                payload={
                    "overall_run_id": overall["run_id"],
                    "candidate_id": int(best.get("candidate_id") or 1),
                    "altitude_m": float(target["altitude_m"]),
                    "mach": float(target["mach"]),
                    "shaft_speed_rpm": float(
                        turbine_boundaries.get("rotation_speed_rpm") or 61000.0
                    ),
                    "control_steps": 5,
                },
            )
        else:
            weak_coupling = skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                send_task_result=send_task_result,
                send_thinking=send_thinking,
                stage="overall.weak_coupling",
                component="performance",
                tool="overall_weak_coupling_tool",
                reason="压气机或涡轮 100% 转速特性阶段未形成可用结果。",
            )
        pipeline["weak_coupling_executed"] = bool(
            weak_coupling.get("weak_coupling_executed") and stage_status(weak_coupling) == "success"
        )

    pipeline["characteristic_executed"] = bool(
        characteristic_enabled
        and all(
            bool(result.get("characteristic_executed")) and stage_status(result) == "success"
            for result in (compressor_characteristic, turbine_characteristic)
        )
    )

    geometry_results = {
        "compressor": compressor_visualization,
        "combustion": combustion_visualization,
        "turbine": turbine_visualization,
    }
    geometry_artifact_ids = {
        component: artifact_id_from_url(
            result.get("visualization_json_path") or result.get("json_path")
        )
        for component, result in geometry_results.items()
    }
    geometry_image_artifact_ids = {
        component: artifact_id_from_url(
            result.get("visualization_path") or result.get("image_path")
        )
        for component, result in geometry_results.items()
    }
    if all(isinstance(value, str) for value in geometry_artifact_ids.values()) and all(
        isinstance(value, str) for value in geometry_image_artifact_ids.values()
    ):
        overall_visualization = pipeline_call(
            state,
            component_state,
            pipeline,
            invoke=invoke,
            send_thinking=send_thinking,
            send_task_result=send_task_result,
            stage="overall.visualization",
            component="performance",
            tool="overall_visualization_tool",
            payload={
                "overall_run_id": overall["run_id"],
                "overall_scheme_index": 1,
                "compressor_json_artifact_id": geometry_artifact_ids["compressor"],
                "combustion_json_artifact_id": geometry_artifact_ids["combustion"],
                "turbine_json_artifact_id": geometry_artifact_ids["turbine"],
                "compressor_image_artifact_id": geometry_image_artifact_ids["compressor"],
                "combustion_image_artifact_id": geometry_image_artifact_ids["combustion"],
                "turbine_image_artifact_id": geometry_image_artifact_ids["turbine"],
                "component_provenance": {
                    component: {
                        "geometry_run_id": result.get("run_id"),
                        "visualization_json_path": result.get("visualization_json_path"),
                    }
                    for component, result in geometry_results.items()
                },
            },
        )
    else:
        missing_geometry = "、".join(
            component
            for component in geometry_results
            if not isinstance(geometry_artifact_ids[component], str)
            or not isinstance(geometry_image_artifact_ids[component], str)
        )
        overall_visualization = skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            send_task_result=send_task_result,
            send_thinking=send_thinking,
            stage="overall.visualization",
            component="performance",
            tool="overall_visualization_tool",
            reason=f"部件交互几何未全部就绪：{missing_geometry}",
        )

    component_statuses = {
        component: component_pipeline_status(pipeline, component)
        for component in ("compressor", "turbine", "combustion")
    }
    pipeline_status = whole_pipeline_status(component_statuses)
    if (
        weak_coupling_enabled
        and not pipeline["weak_coupling_executed"]
        and pipeline_status == "success"
    ):
        pipeline_status = "partial"
    component_runs = {
        component: pipeline_component_runs(pipeline, component)
        for component in ("compressor", "turbine", "combustion")
    }
    compressor_performance = (
        result_performance(compressor_cfd)
        or compressor_evaluation_performance(compressor_optimized_evaluation)
        or result_performance(compressor_optimization)
        or compressor_evaluation_performance(compressor_evaluation)
    )
    if not compressor_performance and isinstance(selected_compressor, Mapping):
        compressor_performance = dict(selected_compressor.get("predicted_performance") or {})
    turbine_performance = (
        result_performance(turbine_pipeline)
        or result_performance(turbine_optimized_evaluation)
        or result_performance(turbine_optimization)
        or result_performance(turbine_evaluation)
    )
    component_performance = {
        "overall": dict(best.get("performance") or {}),
        "overall_weak_coupling": deepcopy(weak_coupling.get("performance") or {}),
        "compressor": compressor_performance,
        "turbine": turbine_performance,
        "combustion": result_performance(combustion_cfd),
    }
    selected_compressor_design = deepcopy(selected_compressor or {})
    active_compressor_params = compressor_optimization.get(
        "params_22d"
    ) or compressor_optimization.get("optimized_design")
    if isinstance(active_compressor_params, list) and len(active_compressor_params) == 22:
        selected_compressor_design["params_22d"] = deepcopy(active_compressor_params)
        selected_compressor_design["params_by_name"] = dict(
            zip(BLADE_22D_PARAMS_ORDER, active_compressor_params, strict=True)
        )
        selected_compressor_design["design_params"] = deepcopy(
            selected_compressor_design["params_by_name"]
        )
        selected_compressor_design["predicted_performance"] = deepcopy(
            compressor_evaluation_performance(compressor_optimized_evaluation)
            or result_performance(compressor_optimization)
        )
        selected_compressor_design["design_version"] = compressor_design_version
        selected_compressor_design["optimized"] = True
    compressor_candidates = deepcopy(compressor_design.get("designs") or [])
    if compressor_candidates and selected_compressor_design:
        compressor_candidates[0] = deepcopy(selected_compressor_design)

    selected_turbine_design = {
        "params_66d": deepcopy(turbine_params or []),
        "design_params": deepcopy(
            turbine_optimization.get("design_params") or turbine_design.get("design_params") or {}
        ),
        "predicted_performance": deepcopy(
            result_performance(turbine_optimized_evaluation)
            or result_performance(turbine_optimization)
            or turbine_design.get("predicted_performance")
            or {}
        ),
        "optimized": bool(turbine_optimization.get("optimization_triggered")),
    }
    turbine_candidates = deepcopy(turbine_design.get("candidates") or [])
    if turbine_candidates:
        turbine_candidates[0] = {
            **turbine_candidates[0],
            **deepcopy(selected_turbine_design),
        }
    component_designs = {
        "compressor": {
            "run_id": compressor_design.get("run_id"),
            "target": compressor_target,
            "candidate_count": len(compressor_design.get("designs") or []),
            "candidates": compressor_candidates,
            "selected_design": selected_compressor_design,
        },
        "combustion": {
            "run_id": combustion_design.get("run_id"),
            "target": combustion_target,
            "candidate_count": int(combustion_design.get("candidate_count") or 0),
            "candidates": deepcopy(combustion_design.get("candidates") or []),
            "selected_design": {
                "geometry_id": combustion_design.get("geometry_id"),
                "design_params": deepcopy(combustion_design.get("design_params") or {}),
            },
        },
        "turbine": {
            "run_id": turbine_design.get("run_id"),
            "target": turbine_target,
            "candidate_count": int(turbine_design.get("candidate_count") or 0),
            "candidates": turbine_candidates,
            "selected_design": selected_turbine_design,
        },
    }
    component_evaluations = {
        "compressor": {
            "run_id": compressor_optimized_evaluation.get("run_id")
            or compressor_evaluation.get("run_id"),
            "performance": compressor_evaluation_performance(compressor_optimized_evaluation)
            or compressor_evaluation_performance(compressor_evaluation),
            "initial_performance": compressor_evaluation_performance(compressor_evaluation),
            "optimization": deepcopy(compressor_optimization),
        },
        "combustion": {
            "run_id": combustion_cfd.get("run_id"),
            "performance": result_performance(combustion_cfd),
        },
        "turbine": {
            "run_id": turbine_optimized_evaluation.get("run_id")
            or turbine_evaluation.get("run_id"),
            "performance": result_performance(turbine_optimized_evaluation)
            or result_performance(turbine_evaluation),
            "initial_performance": result_performance(turbine_evaluation),
            "optimization": deepcopy(turbine_optimization),
        },
    }
    component_artifacts = {
        "compressor": report_artifact_links(
            compressor_design,
            compressor_evaluation,
            compressor_optimization,
            compressor_optimized_evaluation,
            compressor_visualization,
            compressor_cfd,
            compressor_characteristic,
        ),
        "combustion": report_artifact_links(
            combustion_design,
            combustion_visualization,
            combustion_cfd,
        ),
        "turbine": report_artifact_links(
            turbine_design,
            turbine_evaluation,
            turbine_optimization,
            turbine_optimized_evaluation,
            turbine_visualization,
            turbine_pipeline,
            turbine_characteristic,
        ),
        "overall": report_artifact_links(
            overall,
            weak_coupling,
            overall_visualization,
        ),
    }
    summary_payload = {
        "pipeline_version": pipeline["pipeline_version"],
        "pipeline_status": pipeline_status,
        "overall_run_id": overall["run_id"],
        "target": dict(target),
        "target_bridge": bridge,
        "component_runs": component_runs,
        "component_statuses": component_statuses,
        "component_performance": component_performance,
        "overall_candidates": deepcopy(overall.get("candidates") or []),
        "selected_overall_design": deepcopy(dict(best)),
        "component_designs": component_designs,
        "component_evaluations": component_evaluations,
        "component_artifacts": component_artifacts,
        "solver_policy": dict(pipeline["solver_policy"]),
        "characteristic_executed": pipeline["characteristic_executed"],
        "characteristic_results": {
            "compressor": deepcopy(compressor_characteristic),
            "turbine": deepcopy(turbine_characteristic),
        },
        "weak_coupling_executed": pipeline["weak_coupling_executed"],
        "weak_coupling": deepcopy(weak_coupling),
    }
    summary_result = pipeline_call(
        state,
        component_state,
        pipeline,
        invoke=invoke,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        stage="overall.summary",
        component="performance",
        tool="overall_pipeline_summary_tool",
        payload=summary_payload,
    )
    pipeline.update(
        {
            "pipeline_status": pipeline_status,
            "component_statuses": component_statuses,
            "component_runs": component_runs,
            "component_performance": component_performance,
            "summary_run_id": summary_result.get("run_id"),
            "summary_path": summary_result.get("summary_path"),
            "design_report_path": summary_result.get("design_report_path"),
            "characteristic_results": summary_payload["characteristic_results"],
            "weak_coupling": deepcopy(weak_coupling),
        }
    )
    checkpoint_pipeline(state, component_state, pipeline)
    response = {
        "component_id": "performance",
        "run_id": summary_result.get("run_id") or overall.get("run_id"),
        "overall_run_id": overall.get("run_id"),
        "pipeline_version": pipeline["pipeline_version"],
        "pipeline_status": pipeline_status,
        "target": dict(target),
        "target_bridge": bridge,
        "best_design": dict(best),
        "candidates": deepcopy(overall.get("candidates") or []),
        "candidate_count": int(overall.get("candidate_count") or 0),
        "valid_candidate_count": int(overall.get("valid_candidate_count") or 0),
        "design_params": dict(best.get("design_params") or {}),
        "whole_engine_pipeline": pipeline,
        "component_statuses": component_statuses,
        "component_runs": component_runs,
        "component_performance": component_performance,
        "summary": summary_result.get("summary") or summary_payload,
        "summary_path": summary_result.get("summary_path"),
        "design_report_path": summary_result.get("design_report_path"),
        "visualization_path": overall_visualization.get("visualization_path")
        or summary_result.get("visualization_path")
        or overall.get("visualization_path"),
        "visualization_json_path": overall_visualization.get("visualization_json_path"),
        "results_usable": pipeline_status != "failed",
        "publish_partial": pipeline_status == "partial",
        "characteristic_executed": pipeline["characteristic_executed"],
        "characteristic_results": summary_payload["characteristic_results"],
        "weak_coupling_executed": pipeline["weak_coupling_executed"],
        "weak_coupling": deepcopy(weak_coupling),
        "solver_policy": dict(pipeline["solver_policy"]),
    }
    if pipeline_status == "failed":
        response["error"] = "整机流程未形成可用的部件仿真结果。"
    return response


__all__ = [
    "component_agent_for_action",
    "component_agent_label",
    "pipeline_call",
    "record_pipeline_stage",
    "run_whole_engine_pipeline",
    "skipped_pipeline_stage",
]
