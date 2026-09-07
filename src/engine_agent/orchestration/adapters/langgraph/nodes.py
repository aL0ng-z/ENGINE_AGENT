"""LangGraph 节点与节点编排（PLAN.md Phase 7，从 component_expert 原样下移）。

``component_entry_node``/``component_requirement_node``/``unified_chat_expert_node``/
``component_expert_node`` 四个节点入口，以及总师任务编排执行器
``run_component_workflow``（原 ``component_expert_node`` 的函数体）与节点内调度辅助
（``_announce_*``/``_emit_*``/``_component_collaboration_action``/
``_component_workflow_completion_message``/``deep_component_task_plan`` 等）原样下移。

工具分派（``tool_request``）、组件操作（``invoke_operation``）、thinking/task_result
回调（``send_thinking``/``send_task_result``）与跨部件工作流（``run_cross_component``）
经关键字参数注入：旧 facade ``agents/component_expert.py`` 的 wrapper 在调用时传入
模块级名称，``monkeypatch`` 替换继续生效。本模块不反向导入 ``engine_agent.agents.component_expert``。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any

from langchain_core.messages import HumanMessage

from engine_agent.agents.compressor.planning import (
    create_llm,
    extract_json_from_text,
    parse_task_sequence,
    task_base_type,
    track_llm_call,
)
from engine_agent.agents.pending_actions import classify_pending_reply
from engine_agent.agents.shared.callbacks import _send_task_result, get_task_result_callback
from engine_agent.agents.tool_execution import invoke_component_operation
from engine_agent.engineering.combustion.common import COMBUSTION_SECTOR_COUNT
from engine_agent.engineering.turbomachinery_postprocess import is_b2b_postprocess_request
from engine_agent.orchestration.adapters.langgraph.execution import (
    combustion_field_image_request as _combustion_field_image_request,
    combustion_requested_candidates as _combustion_requested_candidates,
    component_agent_for_action,
    component_agent_label,
    select_turbine_scheme as _select_turbine_scheme,
    tool_request,
)
from engine_agent.orchestration.adapters.langgraph.routing import (
    detect_overall_action,
    is_explicit_whole_engine_workflow as _is_explicit_whole_engine_workflow,
    is_unified_chat_query,
    resolve_component_intent,
    route_from_component_entry,
)
from engine_agent.orchestration.domain.intent import DISPLAY_NAMES as _DISPLAY_NAMES
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    MultiAgentState,
    log_collaboration,
    normalize_planning_mode,
)
from engine_agent.orchestration.domain.task_plan import (
    component_task_contract,
    normalized_component_tasks,
)
from engine_agent.orchestration.parsing.common import (
    extract_number,
    is_rp3_lhv,
    negates,
    percent_fraction,
)
from engine_agent.orchestration.parsing.quantities import (
    _OVERALL_DEFAULT_TARGET,
    implicit_overall_target_update,
    last_overall_target_field,
    overall_target_updates,
    requested_combustion_candidate_count,
    requested_overall_candidate_count,
    turbine_boundary_updates,
)
from engine_agent.orchestration.planning.combustion import (
    combustion_task_plan,
)
from engine_agent.orchestration.planning.compressor import (
    compressor_cross_component_plan,
)
from engine_agent.orchestration.planning.cross_component import (
    cross_component_stage_plan,
)
from engine_agent.orchestration.planning.solver_request import (
    DEEP_COMPONENT_ACTIONS,
    DEEP_COMPONENT_CAPABILITIES,
    requested_solver_cores,
    requested_solver_iterations,
)
from engine_agent.orchestration.planning.turbine import (
    turbine_task_plan,
)
from engine_agent.orchestration.presentation.action_summary import (
    chat_message,
    summary_message,
)
from engine_agent.orchestration.presentation.common import (
    display_number,
    display_percent_fraction,
)
from engine_agent.orchestration.presentation.overall_summary import (
    component_state_simulation_requirements,
    simulation_requirement_lines,
)
from engine_agent.orchestration.presentation.pipeline_projection import (
    artifact_id_from_url,
    completed_integrated_result_projection,
    component_task_result_phase,
)
from engine_agent.orchestration.presentation.plan_messages import (
    overall_plan_message,
    unified_chat_plan_message,
)
from engine_agent.orchestration.presentation.whole_engine_results import (
    recover_overall_target_from_candidates,
)
from engine_agent.orchestration.presentation.workspace_projection import (
    component_action_label,
    component_stage_workspace_update,
    project_performance_by_scheme,
    propagate_overall_requirements,
)
from engine_agent.tooling.contracts import ExecutionCancelled

_RUN_ID = re.compile(r"\br_[0-9a-f]{16}\b")
_TURBINE_BOUNDARY_FIELDS = (
    "inlet_total_temperature_k",
    "inlet_total_pressure_pa",
    "outlet_static_pressure_pa",
    "rotation_speed_rpm",
)


def _emit_component_task_plan_normalized(
    state: Mapping[str, Any],
    component: str,
    task_ids: list[str],
) -> None:
    """Emit the same normalized-plan event used by the compressor coordinator."""

    callback = get_task_result_callback()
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
    *,
    send_thinking: Callable[..., None],
) -> None:
    """Use the compressor coordinator's three-step intent announcement format."""

    if component == "performance" and actions == ["integrated"]:
        if language == "en":
            send_thinking("Analyzing your intent...", "info")
            send_thinking("Parsing the cross-component task sequence...", "info")
            send_thinking(
                "Detected a multi-agent workflow: overall → compressor → combustor → "
                "turbine → whole-engine assembly → report",
                "success",
            )
        else:
            send_thinking("正在分析您的意图...", "info")
            send_thinking("正在解析跨部件任务序列...", "info")
            send_thinking(
                "识别到多智能体任务序列：总体 → 压气机 → 燃烧室 → 涡轮 → " "整机装配 → 设计报告",
                "success",
            )
        return

    if component == "performance" and actions == ["multi_component"]:
        if language == "en":
            send_thinking("Analyzing your intent...", "info")
            send_thinking("Parsing the requested component task sequence...", "info")
            send_thinking(
                "Detected a chief-designer cross-component workflow; only the "
                "explicitly requested component stages will run.",
                "success",
            )
        else:
            send_thinking("正在分析您的意图...", "info")
            send_thinking("正在解析用户指定的跨部件任务序列...", "info")
            send_thinking(
                "识别到总师跨部件任务：只调度用户明确点名的部件和阶段。",
                "success",
            )
        return

    if language == "en":
        send_thinking("Analyzing your intent...", "info")
        send_thinking("Parsing the task sequence...", "info")
        labels = [component_action_label(component, action, language) for action in actions]
        if len(labels) == 1:
            send_thinking(f"Detected one task: {labels[0]}", "success")
        else:
            send_thinking(
                "Detected a multi-task sequence: " + " → ".join(labels),
                "success",
            )
        return

    send_thinking("正在分析您的意图...", "info")
    send_thinking("正在解析任务序列...", "info")
    labels = [component_action_label(component, action, language) for action in actions]
    if len(labels) == 1:
        send_thinking(f"识别到单任务：{labels[0]}", "success")
    else:
        send_thinking(f"识别到多任务序列：{' → '.join(labels)}", "success")


