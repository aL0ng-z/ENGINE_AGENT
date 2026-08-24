"""SSE progress and runtime status Blueprint."""

from __future__ import annotations

import json
import queue

from flask import Blueprint, Response, jsonify, request, stream_with_context

from engine_agent.agents.session import validate_session_id
from engine_agent.engineering.compressor.capabilities import capability_status
from engine_agent.web.services import get_web_services
from engine_agent.platform.public_payload import sanitize_public_payload, sanitize_public_text

blueprint = Blueprint("engine_agent_progress", __name__)


@blueprint.route("/api/progress/<session_id>")
def progress_stream(session_id):
    try:
        session_id = validate_session_id(session_id)
        raw_turn_id = request.args.get("turn_id")
        turn_id = validate_session_id(raw_turn_id) if raw_turn_id is not None else None
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    broker = get_web_services().progress

    def generate():
        try:
            subscriber = broker.subscribe(session_id, turn_id=turn_id)
        except RuntimeError as exc:
            payload = json.dumps(
                sanitize_public_payload(
                    {"type": "error", "stage": "error", "message": str(exc)}
                ),
                ensure_ascii=False,
            )
            yield f"data: {payload}\n\n"
            return
        try:
            while True:
                try:
                    serialized = subscriber.get(timeout=5)
                    yield f"data: {serialized}\n\n"
                    event = json.loads(serialized)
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


@blueprint.route("/api/status", methods=["GET"])
def get_api_status():
    runtime = get_web_services().runtime_config
    return jsonify(
        {
            "initialized": runtime.initialized,
            "model": runtime.settings.openai_model_name or "unknown",
            "capabilities": capability_status(
                runtime.settings,
                llm_initialized=runtime.initialized,
            ),
        }
    )


__all__ = ["blueprint"]
