"""Packaged UI and manifest-backed artifact routes."""

from __future__ import annotations

import re
import logging

from flask import Blueprint, abort, jsonify, request, send_file, send_from_directory

from engine_agent.agents.session import validate_session_id
from engine_agent.platform.run_manager import validate_artifact_id
from engine_agent.web import STATIC_ROOT, TEMPLATE_ROOT
from engine_agent.web.services import get_web_services
from engine_agent.web.services.artifacts import viewer_artifact_type
from engine_agent.platform.public_payload import sanitize_public_text

blueprint = Blueprint("engine_agent_artifacts", __name__)
_VISIBLE_ARTIFACT_STATUSES = frozenset({"ready", "published", "available"})


@blueprint.route("/")
def index():
    return send_from_directory(TEMPLATE_ROOT, "index_multi_agent.html")


@blueprint.route("/static/<path:filename>")
def serve_static_files(filename):
    return send_from_directory(STATIC_ROOT, filename)


@blueprint.route("/api/artifacts/<artifact_id>", methods=["GET"])
def get_artifact(artifact_id):
    try:
        artifact_id = validate_artifact_id(artifact_id)
    except ValueError:
        abort(404)
    services = get_web_services()
    resolved = services.artifacts.resolve_artifact(artifact_id)
    if resolved is None:
        abort(404)
    path, record = resolved
    if record.get("is_directory"):
        return jsonify(
            {
                "status": "success",
                "artifact": {
                    "artifact_id": artifact_id,
                    "name": record.get("name"),
                    "kind": record.get("kind"),
                    "role": record.get("role"),
                    "size_bytes": record.get("size_bytes"),
                    "sha256": record.get("sha256"),
                    "is_directory": True,
                },
                "visualization_url": services.artifacts.visualization_url(
                    artifact_id,
                    session_id=record.get("session_id"),
                ),
            }
        )
    if services.engineering is not None:
        return services.artifacts.download(artifact_id, record)
    active_document = path.suffix.lower() in {".html", ".htm", ".svg"}
    response = send_file(
        path,
        mimetype=record.get("media_type"),
        as_attachment=active_document or str(request.args.get("download", "")).lower() in {"1", "true", "yes"},
        download_name=record.get("name") or path.name,
        conditional=True,
        etag=record.get("sha256") or True,
    )
    response.headers["Content-Security-Policy"] = "sandbox"
    return response


@blueprint.route("/api/visualization/history", methods=["GET"])
def get_visualization_history():
    try:
        session_id = validate_session_id(request.args.get("session_id", "default"))
    except ValueError as exc:
        return (
            jsonify({"status": "error", "message": sanitize_public_text(str(exc)), "history": []}),
            400,
        )
    try:
        services = get_web_services()
        history = []
        for artifact in services.engineering_results.list_artifacts(session_id=session_id):
            kind = viewer_artifact_type(artifact)
            if not kind or artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES:
                continue
            artifact_id = str(artifact["artifact_id"])
            if services.artifacts.resolve_artifact(artifact_id) is None:
                continue
            history.append(
                {
                    "artifact_id": artifact_id,
                    "type": kind,
                    "label": artifact.get("name") or kind,
                    "scheme_index": artifact.get("scheme_index") or 1,
                    "version": artifact.get("design_version") or 1,
                    "visualization_url": services.artifacts.visualization_url(
                        artifact_id,
                        session_id=session_id,
                    ),
                    "timestamp": artifact.get("created_at"),
                }
            )
        history.sort(key=lambda item: str(item.get("timestamp") or ""), reverse=True)
        return jsonify({"status": "success", "history": history})
    except Exception as exc:
        return (
            jsonify({"status": "error", "message": sanitize_public_text(str(exc)), "history": []}),
            500,
        )


