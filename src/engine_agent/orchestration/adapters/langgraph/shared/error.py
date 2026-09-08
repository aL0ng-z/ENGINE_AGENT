"""Workflow error expert."""

from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage

from engine_agent.orchestration.adapters.langgraph.state import EdgeConditions, MultiAgentState


def error_handler_node(state: MultiAgentState) -> MultiAgentState:
    """错误处理节点"""

    print(f"\n{'=' * 60}")
    print(f"[ErrorHandler] 处理错误...")
    print(f"{'=' * 60}")

    error_msg = state.get("error_message", "未知错误")

    state["final_result"] = f"❌ 执行出错：{error_msg}"
    state["messages"].append(AIMessage(content=state["final_result"]))
    state["next_action"] = EdgeConditions.TO_END

    return state


__all__ = [
    "error_handler_node",
]
