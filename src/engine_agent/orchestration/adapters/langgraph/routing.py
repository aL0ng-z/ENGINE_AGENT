"""LangGraph 路由函数（PLAN.md Phase 7，从 agents/workflow.py 原样下移）。

``route_from_coordinator``/``route_from_expert`` 只读 state 并返回路由结果；
决策逻辑（等待用户、错误优先、多任务继续调度）原样保留。
"""

from __future__ import annotations

from typing import Any, Mapping

from langgraph.graph import END

from engine_agent.orchestration.adapters.langgraph.state import AgentNames, EdgeConditions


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


__all__ = ["route_from_coordinator", "route_from_expert"]
