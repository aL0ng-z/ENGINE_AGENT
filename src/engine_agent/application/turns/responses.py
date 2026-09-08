"""Web-independent response DTO and typed error results for one chat turn."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class ChatTurnResponse:
    """Status code, JSON payload, and extra headers for one turn.

    The Web presenter maps this to a Flask response; the application use case
    never imports Flask.
    """

    status_code: int
    payload: Mapping[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)


def invalid_request(message: str, *, status_code: int = 400) -> ChatTurnResponse:
    return ChatTurnResponse(status_code, {"error": message})


def conflict(turn_id: str) -> ChatTurnResponse:
    return ChatTurnResponse(
        409,
        {
            "error": "turn_id 已存在，请为新请求使用新的 turn_id",
            "type": "conflict",
            "turn_id": turn_id,
        },
    )


def unconfigured() -> ChatTurnResponse:
    return ChatTurnResponse(503, {"error": "请先配置API设置"})


def busy() -> ChatTurnResponse:
    return ChatTurnResponse(
        409,
        {
            "error": "系统正在执行另一个工程任务，请稍后重试",
            "type": "busy",
        },
        {"Retry-After": "5"},
    )
