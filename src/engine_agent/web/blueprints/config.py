"""Runtime model configuration Blueprint."""

from __future__ import annotations

import traceback

from flask import Blueprint, jsonify, request

from engine_agent.web.services import get_web_services
from engine_agent.platform.public_payload import sanitize_public_payload, sanitize_public_text

from ._shared import system_busy_response

blueprint = Blueprint("engine_agent_config", __name__)


def _begin_update(services):
    runtime = services.runtime_config
    if not runtime.lifecycle_lock.acquire(blocking=False):
        return False
    if runtime.closing:
        runtime.lifecycle_lock.release()
        return False
    if not services.state.begin_exclusive():
        runtime.lifecycle_lock.release()
        return False
    if runtime.active_requests or services.background_tasks.has_pending_tasks():
        _end_update(services)
        return False
    return True


def _end_update(services):
    services.state.end_exclusive()
    services.runtime_config.lifecycle_lock.release()


@blueprint.route("/api/config", methods=["POST"])
def update_config():
    services = get_web_services()
    if not _begin_update(services):
        return system_busy_response()
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"success": False, "error": "请求体必须是 JSON 对象"}), 400
        try:
            model_name = services.runtime_config.configure(data)
            services.background_tasks.resume_pending(services.runtime_config.workflow)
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
        _end_update(services)


@blueprint.route("/api/config/runtime", methods=["GET", "PATCH"])
def runtime_settings():
    services = get_web_services()
    if request.method == "GET":
        return jsonify(services.runtime_config.engineering_settings())
    if not _begin_update(services):
        return system_busy_response()
    try:
        if services.background_tasks.has_pending_tasks():
            return system_busy_response()
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"values"}:
            return jsonify(success=False, error="请求体必须是包含 values 的 JSON 对象"), 400
        try:
            payload = services.runtime_config.update_engineering_settings(data["values"])
        except ValueError as exc:
            return jsonify(success=False, error=sanitize_public_text(str(exc))), 400
        except (OSError, RuntimeError):
            return jsonify(success=False, error="无法保存 .env，原配置继续生效，请检查文件写入权限"), 500
        return jsonify(success=True, **payload)
    finally:
        _end_update(services)


__all__ = ["blueprint"]
