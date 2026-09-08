"""Flask response mapping for chat turn outcomes."""

from __future__ import annotations

from flask import jsonify

from engine_agent.application.turns.responses import ChatTurnResponse


def present_chat_turn_response(response: ChatTurnResponse):
    flask_response = jsonify(dict(response.payload))
    flask_response.status_code = response.status_code
    for name, value in response.headers.items():
        flask_response.headers[name] = value
    return flask_response


__all__ = ["present_chat_turn_response"]
