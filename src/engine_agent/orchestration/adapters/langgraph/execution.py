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
from engine_agent.orchestration.adapters.langgraph.linear_execution import run_stage_sequence
from engine_agent.application.workflows.execute_cross_component_plan import (
    ExecuteCrossComponentPlan,
)
from engine_agent.core.workflow.model import (
    StageSpec,
    StageOutcome,
    StageStatus,
    ComponentId,
    Action,
)

from engine_agent.orchestration.adapters.langgraph.plan_execution import (
    execute_component_action,
    execute_registered_action,
)
from engine_agent.orchestration.planning.performance import overall_design_parameters
from engine_agent.orchestration.parsing.field_images import combustion_field_image_request
from engine_agent.core.provenance import result_provenance, source_metadata

import re
from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any

from engine_agent.engineering.compressor.contracts.blade import (
    BLADE_22D_PARAM_NAMES as BLADE_22D_PARAMS_ORDER,
)
from engine_agent.orchestration.parsing.b2b import (
    UnsupportedB2BVariableError,
    parse_b2b_request,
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
from engine_agent.orchestration.parsing.common import extract_number, percent_fraction
from engine_agent.orchestration.parsing.quantities import (
    overall_report_mode,
    overall_validation_error,
    requested_combustion_candidate_count,
    requested_combustion_scheme_indices,
    requested_overall_candidate_count,
    requested_overall_scheme_indices,
    requested_turbine_candidate_count,
    requested_turbine_scheme_index,
)
from engine_agent.orchestration.planning.solver_request import (
    requested_solver_cores,
    requested_solver_iterations,
    turbine_optimization_options,
)
from engine_agent.orchestration.planning.whole_engine import (
    WHOLE_ENGINE_STAGE_ACTIONS,
    WHOLE_ENGINE_STAGE_ORDER,
    whole_engine_execution_options,
)
from engine_agent.orchestration.presentation.action_summary import summary_message
from engine_agent.orchestration.presentation.common import result_performance, sourced_performance
from engine_agent.orchestration.presentation.pipeline_projection import ARTIFACT_ID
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
from engine_agent.orchestration.presentation.scheme_selection import (
    combustion_candidate_for_scheme,
    overall_candidate_for_scheme,
    overall_capability_result,
    overall_status_result,
    overall_stop_result,
    turbine_candidate_for_scheme,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    component_action_label,
    component_name,
    pipeline_stage_summary,
    propagate_overall_requirements,
)
from engine_agent.orchestration.adapters.langgraph.workspace_state import (
    checkpoint_pipeline,
    component_stage_workspace_update,
    pipeline_stage_workspace_update,
)
from engine_agent.platform.design_identity import design_task_id_for_execution
from engine_agent.tooling.adapters.agent_execution import current_execution_settings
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


def compressor_cross_target(text: str, component_state: Mapping[str, Any]) -> dict[str, float]:
    """Derive the compressor target used by a cross-component compressor stage."""

    target = dict(component_state.get("target") or {})
    fields = {
        "MassOut": extract_number(text, ("质量流量", "流量", "mass flow", "massout")),
        "PressRatio": extract_number(text, ("总压比", "压比", "pressure ratio", "pressratio")),
        "IsEff2": percent_fraction(
            extract_number(text, ("等熵效率", "效率", "efficiency", "iseff2"))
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


def selected_compressor_params(component_state: Mapping[str, Any]) -> list[float] | None:
    """Resolve the currently selected 22-dimensional compressor design vector."""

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


def run_cross_compressor_action(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    state: MultiAgentState,
    *,
    invoke: Callable[..., Any],
    invoke_operation: Callable[..., Any],
) -> tuple[dict[str, Any], dict[str, float]]:
    """Execute one compressor stage inside the cross-component workflow."""

    target = compressor_cross_target(text, component_state)
    if action == "design":
        count = requested_turbine_candidate_count(text) or current_execution_settings().design_top_k
        task_id = design_task_id_for_execution(str(state.get("execution_id") or ""), 1)
        return (
            invoke(
                "compressor",
                "blade_design_tool",
                {
                    **target,
                    "top_k": min(max(int(count), 1), 20),
                    "batch_size": current_execution_settings().design_batch_size,
                    "timesteps": current_execution_settings().design_timesteps,
                    "design_task_id": task_id,
                    "random_seed": 42,
                },
                state,
            ),
            target,
        )
    params = selected_compressor_params(component_state)
    if params is None:
        return ({"error": "当前压气机工作区没有可用的22维设计方案，请先执行设计。"}, target)
    if action == "evaluate":
        return (
            invoke(
                "compressor",
                "blade_performance_evaluation_tool",
                {"params_22d": [params]},
                state,
            ),
            target,
        )
    if action == "visualize":
        return (
            invoke("compressor", "blade_visualization_tool", {"params_22d": params}, state),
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
        design_csv = invoke_operation("compressor", "resolve_design_version_csv", task_id, 1, 1)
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
            return (invoke("compressor", "structural_simulation_tool", payload, state), target)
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
            "partition": requested_solver_cores(text, default=current_execution_settings().cfx_solve_partitions),
            "max_iterations": requested_solver_iterations(text, default=current_execution_settings().cfx_max_iterations),
            "enable_web_monitor": True,
            "force_recalculate": False,
            "web_port": 5100,
            "target_mass_flow": target["MassOut"],
            "target_pressure_ratio": target["PressRatio"],
            "target_efficiency": target["IsEff2"],
            "performance_projection_seed": f"{task_id}:1:1",
        }
        return (invoke("compressor", "cfd_simulation_tool", payload, state), target)
    return ({"error": f"跨部件流程暂不支持压气机动作：{action}。"}, target)


def run_cross_component_workflow(
    state: MultiAgentState,
    performance_state: Mapping[str, Any],
    request_text: str,
    *,
    send_thinking: Callable[..., None],
    send_task_result: Callable[..., None],
    child_node: Callable[[MultiAgentState], dict[str, Any]],
    stage_plan: Callable[[str], list[dict[str, str]]],
    run_compressor_action: Callable[..., tuple[dict[str, Any], dict[str, float]]],
) -> dict[str, Any]:
    """Execute a chief-designer cross-component task sequence stage by stage."""

    plan = stage_plan(request_text)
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
    task_ids, task_subtypes, _ = normalized_component_tasks(actions)
    state["task_queue"] = task_ids
    state["task_subtypes"] = task_subtypes
    intermediate: list[dict[str, Any]] = []
    stage_records: list[dict[str, Any]] = []
    failed = False
    language = "en" if state.get("language") == "en" else "zh"

    def execute_stage(spec, context, payload):
        nonlocal failed
        index = int(spec.metadata["index"])
        stage = plan[index - 1]
        task_id = task_ids[index - 1]
        component = stage["component_id"]
        action = stage["action"]
        task_type, subtype = component_task_contract(action)
        expert = component_agent_for_action(action)
        state.update(
            {
                "component_id": component,
                "current_task_index": index - 1,
                "current_agent": AgentNames.COORDINATOR,
                "target_agent": expert,
            }
        )
        label = component_action_label(component, action, language)
        log_collaboration(
            state,
            AgentNames.COORDINATOR,
            expert,
            f"分派跨部件阶段 {index}/{len(plan)}：{label}",
            {"component_id": component, "component_action": action, "task_id": task_id},
        )
        send_thinking(
            f"正在执行跨部件阶段 {index}/{len(plan)}："
            f"{component_agent_label(component, action, language)} · {label}",
            "dispatch",
        )

        workspaces = deepcopy(state.get("component_workspaces") or {})
        workspace = workspaces.get(component)
        workspace = deepcopy(dict(workspace)) if isinstance(workspace, Mapping) else {}
        child_state = workspace.get("component_state")
        child_state = deepcopy(dict(child_state)) if isinstance(child_state, Mapping) else {}

        if component == "compressor":
            result, target = run_compressor_action(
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
                workspace_update = pipeline_stage_workspace_update(
                    state,
                    mini_pipeline,
                    stage=stage_name,
                    component="compressor",
                    result=result,
                )
            else:
                child_state.update(result)
                child_state["target"] = target
                workspace_update = component_stage_workspace_update(state, component, child_state)
            summary = summary_message(component, action, result, language=language)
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
            child_result = child_node(routed)
            state["component_workspaces"] = deepcopy(
                child_result.get("component_workspaces") or workspaces
            )
            updated_child = child_result.get("component_state")
            updated_child = (
                deepcopy(dict(updated_child)) if isinstance(updated_child, Mapping) else child_state
            )
            workspace_update = component_stage_workspace_update(state, component, updated_child)
            summary = str(child_result.get("final_result") or "")
            run_id = child_result.get("run_id") or updated_child.get("last_run_id")
            image_path = child_result.get("visualization_path")
            json_path = child_result.get("visualization_json_path")
            error = child_result.get("error_message")

        phase = "failed" if error else "completed"
        send_task_result(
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
            send_thinking(
                f"总师决策：{component_name(component, language)}阶段失败，停止依赖于该结果的后续跨部件任务。",
                "warning",
            )
            return StageOutcome(spec.stage_id, spec.component, spec.action, StageStatus.FAILED)
        next_hint = (
            f"继续调度下一阶段 {index + 1}/{len(plan)}。"
            if index < len(plan)
            else "全部跨部件阶段已完成。"
        )
        send_thinking(
            f"总师决策：{component_name(component, language)}阶段结果已接收并同步到工作区；{next_hint}",
            "success",
        )
        return StageOutcome(spec.stage_id, spec.component, spec.action, StageStatus.SUCCESS)

    specs = [
        StageSpec(
            task_id,
            ComponentId(stage["component_id"]),
            Action(stage["action"]),
            stage["request_text"],
            metadata={"index": index},
        )
        for index, (stage, task_id) in enumerate(zip(plan, task_ids, strict=True), start=1)
    ]
    run_stage_sequence(specs, state, execute_stage, use_case_type=ExecuteCrossComponentPlan)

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


_RUN_ID = re.compile(r"\br_[0-9a-f]{16}\b")

_TURBINE_BOUNDARY_FIELDS = (
    "inlet_total_temperature_k",
    "inlet_total_pressure_pa",
    "outlet_static_pressure_pa",
    "rotation_speed_rpm",
)

_COMBUSTION_FIXED_CONDITION_DEFAULTS = {
    "air_mass_flow_kg_s": 0.17,
    "fuel_mass_flow_kg_s": 0.0032,
    "operating_pressure_pa": 183559.0,
    "fuel_temperature_k": 700.0,
    "air_temperature_k": 424.0,
    "fuel_lower_heating_value_j_kg": 43_200_000.0,
}


def run_id(text: str, state: Mapping[str, Any]) -> str | None:
    match = _RUN_ID.search(text)
    if match is not None:
        return match.group(0)
    return state.get("simulation_run_id") or state.get("last_run_id")


def require_design(
    component: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    invoke: Callable[..., Any],
) -> dict[str, Any]:
    if component == "turbine":
        if component_state.get("params_66d"):
            return {}
        selected_index = int(component_state.get("selected_scheme_index") or 1)
        selected = turbine_candidate_for_scheme(component_state, selected_index)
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
        result = invoke(
            component,
            "turbine_design_tool",
            {
                **target,
                "candidate_count": current_execution_settings().turbine_design_candidate_count,
                "batch_size": current_execution_settings().turbine_design_batch_size,
                "sampling_steps": current_execution_settings().turbine_design_sampling_steps,
                "seed": current_execution_settings().turbine_design_seed,
            },
            state,
        )
        component_state.update(result)
        if result.get("error"):
            return result
    elif component == "combustion":
        result = invoke(component, "combustion_design_tool", target, state)
        component_state.update(result)
        if result.get("error"):
            return result
    return {}


def select_turbine_scheme(text: str, component_state: dict[str, Any]) -> dict[str, Any] | None:
    requested = requested_turbine_scheme_index(text)
    if requested is None:
        return None
    candidate = turbine_candidate_for_scheme(component_state, requested)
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


def turbine_existing_report(text: str, component_state: dict[str, Any]) -> dict[str, Any]:
    selected = select_turbine_scheme(text, component_state)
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


def activate_combustion_scheme(
    component_state: dict[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidate = combustion_candidate_for_scheme(component_state, scheme_index)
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


def combustion_requested_candidates(
    text: str,
    component_state: dict[str, Any],
    *,
    activate_single: bool = True,
) -> tuple[list[dict[str, Any]], str | None]:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return [], "当前会话还没有燃烧室设计方案，请先生成方案。"
    normalized = text.casefold()
    requested = requested_combustion_scheme_indices(text)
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
        candidate = combustion_candidate_for_scheme(component_state, scheme_index)
        if candidate is None:
            missing.append(scheme_index)
        else:
            resolved.append(candidate)
    if missing:
        return [], (f"当前燃烧室设计共有 {len(candidates)} 个方案，找不到方案{missing[0]}。")
    if activate_single and len(resolved) == 1:
        scheme_index = int(resolved[0].get("scheme_index", resolved[0].get("rank")) or 1)
        activate_combustion_scheme(component_state, scheme_index)
    return resolved, None


def set_active_overall_scheme(
    component_state: dict[str, Any],
    scheme_index: int,
    *,
    invoke_operation: Callable[..., Any],
) -> dict[str, Any] | None:
    candidate = overall_candidate_for_scheme(component_state, scheme_index)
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
        component_state["target_bridge"] = invoke_operation(
            "performance", "derive_component_targets", candidate
        )
    except Exception:
        # Older saved candidates may not carry full design-point station data.
        # Selection itself remains valid; the existing bridge is retained.
        pass
    return candidate


def workspace_state(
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


def combustion_simulation_conditions(
    component_state: Mapping[str, Any], text: str
) -> dict[str, Any]:
    inherited = component_state.get("overall_fixed_cfd")
    conditions = dict(inherited) if isinstance(inherited, Mapping) else {}
    for key, value in _COMBUSTION_FIXED_CONDITION_DEFAULTS.items():
        conditions.setdefault(key, value)
    confirmed = component_state.get("confirmed_simulation_boundaries")
    if isinstance(confirmed, Mapping):
        for key in _COMBUSTION_FIXED_CONDITION_DEFAULTS:
            if confirmed.get(key) is not None:
                conditions[key] = float(confirmed[key])
    default_iterations = int(conditions.get("iterations") or current_execution_settings().fluent_iterations)
    default_cores = int(conditions.get("cores") or current_execution_settings().fluent_solve_cores)
    confirmed_controls = component_state.get("confirmed_simulation_controls")
    controls = confirmed_controls if isinstance(confirmed_controls, Mapping) else {}
    conditions["iterations"] = int(
        controls.get("iterations") or requested_solver_iterations(text, default=default_iterations)
    )
    conditions["cores"] = int(
        controls.get("cores") or requested_solver_cores(text, default=default_cores)
    )
    return conditions


def combustion_field_artifact(
    component_state: Mapping[str, Any],
    artifact_name: str,
    *,
    invoke_operation: Callable[..., Any],
) -> dict[str, str] | None:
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
            match = ARTIFACT_ID.search(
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
            artifact = invoke_operation(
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
        if ARTIFACT_ID.fullmatch(artifact_id) is None:
            continue
        return {
            "artifact_id": artifact_id,
            "image_path": f"/api/artifacts/{artifact_id}",
        }
    return None


def combustion_existing_report(
    text: str,
    component_state: dict[str, Any],
    *,
    invoke_operation: Callable[..., Any],
) -> dict[str, Any]:
    normalized = text.casefold()
    field_request = combustion_field_image_request(text)
    if field_request is not None:
        artifact = combustion_field_artifact(
            component_state, field_request["artifact_name"], invoke_operation=invoke_operation
        )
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
    requested, error = combustion_requested_candidates(text, component_state)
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


def overall_existing_report(
    text: str,
    component_state: dict[str, Any],
    language: str = "zh",
    *,
    invoke_operation: Callable[..., Any],
) -> dict[str, Any]:
    mode = overall_report_mode(text)
    requested = requested_overall_scheme_indices(text)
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
            selected = set_active_overall_scheme(
                component_state, selected_index, invoke_operation=invoke_operation
            )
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


def whole_engine_geometry_payload(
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
        workspace, child_state = workspace_state(state, component)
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
                candidate = combustion_candidate_for_scheme(child_state, current_scheme)
                geometry_id = (
                    candidate.get("geometry_id")
                    if isinstance(candidate, Mapping)
                    else child_state.get("geometry_id")
                )
                if geometry_id != provenance.get("geometry_id"):
                    status["reason"] = "当前燃烧室几何方案已变化，需要重新生成几何"
                    continue

        artifact_id = artifact_id_from_url(provenance.get("visualization_json_path"))
        if artifact_id is None:
            status["reason"] = "交互几何产物不可用，请重新生成几何"
            continue
        image_artifact_id = artifact_id_from_url(provenance.get("visualization_path"))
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


def _performance_tool_request(
    component: str,
    action: str,
    text: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    language: str = "zh",
    invoke: Callable[..., Any],
    direct_invoke: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    run_whole_engine: Callable[..., Any],
    run_cross_component: Callable[..., Any],
) -> dict[str, Any]:
    if action == "integrated":
        return run_whole_engine(
            target,
            component_state,
            state,
            request_text=text,
        )
    if action == "multi_component":
        return run_cross_component(state, component_state, request_text=text)
    if action in {"report", "evaluate"}:
        return overall_existing_report(
            text, component_state, language, invoke_operation=invoke_operation
        )
    if action == "status":
        return overall_status_result(component_state)
    if action == "stop":
        return overall_stop_result(component_state)
    if action in {"optimize", "simulate"}:
        return overall_capability_result(action)
    if action == "visualize":
        component_state.pop("visualization_path", None)
        component_state.pop("visualization_json_path", None)
        payload, readiness = whole_engine_geometry_payload(component_state, state)
        if payload is None:
            return {
                "error": readiness["message"],
                "geometry_readiness": readiness,
                "no_new_run": True,
            }
        result = invoke(component, "overall_visualization_tool", payload, state)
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
    try:
        parameters = overall_design_parameters(
            text, target, component_state, language,
            candidate_count_default=current_execution_settings().overall_design_candidate_count,
        )
    except ValueError as exc:
        return {"error": str(exc), "validation_error": True}
    result = execute_component_action(
        component,
        "design",
        parameters,
        component_state,
        state,
        invoke=direct_invoke,
        stage_id="overall.design",
    )
    active = result.get("active_design")
    if isinstance(active, Mapping):
        try:
            result["target_bridge"] = invoke_operation(
                "performance", "derive_component_targets", active
            )
        except Exception as exc:
            result["target_bridge_warning"] = str(exc)
    return result


def _combustion_tool_request(
    component: str,
    action: str,
    text: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    language: str = "zh",
    invoke: Callable[..., Any],
    direct_invoke: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    run_whole_engine: Callable[..., Any],
    run_cross_component: Callable[..., Any],
) -> dict[str, Any]:
    if action in {"visualize", "simulate"}:
        prepared = require_design(component, target, component_state, state, invoke=invoke)
        if prepared.get("error"):
            return prepared
    if action == "design":
        requested_count = requested_combustion_candidate_count(text)
        candidate_count = 1 if requested_count is None else requested_count
        if candidate_count < 1 or candidate_count > 10:
            return {
                "error": "燃烧室候选方案数量必须在 1–10 之间。",
                "validation_error": True,
            }
        return invoke(
            component,
            "combustion_design_tool",
            {**target, "candidate_count": candidate_count},
            state,
        )
    if action in {"report", "postprocess"}:
        return combustion_existing_report(text, component_state, invoke_operation=invoke_operation)
    if action == "visualize":
        requested, error = combustion_requested_candidates(text, component_state)
        if error:
            return {"error": error}
        visualizations: list[dict[str, Any]] = []
        successful_results: list[dict[str, Any]] = []
        failures: list[str] = []
        for candidate in requested:
            scheme_index = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
            geometry_id = str(candidate.get("geometry_id") or "")
            rendered = invoke(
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
        active_candidate = combustion_candidate_for_scheme(component_state, selected_scheme)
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
                candidate = combustion_candidate_for_scheme(component_state, int(scheme_index))
                if candidate is None:
                    return {"error": f"找不到燃烧室方案{scheme_index}。"}
                requested.append(candidate)
        else:
            requested, error = combustion_requested_candidates(text, component_state)
            if error:
                return {"error": error}
        fixed_conditions = combustion_simulation_conditions(component_state, text)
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
            simulated = invoke(component, "combustion_simulation_tool", simulation, state)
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
            (item for item in successful if int(item.get("scheme_index") or 0) == selected_scheme),
            successful[0],
        )
        selected_was_simulated = any(
            int(item.get("scheme_index") or 0) == selected_scheme for item in successful
        )
        active_candidate = combustion_candidate_for_scheme(component_state, selected_scheme)
        response = {
            **selected_result,
            "geometry_id": (
                active_candidate.get("geometry_id")
                if isinstance(active_candidate, Mapping)
                else component_state.get("geometry_id")
            ),
            "selected_scheme_index": selected_scheme,
            "simulation_results": simulation_results,
            "simulated_scheme_indices": [int(item.get("scheme_index") or 0) for item in successful],
            "cfd_performance_by_scheme": performance_by_scheme,
            "fixed_design_point": fixed_conditions,
            "run_ids": [item.get("run_id") for item in successful],
        }
        if not selected_was_simulated:
            response.pop("performance", None)
            response.pop("summary", None)
        return response
    if action in {"stop", "status"}:
        selected_run = run_id(text, component_state)
        if selected_run is None:
            return {"error": "当前工作区还没有可查询的燃烧室仿真任务。"}
        tool = "combustion_solve_stop_tool" if action == "stop" else "combustion_status_check_tool"
        return invoke(component, tool, {"run_id": selected_run}, state)
    return {"error": "燃烧室当前不提供结构强度或独立优化工具。"}


def _turbine_tool_request(
    component: str,
    action: str,
    text: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    language: str = "zh",
    invoke: Callable[..., Any],
    direct_invoke: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    run_whole_engine: Callable[..., Any],
    run_cross_component: Callable[..., Any],
) -> dict[str, Any]:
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
            invoke_operation(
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
        candidate_count = requested_turbine_candidate_count(text) or current_execution_settings().turbine_design_candidate_count
        return invoke(
            component,
            "turbine_design_tool",
            {
                **target,
                "candidate_count": candidate_count,
                "batch_size": current_execution_settings().turbine_design_batch_size,
                "sampling_steps": current_execution_settings().turbine_design_sampling_steps,
                "seed": current_execution_settings().turbine_design_seed,
            },
            state,
        )
    if action == "report":
        return turbine_existing_report(text, component_state)
    if action in {"evaluate", "optimize", "visualize"}:
        prepared = require_design(component, target, component_state, state, invoke=invoke)
        if prepared.get("error"):
            return prepared
        selected = select_turbine_scheme(text, component_state)
        if isinstance(selected, Mapping) and selected.get("error"):
            return dict(selected)
        params = component_state["params_66d"]
        if action == "evaluate":
            return invoke(
                component,
                "turbine_performance_evaluation_tool",
                {"params_66d": params},
                state,
            )
        if action == "optimize":
            optimization_options = turbine_optimization_options(text)
            return invoke(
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
        explicit_scheme = requested_turbine_scheme_index(text)
        requested_count = requested_turbine_candidate_count(text)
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
            candidate = turbine_candidate_for_scheme(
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
            rendered = invoke(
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
        prepared = require_design(component, target, component_state, state, invoke=invoke)
        if prepared.get("error"):
            return prepared
        selected = select_turbine_scheme(text, component_state)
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
                or requested_solver_cores(text, default=current_execution_settings().cfx_solve_partitions)
            ),
            "maximum_iterations": int(
                (
                    component_state.get("confirmed_simulation_controls")
                    if isinstance(component_state.get("confirmed_simulation_controls"), Mapping)
                    else {}
                ).get("maximum_iterations")
                or requested_solver_iterations(text, default=current_execution_settings().cfx_max_iterations)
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
        return invoke(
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
        return invoke(component, tool, {"run_id": selected_run}, state)
    return {"error": "暂未识别要执行的涡轮工程操作。"}


_COMPONENT_ACTION_REQUESTS = {
    "performance": _performance_tool_request,
    "combustion": _combustion_tool_request,
    "turbine": _turbine_tool_request,
}


def tool_request(
    component: str,
    action: str,
    text: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    language: str = "zh",
    invoke: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    run_whole_engine: Callable[..., Any],
    run_cross_component: Callable[..., Any],
) -> dict[str, Any]:
    direct_invoke = invoke

    def invoke(component_id, tool_name, payload, request_state):
        return execute_registered_action(
            component_id, tool_name, payload, component_state, request_state, invoke=direct_invoke
        )

    handler = _COMPONENT_ACTION_REQUESTS.get(component)
    if handler is None:
        raise ValueError(f"unsupported component: {component}")
    return handler(
        component,
        action,
        text,
        target,
        component_state,
        state,
        language=language,
        invoke=invoke,
        direct_invoke=direct_invoke,
        invoke_operation=invoke_operation,
        run_whole_engine=run_whole_engine,
        run_cross_component=run_cross_component,
    )


__all__ = [
    "component_agent_for_action",
    "component_agent_label",
    "compressor_cross_target",
    "record_pipeline_stage",
    "run_cross_component_workflow",
    "run_cross_compressor_action",
    "run_whole_engine_pipeline",
    "selected_compressor_params",
    "tool_request",
]


def _pipeline_call_program(
    program,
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
        outcome = yield program.request(stage, component, tool, payload)
        result = program.legacy(outcome)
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


def _skipped_pipeline_program(
    program,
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
    yield program.request(stage, component, tool, reason=reason)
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


def _whole_engine_program(
    program,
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
    options = whole_engine_execution_options(
        request_text, overall_candidate_count_default=current_execution_settings().overall_design_candidate_count
    )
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
    solver_defaults = current_execution_settings()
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
                "cores": requested_cores or solver_defaults.cfx_solve_partitions,
                "maximum_iterations": (requested_iterations or solver_defaults.cfx_max_iterations),
            },
            "turbine": {
                "cores": requested_cores or solver_defaults.cfx_solve_partitions,
                "maximum_iterations": requested_iterations or solver_defaults.cfx_max_iterations,
            },
            "combustion": {
                "cores": requested_cores or solver_defaults.fluent_solve_cores,
                "iterations": requested_iterations or solver_defaults.fluent_iterations,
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
    overall = yield from program.call(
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
            "top_k": min(int(options["overall_candidate_count"]), solver_defaults.overall_design_top_k),
            "batch_size": solver_defaults.overall_design_batch_size,
            "sampling_steps": solver_defaults.overall_design_sampling_steps,
            "seed": solver_defaults.overall_design_seed,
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
    compressor_design = yield from program.call(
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
            "batch_size": solver_defaults.design_batch_size,
            "timesteps": solver_defaults.design_timesteps,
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
        compressor_evaluation = yield from program.skip(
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
            compressor_optimization = yield from program.skip(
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
            compressor_optimized_evaluation = yield from program.skip(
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
        compressor_visualization = yield from program.skip(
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
        compressor_cfd = yield from program.skip(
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
            compressor_characteristic = yield from program.skip(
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
            (
                yield from program.skip(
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
            )
    else:
        params_22d = list(selected_compressor["params_22d"])
        compressor_evaluation = yield from program.call(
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
                compressor_optimization = yield from program.skip(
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
                compressor_optimized_evaluation = yield from program.skip(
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
                compressor_optimization = yield from program.skip(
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
                compressor_optimized_evaluation = yield from program.skip(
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
                compressor_optimization = yield from program.call(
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
                    compressor_optimized_evaluation = yield from program.call(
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
                    compressor_optimized_evaluation = yield from program.skip(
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
        compressor_visualization = yield from program.call(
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
            compressor_cfd = yield from program.call(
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
                    compressor_characteristic = yield from program.call(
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
                    compressor_characteristic = yield from program.skip(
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
                (
                    yield from program.call(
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
                )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            compressor_cfd = yield from program.skip(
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
                compressor_characteristic = yield from program.skip(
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
                (
                    yield from program.skip(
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
                )

    combustion_target = dict(bridge["combustion"])
    combustion_design = yield from program.call(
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
        combustion_visualization = yield from program.call(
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
        combustion_cfd = yield from program.call(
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
                "cores": requested_cores or int(bridge["combustion_fixed_cfd"].get("cores") or solver_defaults.fluent_solve_cores),
                "iterations": requested_iterations
                or int(bridge["combustion_fixed_cfd"].get("iterations") or solver_defaults.fluent_iterations),
            },
        )
    else:
        combustion_visualization = yield from program.skip(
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
        combustion_cfd = yield from program.skip(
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
    turbine_design = yield from program.call(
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
            "batch_size": solver_defaults.turbine_design_batch_size,
            "sampling_steps": solver_defaults.turbine_design_sampling_steps,
            "seed": solver_defaults.turbine_design_seed,
        },
    )
    turbine_params = turbine_design.get("params_66d")
    turbine_optimization: dict[str, Any] = {}
    turbine_optimized_evaluation: dict[str, Any] = {}
    turbine_characteristic: dict[str, Any] = {}
    if isinstance(turbine_params, list) and len(turbine_params) == 66:
        turbine_evaluation = yield from program.call(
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
                turbine_optimization = yield from program.skip(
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
                turbine_optimized_evaluation = yield from program.skip(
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
                turbine_optimization = yield from program.skip(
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
                turbine_optimized_evaluation = yield from program.skip(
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
                turbine_optimization = yield from program.call(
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
                    turbine_optimized_evaluation = yield from program.call(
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
                    turbine_optimized_evaluation = yield from program.skip(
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
        turbine_visualization = yield from program.call(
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
        turbine_evaluation = yield from program.skip(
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
            turbine_optimization = yield from program.skip(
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
            turbine_optimized_evaluation = yield from program.skip(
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
        turbine_visualization = yield from program.skip(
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
    turbine_pipeline = yield from program.call(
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
            "cores": requested_cores or solver_defaults.cfx_solve_partitions,
            "maximum_iterations": requested_iterations or solver_defaults.cfx_max_iterations,
        },
    )
    turbine_run_id = turbine_pipeline.get("run_id")
    if characteristic_enabled:
        if stage_status(turbine_pipeline) != "failed":
            turbine_characteristic = yield from program.call(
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
                    "cores": requested_cores or solver_defaults.cfx_solve_partitions,
                    "maximum_iterations": requested_iterations or solver_defaults.cfx_max_iterations,
                    "rotation_speed_rpm": 61000.0,
                    "reference_map_only": True,
                },
            )
        else:
            turbine_characteristic = yield from program.skip(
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
        (
            yield from program.call(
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
        )
    elif structural_enabled:
        (
            yield from program.skip(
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
        )

    weak_coupling: dict[str, Any] = {}
    if weak_coupling_enabled:
        characteristic_ready = all(
            bool(result.get("characteristic_executed")) and stage_status(result) == "success"
            for result in (compressor_characteristic, turbine_characteristic)
        )
        if characteristic_ready:
            weak_coupling = yield from program.call(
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
            weak_coupling = yield from program.skip(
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
        overall_visualization = yield from program.call(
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
        overall_visualization = yield from program.skip(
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
        sourced_performance(result_performance(compressor_cfd), compressor_cfd)
        or sourced_performance(
            compressor_evaluation_performance(compressor_optimized_evaluation),
            compressor_optimized_evaluation,
        )
        or sourced_performance(result_performance(compressor_optimization), compressor_optimization)
        or sourced_performance(
            compressor_evaluation_performance(compressor_evaluation), compressor_evaluation
        )
    )
    if not compressor_performance and isinstance(selected_compressor, Mapping):
        compressor_performance = sourced_performance(
            dict(selected_compressor.get("predicted_performance") or {}),
            source_metadata("surrogate"),
        )
    turbine_performance = (
        sourced_performance(result_performance(turbine_pipeline), turbine_pipeline)
        or sourced_performance(
            result_performance(turbine_optimized_evaluation), turbine_optimized_evaluation
        )
        or sourced_performance(result_performance(turbine_optimization), turbine_optimization)
        or sourced_performance(result_performance(turbine_evaluation), turbine_evaluation)
    )
    component_performance = {
        "overall": sourced_performance(
            dict(best.get("performance") or {}), source_metadata("reduced_order_model")
        ),
        "overall_weak_coupling": sourced_performance(
            weak_coupling.get("performance") or {}, weak_coupling
        ),
        "compressor": compressor_performance,
        "turbine": turbine_performance,
        "combustion": sourced_performance(result_performance(combustion_cfd), combustion_cfd),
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
    summary_result = yield from program.call(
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


def run_whole_engine_pipeline(
    target,
    component_state,
    state,
    *,
    request_text="",
    invoke,
    invoke_operation,
    send_thinking,
    send_task_result,
    emit_task_plan,
):
    from engine_agent.orchestration.adapters.langgraph.whole_engine_execution import (
        WholeEngineProgram,
    )

    program = WholeEngineProgram(state, invoke, _pipeline_call_program, _skipped_pipeline_program)
    generator = _whole_engine_program(
        program,
        target,
        component_state,
        state,
        request_text=request_text,
        invoke=invoke,
        invoke_operation=invoke_operation,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        emit_task_plan=emit_task_plan,
    )
    return program.run(generator, component_state)
