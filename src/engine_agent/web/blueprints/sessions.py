"""SQLite-backed session listing, restoration, archive, and trash routes."""

from __future__ import annotations

from urllib.parse import quote

from flask import Blueprint, jsonify, request

from engine_agent.agents.session import validate_session_id
from engine_agent.platform.session_trash import SessionTrashError, SessionTrashManager
from engine_agent.web.services import get_web_services
from engine_agent.platform.public_payload import (
    sanitize_public_payload as _sanitize_public_payload,
    sanitize_public_text,
)

from ._shared import system_busy_response
from engine_agent.web.services.simulation_runs import project_simulation_runs

blueprint = Blueprint("engine_agent_sessions", __name__)
_VISIBLE_ARTIFACT_STATUSES = frozenset({"ready", "published", "available"})


def _read_design_version_params(container, context, *args, **kwargs):
    return container.invoke_component_operation(
        "compressor",
        "read_design_version_params",
        *args,
        context=context,
        **kwargs,
    )


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _artifact_url(artifact_id: str) -> str:
    return f"/api/artifacts/{artifact_id}"


def _is_characteristic_image(artifact: dict) -> bool:
    return str(artifact.get("kind") or "").startswith("characteristic")


def _characteristic_image_rank(artifact: dict) -> tuple[int, int, str, str]:
    """Prefer a merged plot, then the shallowest deterministic single-line PNG."""

    name = str(artifact.get("name") or "").lower()
    relative_path = str(artifact.get("relative_path") or "").replace("\\", "/")
    if name.startswith("multi_speed_characteristic_") and name.endswith(".png"):
        plot_rank = 0
    elif name.startswith("characteristic_line_") and name.endswith(".png"):
        plot_rank = 1
    else:
        plot_rank = 2
    depth = len([part for part in relative_path.split("/") if part])
    return plot_rank, depth, relative_path, str(artifact.get("artifact_id") or "")


def _artifact_gallery(services, session_id: str) -> list[dict]:
    candidates: list[tuple[dict, dict, bool]] = []
    for artifact in services.container.session_repository.list_artifacts(session_id=session_id):
        if artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES or artifact.get("is_directory"):
            continue
        if services.artifacts.resolve_artifact(str(artifact["artifact_id"])) is None:
            continue
        media_type = str(artifact.get("media_type") or "")
        suffix = str(artifact.get("name") or "").lower()
        if not (
            media_type.startswith("image/")
            or suffix.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"))
        ):
            continue
        characteristic = _is_characteristic_image(artifact)
        candidates.append(
            (
                artifact,
                {
                    "artifact_id": artifact["artifact_id"],
                    "path": _artifact_url(str(artifact["artifact_id"])),
                    "label": artifact.get("name") or artifact.get("kind") or "Artifact",
                    "type": (
                        "characteristic"
                        if characteristic
                        else artifact.get("kind") or "visualization"
                    ),
                    "jsonPath": None,
                },
                characteristic,
            )
        )

    characteristic_runs: dict[str, list[int]] = {}
    for index, (artifact, _item, characteristic) in enumerate(candidates):
        run_id = artifact.get("run_id")
        if characteristic and isinstance(run_id, str) and run_id:
            characteristic_runs.setdefault(run_id, []).append(index)

    selected_characteristic = {
        min(indices, key=lambda index: _characteristic_image_rank(candidates[index][0]))
        for indices in characteristic_runs.values()
    }
    gallery = []
    for index, (artifact, item, characteristic) in enumerate(candidates):
        has_run = isinstance(artifact.get("run_id"), str) and bool(artifact.get("run_id"))
        if characteristic and has_run and index not in selected_characteristic:
            continue
        gallery.append(item)
    return gallery


