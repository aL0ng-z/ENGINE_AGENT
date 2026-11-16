"""Thin HTTP controller for the chat turn endpoint.

The controller only reads the request, performs HTTP type/length validation,
builds a ``ChatTurnCommand``, and maps the use case's ``ChatTurnResponse`` back
to Flask.  The turn lifecycle lives in ``application.turns.handle_chat_turn``.
"""

from __future__ import annotations

from flask import request

from engine_agent.agents.session import validate_session_id
from engine_agent.agents.session.workspace import COMPONENT_IDS
from engine_agent.orchestration.adapters.langgraph.state import normalize_planning_mode
from engine_agent.application.turns.commands import ChatTurnCommand
from engine_agent.application.turns.responses import (
    invalid_request,
    unconfigured,
    ChatTurnKind,
    ChatTurnResponse,
)
from engine_agent.platform.public_payload import sanitize_public_text
from engine_agent.web.presenters.chat import present_chat_turn_response
from engine_agent.web.services import get_web_services
from engine_agent.web.services.runtime import ServiceClosing
from engine_agent.web.services.chat_turn import (
    build_chat_turn_use_case,
)


def handle_chat(*, interactive=False):
    services = get_web_services()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return present_chat_turn_response(invalid_request("请求体必须是 JSON 对象"))
    user_message = data.get("message")
    try:
        session_id = validate_session_id(data.get("session_id", "default"))
        raw_turn_id = data.get("turn_id")
        turn_id = validate_session_id(raw_turn_id) if raw_turn_id is not None else None
    except ValueError as exc:
        return present_chat_turn_response(invalid_request(sanitize_public_text(str(exc))))
    language = data.get("language", "zh")
    raw_planning_mode = data.get("planning_mode")
    try:
        planning_mode = (
            normalize_planning_mode(raw_planning_mode) if raw_planning_mode is not None else None
        )
    except ValueError as exc:
        return present_chat_turn_response(invalid_request(sanitize_public_text(str(exc))))
    raw_full_access_mode = data.get("full_access_mode")
    if raw_full_access_mode is not None and not isinstance(raw_full_access_mode, bool):
        return present_chat_turn_response(invalid_request("full_access_mode 必须是布尔值"))
    workspace_component_id = str(data.get("component_id", "performance")).strip().lower()
    if workspace_component_id == "chief":
        workspace_component_id = "performance"
    if not isinstance(user_message, str) or not user_message.strip():
        return present_chat_turn_response(invalid_request("请输入有效的问题"))
    if len(user_message) > services.max_user_message_chars:
        return present_chat_turn_response(
            invalid_request(
                f"消息长度不能超过 {services.max_user_message_chars} 个字符",
                kind=ChatTurnKind.TOO_LARGE,
            )
        )
    if not isinstance(language, str) or language not in {"zh", "en"}:
        return present_chat_turn_response(invalid_request("language 只能是 zh 或 en"))
    if workspace_component_id not in COMPONENT_IDS:
        return present_chat_turn_response(
            invalid_request("component_id 必须是 compressor、performance、turbine 或 combustion")
        )

    command = ChatTurnCommand(
        session_id=session_id,
        turn_id=turn_id,
        user_message=user_message,
        language=language,
        workspace_component_id=workspace_component_id,
        planning_mode=planning_mode,
        full_access_mode=raw_full_access_mode,
    )
    try:
        with services.runtime_config.use_workflow() as workflow:
            if not workflow:
                return present_chat_turn_response(unconfigured())
            if interactive:
                response = services.background_tasks.converse(command, workflow)
            else:
                use_case = build_chat_turn_use_case(services)
                response = use_case.execute(command, workflow=workflow)
    except ServiceClosing as exc:
        response = ChatTurnResponse(
            ChatTurnKind.UNCONFIGURED, {"error": str(exc), "type": "shutting_down"}
        )
    return present_chat_turn_response(response)


__all__ = ["handle_chat"]
