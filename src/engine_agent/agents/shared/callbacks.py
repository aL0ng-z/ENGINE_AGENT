"""Streaming, task-result, cancellation, and token callbacks for Agents."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ..session import get_memory

TaskResultCallback = Callable[[Mapping[str, Any]], None]
TASK_RESULT_PHASES = frozenset(
    {
        "started",
        "completed",
        "partial",
        "waiting",
        "skipped",
        "cancelled",
        "failed",
    }
)

_task_result_callback: ContextVar[TaskResultCallback | None] = ContextVar(
    "engine_agent_task_result_callback",
    default=None,
)


@contextmanager
def bind_task_result_callback(
    callback: TaskResultCallback | None,
) -> Iterator[TaskResultCallback | None]:
    """Bind a task-result callback to the current request context."""

    token = _task_result_callback.set(callback)
    try:
        yield callback
    finally:
        _task_result_callback.reset(token)


def set_task_result_callback(callback: TaskResultCallback | None) -> None:
    """设置任务结果回调函数，用于在多任务执行中实时输出每个任务的结果"""

    _task_result_callback.set(callback)


def _send_stream_token(token: str):
    """发送流式token到前端"""
    callback = get_task_result_callback()
    if callback:
        try:
            callback({"stage": "llm_stream", "token": token})
        except Exception as e:
            print(f"[流式输出] 发送token失败: {e}")


def _send_stream_start():
    """发送流式输出开始信号"""
    callback = get_task_result_callback()
    if callback:
        try:
            callback({"stage": "llm_stream_start"})
        except Exception as e:
            print(f"[流式输出] 发送开始信号失败: {e}")


def _send_stream_end():
    """发送流式输出结束信号"""
    callback = get_task_result_callback()
    if callback:
        try:
            callback({"stage": "llm_stream_end"})
        except Exception as e:
            print(f"[流式输出] 发送结束信号失败: {e}")


def _send_thinking(message: str, thinking_type: str = "info"):
    """
    发送思考过程到前端

    Args:
        message: 思考过程的消息内容（已翻译的）
        thinking_type: 思考类型 ("info", "success", "warning", "dispatch")
    """
    callback = get_task_result_callback()
    if callback:
        try:
            callback({"stage": "thinking", "message": message, "thinking_type": thinking_type})
            print(f"[思考过程] {message}")
        except Exception as e:
            print(f"[思考过程] 发送失败: {e}")


def _send_task_result(
    task: str,
    result: str,
    task_index: int,
    total_tasks: int,
    image_path: str = None,
    json_path: str = None,
    phase: str = "completed",
    task_id: str | None = None,
    task_type: str | None = None,
    subtype: str | None = None,
    decision: str | None = None,
    run_id: str | None = None,
    component_id: str | None = None,
    workspace_update: dict | None = None,
):
    """发送任务结果到前端"""
    if phase not in TASK_RESULT_PHASES:
        raise ValueError(
            f"非法 task_result phase: {phase!r}; "
            f"允许值为 {sorted(TASK_RESULT_PHASES)}"
        )
    callback = get_task_result_callback()
    if callback:
        try:
            data = {
                "stage": "task_result",
                "task": task,
                "result": result,
                "task_index": task_index,
                "total_tasks": total_tasks,
                "phase": phase,
            }
            if image_path:
                data["image_path"] = image_path
            if json_path:
                data["json_path"] = json_path
            for key, value in (
                ("task_id", task_id),
                ("task_type", task_type),
                ("subtype", subtype),
                ("decision", decision),
                ("run_id", run_id),
                ("component_id", component_id),
            ):
                if value:
                    data[key] = value
            if workspace_update:
                data["workspace_update"] = workspace_update
            callback(data)
            print(f"[TaskResult] 发送任务结果到前端: {task} ({task_index}/{total_tasks})")
        except Exception as e:
            print(f"[TaskResult回调错误] {e}")


def get_task_result_callback() -> TaskResultCallback | None:
    """Return the currently configured task-result callback, if any."""

    return _task_result_callback.get()


def _record_optimization_token_usage(
    input_tokens: int,
    output_tokens: int,
    caller: str,
    task_label: str,
) -> None:
    """Record optimizer LLM usage against the context-bound session."""

    get_memory().record_token_usage(
        input_tokens,
        output_tokens,
        caller=caller,
        task_label=task_label,
    )


__all__ = [
    "TASK_RESULT_PHASES",
    "TaskResultCallback",
    "bind_task_result_callback",
    "get_task_result_callback",
    "set_task_result_callback",
]
