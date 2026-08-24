"""Small response helpers shared by Web blueprints."""

from __future__ import annotations

from flask import jsonify

from engine_agent.web.services import get_web_services


def system_busy_response():
    payload, status, headers = get_web_services().state.busy_payload()
    response = jsonify(payload)
    response.status_code = status
    for name, value in headers.items():
        response.headers[name] = value
    return response


__all__ = ["system_busy_response"]
