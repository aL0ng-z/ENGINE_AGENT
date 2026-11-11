"""Web-independent response DTO and typed error results for one chat turn."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping


class ChatTurnKind(StrEnum):
    COMPLETED = "completed"
    PARTIAL = "partial"
    WAITING_FOR_USER = "waiting_for_user"
    INVALID_REQUEST = "invalid_request"
    TOO_LARGE = "too_large"
    CONFLICT = "conflict"
    BUSY = "busy"
    UNCONFIGURED = "unconfigured"
    WORKFLOW_FAILED = "workflow_failed"
    INTERNAL_FAILURE = "internal_failure"


@dataclass(frozen=True, slots=True)
class ChatTurnResponse:
    """框架无关的结果分类与数据；HTTP 状态及 header 仅由 presenter 决定。"""

    kind: ChatTurnKind
    payload: Mapping[str, Any]
    retry_after_seconds: int | None = None


def invalid_request(
    message: str, *, kind: ChatTurnKind = ChatTurnKind.INVALID_REQUEST
) -> ChatTurnResponse:
    return ChatTurnResponse(kind, {"error": message})


def conflict(turn_id: str) -> ChatTurnResponse:
    return ChatTurnResponse(
        ChatTurnKind.CONFLICT,
        {
            "error": "turn_id 已存在，请为新请求使用新的 turn_id",
            "type": "conflict",
            "turn_id": turn_id,
        },
    )


def unconfigured() -> ChatTurnResponse:
    return ChatTurnResponse(ChatTurnKind.UNCONFIGURED, {"error": "请先配置API设置"})


def busy() -> ChatTurnResponse:
    return ChatTurnResponse(
        ChatTurnKind.BUSY,
        {
            "error": "系统正在执行另一个工程任务，请稍后重试",
            "type": "busy",
        },
        5,
    )
