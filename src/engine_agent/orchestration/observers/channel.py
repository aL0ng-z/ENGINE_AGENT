"""请求级进度 callback 通道；旧 Agent 导出与新编排共享同一 ContextVar。"""

from __future__ import annotations
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

TaskResultCallback = Callable[[Mapping[str, Any]], None]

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


def get_task_result_callback() -> TaskResultCallback | None:
    """Return the currently configured task-result callback, if any."""

    return _task_result_callback.get()