@blueprint.route("/api/visualization/<artifact_id>/activate", methods=["POST"])
def activate_visualization(artifact_id):
    """Start or reuse the shared Viewer for one ready directory Artifact."""

    try:
        artifact_id = validate_artifact_id(artifact_id)
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"status": "error", "message": "请求体必须是 JSON 对象"}), 400
        session_id = validate_session_id(data.get("session_id", "default"))
        services = get_web_services()
        artifact = services.artifacts.validate_visualization_artifact(
            artifact_id,
            session_id=session_id,
        )
        if artifact is None:
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": "Artifact 尚未发布、不可用或不属于当前会话",
                    }
                ),
                404,
            )
        error_code = None
        try:
            if services.engineering is not None:
                started = services.engineering.call("viewer_activate", {
                    "context_id": session_id, "artifact_id": artifact_id})["started"]
            else:
                runtime = services.container.component_runtime("compressor")
                started = bool(runtime.viewer_launcher(port=services.container.settings.viewer_port,
                                                       artifact_id=artifact_id))
        except Exception as exc:
            started = False
            message = "Viewer 启动失败，请稍后重试"
            error_code = "viewer_launch_failed"
            logging.getLogger(__name__).exception(
                "Viewer launch failed session=%s artifact=%s", session_id, artifact_id
            )
        else:
            message = "Viewer 已就绪" if started else "Viewer 暂不可用"
        viz_type = viewer_artifact_type(artifact)
        visualization_url = services.artifacts.visualization_url(
            artifact_id,
            session_id=session_id,
        )
        run_id = artifact.get("run_id")
        detail = {
            "run_id": run_id,
            "analysis_type": viz_type,
            "viz_type": viz_type,
            "scheme_index": artifact.get("scheme_index") or 1,
            "version": artifact.get("design_version") or 1,
            "artifact_id": artifact_id,
            "visualization_url": visualization_url if started else "",
            "viewer_status": "ready" if started else "unavailable",
            "retryable": not started,
            "message": message,
            **({"error_code": error_code} if error_code else {}),
        }
        if services.engineering is None and isinstance(run_id, str) and run_id:
            services.container.session_repository.add_run_event(
                run_id,
                "presentation_ready" if started else "presentation_unavailable",
                session_id=session_id,
                stage="presentation",
                status="ready" if started else "unavailable",
                detail=detail,
            )
        memory = services.container.session_registry.get(session_id)
        memory.add_visualization_result(
            viz_type=viz_type,
            artifact_id=artifact_id,
            scheme_index=int(artifact.get("scheme_index") or 1),
            version=int(artifact.get("design_version") or 1),
            task_id=str(artifact.get("design_task_id") or ""),
            visualization_url=visualization_url,
            run_id=str(run_id or ""),
            viewer_status="ready" if started else "unavailable",
            retryable=not started,
        )
        services.container.session_registry.save(session_id)
        response = {
            "status": "success" if started else "unavailable",
            "message": message,
            "presentation": detail,
            **({"error_code": error_code} if error_code else {}),
        }
        return jsonify(response), 200 if started else 503
    except (TypeError, ValueError) as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500


@blueprint.route("/api/visualization/add", methods=["POST"])
def add_visualization_result():
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"status": "error", "message": "请求体必须是 JSON 对象"}), 400
        session_id = validate_session_id(data.get("session_id", "default"))
        artifact_id = validate_artifact_id(data.get("artifact_id"))
        services = get_web_services()
        artifact = services.artifacts.validate_visualization_artifact(
            artifact_id,
            session_id=session_id,
        )
        if artifact is None:
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": "artifact_id 必须指向本会话的目录型结果产物",
                    }
                ),
                400,
            )
        viz_type = data.get("type", "cfd")
        if viz_type not in {"cfd", "structural"}:
            return jsonify({"status": "error", "message": "type 只能是 cfd 或 structural"}), 400
        scheme_index = data.get("scheme_index", artifact.get("scheme_index") or 1)
        version = data.get("version", artifact.get("design_version") or 1)
        if (
            isinstance(scheme_index, bool)
            or isinstance(version, bool)
            or not isinstance(scheme_index, int)
            or not isinstance(version, int)
            or not 1 <= scheme_index <= 9999
            or not 1 <= version <= 9999
        ):
            return jsonify({"status": "error", "message": "方案与版本编号格式无效"}), 400
        task_id = data.get("task_id", artifact.get("design_task_id") or "")
        if task_id and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}",
            str(task_id),
        ):
            return jsonify({"status": "error", "message": "task_id 格式无效"}), 400
        memory = services.container.session_registry.get(session_id)
        visualization_url = services.artifacts.visualization_url(
            artifact_id,
            session_id=session_id,
        )
        memory.add_visualization_result(
            viz_type=viz_type,
            artifact_id=artifact_id,
            scheme_index=scheme_index,
            version=version,
            task_id=str(task_id),
            label=data.get("label"),
            visualization_url=visualization_url,
        )
        services.container.session_registry.save(session_id)
        return jsonify(
            {
                "status": "success",
                "message": "可视化结果已记录",
                "artifact_id": artifact_id,
                "visualization_url": visualization_url,
            }
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500


__all__ = ["blueprint"]
