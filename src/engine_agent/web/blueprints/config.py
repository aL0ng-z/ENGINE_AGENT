"""Runtime model configuration Blueprint."""

from __future__ import annotations

import traceback

from flask import Blueprint, jsonify, request

from engine_agent.web.services import get_web_services
from engine_agent.platform.public_payload import sanitize_public_payload, sanitize_public_text

from ._shared import system_busy_response

blueprint = Blueprint("engine_agent_config", __name__)


@blueprint.route("/api/config", methods=["POST"])
def update_config():
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"success": False, "error": "请求体必须是 JSON 对象"}), 400
        try:
            model_name = services.runtime_config.configure(data)
        except ValueError as exc:
            return jsonify({"success": False, "error": sanitize_public_text(str(exc))}), 400
        return jsonify(
            {
                "success": True,
                "message": f"配置更新成功！已连接到模型: {model_name}",
                "framework": "LangGraph-MultiAgent",
            }
        )
    except Exception as exc:
        traceback.print_exc()
        return jsonify(
            sanitize_public_payload({"success": False, "error": f"配置失败: {str(exc)}"})
        ), 502
    finally:
        services.state.end_exclusive()


__all__ = ["blueprint"]
