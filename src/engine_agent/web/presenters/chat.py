"""Flask response mapping for chat turn outcomes."""

from __future__ import annotations

from flask import jsonify

from engine_agent.application.turns.responses import ChatTurnResponse, ChatTurnKind

_HTTP_STATUS = {
    ChatTurnKind.COMPLETED: 200,
    ChatTurnKind.PARTIAL: 200,
    ChatTurnKind.WAITING_FOR_USER: 200,
    ChatTurnKind.INVALID_REQUEST: 400,
    ChatTurnKind.TOO_LARGE: 413,
    ChatTurnKind.CONFLICT: 409,
    ChatTurnKind.BUSY: 409,
    ChatTurnKind.UNCONFIGURED: 503,
    ChatTurnKind.WORKFLOW_FAILED: 422,
    ChatTurnKind.INTERNAL_FAILURE: 500,
}


def present_chat_turn_response(response: ChatTurnResponse):
    flask_response = jsonify(dict(response.payload))
    flask_response.status_code = _HTTP_STATUS[response.kind]
    if response.retry_after_seconds is not None:
        flask_response.headers["Retry-After"] = str(response.retry_after_seconds)
    return flask_response


__all__ = ["present_chat_turn_response"]
