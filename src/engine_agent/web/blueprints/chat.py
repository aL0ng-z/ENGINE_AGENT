"""Chat HTTP facade: routes plus test-compatible re-exports.

The ``/api/chat`` turn lifecycle moved to ``application.turns.handle_chat_turn``
and is reached through ``web.controllers.chat``; this module only registers the
blueprint and keeps the read-only history/collaboration routes.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from engine_agent.agents.session import validate_session_id
from engine_agent.orchestration.adapters.langgraph.state_factory import (
    build_accepted_state as _accepted_state,
    build_initial_state as _initial_state,
)
from engine_agent.platform.public_payload import (
    sanitize_public_payload as _sanitize_public_payload,
    sanitize_public_text,
)
from engine_agent.web.controllers.chat import handle_chat
from engine_agent.web.services import get_web_services
from engine_agent.web.services.background_tasks import WorkflowUnavailable
from engine_agent.web.services.runtime import ServiceClosing
from engine_agent.web.services.chat_turn import _log_assistant_response_persisted, cancel_chat_turn

from ._shared import system_busy_response

blueprint = Blueprint("engine_agent_chat", __name__)


@blueprint.route("/api/chat", methods=["POST"])
@blueprint.route("/api/chat/stream", methods=["POST"])
def chat():
    return handle_chat()


@blueprint.route("/api/conversation", methods=["POST"])
def conversation():
    """持续对话入口；工程任务提交后在独立任务图中执行。"""
    return handle_chat(interactive=True)


@blueprint.route("/api/tasks", methods=["GET"])
def background_tasks():
    try:
        session_id = validate_session_id(request.args.get("session_id", "default"))
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    return jsonify(get_web_services().background_tasks.snapshot(
        session_id, since=request.args.get("since")
    ))


@blueprint.route("/api/tasks/<task_id>/reply", methods=["POST"])
@blueprint.route("/api/tasks/<task_id>/cancel", methods=["POST"])
def background_task_action(task_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求体必须是 JSON 对象"}), 400
    try:
        session_id = validate_session_id(data.get("session_id", "default"))
        task_id = validate_session_id(task_id)
        service = get_web_services().background_tasks
        if request.path.endswith("/cancel"):
            result = service.cancel(session_id, task_id)
        else:
            message = data.get("message")
            if not isinstance(message, str) or not message.strip():
                raise ValueError("请输入任务答复")
            if len(message) > get_web_services().max_user_message_chars:
                raise ValueError("任务答复过长")
            result = service.reply(session_id, task_id, message)
        return jsonify(result)
    except ServiceClosing as exc:
        return jsonify({"error": str(exc), "type": "shutting_down"}), 503
    except WorkflowUnavailable as exc:
        return jsonify({"error": sanitize_public_text(str(exc)), "type": "unconfigured"}), 503
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400


@blueprint.route("/api/chat/cancel", methods=["POST"])
def cancel_chat():
    """取消图中的后续动作；工程求解器仍通过已有的安全停止入口处理。"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "请求体必须是 JSON 对象"}), 400
    try:
        session_id = validate_session_id(data.get("session_id", "default"))
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    services = get_web_services()
    try:
        with services.runtime_config.use_workflow() as workflow:
            cancelled = cancel_chat_turn(services, workflow, session_id)
    except ServiceClosing as exc:
        return jsonify({"error": str(exc), "type": "shutting_down"}), 503
    if cancelled is None:
        return system_busy_response()
    return jsonify({"cancelled": cancelled, "session_id": session_id})


def _display_history(memory) -> list[dict]:
    records: list[dict] = []
    pending: dict | None = None
    for message in memory.snapshot().get("conversation_history", []):
        role = message.get("role")
        if role == "user":
            pending = {
                "user_message": message.get("content", ""),
                "timestamp": message.get("timestamp", ""),
                "turn_id": message.get("turn_id"),
                "type": "response",
            }
            records.append(pending)
        elif role == "assistant":
            target = pending
            message_turn = message.get("turn_id")
            if message_turn:
                target = next(
                    (item for item in reversed(records) if item.get("turn_id") == message_turn),
                    None,
                )
            if target is None or "assistant_response" in target:
                target = {
                    "timestamp": message.get("timestamp", ""),
                    "turn_id": message_turn,
                    "type": "response",
                }
                records.append(target)
            target["assistant_response"] = message.get("content", "")
            if not target.get("timestamp"):
                target["timestamp"] = message.get("timestamp", "")
    return records


def _find_session_summary(repository, session_id: str) -> dict | None:
    return repository.get_session_summary(session_id)


@blueprint.route("/api/history", methods=["GET"])
def get_history():
    try:
        session_id = validate_session_id(request.args.get("session_id", "default"))
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    services = get_web_services()
    memory = services.container.session_registry.get(session_id)
    summary = _find_session_summary(
        services.container.session_repository,
        session_id,
    )
    return jsonify(
        _sanitize_public_payload(
            {
                "history": _display_history(memory),
                "status": summary.get("status") if summary else None,
                "last_turn_status": summary.get("last_turn_status") if summary else None,
                "artifact_bytes": int(summary.get("artifact_bytes") or 0) if summary else 0,
                "continuation": summary.get("continuation") if summary else None,
            }
        )
    )


@blueprint.route("/api/collaboration_log", methods=["GET"])
def get_collaboration_log():
    try:
        session_id = validate_session_id(request.args.get("session_id", "default"))
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    services = get_web_services()
    session = services.state.sessions.get(session_id)
    state = session.get("state") if session else None
    if state is None:
        checkpoint = services.container.session_repository.get_checkpoint(session_id)
        state = checkpoint.get("state") if checkpoint else None
    if state:
        return jsonify(
            _sanitize_public_payload(
                {
                    "collaboration_log": state.get("collaboration_log", []),
                    "agent_messages": state.get("agent_messages", []),
                }
            )
        )
    return jsonify({"collaboration_log": [], "agent_messages": []})


__all__ = ["blueprint"]
