"""
LangGraph 多智能体工作流构建（增强版）
======================================

构建多Agent协作的状态图
调度功能已合并至协调者节点
"""

from langgraph.graph import StateGraph, END
from .state import MultiAgentState, AgentNames, EdgeConditions
from .compressor import (
    coordinator_node,
    design_expert_node,
    evaluation_expert_node,
    optimization_expert_node,
    simulation_expert_node,
    visualization_expert_node,
)
from .shared import chat_expert_node, error_handler_node
from .component_expert import (
    component_entry_node,
    component_expert_node,
    component_requirement_node,
    route_from_component_entry,
    unified_chat_expert_node,
)

# ==================== 路由函数（增强版）====================


def route_from_coordinator(state: MultiAgentState) -> str:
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


def route_from_expert(state: MultiAgentState) -> str:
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


# ==================== 工作流构建（增强版 - 调度功能已合并至协调者）====================


def build_multi_agent_workflow() -> StateGraph:
    """
     构建多智能体工作流（增强版 - 调度功能已合并至协调者）

     工作流结构：

     START → 总师智能体（component_entry，识别总体/部件）
               ↓
          总体/部件智能体
               ↓
        部件内 Coordinator（任务规划与调度）
               ↓
          {条件路由}
       ↙   ↓   ↓   ↘   ↘
    Design Eval Viz Opt Chat
       ↓   ↓   ↓   ↓    ↓
       ↘   ↓   ↓   ↓   ↙ (多任务时返回Coordinator继续调度)
           END END END

     特点：
     1. 总师智能体识别总体/部件意图并路由，不直接执行领域计算
     2. 总体/部件智能体负责本领域任务规划
     3. 部件内 Coordinator 分派任务并管理多任务调度
     4. 专家执行后可返回Coordinator（多任务序列）
     5. 未知意图由ChatExpert处理，并支持判断是否使用已有结果
    """

    # 创建状态图
    workflow = StateGraph(MultiAgentState)
    workflow.add_node("component_entry", component_entry_node)
    workflow.add_node("component_expert", component_expert_node)
    workflow.add_node("component_requirement_expert", component_requirement_node)
    workflow.add_node("unified_chat_expert", unified_chat_expert_node)

    # ============ 添加节点 ============

    # 主节点（含调度功能）
    workflow.add_node(AgentNames.COORDINATOR, coordinator_node)

    # 专家节点
    workflow.add_node(AgentNames.DESIGN_EXPERT, design_expert_node)
    workflow.add_node(AgentNames.EVALUATION_EXPERT, evaluation_expert_node)
    workflow.add_node(AgentNames.VISUALIZATION_EXPERT, visualization_expert_node)
    workflow.add_node(AgentNames.OPTIMIZATION_EXPERT, optimization_expert_node)
    workflow.add_node(AgentNames.SIMULATION_EXPERT, simulation_expert_node)  # CFD仿真专家
    workflow.add_node(AgentNames.CHAT_EXPERT, chat_expert_node)

    # 错误处理节点
    workflow.add_node("error_handler", error_handler_node)

    # ============ 设置入口 ============

    workflow.set_entry_point("component_entry")
    workflow.add_conditional_edges(
        "component_entry",
        route_from_component_entry,
        {
            "compressor": AgentNames.COORDINATOR,
            "component": "component_expert",
            "chat": "unified_chat_expert",
        },
    )
    workflow.add_edge("component_expert", END)
    workflow.add_edge("component_requirement_expert", END)
    workflow.add_edge("unified_chat_expert", END)

    # ============ 添加边 ============

    # 1. 协调者的条件路由
    workflow.add_conditional_edges(
        AgentNames.COORDINATOR,
        route_from_coordinator,
        {
            EdgeConditions.TO_DESIGN: AgentNames.DESIGN_EXPERT,
            EdgeConditions.TO_EVALUATION: AgentNames.EVALUATION_EXPERT,
            EdgeConditions.TO_VISUALIZATION: AgentNames.VISUALIZATION_EXPERT,
            EdgeConditions.TO_OPTIMIZATION: AgentNames.OPTIMIZATION_EXPERT,
            EdgeConditions.TO_SIMULATION: AgentNames.SIMULATION_EXPERT,  # CFD仿真专家
            EdgeConditions.TO_CHAT: AgentNames.CHAT_EXPERT,
            EdgeConditions.TO_ERROR: "error_handler",
            END: END,
        },
    )

    # 2. 设计专家 → END 或 返回协调者
    workflow.add_conditional_edges(
        AgentNames.DESIGN_EXPERT,
        route_from_expert,
        {
            EdgeConditions.TO_ERROR: "error_handler",
            "to_coordinator": AgentNames.COORDINATOR,  # 返回协调者继续调度
            END: END,
        },
    )

    # 3. 评估专家 → END 或 返回协调者
    workflow.add_conditional_edges(
        AgentNames.EVALUATION_EXPERT,
        route_from_expert,
        {
            EdgeConditions.TO_ERROR: "error_handler",
            "to_coordinator": AgentNames.COORDINATOR,
            END: END,
        },
    )

    # 4. 可视化专家 → END 或 返回协调者
    workflow.add_conditional_edges(
        AgentNames.VISUALIZATION_EXPERT,
        route_from_expert,
        {
            EdgeConditions.TO_ERROR: "error_handler",
            "to_coordinator": AgentNames.COORDINATOR,
            END: END,
        },
    )

    # 5. 优化专家 → END 或 返回协调者
    workflow.add_conditional_edges(
        AgentNames.OPTIMIZATION_EXPERT,
        route_from_expert,
        {
            EdgeConditions.TO_ERROR: "error_handler",
            "to_coordinator": AgentNames.COORDINATOR,
            END: END,
        },
    )

    # 6. 仿真专家 → END 或 返回协调者
    workflow.add_conditional_edges(
        AgentNames.SIMULATION_EXPERT,
        route_from_expert,
        {
            EdgeConditions.TO_ERROR: "error_handler",
            "to_coordinator": AgentNames.COORDINATOR,
            END: END,
        },
    )

    # 7. 闲聊专家 → END 或 返回协调者
    workflow.add_conditional_edges(
        AgentNames.CHAT_EXPERT,
        route_from_expert,
        {
            EdgeConditions.TO_ERROR: "error_handler",
            "to_coordinator": AgentNames.COORDINATOR,
            END: END,
        },
    )

    # 8. 错误处理 → END
    workflow.add_edge("error_handler", END)

    return workflow


