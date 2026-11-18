"""SSE progress and runtime status Blueprint."""

from __future__ import annotations

import json
import queue

from flask import Blueprint, Response, jsonify, request, stream_with_context

from engine_agent.agents.session import validate_session_id
from engine_agent.web.services import get_web_services
from engine_agent.platform.public_payload import sanitize_public_payload, sanitize_public_text

blueprint = Blueprint("engine_agent_progress", __name__)


@blueprint.route("/api/progress/<session_id>")
def progress_stream(session_id):
    try:
        session_id = validate_session_id(session_id)
        raw_turn_id = request.args.get("turn_id")
        turn_id = validate_session_id(raw_turn_id) if raw_turn_id is not None else None
        raw_after = request.args.get("after", request.headers.get("Last-Event-ID"))
        after = int(raw_after) if raw_after is not None else None
        if after is not None and after < 0:
            raise ValueError("after 必须是非负事件序号")
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    broker = get_web_services().progress

    def generate():
        try:
            subscriber = broker.subscribe(session_id, turn_id=turn_id, after=after)
        except RuntimeError as exc:
            payload = json.dumps(
                sanitize_public_payload(
                    {"type": "transport_error", "stage": "transport_error", "message": str(exc)}
                ),
                ensure_ascii=False,
            )
            yield f"data: {payload}\n\n"
            return
        try:
            while True:
                try:
                    serialized = subscriber.get(timeout=5)
                    event = json.loads(serialized)
                    event_id = f"id: {event['sequence']}\n" if "sequence" in event else ""
                    yield f"{event_id}data: {serialized}\n\n"
                    if event.get("type") in {"complete", "error"}:
                        break
                except queue.Empty:
                    yield f"data: {json.dumps({'type': 'heartbeat'})}\n\n"
        finally:
            broker.remove(session_id, subscriber, turn_id=turn_id)

    response = Response(stream_with_context(generate()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache, no-transform"
    response.headers["X-Accel-Buffering"] = "no"
    return response


@blueprint.route("/api/progress/<session_id>/snapshot", methods=["GET"])
def progress_snapshot(session_id):
    """读取持久化任务与历史；不恢复会话、不替换 registry、不启动工程任务。"""
    try:
        session_id = validate_session_id(session_id)
        turn_id = validate_session_id(request.args.get("turn_id"))
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    services = get_web_services()
    repository = services.container.session_repository
    turn = repository.get_turn(turn_id)
    if turn is None or turn.get("session_id") != session_id:
        return jsonify({"error": "未找到该会话的轮次记录"}), 404
    memory = repository.load(session_id) or {}
    checkpoint = repository.get_checkpoint(session_id) or {}
    state = checkpoint.get("state") or {}
    from engine_agent.web.services.simulation_runs import project_simulation_runs

    return jsonify(
        sanitize_public_payload(
            {
                "session_id": session_id,
                "turn_id": turn_id,
                "turn_status": turn.get("status"),
                "workflow_status": (
                    "completed" if turn.get("status") == "succeeded" else turn.get("status")
                ),
                "issues": state.get("issues", []) if state.get("turn_id") == turn_id else [],
                **services.progress.snapshot(session_id, turn_id),
                "conversation_history": memory.get("conversation_history", []),
                "component_workspaces": state.get("component_workspaces", {}),
                "simulation_runs": project_simulation_runs(services, session_id, turn_id=turn_id),
            }
        )
    )


@blueprint.route("/api/status", methods=["GET"])
def get_api_status():
    services = get_web_services()
    runtime = services.runtime_config
    if services.engineering is not None:
        capabilities = services.engineering.call("host_web_capabilities", {"initialized": runtime.initialized})
    else:
        from engine_agent.engineering.compressor.capabilities import capability_status
        capabilities = capability_status(runtime.settings, llm_initialized=runtime.initialized)
    return jsonify(
        {
            "initialized": runtime.initialized,
            "model": runtime.settings.openai_model_name or "unknown",
            "capabilities": capabilities,
        }
    )


__all__ = ["blueprint"]