def _interactive_artifacts(services, session_id: str) -> list[dict]:
    public_url = services.artifacts.visualization_public_base_url()
    result = []
    for artifact in services.container.session_repository.list_artifacts(session_id=session_id):
        if (
            not artifact.get("is_directory")
            or artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES
            or artifact.get("kind") not in {"cfd", "structural"}
        ):
            continue
        artifact_id = str(artifact["artifact_id"])
        if services.artifacts.resolve_artifact(artifact_id) is None:
            continue
        kind = str(artifact.get("kind") or "")
        viz_type = "structural" if "structural" in kind else "cfd"
        encoded_artifact = quote(artifact_id, safe="")
        encoded_session = quote(session_id, safe="")
        result.append(
            {
                "artifact_id": artifact_id,
                "visualization_url": (
                    f"{public_url}/?artifact_id={encoded_artifact}" f"&session_id={encoded_session}"
                ),
                "viz_type": viz_type,
                "scheme_index": artifact.get("scheme_index") or 1,
                "design_version": artifact.get("design_version") or 1,
                "label": artifact.get("name") or kind,
            }
        )
    return result


@blueprint.route("/api/solutions/current_session", methods=["GET"])
def get_current_session_solutions():
    try:
        session_id = validate_session_id(request.args.get("session_id", "default"))
    except ValueError as exc:
        return (
            jsonify(
                {"status": "error", "message": sanitize_public_text(str(exc)), "solutions": []}
            ),
            400,
        )
    try:
        services = get_web_services()
        container = services.container
        memory = container.session_registry.get(session_id)
        context = container.execution_context(
            session_id=session_id,
            task_id="task_19700101_000000_session_read",
        )
        solutions = []
        for task_id, task_info in memory.current_state.get("design_tasks", {}).items():
            task_solutions = {
                "task_id": task_id,
                "timestamp": task_info.get("timestamp", ""),
                "targets": task_info.get("targets", {}),
                "schemes": [],
            }
            for scheme_index in range(1, int(task_info.get("scheme_count", 0)) + 1):
                scheme_key = f"{task_id}::{scheme_index}"
                version_state = memory.current_state.get("scheme_versions", {}).get(scheme_key, {})
                scheme = {
                    "scheme_index": scheme_index,
                    "current_version": version_state.get("current_version", 1),
                    "versions": [],
                }
                for version_item in version_state.get("versions", []):
                    version = int(version_item.get("version", 1))
                    try:
                        parameters = _read_design_version_params(
                            container,
                            context,
                            task_id,
                            scheme_index,
                            version,
                            legacy_reference=memory.get_scheme_csv_path(
                                task_id, scheme_index, version
                            ),
                        )
                    except (OSError, TypeError, ValueError):
                        parameters = None
                    if parameters:
                        scheme["versions"].append(
                            {
                                "version": version,
                                "params_21d": parameters,
                                "source": version_item.get("source", "unknown"),
                                "timestamp": version_item.get("timestamp", ""),
                                "modification": version_item.get("modification"),
                                "algorithm": version_item.get("algorithm"),
                                "source_version": version_item.get("source_version"),
                                "selected": bool(version_item.get("selected", False)),
                                "feasible": version_item.get("feasible"),
                                "constraint_violation": version_item.get("constraint_violation"),
                            }
                        )
                if scheme["versions"]:
                    task_solutions["schemes"].append(scheme)
            if task_solutions["schemes"]:
                solutions.append(task_solutions)
        solutions.sort(key=lambda item: item.get("timestamp", ""), reverse=True)
        total_base_schemes = sum(len(item["schemes"]) for item in solutions)
        total_versions = sum(
            len(scheme["versions"]) for item in solutions for scheme in item["schemes"]
        )
        return jsonify(
            _sanitize_public_payload(
                {
                    "status": "success",
                    "solutions": solutions,
                    "total_tasks": len(solutions),
                    "total_schemes": total_base_schemes,
                    "total_base_schemes": total_base_schemes,
                    "total_versions": total_versions,
                }
            )
        )
    except Exception as exc:
        return (
            jsonify(
                {"status": "error", "message": sanitize_public_text(str(exc)), "solutions": []}
            ),
            500,
        )


@blueprint.route("/api/sessions", methods=["GET"])
def get_saved_sessions():
    services = get_web_services()
    try:
        sessions = services.container.session_repository.list_sessions(
            include_archived=_truthy(request.args.get("include_archived")),
            include_trashed=_truthy(request.args.get("include_trashed")),
        )
        return jsonify(
            _sanitize_public_payload(
                {"status": "success", "sessions": sessions, "total": len(sessions)}
            )
        )
    except Exception as exc:
        return (
            jsonify({"status": "error", "message": sanitize_public_text(str(exc)), "sessions": []}),
            500,
        )


