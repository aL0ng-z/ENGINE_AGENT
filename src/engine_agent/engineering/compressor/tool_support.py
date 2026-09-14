"""压气机 feature/tool.py 共享的 ToolSpec 构建原语。"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any, Optional, get_type_hints

from pydantic import BaseModel, create_model

from engine_agent.tooling.contracts import (
    ExecutionCancelled,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)

_STATUS_ALIASES = {
    "pending": TaskStatus.PENDING,
    "not_started": TaskStatus.PENDING,
    "running": TaskStatus.RUNNING,
    "in_progress": TaskStatus.RUNNING,
    "success": TaskStatus.SUCCESS,
    "succeeded": TaskStatus.SUCCESS,
    "ok": TaskStatus.SUCCESS,
    "complete": TaskStatus.SUCCESS,
    "completed": TaskStatus.SUCCESS,
    "partial": TaskStatus.PARTIAL,
    "error": TaskStatus.ERROR,
    "failed": TaskStatus.ERROR,
    "failure": TaskStatus.ERROR,
    "stopped": TaskStatus.STOPPED,
    "cancelled": TaskStatus.STOPPED,
    "canceled": TaskStatus.STOPPED,
    "waiting_for_user": TaskStatus.WAITING_FOR_USER,
}


def payload_to_task_result(payload: Any) -> TaskResult:
    if isinstance(payload, TaskResult):
        return payload
    if not isinstance(payload, Mapping):
        return TaskResult(TaskStatus.SUCCESS, data={"result": payload})
    data = dict(payload)
    raw_status = payload.get("status")
    if isinstance(raw_status, TaskStatus):
        status = raw_status
    elif isinstance(raw_status, str) and raw_status.strip().lower() in _STATUS_ALIASES:
        status = _STATUS_ALIASES[raw_status.strip().lower()]
    elif isinstance(payload.get("success"), bool):
        status = TaskStatus.SUCCESS if payload["success"] else TaskStatus.ERROR
    elif payload.get("error") not in (None, "", False):
        status = TaskStatus.ERROR
    else:
        status = TaskStatus.SUCCESS
    message_value = payload.get("message") or payload.get("error") or ""
    artifacts = payload.get("artifacts")
    return TaskResult(
        status,
        message=str(message_value),
        data=data,
        artifacts=(
            {str(key): str(value) for key, value in artifacts.items()}
            if isinstance(artifacts, Mapping)
            else {}
        ),
    )


def input_model_from_function(function: Callable[..., Any]) -> type[BaseModel]:
    """不依赖 LangChain 地复现既有函数参数 schema。"""

    signature = inspect.signature(function)
    hints = get_type_hints(function)
    fields: dict[str, tuple[Any, Any]] = {}
    for name, parameter in signature.parameters.items():
        if name in {"runtime", "context"}:
            continue
        annotation = hints.get(name, Any)
        default = ... if parameter.default is inspect.Parameter.empty else parameter.default
        # 函数带 ``from __future__ import annotations`` 时，``x: str = None``
        # 的注解是 str 而非 Optional[str]；把带 None 默认值的字段提升为
        # Optional，否则 pydantic 校验会拒绝缺失/为 None 的参数
        # （``Input should be a valid string``，input: None）。
        if default is not ... and default is None:
            annotation = Optional[annotation]
        fields[name] = (annotation, default)
    return create_model(
        function.__name__,
        __doc__=inspect.getdoc(function) or "",
        **fields,
    )


def tool_spec_from_function(
    runtime: Any,
    function: Callable[..., Any],
    *,
    capability: str,
) -> ToolSpec:
    input_model = input_model_from_function(function)

    def handler(payload: BaseModel, execution: ExecutionContext) -> TaskResult:
        execution.check_cancelled()
        try:
            with runtime.bind(execution):
                raw_result = function(**payload.model_dump(mode="python"))
        except ExecutionCancelled:
            raise
        except Exception as exc:
            return TaskResult(
                TaskStatus.ERROR,
                message=str(exc),
                data={"exception_type": type(exc).__name__},
            )
        return payload_to_task_result(raw_result)

    return ToolSpec(
        name=function.__name__,
        component="compressor",
        capability=capability,
        input_model=input_model,
        handler=handler,
        description=inspect.getdoc(function) or "",
    )


__all__ = [
    "input_model_from_function",
    "payload_to_task_result",
    "tool_spec_from_function",
]