def component_entry_node(
    state: MultiAgentState, *, send_thinking: Callable[..., None]
) -> dict[str, Any]:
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
    send_thinking(routing_message, "dispatch")
    return {
        "component_id": component_id,
        "planning_mode": planning_mode,
        "_component_requirement_query": requirement_query,
        "_unified_chat_query": unified_chat,
        "current_agent": (AgentNames.CHAT_EXPERT if unified_chat else AgentNames.COORDINATOR),
    }


def _is_component_requirement_query(text: str, component_state: Mapping[str, Any] | None) -> bool:
    if not isinstance(component_state, Mapping) or not (
        component_state.get("overall_design_requirements")
        or component_state.get("overall_interface_conditions")
        or component_state.get("overall_simulation_boundaries")
    ):
        return False
    normalized = text.casefold()
    if re.search(r"仿真|求解|开始|执行|运行|cfd|fluent|numeca|cfx", normalized) and not negates(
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


def _deep_component_task_plan(
    component: str,
    text: str,
    component_state: Mapping[str, Any],
    fallback_plan: list[str],
    *,
    create_llm: Callable[..., Any],
    track_llm_call: Callable[..., Any],
    extract_json_from_text: Callable[..., Any],
) -> list[str]:
    """Plan one non-compressor engineering turn with one validated LLM call."""

    allowed = DEEP_COMPONENT_ACTIONS[component]
    candidates = component_state.get("candidates")
    candidate_count = len(candidates) if isinstance(candidates, list) else 0
    prompt = f"""你是 EngineAgent 的统一任务规划器。四个部件使用相同的规划合同，
当前数据范围为 {component}。只规划用户明确要求的动作，不执行工具。

部件能力：{DEEP_COMPONENT_CAPABILITIES[component]}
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
    if negates(normalized, r"仿真|模拟|求解|cfd|fluent|numeca|cfx|全流程"):
        actions = [action for action in actions if action not in {"simulate", "integrated"}]
    if negates(normalized, r"优化|optimization|optimize"):
        actions = [action for action in actions if action != "optimize"]
    if negates(normalized, r"设计|生成(?:新)?方案|design"):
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


def _cross_component_stage_plan(text: str) -> list[dict[str, str]]:
    """Build an ordered chief-designer plan for explicitly named components."""

    return cross_component_stage_plan(
        text,
        compressor_plan=_compressor_cross_component_plan,
        combustion_plan=lambda clause, cs=None: combustion_task_plan(
            clause, cs, combustion_field_image_request=_combustion_field_image_request
        ),
        turbine_plan=turbine_task_plan,
    )


def _compressor_cross_component_plan(text: str) -> list[str]:
    """Binding：压气机跨部件任务计划（注入 agents.compressor.planning 依赖）。"""

    return compressor_cross_component_plan(
        text,
        parse_task_sequence=parse_task_sequence,
        task_base_type=task_base_type,
    )


def _overall_plan_message(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    language: str = "zh",
) -> str | None:
    """Binding：总体计划预告消息（注入本地跨部件阶段计划）。"""

    return overall_plan_message(
        action,
        text,
        component_state,
        cross_component_plan=_cross_component_stage_plan,
        language=language,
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
        controls.get("iterations") or requested_solver_iterations(text, default=default_iterations)
    )
    conditions["cores"] = int(
        controls.get("cores") or requested_solver_cores(text, default=default_cores)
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
        if "fuel_type" not in target and is_rp3_lhv(target.get("fuel_lower_heating_value_kj_kg")):
            target["fuel_type"] = "RP3"
        target = recover_overall_target_from_candidates(previous, target)
        overall_action = detect_overall_action(text, previous)
        fields = overall_target_updates(text) if overall_action in {"design", "integrated"} else {}
        if not fields and overall_action in {"design", "integrated"}:
            fields = implicit_overall_target_update(text, previous)
        defaults = _OVERALL_DEFAULT_TARGET
    elif component == "turbine":
        fields = {
            "mass_flow_kg_s": extract_number(text, ("质量流量", "流量", "mass flow", "massflow")),
            "expansion_ratio": extract_number(
                text, ("总压膨胀比", "膨胀比", "压比", "expansion ratio")
            ),
            "isentropic_efficiency": percent_fraction(
                extract_number(text, ("等熵效率", "效率", "efficiency"))
            ),
        }
        defaults = {
            "mass_flow_kg_s": 0.8628,
            "expansion_ratio": 2.073,
            "isentropic_efficiency": 0.8743,
        }
    else:
        fields = {
            "efficiency_target": percent_fraction(
                extract_number(text, ("燃烧效率", "效率", "efficiency"))
            ),
            "pressure_loss_target_pct": extract_number(
                text, ("总压损失", "压力损失", "压损", "pressure loss")
            ),
            "temperature_rise_target_k": extract_number(text, ("温升", "temperature rise")),
            "air_mass_flow_kg_s": extract_number(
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
        return detect_overall_action(text, component_state)
    if component == "combustion":
        return combustion_task_plan(
            text, component_state, combustion_field_image_request=_combustion_field_image_request
        )[0]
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
        and not negates(
            normalized,
            r"结构(?:分析)?|强度(?:分析)?|应力(?:分析)?|structural|stress",
        )
    ):
        return "structural"
    if (
        component == "turbine"
        and re.search(r"特性线|特性图|characteristic|map", normalized)
        and not negates(normalized, r"特性线|特性图|characteristic|map")
    ):
        return "characteristic"
    if re.search(r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx", normalized) and not negates(
        normalized, r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx"
    ):
        return "simulate"
    if re.search(r"优化|optimization|optimize", normalized) and not negates(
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


def _announce_component_plan(
    component: str,
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    *,
    task_plan: list[str] | None = None,
    language: str = "zh",
    planning_mode: str = "deep",
    send_thinking: Callable[..., None],
    overall_plan_message: Callable[..., str | None],
    cross_component_plan: Callable[..., list[dict[str, str]]],
) -> None:
    tasks = list(task_plan or [action])
    if not tasks:
        return

    if component == "performance" and tasks in (["integrated"], ["multi_component"]):
        message = overall_plan_message(
            action,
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
            send_thinking(message, "plan")
        return

    notes: list[str] = []
    if component == "performance" and "design" in tasks:
        count = requested_overall_candidate_count(text)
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
                    f"CFD uses {requested_solver_cores(text, default=40)} cores"
                    if language == "en"
                    else f"CFD 使用{requested_solver_cores(text, default=40)}核"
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
        requested_count = requested_combustion_candidate_count(text)
        notes.append(
            f"Generate {requested_count or 1} distinct candidate schemes"
            if language == "en"
            else f"本次生成 {requested_count or 1} 个互不重复候选方案"
        )
    if component == "combustion" and "simulate" in tasks:
        notes.append(
            ("Use the fixed design point with " f"{requested_solver_cores(text, default=24)} cores")
            if language == "en"
            else ("仿真采用固定设计点，" f"{requested_solver_cores(text, default=24)}核")
        )

    if len(tasks) == 1:
        task = tasks[0]
        agent_label = component_agent_label(component, task, language)
        task_label = component_action_label(component, task, language)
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
                f"{number} **{component_agent_label(component, task, language)}**"
                f"（{component_action_label(component, task, language)}）"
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
    send_thinking(message, "plan")


def _component_geometry_provenance(
    component: str,
    component_state: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    action: str,
) -> dict[str, Any] | None:
    json_path = result.get("visualization_json_path")
    if artifact_id_from_url(json_path) is None:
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


def component_requirement_node(
    state: MultiAgentState, *, send_thinking: Callable[..., None]
) -> dict[str, Any]:
    """Answer an upstream overall-to-component contract query without rerunning tools."""

    component = str(state.get("component_id") or "compressor")
    component_state = deepcopy(state.get("component_state") or {})
    target = component_state.get("overall_design_requirements")
    target = target if isinstance(target, Mapping) else component_state.get("target")
    target = target if isinstance(target, Mapping) else {}
    boundary, controls, boundary_source = component_state_simulation_requirements(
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
            display_percent_fraction(target.get(key))
            if percent
            else f"{display_number(target.get(key))} {unit}".strip()
        )
        lines.append(f"- {en_label if language == 'en' else zh_label}：{value}")
    lines.append(
        "\nSolver inputs required by this component:"
        if language == "en"
        else "\n该部件实际需要的仿真输入："
    )
    lines.extend(
        simulation_requirement_lines(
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
        send_thinking(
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
        action = detect_overall_action(text, component_state)
        return action if action in {"report", "status"} else "chat"
    if component == "turbine":
        plan = turbine_task_plan(text)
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
        plan = combustion_task_plan(
            text, component_state, combustion_field_image_request=_combustion_field_image_request
        )
        return "report" if "report" in plan else "chat"
    return "chat"


def unified_chat_expert_node(
    state: MultiAgentState,
    *,
    send_thinking: Callable[..., None],
    send_task_result: Callable[..., None],
    tool_request: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    run_cross_component: Callable[..., Any],
    deep_component_task_plan: Callable[..., Any],
) -> dict[str, Any]:
    """Answer every non-engineering turn through one shared chat task."""

    component = str(state.get("component_id") or "compressor")
    language = "en" if state.get("language") == "en" else "zh"
    planning_mode = normalize_planning_mode(state.get("planning_mode"))
    send_thinking(unified_chat_plan_message(component, language, planning_mode), "plan")
    routed_state = dict(state)
    routed_state["_suppress_component_plan"] = True
    routed_state["_organize_structured_answer"] = True

    if state.get("_component_requirement_query"):
        result = component_requirement_node(routed_state, send_thinking=send_thinking)
    elif component == "compressor":
        # Imported lazily to keep the component router independent of the
        # compressor chat implementation during module initialization.
        from engine_agent.agents.shared.chat import chat_expert_node

        result = dict(chat_expert_node(routed_state))
    else:
        component_state = state.get("component_state")
        component_state = component_state if isinstance(component_state, Mapping) else {}
        action = _unified_chat_report_action(
            component, str(state.get("user_input") or ""), component_state
        )
        if action == "chat":
            from engine_agent.agents.shared.chat import chat_expert_node

            result = dict(chat_expert_node(routed_state))
        else:
            routed_state["_forced_component_action"] = action
            result = component_expert_node(
                routed_state,
                tool_request=tool_request,
                invoke_operation=invoke_operation,
                send_thinking=send_thinking,
                send_task_result=send_task_result,
                run_cross_component=run_cross_component,
                deep_component_task_plan=deep_component_task_plan,
            )
            structured = result.get("final_result")
            if isinstance(structured, str) and structured:
                from engine_agent.agents.shared.chat import organize_structured_chat_answer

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
    labels = [component_action_label(component, action, language) for action in completed_actions]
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


def run_component_workflow(
    state: MultiAgentState,
    *,
    tool_request: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    send_thinking: Callable[..., None],
    send_task_result: Callable[..., None],
    run_cross_component: Callable[..., Any],
    deep_component_task_plan: Callable[..., Any],
) -> dict[str, Any]:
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
        last_target_field = last_overall_target_field(text)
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
        boundary_updates = turbine_boundary_updates(text) if component == "turbine" else {}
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
            pending_task_ids, pending_subtypes, _ = normalized_component_tasks(pending_plan)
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
            pending_task_ids, pending_subtypes, _ = normalized_component_tasks(pending_plan)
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
                turbine_task_plan(text)
                if component == "turbine"
                else (
                    combustion_task_plan(
                        text,
                        component_state,
                        combustion_field_image_request=_combustion_field_image_request,
                    )
                    if component == "combustion"
                    else [_detect_action(component, text, component_state)]
                )
            )
            task_plan = (
                deep_component_task_plan(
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
            "final_result": chat_message(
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
        normalized_tasks, task_subtypes, _ = normalized_component_tasks(stage_actions)
        state["component_id"] = component
        state["task_queue"] = normalized_tasks
        state["task_subtypes"] = task_subtypes
        state["current_task_index"] = 0
        state["current_agent"] = AgentNames.COORDINATOR
        state["target_agent"] = AgentNames.COORDINATOR
        if not state.get("_suppress_component_plan"):
            _announce_component_intent(component, [action], language, send_thinking=send_thinking)
            _emit_component_task_plan_normalized(state, component, normalized_tasks)
            _announce_component_plan(
                component,
                action,
                text,
                component_state,
                task_plan=[action],
                language=language,
                planning_mode=planning_mode,
                send_thinking=send_thinking,
                overall_plan_message=_overall_plan_message,
                cross_component_plan=_cross_component_stage_plan,
            )
        workflow_result = run_cross_component(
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
    normalized_tasks, task_subtypes, _ = normalized_component_tasks(execution_plan)
    state["component_id"] = component
    state["task_queue"] = normalized_tasks
    state["task_subtypes"] = task_subtypes
    state["current_task_index"] = 0
    state["current_agent"] = AgentNames.COORDINATOR
    state["target_agent"] = AgentNames.COORDINATOR
    if not state.get("_suppress_component_plan"):
        _announce_component_intent(component, execution_plan, language, send_thinking=send_thinking)
        _emit_component_task_plan_normalized(state, component, normalized_tasks)
        _announce_component_plan(
            component,
            action,
            text,
            component_state,
            task_plan=execution_plan,
            language=language,
            planning_mode=planning_mode,
            send_thinking=send_thinking,
            overall_plan_message=_overall_plan_message,
            cross_component_plan=_cross_component_stage_plan,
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
                boundaries = dict(invoke_operation("turbine", "read_design_boundary_conditions"))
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
                "cores": requested_solver_cores(text, default=40),
                "maximum_iterations": requested_solver_iterations(text, default=30),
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
        task_type, subtype = component_task_contract(planned_action)
        expert_agent = component_agent_for_action(planned_action)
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
                f"{component_agent_label(component, planned_action, language)}: "
                f"{component_action_label(component, planned_action, language)}"
            )
        else:
            dispatch_message = (
                f"正在分派任务 {step_index}/{len(execution_plan)} 给"
                f"{component_agent_label(component, planned_action, language)}："
                f"{component_action_label(component, planned_action, language)}"
            )
        if expose_internal_dispatch:
            send_thinking(dispatch_message, "dispatch")
        state["current_agent"] = expert_agent
        try:
            step_result = tool_request(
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
            state_result = completed_integrated_result_projection(result)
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
        step_summary = summary_message(
            component,
            planned_action,
            result,
            language=language,
        )
        summaries.append(step_summary)
        phase = component_task_result_phase(result)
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
        workspace_update = component_stage_workspace_update(
            state,
            component,
            component_state,
        )
        if len(execution_plan) > 1:
            send_task_result(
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
        component_workspaces = propagate_overall_requirements(state, merged)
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
        "performance_by_scheme": project_performance_by_scheme(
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


def component_expert_node(
    state: MultiAgentState,
    *,
    tool_request: Callable[..., Any],
    invoke_operation: Callable[..., Any],
    send_thinking: Callable[..., None],
    send_task_result: Callable[..., None],
    run_cross_component: Callable[..., Any],
    deep_component_task_plan: Callable[..., Any],
) -> dict[str, Any]:
    """LangGraph 节点：读 state → 调 run_component_workflow → 返回 state patch。"""

    return run_component_workflow(
        state,
        tool_request=tool_request,
        invoke_operation=invoke_operation,
        send_thinking=send_thinking,
        send_task_result=send_task_result,
        run_cross_component=run_cross_component,
        deep_component_task_plan=deep_component_task_plan,
    )


__all__ = [
    "component_entry_node",
    "component_expert_node",
    "component_requirement_node",
    "run_component_workflow",
    "unified_chat_expert_node",
]