@blueprint.route("/api/sessions/trashed", methods=["DELETE"])
def empty_session_trash():
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    try:
        data = request.get_json(silent=True) or {}
        confirmation = data.get("confirm")
        if confirmation != "purge_all_trashed_sessions":
            return (
                jsonify(
                    {
                        "status": "confirmation_required",
                        "message": "请输入确认短语后再永久清空回收站",
                        "confirm": "purge_all_trashed_sessions",
                    }
                ),
                400,
            )

        summaries = services.container.session_repository.list_sessions(
            include_archived=True,
            include_trashed=True,
        )
        targets = [
            str(item["session_id"])
            for item in summaries
            if item.get("status") == "trashed"
        ]
        manager = SessionTrashManager(
            services.container.runtime_paths,
            services.container.session_repository,
        )
        purged_session_ids = []
        reclaimed_bytes = 0
        failures = []
        warnings = []
        for target in targets:
            try:
                result = manager.purge(target)
                purged_session_ids.append(target)
                reclaimed_bytes += int(result.get("reclaimed_bytes") or 0)
                if result.get("warning"):
                    warnings.append(
                        {
                            "session_id": target,
                            "message": sanitize_public_text(str(result["warning"])),
                        }
                    )
                services.monitor_activation.close_session(target)
                services.state.clear_runtime_state(target)
                services.container.session_registry.discard(target)
            except Exception as exc:
                failures.append(
                    {
                        "session_id": target,
                        "message": sanitize_public_text(str(exc)),
                    }
                )

        partial = bool(failures or warnings)
        payload = {
            "status": "partial" if partial else "success",
            "purged_count": len(purged_session_ids),
            "purged_session_ids": purged_session_ids,
            "reclaimed_bytes": reclaimed_bytes,
            "failures": failures,
            "warnings": warnings,
        }
        return jsonify(payload), (207 if partial else 200)
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500
    finally:
        services.state.end_exclusive()


