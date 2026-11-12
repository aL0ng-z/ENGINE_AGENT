"""Coordinator expert and plan-announcement construction."""

from collections.abc import Mapping
import json
from engine_agent.tooling.adapters.agent_execution import current_execution_settings
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage

from engine_agent.orchestration.parsing.b2b import is_b2b_postprocess_request

from engine_agent.orchestration.adapters.langgraph.compressor.prompts import (
    get_lang_from_state,
    get_msg,
)

from engine_agent.orchestration.adapters.langgraph.shared import (
    callbacks,
    task_results as task_result_contract,
)
from engine_agent.orchestration.adapters.langgraph.shared.callbacks import _send_thinking
from engine_agent.orchestration.parsing.pending import (
    classify_cfd_acceptance_reply,
    classify_pending_reply,
    format_pending_confirmation,
    infer_legacy_pending_actions,
    normalize_cfd_acceptance_decision,
    normalize_pending_action,
    restore_pending_plan,
)
from engine_agent.orchestration.adapters.langgraph.compressor.planning import (
    analyze_intent_type,
    create_llm,
    extract_json_from_text,
    parse_task_sequence,
    normalize_task_state,
    task_base_type,
    task_display_name,
    track_llm_call,
    verify_and_rewrite_tasks,
)
from engine_agent.agents.session import get_memory
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    EdgeConditions,
    MultiAgentState,
    log_collaboration,
    normalize_planning_mode,
)

import re

_TASK_TO_AGENT = {
    "design": AgentNames.DESIGN_EXPERT,
    "evaluate": AgentNames.EVALUATION_EXPERT,
    "visualize": AgentNames.VISUALIZATION_EXPERT,
    "optimize": AgentNames.OPTIMIZATION_EXPERT,
    "simulate": AgentNames.SIMULATION_EXPERT,
    "chat": AgentNames.CHAT_EXPERT,
}


