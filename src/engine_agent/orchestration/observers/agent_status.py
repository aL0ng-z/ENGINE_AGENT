"""Agent 消息与状态推送的旧实现（PLAN.md Phase 8 从 state 定义模块拆出）。

``create_agent_message`` / ``log_collaboration`` / ``push_agent_status`` 与
ContextVar 回调从 ``orchestration/adapters/langgraph/state`` 原样下移，保留
输出字典合同；``state.py`` 经 facade re-export 同一批符号。新用例侧的
``CollaborationRecorder`` / ``ProgressObserver`` 见同目录其余观察者。
``log_collaboration`` 的 ``state`` 形参注解从 ``MultiAgentState`` 放宽为
``MutableMapping[str, Any]``（TypedDict 兼容 MutableMapping，行为不变）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict

# ==================== 工具函数 ====================


def create_agent_message(
    from_agent: str, to_agent: str, message_type: str, content: Any
) -> Dict[str, Any]:
    """
    创建Agent间的标准消息

    参数：
        from_agent: 发送者Agent名称
        to_agent: 接收者Agent名称
        message_type: 消息类型（MessageType中的值）
        content: 消息内容

    返回：
        标准化的消息字典
    """
    from datetime import datetime

    return {
        "from": from_agent,
        "to": to_agent,
        "type": message_type,
        "content": content,
        "timestamp": datetime.now().isoformat(),
    }


def log_collaboration(
    state: MutableMapping[str, Any],
    from_agent: str,
    to_agent: str,
    action: str,
    details: Any = None,
) -> None:
    """
    记录Agent协作日志

    参数：
        state: 当前状态
        from_agent: 发起者
        to_agent: 目标者
        action: 动作描述
        details: 详细信息
    """
    from datetime import datetime

    if "collaboration_log" not in state:
        state["collaboration_log"] = []

    log_entry = {
        "from": from_agent,
        "to": to_agent,
        "action": action,
        "details": details,
        "timestamp": datetime.now().isoformat(),
    }

    state["collaboration_log"].append(log_entry)

    # ✅ 实时推送协作状态到前端
    push_agent_status(from_agent, to_agent, action, state)


# ==================== Agent 状态推送回调 ====================
AgentStatusCallback = Callable[[Dict[str, Any]], None]

_agent_status_callback: ContextVar[AgentStatusCallback | None] = ContextVar(
    "engine_agent_agent_status_callback",
    default=None,
)


@contextmanager
def bind_agent_status_callback(
    callback: AgentStatusCallback | None,
) -> Iterator[AgentStatusCallback | None]:
    """Bind an Agent status callback to the current request context."""

    token = _agent_status_callback.set(callback)
    try:
        yield callback
    finally:
        _agent_status_callback.reset(token)


def set_agent_status_callback(callback: AgentStatusCallback | None) -> None:
    """设置Agent状态推送回调函数"""

    _agent_status_callback.set(callback)


def get_agent_status_callback() -> AgentStatusCallback | None:
    """Return the Agent status callback bound to the current request."""

    return _agent_status_callback.get()


def push_agent_status(from_agent: str, to_agent: str, action: str, state: dict = None):
    """
    推送Agent协作状态到前端

    参数：
        from_agent: 发起Agent
        to_agent: 目标Agent
        action: 动作描述
        state: 当前状态（可选，用于获取更多上下文）
    """
    callback = get_agent_status_callback()
    if callback:
        # 获取任务队列信息
        task_queue = state.get("task_queue", []) if state else []
        current_task_index = state.get("current_task_index", 0) if state else 0
        task_subtypes = state.get("task_subtypes", {}) if state else {}

        status_data = {
            "stage": "agent_status",
            "from_agent": from_agent,
            "to_agent": to_agent,
            "action": action,
            "component_id": state.get("component_id") if state else None,
            "task_queue": task_queue,
            "current_task_index": current_task_index,
            "task_subtypes": task_subtypes,
            "active_agent": to_agent,  # 当前活跃的Agent
        }

        try:
            callback(status_data)
        except Exception as e:
            print(f"[AgentStatus] 推送失败: {e}")


__all__ = [
    "AgentStatusCallback",
    "bind_agent_status_callback",
    "create_agent_message",
    "get_agent_status_callback",
    "log_collaboration",
    "push_agent_status",
    "set_agent_status_callback",
]