@blueprint.route("/api/sessions/<session_id>/simulation-runs", methods=["GET"])
def get_session_simulation_runs(session_id):
    try:
        session_id = validate_session_id(session_id)
        services = get_web_services()
        runs = project_simulation_runs(services, session_id)
        return jsonify(
            _sanitize_public_payload(
                {
                    "status": "success",
                    "session_id": session_id,
                    "simulation_runs": runs,
                }
            )
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500


@blueprint.route("/api/sessions/<session_id>/restore", methods=["POST"])
def restore_session(session_id):
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    try:
        session_id = validate_session_id(session_id)
        summaries = services.container.session_repository.list_sessions(
            include_archived=True,
            include_trashed=True,
        )
        summary = next(
            (item for item in summaries if item.get("session_id") == session_id),
            None,
        )
        if summary is None:
            return jsonify({"status": "error", "message": "会话不存在"}), 404
        if summary.get("status") == "trashed":
            return jsonify({"status": "error", "message": "会话位于回收站，请先恢复"}), 409
        memory = services.container.session_registry.load(session_id)
        if memory is None:
            return jsonify({"status": "error", "message": "会话状态损坏"}), 500
        checkpoint = services.container.session_repository.get_checkpoint(session_id)
        restored_state = (
            checkpoint.get("state")
            if checkpoint
            else {
                "task_results": {},
                "design_params": memory.current_state.get("design_params"),
                "evaluation_results": memory.current_state.get("evaluation_results"),
                "waiting_for_user": False,
            }
        )
        restored_state = dict(restored_state)
        restored_state.setdefault(
            "active_design_ref", memory.current_state.get("active_design_ref")
        )
        restored_state.setdefault(
            "selected_scheme_indices",
            memory.current_state.get("selected_scheme_indices", []),
        )
        restored_state.setdefault(
            "performance_by_scheme",
            memory.current_state.get("performance_by_scheme", {}),
        )
        services.state.get_or_create_state(session_id)["state"] = restored_state
        snapshot = memory.snapshot()
        design_tasks = snapshot.get("current_state", {}).get("design_tasks", {})
        conversation_count = len(snapshot.get("conversation_history", []))
        return jsonify(
            _sanitize_public_payload(
                {
                    "status": "success",
                    "session_id": session_id,
                    "conversation_history": snapshot.get("conversation_history", []),
                    "task_count": len(snapshot.get("task_executions", [])),
                    "design_count": len(design_tasks),
                    "has_design": (
                        snapshot.get("current_state", {}).get("design_params") is not None
                    ),
                    "has_evaluation": (
                        snapshot.get("current_state", {}).get("evaluation_results") is not None
                    ),
                    "has_optimization": (
                        snapshot.get("current_state", {}).get("optimization_result") is not None
                    ),
                    "gallery_images": _artifact_gallery(
                        services,
                        session_id,
                    ),
                    "interactive_visualizations": _interactive_artifacts(services, session_id),
                    "simulation_runs": project_simulation_runs(services, session_id),
                    "session_status": summary.get("status"),
                    "last_turn_status": summary.get("last_turn_status"),
                    "artifact_bytes": int(summary.get("artifact_bytes") or 0),
                    "continuation": summary.get("continuation"),
                    "message": (f"会话已恢复，包含 " f"{conversation_count} 条对话记录"),
                }
            )
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500
    finally:
        services.state.end_exclusive()


@blueprint.route("/api/sessions/<session_id>/archive", methods=["POST"])
def archive_session(session_id):
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    try:
        session_id = validate_session_id(session_id)
        if not services.container.session_repository.archive_session(session_id):
            return jsonify({"status": "error", "message": "会话不存在或已归档"}), 404
        services.state.clear_runtime_state(session_id)
        return jsonify(
            {"status": "success", "session_id": session_id, "session_status": "archived"}
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    finally:
        services.state.end_exclusive()


@blueprint.route("/api/sessions/<session_id>", methods=["DELETE"])
def remove_session(session_id):
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    try:
        session_id = validate_session_id(session_id)
        data = request.get_json(silent=True) or {}
        confirmation = (
            data.get("confirm")
            or request.args.get("confirm")
            or request.headers.get("X-Confirm-Session-Delete")
        )
        if confirmation != session_id:
            return (
                jsonify(
                    {
                        "status": "confirmation_required",
                        "message": "请使用会话 ID 进行二次确认",
                        "confirm": session_id,
                    }
                ),
                400,
            )
        manager = SessionTrashManager(
            services.container.runtime_paths,
            services.container.session_repository,
        )
        manager.trash(session_id)
        services.monitor_activation.close_session(session_id)
        services.state.clear_runtime_state(session_id)
        return jsonify(
            {
                "status": "success",
                "session_id": session_id,
                "session_status": "trashed",
                "message": "会话及其产物已移入回收站",
            }
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except SessionTrashError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 409
    finally:
        services.state.end_exclusive()


@blueprint.route("/api/sessions/<session_id>/untrash", methods=["POST"])
def untrash_session(session_id):
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    try:
        session_id = validate_session_id(session_id)
        manager = SessionTrashManager(
            services.container.runtime_paths,
            services.container.session_repository,
        )
        manager.untrash(session_id)
        services.container.session_registry.discard(session_id)
        restored_summary = next(
            (
                item
                for item in services.container.session_repository.list_sessions(
                    include_archived=True,
                    include_trashed=True,
                )
                if item.get("session_id") == session_id
            ),
            None,
        )
        restored_status = (
            str(restored_summary.get("status")) if restored_summary is not None else "active"
        )
        return jsonify(
            {
                "status": "success",
                "session_id": session_id,
                "session_status": restored_status,
                "message": "会话已从回收站恢复",
            }
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except SessionTrashError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 409
    finally:
        services.state.end_exclusive()


@blueprint.route("/api/sessions/save", methods=["POST"])
def manual_save_session():
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    data = request.get_json(silent=True) or {}
    try:
        session_id = validate_session_id(data.get("session_id", "default"))
        services.container.session_registry.save(session_id)
        return jsonify(
            {
                "status": "success",
                "message": "会话已保存",
                "session_id": session_id,
            }
        )
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500
    finally:
        services.state.end_exclusive()


__all__ = ["blueprint"]