def _emit_task_plan_normalized(state: MultiAgentState, source: str) -> None:
    task_queue = list(state.get("task_queue") or [])
    payload = {
        "stage": "task_plan_normalized",
        "message": "任务计划已标准化",
        "task_count": len(task_queue),
        "task_ids": task_queue,
        "source": source,
    }
    task_result_callback = callbacks.get_task_result_callback()
    if task_result_callback:
        try:
            task_result_callback(payload)
        except Exception as exc:
            print(f"[Coordinator] task_plan_normalized 推送失败: {type(exc).__name__}")
    print(
        "[EngineAgentEvent] "
        + json.dumps(
            {
                "event": "task_plan_normalized",
                "source": source,
                "task_count": len(task_queue),
                "task_ids": task_queue,
                "turn_id": state.get("turn_id"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )


def _dispatch_task_instance(
    state: MultiAgentState,
    task_id: str,
    *,
    decision: str = "execute",
) -> MultiAgentState:
    """Route one normalized task instance and emit auditable dispatch evidence."""

    task_type = task_base_type(task_id)
    agent = _TASK_TO_AGENT.get(task_type, AgentNames.CHAT_EXPERT)
    resolved_type = task_type if task_type in _TASK_TO_AGENT else "chat"
    subtype = (state.get("task_subtypes") or {}).get(task_id)
    state["target_agent"] = agent
    state["current_agent"] = agent
    state["intent"] = resolved_type
    state["waiting_for_user"] = False
    state["user_question"] = None

    record = {
        "task_id": task_id,
        "task_type": resolved_type,
        "subtype": subtype,
        "decision": decision,
        "target_agent": agent,
        "turn_id": state.get("turn_id"),
    }
    dispatches = state.setdefault("_task_dispatches", [])
    dispatches.append(record)

    event = {
        "stage": "task_dispatched",
        "message": f"已分派{task_display_name(state, task_id)}",
        "task": resolved_type,
        "task_id": task_id,
        "task_type": resolved_type,
        "decision": decision,
        "target_agent": agent,
    }
    if subtype:
        event["subtype"] = subtype
    task_result_callback = callbacks.get_task_result_callback()
    if task_result_callback:
        try:
            task_result_callback(event)
        except Exception as exc:
            print(f"[Coordinator] task_dispatched 推送失败: {type(exc).__name__}")
    print(
        "[EngineAgentEvent] "
        + json.dumps(
            {"event": "task_dispatched", **record},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return state


def _configured_positive_int(name: str, default: int) -> int:
    try:
        value = int(current_execution_settings().canonical_environment().get(name, str(default)))
    except (TypeError, ValueError, OverflowError):
        return default
    return value if value > 0 else default


def _configured_positive_float(name: str, default: float) -> float:
    try:
        value = float(current_execution_settings().canonical_environment().get(name, str(default)))
    except (TypeError, ValueError, OverflowError):
        return default
    return value if value > 0 else default


def _selected_schemes_for_task(state: Mapping[str, Any], task_id: str) -> list[int]:
    context = str((state.get("task_contexts") or {}).get(task_id) or "")
    selected: list[int] = []
    for match in re.finditer(r"(?:方案|scheme)\s*#?\s*(\d{1,4})", context, re.IGNORECASE):
        value = int(match.group(1))
        if value not in selected:
            selected.append(value)
    if selected:
        return selected
    for raw_value in state.get("selected_scheme_indices") or []:
        if isinstance(raw_value, int) and not isinstance(raw_value, bool) and raw_value > 0:
            if raw_value not in selected:
                selected.append(raw_value)
    return selected


def _cfd_boundary_confirmation_message(
    state: Mapping[str, Any],
    selected: list[int],
) -> str:
    component_state = state.get("component_state") or {}
    inherited = component_state.get("overall_simulation_boundaries") or {}
    controls = component_state.get("overall_simulation_controls") or {}

    inlet_pressure_pa = float(
        inherited.get("inlet_total_pressure_pa")
        or _configured_positive_float("ENGINE_AGENT_CFX_INLET_TOTAL_PRESSURE_ATM", 0.39382363)
        * 101325.0
    )
    inlet_temperature_k = float(
        inherited.get("inlet_total_temperature_k")
        or _configured_positive_float("ENGINE_AGENT_CFX_INLET_TOTAL_TEMPERATURE_K", 251.78288707)
    )
    outlet_pressure_pa = float(
        inherited.get("outlet_static_pressure_pa")
        or _configured_positive_float("ENGINE_AGENT_CFX_OUTLET_PRESSURE_ATM", 1.8010919) * 101325.0
    )
    rotation_speed_rpm = float(
        inherited.get("rotation_speed_rpm")
        or _configured_positive_float("ENGINE_AGENT_COMPRESSOR_ROTATION_SPEED_RPM", 61000.0)
    )
    cores = int(
        controls.get("cores") or _configured_positive_int("ENGINE_AGENT_CFX_SOLVE_PARTITIONS", 30)
    )
    scheme_text = "、".join(str(item) for item in selected) if selected else "当前"
    source = component_state.get("overall_simulation_boundary_source")
    source_text = (
        "当前总体热力设计点" if source == "overall_thermodynamic_design_point" else "当前项目配置"
    )
    return (
        f"压气机方案{scheme_text}的设计点 CFD 已准备，但尚未启动任何工程程序。\n\n"
        "请确认以下仿真边界与求解设置：\n"
        f"- 入口总温：{inlet_temperature_k:.3f} K\n"
        f"- 入口总压：{inlet_pressure_pa:.3f} Pa\n"
        f"- 出口静压：{outlet_pressure_pa:.3f} Pa\n"
        f"- 转速：{rotation_speed_rpm:.0f} rpm\n"
        f"- 并行核数：{cores}\n"
        f"- 边界来源：{source_text}\n\n"
        "确认正确后请回复“确认执行”；如不启动，请回复“取消”。"
    )


def _pending_action_starts_cfd(pending_action: Mapping[str, Any]) -> bool:
    queue = pending_action.get("task_queue") or []
    if not queue:
        return False
    task_id = queue[0]
    return (
        task_base_type(str(task_id)) == "simulate"
        and (pending_action.get("task_subtypes") or {}).get(task_id) == "cfd"
    )


def _parse_pending_cfd_solver_updates(text: str) -> tuple[dict[str, int], str | None]:
    """Parse deterministic solver-control edits while the CFD gate is open."""

    patterns = {
        "max_iterations": (
            r"(?:最大\s*)?(?:仿真|求解|迭代)\s*(?:轮数|次数|步数|轮|次)?"
            r"\s*(?:设(?:置)?|改|调整)?\s*(?:为|成|到|=|：|:)?\s*(-?\d+)",
            r"(-?\d+)\s*(?:轮|次迭代)",
        ),
        "partitions": (
            r"(?:并行\s*)?(?:核数|核心数|进程数|分区数)"
            r"\s*(?:设(?:置)?|改|调整)?\s*(?:为|成|到|=|：|:)?\s*(-?\d+)",
            r"(?:用|使用)?\s*(-?\d+)\s*(?:个)?\s*(?:核|核心)",
        ),
    }
    limits = {
        "max_iterations": (1, 1_000_000, "最大迭代轮数"),
        "partitions": (1, 256, "并行核数"),
    }
    updates: dict[str, int] = {}
    for field, field_patterns in patterns.items():
        match = next(
            (
                candidate
                for pattern in field_patterns
                if (candidate := re.search(pattern, text, re.IGNORECASE)) is not None
            ),
            None,
        )
        if match is None:
            continue
        value = int(match.group(1))
        minimum, maximum, label = limits[field]
        if not minimum <= value <= maximum:
            return {}, f"{label}必须在 {minimum} 到 {maximum} 之间。"
        updates[field] = value
    return updates, None


def _keep_pending_cfd_confirmation(
    state: MultiAgentState,
    pending_action: Mapping[str, Any],
    question: str,
) -> MultiAgentState:
    state["pending_action"] = dict(pending_action)
    state["waiting_for_user"] = True
    state["user_question"] = question
    state["pending_agent"] = AgentNames.COORDINATOR
    state["pending_interaction"] = {
        "kind": "expert_followup",
        "agent": AgentNames.COORDINATOR,
        "question": question,
        "source_turn_id": state.get("turn_id"),
    }
    state["target_agent"] = None
    state["current_agent"] = AgentNames.COORDINATOR
    state["final_result"] = None
    state["next_action"] = EdgeConditions.TO_END
    state.setdefault("messages", []).append(AIMessage(content=question))
    return state


def _request_cfd_boundary_confirmation(
    state: MultiAgentState,
    task_id: str,
) -> bool:
    """Create a durable confirmation gate before any compressor CFD dispatch."""

    if task_base_type(task_id) != "simulate":
        return False
    if (state.get("task_subtypes") or {}).get(task_id) != "cfd":
        return False

    selected = _selected_schemes_for_task(state, task_id)
    queue = list(state.get("task_queue") or [])
    try:
        start_index = queue.index(task_id)
    except ValueError:
        remaining_queue = [task_id]
    else:
        remaining_queue = queue[start_index:]
    contexts = state.get("task_contexts") or {}
    subtypes = state.get("task_subtypes") or {}
    conditions = state.get("task_conditions") or {}
    raw_action = {
        "kind": "execute_task_plan",
        "task_queue": remaining_queue,
        "task_contexts": {
            item: str(contexts.get(item) or state.get("user_input") or "")
            for item in remaining_queue
        },
        "task_subtypes": {
            item: str(subtypes[item]) for item in remaining_queue if subtypes.get(item)
        },
        "task_conditions": {
            item: conditions[item] for item in remaining_queue if conditions.get(item)
        },
        "selected_scheme_indices": selected,
        "source_turn_id": state.get("turn_id"),
    }
    pending_action = normalize_pending_action(raw_action)
    if pending_action is None:
        raise RuntimeError("压气机 CFD 边界确认计划无法标准化")

    # The current compressor service accepts the outlet boundary through the
    # session CFD configuration. Synchronize the inherited overall value before
    # displaying it so confirmation and execution use the same pressure.
    component_state = state.get("component_state") or {}
    inherited = component_state.get("overall_simulation_boundaries") or {}
    controls = component_state.get("overall_simulation_controls") or {}
    config_updates = {
        "partitions": int(
            controls.get("cores")
            or _configured_positive_int("ENGINE_AGENT_CFX_SOLVE_PARTITIONS", 20)
        ),
        "max_iterations": int(
            controls.get("iterations")
            or _configured_positive_int("ENGINE_AGENT_CFX_MAX_ITERATIONS", 30)
        ),
    }
    outlet_pressure_pa = inherited.get("outlet_static_pressure_pa")
    if outlet_pressure_pa is not None:
        config_updates["outlet_pressure"] = float(outlet_pressure_pa) / 101325.0
    try:
        get_memory().update_simulation_config("cfd", config_updates)
    except (TypeError, ValueError, AttributeError):
        pass

    if state.get("full_access_mode"):
        state["pending_action"] = None
        state["pending_agent"] = None
        state["pending_interaction"] = None
        state["waiting_for_user"] = False
        state["user_question"] = None
        return False

    question = _cfd_boundary_confirmation_message(state, selected)
    state["pending_action"] = pending_action
    state["waiting_for_user"] = True
    state["user_question"] = question
    state["pending_agent"] = AgentNames.COORDINATOR
    state["pending_interaction"] = {
        "kind": "expert_followup",
        "agent": AgentNames.COORDINATOR,
        "question": question,
        "source_turn_id": state.get("turn_id"),
    }
    state["final_result"] = None
    state["next_action"] = EdgeConditions.TO_END
    state["target_agent"] = None
    state["current_agent"] = AgentNames.COORDINATOR
    state.setdefault("messages", []).append(AIMessage(content=question))
    return True


def _latest_assistant_text(memory: Any) -> str:
    try:
        history = memory.snapshot().get("conversation_history", ())
    except Exception:
        return ""
    for item in reversed(history):
        if isinstance(item, Mapping) and item.get("role") == "assistant":
            content = item.get("content")
            return content if isinstance(content, str) else ""
    return ""


def _build_plan_announcement(state, task_queue, task_contexts, thinking, has_conditional, lang):
    """
    构建结构化的任务规划公告消息，展示智能体调用计划。

    返回: (message_str, thinking_type_str)
    """
    task_to_agent_key = {
        "design": "agent_design_expert",
        "evaluate": "agent_evaluation_expert",
        "visualize": "agent_visualization_expert",
        "optimize": "agent_optimization_expert",
        "simulate": "agent_simulation_expert",
        "chat": "agent_chat_expert",
    }
    task_name_keys = {
        "design": "task_name_design",
        "evaluate": "task_name_evaluate",
        "visualize": "task_name_visualize",
        "optimize": "task_name_optimize",
        "simulate": "task_name_simulate",
        "chat": "task_name_chat",
    }
    capability_keys = {
        "design": "agent_capability_design",
        "evaluate": "agent_capability_evaluation",
        "visualize": "agent_capability_visualization",
        "optimize": "agent_capability_optimization",
        "simulate": "agent_capability_simulation",
        "chat": "agent_capability_chat",
    }

    reason = thinking if thinking else ""

    # 标准化任务键（去掉 _1, _2 后缀）
    base_tasks = [re.sub(r"_\d+$", "", t) for t in task_queue]

    if len(base_tasks) == 1:
        # --- 单任务规划 ---
        task_key = base_tasks[0]
        agent_name = get_msg(task_to_agent_key.get(task_key, "agent_chat_expert"), lang)
        task_name = task_display_name(state, task_queue[0], lang)
        capability = get_msg(capability_keys.get(task_key, "agent_capability_chat"), lang)
        if not reason:
            reason = capability
        msg = get_msg("thinking_plan_single", lang, agent=agent_name, task=task_name, reason=reason)
        return msg, "plan"

    else:
        # --- 多任务规划（顺序 / 条件分支）---
        # 构建工作流箭头：① 设计专家（叶片设计） → ② 评估专家（性能评估） → ...
        circled_digits = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
        workflow_parts = []
        for i, (task_id, tk) in enumerate(zip(task_queue, base_tasks)):
            agent_name = get_msg(task_to_agent_key.get(tk, "agent_chat_expert"), lang)
            task_name = task_display_name(state, task_id, lang)
            num_icon = circled_digits[i] if i < len(circled_digits) else str(i + 1)
            workflow_parts.append(f"{num_icon} **{agent_name}**（{task_name}）")
        workflow_str = "  →  ".join(workflow_parts)

        if has_conditional:
            conditions = reason if reason else ""
            msg = get_msg(
                "thinking_plan_conditional",
                lang,
                workflow=workflow_str,
                conditions=conditions,
                reason=reason,
            )
        else:
            msg = get_msg("thinking_plan_sequential", lang, workflow=workflow_str, reason=reason)
        return msg, "plan"


def coordinator_node(state: MultiAgentState) -> MultiAgentState:
    """
    协调者Agent - 增强版

    新增能力：
    1. 多任务序列解析
    2. 智能意图判断（使用已有结果 vs 新任务）
    3. 任务结果传递

    职责：
    1. 解析任务序列（单任务/多任务）
    2. 分析用户意图类型（新任务/继续/使用已有结果）
    3. 分配任务给专家或调度器
    """

    print(f"\n{'=' * 60}")
    print(f"[Coordinator] 开始分析用户需求...")
    print(f"{'=' * 60}")

    user_input = state.get("user_input", "")

    # ==================== 记录用户输入到记忆（除非是chat智能体会处理的情况）====================
    # 注意：chat_expert_node 也会记录用户输入，但只有当路由到chat时才会执行
    # 对于任务型请求（design/evaluate/optimize/visualize），需要在这里记录
    memory = get_memory()
    # 这里不记录用户输入，因为 chat_expert_node 和其他智能体会在需要时记录
    # 但我们记录协调者的决策

    # ==================== 初始化新增字段 ====================
    if state.get("component_id") is None:
        state["component_id"] = "compressor"
    if state.get("component_state") is None:
        state["component_state"] = {}
    if state.get("task_results") is None:
        state["task_results"] = {}
    if state.get("task_mode") is None:
        state["task_mode"] = "single"
    if state.get("task_queue") is None:
        state["task_queue"] = []
    if state.get("current_task_index") is None:
        state["current_task_index"] = 0
    if state.get("awaiting_confirmation") is None:
        state["awaiting_confirmation"] = False
    if state.get("task_contexts") is None:
        state["task_contexts"] = {}
    if state.get("task_subtypes") is None:
        state["task_subtypes"] = {}
    if state.get("task_conditions") is None:
        state["task_conditions"] = {}
    if state.get("task_parameters") is None:
        state["task_parameters"] = {}
    if state.get("_task_dispatches") is None:
        state["_task_dispatches"] = []

    if state.get("task_queue"):
        legacy_plan = {
            "task_queue": list(state.get("task_queue") or []),
            "task_contexts": dict(state.get("task_contexts") or {}),
            "task_subtypes": dict(state.get("task_subtypes") or {}),
            "task_conditions": dict(state.get("task_conditions") or {}),
            "task_parameters": dict(state.get("task_parameters") or {}),
        }
        normalize_task_state(state)
        normalized_plan = {
            "task_queue": list(state.get("task_queue") or []),
            "task_contexts": dict(state.get("task_contexts") or {}),
            "task_subtypes": dict(state.get("task_subtypes") or {}),
            "task_conditions": dict(state.get("task_conditions") or {}),
            "task_parameters": dict(state.get("task_parameters") or {}),
        }
        if normalized_plan != legacy_plan:
            _emit_task_plan_normalized(state, "legacy_checkpoint")

    # A span-contour request is an explicit read-only action on an existing .res
    # file. It supersedes a stale CFD confirmation/acceptance gate from a prior
    # turn and must never be interpreted as permission to launch that pending solve.
    if is_b2b_postprocess_request(user_input):
        state["pending_action"] = None
        state["pending_cfd_acceptance"] = None
        state["pending_agent"] = None
        state["pending_interaction"] = None
        state["pending_condition"] = None
        state["pending_task_decision"] = None
        state["waiting_for_user"] = False
        state["user_question"] = None
        state["task_queue"] = []
        state["task_contexts"] = {}
        state["task_subtypes"] = {}
        state["task_conditions"] = {}
        state["task_parameters"] = {}
        state["current_task_index"] = 0

    cfd_acceptance_decision = normalize_cfd_acceptance_decision(state.get("pending_cfd_acceptance"))
    if state.get("pending_cfd_acceptance") is not None and cfd_acceptance_decision is None:
        state["pending_cfd_acceptance"] = None
    if cfd_acceptance_decision is not None:
        acceptance_reply = classify_cfd_acceptance_reply(user_input)
        if acceptance_reply in {"structural", "optimize"}:
            selected_action = cfd_acceptance_decision[f"{acceptance_reply}_action"]
            state = restore_pending_plan(state, selected_action)
            state["pending_cfd_acceptance"] = None
            state["original_user_input"] = state.get("original_user_input") or next(
                iter((state.get("task_contexts") or {}).values()),
                user_input,
            )
            _emit_task_plan_normalized(state, f"cfd_acceptance_{acceptance_reply}")
            task_id = state["task_queue"][0]
            _dispatch_task_instance(
                state,
                task_id,
                decision=f"cfd_acceptance_{acceptance_reply}",
            )
            log_collaboration(
                state,
                AgentNames.COORDINATOR,
                state["target_agent"],
                (
                    "用户选择忽略 CFD 性能未达标并继续结构强度校核"
                    if acceptance_reply == "structural"
                    else "用户选择返回优化并在优化后重新执行 CFD 性能校核"
                ),
                {
                    "task_id": task_id,
                    "schemes": cfd_acceptance_decision["scheme_indices"],
                },
            )
            return state
        if acceptance_reply == "cancel":
            state["pending_cfd_acceptance"] = None
            state["pending_agent"] = None
            state["pending_interaction"] = None
            state["waiting_for_user"] = False
            state["user_question"] = None
            state["task_queue"] = []
            state["task_contexts"] = {}
            state["task_subtypes"] = {}
            state["task_conditions"] = {}
            state["task_parameters"] = {}
            state["_characteristic_followup_context"] = None
            state["current_task_index"] = 0
            state["target_agent"] = None
            state["current_agent"] = AgentNames.COORDINATOR
            state["final_result"] = "已取消 CFD 性能校核后的待执行任务。"
            state["next_action"] = EdgeConditions.TO_END
            state.setdefault("messages", []).append(AIMessage(content=state["final_result"]))
            return state

        question = cfd_acceptance_decision["question"]
        state["pending_cfd_acceptance"] = cfd_acceptance_decision
        state["waiting_for_user"] = True
        state["user_question"] = question
        state["pending_agent"] = AgentNames.COORDINATOR
        state["final_result"] = None
        state.setdefault("messages", []).append(AIMessage(content=question))
        return state

    # Structured pending actions always take precedence over planner and pending-agent LLMs.
    pending_action = normalize_pending_action(state.get("pending_action"))
    if state.get("pending_action") is not None and pending_action is None:
        state["pending_action"] = None
    pending_reply = classify_pending_reply(user_input)
    legacy_inference: Mapping[str, Any] | None = None
    if pending_action is None and pending_reply == "confirm":
        legacy_inference = infer_legacy_pending_actions(
            _latest_assistant_text(memory),
            source_turn_id=state.get("turn_id"),
            require_confirmation=True,
        )
        if legacy_inference.get("status") == "unique":
            pending_action = legacy_inference["actions"][0]
            state["pending_action"] = pending_action
        elif legacy_inference.get("status") == "ambiguous":
            question = (
                "上一条回复中包含多个可执行动作，不能根据简短确认自动选择。"
                "请明确指定要执行的任务（例如 CFD 仿真或结构强度校核）。"
            )
            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.COORDINATOR
            state["final_result"] = None
            state.setdefault("messages", []).append(AIMessage(content=question))
            return state

    if pending_action is not None:
        if _pending_action_starts_cfd(pending_action):
            config_updates, config_error = _parse_pending_cfd_solver_updates(user_input)
            if config_error is not None:
                question = f"⚠️ {config_error}\n\n" + _cfd_boundary_confirmation_message(
                    state,
                    list(pending_action.get("selected_scheme_indices") or []),
                )
                return _keep_pending_cfd_confirmation(state, pending_action, question)
            if config_updates:
                update_result = memory.update_simulation_config("cfd", config_updates)
                try:
                    saved_config = memory.get_simulation_config("cfd")
                except (AttributeError, TypeError, ValueError):
                    saved_config = {}
                settings_saved = all(
                    saved_config.get(field) == value for field, value in config_updates.items()
                )
                if not update_result.get("success") and not settings_saved:
                    question = (
                        "⚠️ 求解设置未能保存，请重新输入。\n\n"
                        + _cfd_boundary_confirmation_message(
                            state,
                            list(pending_action.get("selected_scheme_indices") or []),
                        )
                    )
                    return _keep_pending_cfd_confirmation(state, pending_action, question)

                component_state = dict(state.get("component_state") or {})
                controls = dict(component_state.get("overall_simulation_controls") or {})
                if "partitions" in config_updates:
                    controls["cores"] = config_updates["partitions"]
                if "max_iterations" in config_updates:
                    controls["iterations"] = config_updates["max_iterations"]
                component_state["overall_simulation_controls"] = controls
                state["component_state"] = component_state
                changed = "，".join(
                    (f"并行核数={value}" if field == "partitions" else f"最大迭代轮数={value}")
                    for field, value in config_updates.items()
                )
                question = (
                    f"✅ 已确认求解设置：{changed}。尚未启动求解。\n\n"
                    + _cfd_boundary_confirmation_message(
                        state,
                        list(pending_action.get("selected_scheme_indices") or []),
                    )
                )
                return _keep_pending_cfd_confirmation(state, pending_action, question)
        if pending_reply == "confirm":
            state = restore_pending_plan(state, pending_action)
            state["original_user_input"] = state.get("original_user_input") or next(
                iter((state.get("task_contexts") or {}).values()),
                user_input,
            )
            state["pending_condition"] = None
            state["pending_task_decision"] = None
            _emit_task_plan_normalized(state, "pending_action")
            task_id = state["task_queue"][0]
            _dispatch_task_instance(state, task_id, decision="confirmed_execute")
            log_collaboration(
                state,
                AgentNames.COORDINATOR,
                state["target_agent"],
                "用户确认后分派结构化待执行任务",
                {"task_id": task_id, "subtype": (state.get("task_subtypes") or {}).get(task_id)},
            )
            return state
        if pending_reply == "reject":
            state["pending_action"] = None
            state["pending_condition"] = None
            state["pending_task_decision"] = None
            state["pending_agent"] = None
            state["pending_interaction"] = None
            state["waiting_for_user"] = False
            state["user_question"] = None
            state["task_queue"] = []
            state["task_contexts"] = {}
            state["task_subtypes"] = {}
            state["task_conditions"] = {}
            state["task_parameters"] = {}
            state["_characteristic_followup_context"] = None
            state["current_task_index"] = 0
            state["target_agent"] = None
            state["current_agent"] = AgentNames.COORDINATOR
            state["final_result"] = "已取消待执行任务。"
            state["next_action"] = EdgeConditions.TO_END
            state.setdefault("messages", []).append(AIMessage(content=state["final_result"]))
            return state
        if pending_reply == "switch":
            state["pending_action"] = None
            state["pending_condition"] = None
            state["pending_task_decision"] = None
            state["pending_agent"] = None
            state["pending_interaction"] = None
            state["waiting_for_user"] = False
            state["user_question"] = None
            state["task_queue"] = []
            state["task_contexts"] = {}
            state["task_subtypes"] = {}
            state["task_conditions"] = {}
            state["task_parameters"] = {}
            state["_characteristic_followup_context"] = None
            state["task_mode"] = "single"
            state["current_task_index"] = 0
            state["next_action"] = None
            state["target_agent"] = None
            state["final_result"] = None
        else:
            question = format_pending_confirmation(
                pending_action,
                language="en" if get_lang_from_state(state) == "en" else "zh",
            )
            state["pending_action"] = pending_action
            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.COORDINATOR
            state["final_result"] = None
            state.setdefault("messages", []).append(AIMessage(content=question))
            return state
    elif state.get("pending_agent") == AgentNames.COORDINATOR:
        state["pending_agent"] = None
        state["pending_interaction"] = None

    # ==================== 【调度功能】处理多任务序列的继续执行 ====================
    # 当专家完成任务后返回协调者，协调者检查是否需要继续执行下一个任务
    if state.get("next_action") == "to_coordinator" and state.get("task_mode") == "sequential":
        task_queue = state.get("task_queue", [])
        current_index = state.get("current_task_index", 0)

        print(f"\n{'=' * 60}")
        print(f"[Coordinator] 多任务调度：专家返回，检验任务队列...")
        print(f"{'=' * 60}")
        print(f"[Coordinator] 任务队列: {task_queue}, 当前索引: {current_index}")

        # 清除 next_action，避免循环
        state["next_action"] = None

        # ==================== 【关键改进】验证并改写任务队列 ====================
        # 根据前序任务结果，动态调整后续任务描述
        completed_task = task_queue[current_index - 1] if current_index > 0 else None
        if completed_task:
            completed_task_base = re.sub(r"_\d+$", "", completed_task)
            state = verify_and_rewrite_tasks(state, completed_task_base)
            if state.get("waiting_for_user"):
                return state
            # 重新获取索引（可能被跳过了某些任务）
            current_index = state.get("current_task_index", 0)

        # 检查是否所有任务都已完成
        if current_index >= len(task_queue):
            print(f"[Coordinator] 所有任务已完成")

            incomplete_simulations = [
                task_id
                for task_id in task_queue
                if task_base_type(task_id) == "simulate"
                and not task_result_contract.simulation_result_is_complete(state, task_id)
            ]

            # 汇总所有任务结果
            summary = (
                "⚠️ **任务序列已结束，但部分仿真未通过完成校验**\n\n"
                if incomplete_simulations
                else "✅ **所有任务已完成**\n\n"
            )

            results = state.get("task_results", {})
            if results.get("chat"):
                summary += "💬 **知识问答**: 已回答\n"
            if results.get("design"):
                summary += "📐 **设计结果**: 已生成22维参数\n"
            if results.get("evaluate"):
                summary += "📊 **评估结果**: 性能已评估\n"
            if results.get("visualize"):
                summary += "🎨 **可视化结果**: 图片已生成\n"
            if results.get("optimize"):
                summary += "🔧 **优化结果**: 设计已优化\n"
            for task_id in task_queue:
                if task_base_type(task_id) != "simulate":
                    continue
                task_name = task_display_name(state, task_id)
                if task_result_contract.simulation_result_is_complete(state, task_id):
                    summary += f"🧪 **{task_name}**: 已完成\n"
                else:
                    summary += f"⚠️ **{task_name}**: 未通过完成校验\n"

            state["final_result"] = summary
            state["messages"].append(AIMessage(content=summary))
            state["next_action"] = EdgeConditions.TO_END

            # 【关键修复】清除 target_agent，避免路由错误
            state["target_agent"] = None
            state["current_agent"] = None

            return state

        # 获取当前任务
        current_task = task_queue[current_index]
        base_task = task_base_type(current_task)
        print(f"[Coordinator] 调度任务: {current_task} ({current_index + 1}/{len(task_queue)})")

        # 检查依赖：评估、可视化和优化需要设计结果
        if base_task in ["evaluate", "visualize", "optimize"]:
            has_design = (
                state.get("design_params") is not None
                or state.get("task_results", {}).get("design") is not None
            )

            if not has_design and "design" not in [
                task_base_type(item) for item in task_queue[:current_index]
            ]:
                # 没有设计结果，需要先设计
                print(f"[Coordinator] {current_task} 缺少设计结果")

                task_name = {"evaluate": "性能评估", "visualize": "可视化", "optimize": "优化"}[
                    base_task
                ]
                question = f"⚠️ {task_name}需要叶片参数，但没有可用的设计结果。\n\n"
                question += "请先提供参数或执行设计任务。"

                state["waiting_for_user"] = True
                state["user_question"] = question
                state["messages"].append(AIMessage(content=question))

                return state

            # 如果有设计结果，且用户没有明确要求新任务，才自动使用已有结果
            if has_design and state.get("use_existing_result") is None:
                state["use_existing_result"] = True
                print(f"[Coordinator] 自动使用已有设计结果")

            # 保障：将 task_results 中的设计结果同步到 design_params
            # 确保后续专家节点能从标准字段中读取
            if has_design and state.get("design_params") is None:
                design_result = state.get("task_results", {}).get("design")
                if design_result:
                    state["design_params"] = design_result
                    print(f"[Coordinator] 自动同步 task_results.design → design_params")

        # 优化任务检查评估结果
        if base_task == "optimize":
            has_eval = (
                state.get("evaluation_results") is not None
                or state.get("task_results", {}).get("evaluate") is not None
            )
            if not has_eval:
                print(f"[Coordinator] 优化任务将自动评估初始设计")

        if base_task not in _TASK_TO_AGENT:
            print(
                f"[Coordinator] 未知任务类型: {current_task}（base: {base_task}），分派到闲聊专家"
            )
        if _request_cfd_boundary_confirmation(state, current_task):
            return state
        _dispatch_task_instance(state, current_task)

        lang = get_lang_from_state(state)
        log_collaboration(
            state,
            from_agent=AgentNames.COORDINATOR,
            to_agent=state["target_agent"],
            action=get_msg(
                "log_dispatch_task_n", lang, current=current_index + 1, total=len(task_queue)
            ),
            details={
                "task": current_task,
                "subtype": (state.get("task_subtypes") or {}).get(current_task),
            },
        )

        return state

    # ==================== 处理确认使用已有结果的回复 ====================
    if state.get("awaiting_confirmation"):
        print(f"[Coordinator] 检测到正在等待用户确认是否使用已有结果")

        user_lower = user_input.lower().strip()

        # 判断用户选择
        if user_lower in ["1", "是", "对", "好的", "直接用", "使用已有", "用刚才的"]:
            # 用户选择使用已有结果
            state["use_existing_result"] = True
            state["awaiting_confirmation"] = False
            # 记录并立即清除结构化确认交互，避免回复 "1" 被二次解释为方案 1。
            state["pending_interaction"] = {
                "kind": "use_existing_confirmation",
                "agent": state.get("pending_agent"),
                "question": state.get("user_question"),
                "source_turn_id": state.get("turn_id"),
            }
            print(f"[Coordinator] 用户确认使用已有结果")

            # 路由到之前记录的目标任务
            pending_task = state.get("pending_agent")
            if pending_task == AgentNames.EVALUATION_EXPERT:
                task_id = (state.get("task_queue") or ["evaluate"])[
                    int(state.get("current_task_index", 0) or 0)
                ]
                state["pending_interaction"] = None
                state["pending_agent"] = None
                state["user_question"] = None
                _dispatch_task_instance(state, task_id, decision="use_existing")
                return state
            elif pending_task == AgentNames.VISUALIZATION_EXPERT:
                task_id = (state.get("task_queue") or ["visualize"])[
                    int(state.get("current_task_index", 0) or 0)
                ]
                state["pending_interaction"] = None
                state["pending_agent"] = None
                state["user_question"] = None
                _dispatch_task_instance(state, task_id, decision="use_existing")
                return state

        elif user_lower in ["2", "否", "不", "新的", "重新输入", "我自己提供"]:
            # 用户选择新输入
            state["use_existing_result"] = False
            state["awaiting_confirmation"] = False
            state["partial_blade_params"] = {}  # 清空累积参数
            print(f"[Coordinator] 用户选择新输入参数")

            pending_task = state.get("pending_agent")
            if pending_task == AgentNames.EVALUATION_EXPERT:
                task_id = (state.get("task_queue") or ["evaluate"])[
                    int(state.get("current_task_index", 0) or 0)
                ]
                state["pending_interaction"] = None
                state["pending_agent"] = None
                state["user_question"] = None
                _dispatch_task_instance(state, task_id, decision="new_input")
                return state
            elif pending_task == AgentNames.VISUALIZATION_EXPERT:
                task_id = (state.get("task_queue") or ["visualize"])[
                    int(state.get("current_task_index", 0) or 0)
                ]
                state["pending_interaction"] = None
                state["pending_agent"] = None
                state["user_question"] = None
                _dispatch_task_instance(state, task_id, decision="new_input")
                return state

        else:
            # 用户回复不明确，再次询问
            question = (
                "抱歉，我没有理解您的选择。请回复：\n1️⃣ - 使用刚才的设计结果\n2️⃣ - 提供新的参数"
            )
            state["user_question"] = question
            state["waiting_for_user"] = True
            state["messages"].append(AIMessage(content=question))
            return state

    # ==================== 检查是否是恢复状态（参数补充）====================
    pending_agent = state.get("pending_agent")
    if pending_agent and not state.get("awaiting_confirmation"):
        print(f"[Coordinator] 检测到恢复状态（之前等待的Agent: {pending_agent}）")

        try:
            planning_mode = normalize_planning_mode(state.get("planning_mode"))
            state["planning_mode"] = planning_mode
            pending_interaction = state.get("pending_interaction")
            original_question = (
                (
                    pending_interaction.get("question")
                    if isinstance(pending_interaction, Mapping)
                    else None
                )
                or state.get("user_question")
                or "（未记录）"
            )

            if planning_mode == "deep":
                llm = create_llm(
                    temperature=0.1,
                    timeout_seconds=20.0,
                    max_retries=0,
                    max_tokens=384,
                )
                task_switch_prompt = f"""你是叶片设计系统的对话流程控制助手。

原问题：{original_question}
当前专家：{pending_agent}
用户回复：{user_input}

请判断用户是在回答问题（继续当前任务），还是想切换到别的任务。

判断逻辑：
- 简短回复如"第二个"、"前两个"、"15"、"好的" → 通常是回答问题
- 描述新任务如"帮我设计一个叶片"、"我想评估" → 可能是切换任务
- 放弃表达如"算了"、"不要了" → 切换任务

返回JSON：{{"is_task_switch": true/false, "reason": "简短理由"}}"""

                response = track_llm_call(
                    llm,
                    [HumanMessage(content=task_switch_prompt)],
                    "coordinator",
                    "task_switch",
                )
                result = extract_json_from_text(response.content)
            else:
                normalized_reply = user_input.casefold().strip()
                switches_task = bool(
                    re.search(
                        r"(?:帮我|请|我要|我想|改为|改成|转到|切换到|重新)"
                        r".{0,20}(?:设计|生成|评估|优化|可视化|仿真|模拟|求解|"
                        r"结构|特性线|后处理|查询|比较)|"
                        r"(?:不需要|不用了|跳过|取消|算了|不要了|不做了)",
                        normalized_reply,
                    )
                )
                result = {
                    "is_task_switch": switches_task,
                    "reason": "快速模式本地规则判断",
                }

            is_task_switch = False
            if result and isinstance(result.get("is_task_switch"), bool):
                # LLM JSON 中 is_task_switch 只接受真正的布尔值。
                is_task_switch = result["is_task_switch"]
                print(f"[Coordinator] 任务切换判断: {is_task_switch} - {result.get('reason', '')}")
            else:
                # 输出非法或缺失：默认继续原任务，保留 pending_agent/pending_interaction。
                print("[Coordinator] LLM任务切换判断输出非法，默认继续当前任务")

            if is_task_switch:
                # ==================== 检测是否是"拒绝当前任务"而非"切换到新任务" ====================
                decline_keywords = ["不需要", "不用了", "跳过", "取消", "算了", "不要了", "不做了"]
                user_input_lower = user_input.lower()
                is_decline = any(kw in user_input_lower for kw in decline_keywords)

                if is_decline:
                    print(f"[Coordinator] 用户拒绝当前任务，直接结束工作流")
                    state["pending_agent"] = None
                    state["pending_interaction"] = None
                    state["waiting_for_user"] = False
                    state["user_question"] = None

                    # 生成完成摘要
                    accumulated = state.get("accumulated_results", [])
                    if accumulated:
                        lang = get_lang_from_state(state)
                        summary = "✅ **任务已完成**（用户跳过后续步骤）\n\n"
                        summary += f"已完成 {len(accumulated)} 个步骤的结果已在上方显示。"
                        state["final_result"] = summary
                        state["messages"].append(AIMessage(content=summary))
                    else:
                        state["final_result"] = "已取消当前任务。"
                        state["messages"].append(AIMessage(content=state["final_result"]))

                    state["next_action"] = EdgeConditions.TO_END
                    state["target_agent"] = None
                    state["task_queue"] = []
                    state["task_contexts"] = {}
                    state["task_subtypes"] = {}
                    state["task_conditions"] = {}
                    state["task_parameters"] = {}
                    state["_characteristic_followup_context"] = None
                    state["task_mode"] = "single"
                    state["current_task_index"] = 0
                    return state

                print(f"[Coordinator] 用户想切换任务，清除恢复状态和多任务遗留状态")
                # 清除等待状态
                state["pending_agent"] = None
                state["pending_interaction"] = None
                state["partial_blade_params"] = {}
                state["performance_targets"] = {}
                state["waiting_for_user"] = False
                state["user_question"] = None

                # ✅ 清除多任务遗留状态（修复路由错误问题）
                state["next_action"] = None
                state["task_queue"] = []
                state["task_contexts"] = {}
                state["task_subtypes"] = {}
                state["task_conditions"] = {}
                state["task_parameters"] = {}
                state["_characteristic_followup_context"] = None
                state["task_mode"] = "single"
                state["current_task_index"] = 0
                state["accumulated_results"] = []
                state["optimization_config"] = None
                state["awaiting_confirmation"] = False

                # ✅ 【关键】任务切换时，清除原始用户输入
                state["original_user_input"] = None
                print(f"[Coordinator] 清除原始用户输入，准备使用新任务的 prompt")

                # 继续后续的正常意图识别流程
            else:
                print(f"[Coordinator] 用户继续当前任务，路由回 {pending_agent}")
                state["target_agent"] = pending_agent
                state["current_agent"] = pending_agent
                state["intent_type"] = "continue"

                # 【关键】不清除 pending_agent，让专家节点知道用户在回答问题
                # 专家节点会检查 pending_agent == self 来判断

                if pending_agent == AgentNames.DESIGN_EXPERT:
                    state["next_action"] = EdgeConditions.TO_DESIGN
                elif pending_agent == AgentNames.EVALUATION_EXPERT:
                    state["next_action"] = EdgeConditions.TO_EVALUATION
                elif pending_agent == AgentNames.VISUALIZATION_EXPERT:
                    state["next_action"] = EdgeConditions.TO_VISUALIZATION
                elif pending_agent == AgentNames.OPTIMIZATION_EXPERT:
                    state["next_action"] = EdgeConditions.TO_OPTIMIZATION
                elif pending_agent == AgentNames.SIMULATION_EXPERT:
                    state["next_action"] = EdgeConditions.TO_SIMULATION

                log_collaboration(
                    state,
                    AgentNames.COORDINATOR,
                    pending_agent,
                    "恢复到等待的Agent",
                    f"用户继续提供参数/方案",
                )
                return state

        except Exception as e:
            print(f"[Coordinator] 任务切换判断失败: {e}，默认继续当前任务")
            # 保留 pending_agent/pending_interaction，让专家节点仍能识别为反问回答。
            state["target_agent"] = pending_agent
            state["current_agent"] = pending_agent

            if pending_agent == AgentNames.DESIGN_EXPERT:
                state["next_action"] = EdgeConditions.TO_DESIGN
            elif pending_agent == AgentNames.EVALUATION_EXPERT:
                state["next_action"] = EdgeConditions.TO_EVALUATION
            elif pending_agent == AgentNames.VISUALIZATION_EXPERT:
                state["next_action"] = EdgeConditions.TO_VISUALIZATION
            elif pending_agent == AgentNames.SIMULATION_EXPERT:
                state["next_action"] = EdgeConditions.TO_SIMULATION

            return state

    # ==================== 正常意图识别流程（增强版）====================
    try:
        # ✅ 【关键】进入正常意图识别流程，说明这是一个新任务
        # 将当前用户输入设置为原始用户输入，用于后续任务（如优化）提取参数
        state["original_user_input"] = user_input
        print(f"[Coordinator] 设置原始用户输入: {user_input[:50]}...")

        # 获取语言设置
        lang = get_lang_from_state(state)

        # 推送思考过程：正在分析意图
        _send_thinking(get_msg("thinking_analyzing_intent", lang), "info")

        planning_mode = normalize_planning_mode(state.get("planning_mode"))
        state["planning_mode"] = planning_mode
        llm = (
            create_llm(
                timeout_seconds=120.0,
                max_retries=0,
                max_tokens=1024,
            )
            if planning_mode == "deep"
            else None
        )

        # 步骤1：解析任务序列（增强版：包含任务-参数分离）
        print(f"[Coordinator] 步骤1: 解析任务序列...")
        _send_thinking(get_msg("thinking_parsing_tasks", lang), "info")
        task_info = parse_task_sequence(user_input, llm, state)

        state["task_mode"] = task_info.get("mode", "single")
        state["task_queue"] = task_info.get("tasks", [])
        state["current_task_index"] = 0

        # 【增强】保存各任务对应的参数子句，供各专家使用
        state["task_contexts"] = task_info.get("task_contexts", {})
        state["task_subtypes"] = task_info.get("task_subtypes", {})
        state["task_conditions"] = task_info.get("task_conditions", {})
        state["task_parameters"] = task_info.get("task_parameters", {})
        state["_characteristic_followup_context"] = None
        normalize_task_state(state)
        _emit_task_plan_normalized(state, "planner")

        # 【关键修复】保存条件逻辑标记到 state，供后续 verify_and_rewrite_tasks 使用
        has_conditional = state.get("has_conditional_logic", False)
        state["has_conditional_logic"] = has_conditional  # 保存到 state！
        thinking = task_info.get("thinking", "")

        print(f"[Coordinator] 任务模式: {state['task_mode']}, 任务队列: {state['task_queue']}")
        if has_conditional:
            print(f"[Coordinator] 检测到条件逻辑，后续任务可能根据结果动态调整")
        if thinking:
            print(f"[Coordinator] 规划思考: {thinking[:100]}...")
        if state["task_contexts"]:
            print(f"[Coordinator] 任务参数分离:")
            for task_type, context in state["task_contexts"].items():
                print(
                    f"  {task_type}: {context[:50]}..."
                    if len(context) > 50
                    else f"  {task_type}: {context}"
                )

        # 推送思考过程：识别到的任务
        task_name_keys = {
            "design": "task_name_design",
            "evaluate": "task_name_evaluate",
            "visualize": "task_name_visualize",
            "optimize": "task_name_optimize",
            "simulate": "task_name_simulate",
            "chat": "task_name_chat",
        }
        if len(state["task_queue"]) == 1:
            # 单任务
            task_id = state["task_queue"][0]
            detected_task_name = task_display_name(state, task_id, lang)
            _send_thinking(
                get_msg("thinking_detected_single_task", lang, task=detected_task_name), "success"
            )
        elif len(state["task_queue"]) > 1:
            # 多任务序列
            task_names_list = []
            for t in state["task_queue"]:
                task_names_list.append(task_display_name(state, t, lang))
            tasks_str = " → ".join(task_names_list)
            _send_thinking(
                get_msg("thinking_detected_multi_tasks", lang, tasks=tasks_str), "success"
            )

        # 如果有条件逻辑，推送提示
        if has_conditional:
            _send_thinking(get_msg("thinking_conditional_check", lang), "info")

        # ==================== 推送任务规划公告 ====================
        plan_msg, plan_type = _build_plan_announcement(
            state,
            state["task_queue"],
            state.get("task_contexts", {}),
            thinking,
            has_conditional,
            lang,
        )
        mode_label = (
            ("Deep thinking" if planning_mode == "deep" else "Fast")
            if lang == "en"
            else ("深度思考" if planning_mode == "deep" else "快速")
        )
        plan_msg += (
            f"\n\n> Planning mode: **{mode_label}**"
            if lang == "en"
            else f"\n\n> 规划模式：**{mode_label}**"
        )
        _send_thinking(plan_msg, plan_type)

        # 步骤2：分析意图类型（是否使用已有结果）
        print(f"[Coordinator] 步骤2: 分析意图类型...")
        # Task planning already consumed the only LLM call in deep mode.  The
        # follow-up/new-task distinction is deterministic from state and text,
        # avoiding a second serial network request on every compressor turn.
        intent_info = analyze_intent_type(state, user_input, None)

        state["intent_type"] = intent_info.get("intent_type", "new")
        state["use_existing_result"] = intent_info.get("use_existing_result")

        print(
            f"[Coordinator] 意图类型: {state['intent_type']}, 使用已有结果: {state['use_existing_result']}"
        )

        # 初始计划与续调度共享同一条件判定入口。判定可能保持当前实例、
        # 跳过一个或多个实例，或因证据不足进入等待状态。
        state = verify_and_rewrite_tasks(state, "")
        if state.get("waiting_for_user"):
            return state

        current_index = int(state.get("current_task_index", 0) or 0)
        task_queue = state.get("task_queue", [])
        if current_index >= len(task_queue):
            if lang == "en":
                summary = (
                    "All conditional tasks in this plan were skipped based on "
                    "the available numeric evidence. No task was dispatched."
                )
            else:
                summary = "根据现有数值证据，计划中的条件任务均已跳过，未分派任何任务。"
            state["final_result"] = summary
            state.setdefault("messages", []).append(AIMessage(content=summary))
            state["next_action"] = EdgeConditions.TO_END
            state["target_agent"] = None
            state["current_agent"] = None
            return state

        # ==================== 处理多任务序列（调度功能已合并至协调者）====================
        if state["task_mode"] == "sequential" and len(state["task_queue"]) > 1:
            print(f"[Coordinator] 检测到多任务序列，启动调度")

            # 通知用户
            task_list = [
                task_display_name(state, task_id, lang)
                for task_id in state["task_queue"][current_index:]
            ]

            info_msg = f"📋 检测到多任务序列，将依次执行：\n"
            for i, task in enumerate(task_list, 1):
                info_msg += f"  {i}. {task}\n"
            info_msg += f"\n开始执行第 {current_index + 1} 个任务..."

            state["messages"].append(AIMessage(content=info_msg))

            # 从条件判定后的当前实例开始执行。
            first_task = state["task_queue"][current_index]

            if _request_cfd_boundary_confirmation(state, first_task):
                return state
            _dispatch_task_instance(state, first_task)

            lang = get_lang_from_state(state)
            log_collaboration(
                state,
                AgentNames.COORDINATOR,
                state["target_agent"],
                get_msg(
                    "log_start_multi_task",
                    lang,
                    current=current_index + 1,
                    total=len(state["task_queue"]),
                ),
                {
                    "tasks": state["task_queue"],
                    "subtypes": state.get("task_subtypes", {}),
                },
            )

            return state

        # ==================== 处理单任务（含智能意图判断）====================
        # 获取首个任务
        current_task = state["task_queue"][current_index]
        base_current_task = task_base_type(current_task)
        state["intent"] = base_current_task if base_current_task in _TASK_TO_AGENT else "chat"

        # 检查是否应该询问用户是否使用已有结果
        has_design_result = (
            state.get("design_params") is not None
            or state.get("task_results", {}).get("design") is not None
        )

        # 条件：有设计结果 + 当前任务是评估或可视化 + 意图类型可能使用已有结果
        if (
            has_design_result
            and base_current_task in ["evaluate", "visualize"]
            and state["intent_type"] in ["use_existing", "new"]
            and state["use_existing_result"] is None
        ):
            print(f"[Coordinator] 检测到可能使用已有设计结果，询问用户确认")

            question = f"""🔍 检测到您之前完成了叶片设计。

请问您想：
1️⃣ 对刚才的设计进行{'性能评估' if base_current_task == 'evaluate' else '3D可视化'}（回复 1）
2️⃣ 提供新的参数进行{'评估' if base_current_task == 'evaluate' else '可视化'}（回复 2）"""

            state["waiting_for_user"] = True
            state["awaiting_confirmation"] = True
            state["user_question"] = question
            state["pending_agent"] = (
                AgentNames.EVALUATION_EXPERT
                if base_current_task == "evaluate"
                else AgentNames.VISUALIZATION_EXPERT
            )
            state["messages"].append(AIMessage(content=question))

            return state

        # ==================== 正常路由逻辑（统一使用字典+标准化）====================
        single_task_routing = {
            "design": (AgentNames.DESIGN_EXPERT, "分派设计任务"),
            "evaluate": (AgentNames.EVALUATION_EXPERT, "分派评估任务"),
            "visualize": (AgentNames.VISUALIZATION_EXPERT, "分派可视化任务"),
            "optimize": (AgentNames.OPTIMIZATION_EXPERT, "分派优化任务"),
            "simulate": (
                AgentNames.SIMULATION_EXPERT,
                f"分派{task_display_name(state, current_task, lang)}任务",
            ),
            "chat": (AgentNames.CHAT_EXPERT, "分派知识询问/闲聊任务"),
        }

        # Agent 名称映射（用于思考过程显示）
        agent_name_keys = {
            AgentNames.DESIGN_EXPERT: "agent_design_expert",
            AgentNames.EVALUATION_EXPERT: "agent_evaluation_expert",
            AgentNames.VISUALIZATION_EXPERT: "agent_visualization_expert",
            AgentNames.OPTIMIZATION_EXPERT: "agent_optimization_expert",
            AgentNames.SIMULATION_EXPERT: "agent_simulation_expert",
            AgentNames.CHAT_EXPERT: "agent_chat_expert",
        }

        if base_current_task in single_task_routing:
            agent, action_desc = single_task_routing[base_current_task]
            if _request_cfd_boundary_confirmation(state, current_task):
                return state
            _dispatch_task_instance(state, current_task)
            log_collaboration(state, AgentNames.COORDINATOR, agent, action_desc, None)

            # 推送思考过程：正在分派给专家
            agent_display_name = get_msg(agent_name_keys.get(agent, "agent_chat_expert"), lang)
            _send_thinking(
                get_msg("thinking_dispatching_to", lang, agent=agent_display_name), "dispatch"
            )
        else:
            print(
                f"[Coordinator] 意图未知（{current_task} → base: {base_current_task}），分派给闲聊专家"
            )
            _dispatch_task_instance(state, current_task)
            log_collaboration(
                state,
                AgentNames.COORDINATOR,
                AgentNames.CHAT_EXPERT,
                "分派闲聊任务",
                {"user_input": user_input},
            )

            # 推送思考过程：分派给问答专家
            agent_display_name = get_msg("agent_chat_expert", lang)
            _send_thinking(
                get_msg("thinking_dispatching_to", lang, agent=agent_display_name), "dispatch"
            )

    except Exception as e:
        import traceback

        traceback.print_exc()
        print(f"[Coordinator] 错误: {str(e)}")

        error_msg = (
            f"❌ 处理您的请求时出错：{str(e)}\n\n"
            f"可能的原因：\n"
            f"1. API配置错误（请检查API Key和Base URL）\n"
            f"2. 网络连接问题\n"
            f"3. LLM服务暂时不可用\n\n"
            f"请稍后重试或检查配置。"
        )

        state["final_result"] = error_msg
        state["messages"].append(AIMessage(content=error_msg))
        state["error_message"] = f"协调者执行失败: {str(e)}"
        state["next_action"] = EdgeConditions.TO_END

    return state


__all__ = [
    "_build_plan_announcement",
    "coordinator_node",
]