def create_multi_agent_app():
    """
    创建可执行的多智能体应用

    返回：
        编译后的工作流
    """

    workflow = build_multi_agent_workflow()
    app = workflow.compile()

    return app


def visualize_multi_agent_workflow():
    """
    可视化多智能体工作流

    生成 Mermaid 图或 PNG 图
    """
    try:
        workflow = build_multi_agent_workflow()
        graph = workflow.compile()

        # 尝试生成图片
        try:
            from IPython.display import Image  # type: ignore[import-not-found]

            mermaid_png = graph.get_graph().draw_mermaid_png()

            with open("multi_agent_workflow.png", "wb") as f:
                f.write(mermaid_png)

            print("✅ 工作流图已保存到: multi_agent_workflow.png")

            return mermaid_png
        except:
            # 如果无法生成图片，打印文本描述
            print("工作流结构：")
            print("  START → Coordinator")
            print("            ↓")
            print("       {条件路由}")
            print("       ↙  ↓  ↘  ↘")
            print("  Design Eval Viz User")
            print("     ↓    ↓   ↓    ↓")
            print("  Coordinator ← ← ←")
            print("     ↓")
            print("    END")

    except Exception as e:
        print(f"可视化失败: {e}")


# ==================== 测试与调试 ====================

if __name__ == "__main__":
    print("=" * 60)
    print("LangGraph 多智能体工作流构建测试")
    print("=" * 60)

    # 测试1: 构建工作流
    print("\n1. 构建工作流图...")
    try:
        workflow = build_multi_agent_workflow()
        app = workflow.compile()
        print("✓ 工作流图构建成功")
    except Exception as e:
        print(f"✗ 工作流图构建失败: {e}")

    # 测试2: 可视化
    print("\n2. 可视化工作流...")
    visualize_multi_agent_workflow()

    print("\n" + "=" * 60)
    print("测试完成！")
    print("=" * 60)

    print("\n工作流说明：")
    print("-" * 60)
    print("节点列表：")
    print("  1. coordinator - 协调者（中心节点，含调度功能）")
    print("  2. design_expert - 设计专家")
    print("  3. evaluation_expert - 评估专家")
    print("  4. visualization_expert - 可视化专家")
    print("  5. optimization_expert - 优化专家")
    print("  6. simulation_expert - CFD仿真专家")
    print("  7. chat_expert - 闲聊专家")
    print("  8. error_handler - 错误处理")
    print("\n执行流程：")
    print("  用户输入 → 协调者分析/调度 → 分派专家 → 专家执行 → 返回协调者（多任务）→ 整合结果")
    print("\n特殊功能：")
    print("  - 多任务调度：协调者内置调度功能，支持顺序执行多任务")
    print("  - 反问用户：任何Agent可以触发等待用户回答")
    print("  - 暂停/恢复：用户回答后恢复到原Agent")
    print("  - Agent协作：通过协调者中转消息和调度")
    print("=" * 60)
