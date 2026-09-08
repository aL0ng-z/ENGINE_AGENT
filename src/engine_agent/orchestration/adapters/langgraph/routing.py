"""LangGraph 路由函数（PLAN.md Phase 7，从 agents/workflow.py / component_expert 原样下移）。

``route_from_coordinator``/``route_from_expert`` 只读 state 并返回路由结果；
决策逻辑（等待用户、错误优先、多任务继续调度）原样保留。总师意图路由
（``resolve_component_intent``/``is_unified_chat_query``/``route_from_component_entry``）
与只读意图识别（``is_component_requirement_query``/``is_explicit_*`` 等）原样下移，
``component_entry_node`` 调用这些路由函数。
"""

from __future__ import annotations
from engine_agent.orchestration.planning.intent_router import (
    is_explicit_component_execution_request,
    is_explicit_whole_engine_workflow,
    is_explicit_multi_component_workflow,
    detect_overall_action,
)

import re
from typing import Any, Mapping

from langgraph.graph import END

from engine_agent.orchestration.parsing.b2b import is_b2b_postprocess_request
from engine_agent.orchestration.adapters.langgraph.execution import (
    combustion_field_image_request,
)
from engine_agent.orchestration.adapters.langgraph.state import AgentNames, EdgeConditions
from engine_agent.orchestration.parsing.common import negates
from engine_agent.orchestration.planning.cross_component import ordered_explicit_components
from engine_agent.orchestration.planning.intent_router import (
    resolve_component_intent as _resolve_component_intent_impl,
)
from engine_agent.orchestration.planning.performance import (
    detect_overall_action as _detect_overall_action_impl,
)


def route_from_coordinator(state: Mapping[str, Any]) -> str:
    """
    从协调者路由（增强版 - 调度功能已合并）

    决策逻辑：
    1. 如果等待用户输入 → 结束（等待用户回答）
    2. 如果有错误 → 错误处理节点
    3. 如果指定了目标Agent → 路由到对应Agent
    4. 否则 → 结束
    """

    # 检查是否等待用户输入
    if state.get("waiting_for_user"):
        print(f"[Router] 协调者 → 结束（等待用户输入）")
        return END

    # 检查错误
    if state.get("error_message"):
        print(f"[Router] 协调者 → 错误处理")
        return EdgeConditions.TO_ERROR

    # 路由到目标Agent
    target_agent = state.get("target_agent")

    if target_agent == AgentNames.DESIGN_EXPERT:
        print(f"[Router] 协调者 → 设计专家")
        return EdgeConditions.TO_DESIGN

    elif target_agent == AgentNames.EVALUATION_EXPERT:
        print(f"[Router] 协调者 → 评估专家")
        return EdgeConditions.TO_EVALUATION

    elif target_agent == AgentNames.VISUALIZATION_EXPERT:
        print(f"[Router] 协调者 → 可视化专家")
        return EdgeConditions.TO_VISUALIZATION

    elif target_agent == AgentNames.OPTIMIZATION_EXPERT:
        print(f"[Router] 协调者 → 优化专家")
        return EdgeConditions.TO_OPTIMIZATION

    elif target_agent == AgentNames.SIMULATION_EXPERT:
        print(f"[Router] 协调者 → 仿真专家")
        return EdgeConditions.TO_SIMULATION

    elif target_agent == AgentNames.CHAT_EXPERT:
        print(f"[Router] 协调者 → 闲聊专家")
        return EdgeConditions.TO_CHAT

    else:
        # 默认结束
        print(f"[Router] 协调者 → 结束")
        return END


def route_from_expert(state: Mapping[str, Any]) -> str:
    """
    从专家Agent路由（增强版 - 调度功能已合并至协调者）

    决策逻辑：
    1. 如果等待用户输入 → 结束（等待用户回答）
    2. 如果需要继续调度（多任务序列）→ 返回协调者
    3. 如果next_action是TO_END → 结束
    4. 如果有错误 → 错误处理
    5. 否则 → 结束（专家完成即结束）
    """

    current_agent = state.get("current_agent", "unknown")

    # 检查是否等待用户输入
    if state.get("waiting_for_user"):
        print(f"[Router] {current_agent} → 结束（等待用户输入）")
        return END

    # 错误优先于 final_result/next_action。错误节点可能同时写入最终提示，
    # 若先检查 final_result 会把失败误路由成正常结束。
    if state.get("error_message"):
        print(f"[Router] {current_agent} → 错误处理")
        return EdgeConditions.TO_ERROR

    # 检查是否需要返回协调者继续调度（多任务序列）
    if state.get("next_action") == "to_coordinator":
        print(f"[Router] {current_agent} → 协调者（继续调度下一任务）")
        return "to_coordinator"

    # 检查next_action
    next_action = state.get("next_action")
    if next_action == EdgeConditions.TO_END or state.get("final_result"):
        print(f"[Router] {current_agent} → 结束")
        return END

    # 默认结束
    print(f"[Router] {current_agent} → 结束")
    return END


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


def has_pending_engineering_interaction(state: Mapping[str, Any]) -> bool:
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


def is_component_requirement_query(text: str, component_state: Mapping[str, Any] | None) -> bool:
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


def is_unified_chat_query(state: Mapping[str, Any]) -> bool:
    """Classify all read-only/result/knowledge turns into one chat task."""

    text = str(state.get("user_input") or "")
    component = str(state.get("component_id") or "compressor")
    component_state = state.get("component_state")
    if component == "combustion" and combustion_field_image_request(text):
        return False
    if is_component_requirement_query(
        text, component_state if isinstance(component_state, Mapping) else None
    ):
        return True
    if str(state.get("pending_agent") or "") == AgentNames.CHAT_EXPERT:
        return True
    if has_pending_engineering_interaction(state):
        return False
    if component == "performance":
        return detect_overall_action(
            text, component_state if isinstance(component_state, Mapping) else None
        ) in {"chat", "report", "status"}
    return not is_explicit_component_execution_request(text)


def route_from_component_entry(state: Mapping[str, Any]) -> str:
    if state.get("_unified_chat_query"):
        return "chat"
    return "compressor" if state.get("component_id", "compressor") == "compressor" else "component"


__all__ = [
    "detect_overall_action",
    "has_pending_engineering_interaction",
    "is_component_requirement_query",
    "is_explicit_component_execution_request",
    "is_explicit_multi_component_workflow",
    "is_explicit_whole_engine_workflow",
    "is_unified_chat_query",
    "resolve_component_intent",
    "route_from_component_entry",
    "route_from_coordinator",
    "route_from_expert",
]
