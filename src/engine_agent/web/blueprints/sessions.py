"""SQLite-backed session listing, restoration, archive, and trash routes."""

from __future__ import annotations

from urllib.parse import quote

from flask import Blueprint, jsonify, request

from engine_agent.agents.session import validate_session_id
from engine_agent.agents.session.workspace import (
    COMPONENT_IDS,
    select_component_workspace,
)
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


def _trash_manager(services):
    if services.engineering is not None:
        from engine_agent.web.services.remote_engineering import RemoteSessionLifecycle
        return RemoteSessionLifecycle(services)
    return SessionTrashManager(services.container.runtime_paths, services.container.session_repository)


def _read_design_version_params(container, context, *args, **kwargs):
    client = getattr(container, "engineering", None)
    if client is not None:
        task_id, scheme, version = args
        return client.call("host_web_design_parameters", {"context_id": context.session_id,
            "task_id": task_id, "scheme": scheme, "version": version})["parameters"]
    return container.invoke_component_operation(
        "compressor",
        "read_design_version_params",
        *args,
        context=context,
        **kwargs,
    )


def _compressor_artifact_solution_state(artifacts: list[dict], compressor_workspace: dict) -> dict:
    """Rebuild the compressor version table from canonical design artifacts."""

    component_state = compressor_workspace.get("component_state")
    component_state = component_state if isinstance(component_state, dict) else {}
    task_id = component_state.get("design_task_id")
    if not isinstance(task_id, str) or not task_id:
        return {}
    version_pairs = sorted(
        {
            (int(item["scheme_index"]), int(item["design_version"]))
            for item in artifacts
            if isinstance(item, dict)
            and item.get("design_task_id") == task_id
            and item.get("kind") == "design_version"
            and isinstance(item.get("scheme_index"), int)
            and isinstance(item.get("design_version"), int)
        }
    )
    if not version_pairs:
        return {}
    selected_scheme = int(component_state.get("selected_scheme_index") or 1)
    selected_version = int(component_state.get("design_version") or 1)
    scheme_versions: dict[str, dict] = {}
    for scheme_index, version in version_pairs:
        key = f"{task_id}::{scheme_index}"
        version_state = scheme_versions.setdefault(
            key, {"current_version": version, "versions": []}
        )
        version_state["current_version"] = max(int(version_state["current_version"]), version)
        version_state["versions"].append(
            {
                "version": version,
                "source": "design" if version == 1 else "optimization",
                "selected": scheme_index == selected_scheme and version == selected_version,
            }
        )
    targets = component_state.get("overall_design_requirements")
    if not isinstance(targets, dict):
        targets = component_state.get("target") or {}
    return {
        "design_tasks": {
            task_id: {
                "task_id": task_id,
                "timestamp": "",
                "targets": dict(targets) if isinstance(targets, dict) else {},
                "scheme_count": max(scheme for scheme, _ in version_pairs),
                "source": "managed_artifacts",
            }
        },
        "scheme_versions": scheme_versions,
    }


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _checkpoint_continuation(checkpoint: dict | None) -> dict | None:
    if not isinstance(checkpoint, dict) or checkpoint.get("stage") is None:
        return None
    continuation = {
        "stage": checkpoint["stage"],
        "revision": checkpoint.get("revision"),
        "resumable": (
            checkpoint["stage"] == "waiting"
            and bool((checkpoint.get("state") or {}).get("native_checkpointing"))
        ),
    }
    state = checkpoint.get("state")
    if isinstance(state, dict):
        for key in (
            "pending_agent",
            "user_question",
        ):
            if key in state:
                continuation[key] = state[key]
    return continuation


def _artifact_url(artifact_id: str) -> str:
    return f"/api/artifacts/{artifact_id}"


def _is_characteristic_image(artifact: dict) -> bool:
    return "characteristic" in str(artifact.get("kind") or "").casefold()


def _is_preview_diagnostic_image(artifact: dict) -> bool:
    """Keep solver diagnostics out of previews while retaining optimization plots."""

    name = str(artifact.get("name") or "").strip().lower()
    kind = str(artifact.get("kind") or "").strip().lower()
    relative_path = str(artifact.get("relative_path") or "").replace("\\", "/").lower()
    if "optimization" in kind or "/optimization/" in relative_path:
        return False
    if "convergence" in name or "residual" in name:
        return True
    if "convergence" in kind or "residual" in kind:
        return True
    return "/convergence/" in relative_path and name.endswith(
        (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
    )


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


def _characteristic_gallery_label(component_id: str | None) -> str:
    return {
        "compressor": "压气机 100% 转速特性图",
        "turbine": "涡轮 100% 转速特性图",
    }.get(component_id, "100% 转速特性图")


def _component_by_run(services, session_id: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for run in services.container.session_repository.list_runs(session_id=session_id):
        metadata = run.get("metadata") or {}
        component = str(metadata.get("component_id") or "").strip().lower()
        kind = str(run.get("kind") or "").strip().lower()
        if component not in COMPONENT_IDS:
            component = next(
                (
                    candidate
                    for candidate in ("performance", "turbine", "combustion")
                    if kind.startswith(f"{candidate}_")
                ),
                "compressor",
            )
        run_id = str(run.get("run_id") or "")
        if run_id:
            result[run_id] = component
    return result


def _artifact_gallery(services, session_id: str, component_id: str | None = None) -> list[dict]:
    artifacts = services.container.session_repository.list_artifacts(session_id=session_id)
    runs = (
        services.container.session_repository.list_runs(session_id=session_id)
        if component_id == "combustion"
        else []
    )
    runs_by_id = {
        str(run.get("run_id")): run
        for run in runs
        if isinstance(run.get("run_id"), str) and run.get("run_id")
    }
    latest_combustion_visualization_turn: str | None = None
    if component_id == "combustion":
        completed_visualizations = [
            run
            for run in runs
            if run.get("kind") == "combustion_visualization"
            and run.get("status") == "succeeded"
            and run.get("turn_id")
        ]
        if completed_visualizations:
            latest = max(
                completed_visualizations,
                key=lambda run: str(run.get("created_at") or ""),
            )
            latest_combustion_visualization_turn = str(latest["turn_id"])
    if component_id in COMPONENT_IDS:
        component_by_run = _component_by_run(services, session_id)
        artifacts = [
            artifact
            for artifact in artifacts
            if component_by_run.get(str(artifact.get("run_id") or ""), "compressor") == component_id
        ]
    if component_id == "performance":
        artifacts = [
            artifact for artifact in artifacts if artifact.get("kind") != "overall_engine_image"
        ]
    scenes: dict[tuple[str, str], dict] = {}
    for artifact in artifacts:
        if artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES or artifact.get("is_directory"):
            continue
        name = str(artifact.get("name") or "")
        media_type = str(artifact.get("media_type") or "")
        if not (name.lower().endswith(".json") or media_type == "application/json"):
            continue
        artifact_id = str(artifact.get("artifact_id") or "")
        if not artifact_id:
            continue
        run_id = str(artifact.get("run_id") or "")
        stem = name.rsplit(".", 1)[0].lower()
        if run_id and stem:
            scenes[(run_id, stem)] = artifact

    candidates: list[tuple[dict, dict, bool]] = []
    for artifact in artifacts:
        if artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES or artifact.get("is_directory"):
            continue
        if str(artifact.get("name") or "").casefold() == "turbine_performance.png":
            continue
        if (
            str(artifact.get("kind") or "").endswith("_b2b_postprocess_file")
            or artifact.get("kind") == "b2b_contour"
        ):
            continue
        if _is_preview_diagnostic_image(artifact):
            continue
        media_type = str(artifact.get("media_type") or "")
        suffix = str(artifact.get("name") or "").lower()
        if not (
            media_type.startswith("image/")
            or suffix.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"))
        ):
            continue
        if services.artifacts.resolve_artifact(str(artifact["artifact_id"])) is None:
            continue
        characteristic = _is_characteristic_image(artifact)
        optimization = "optimization" in str(artifact.get("kind") or "").lower()
        run_id = str(artifact.get("run_id") or "")
        run = runs_by_id.get(run_id, {})
        if (
            component_id == "combustion"
            and artifact.get("kind") == "combustion_geometry_preview"
            and latest_combustion_visualization_turn is not None
            and (
                run.get("kind") != "combustion_visualization"
                or str(run.get("turn_id") or "") != latest_combustion_visualization_turn
            )
        ):
            continue
        image_stem = str(artifact.get("name") or "").rsplit(".", 1)[0].lower()
        scene = scenes.get((run_id, image_stem))
        if (
            scene is not None
            and services.artifacts.resolve_artifact(str(scene.get("artifact_id") or "")) is None
        ):
            scene = None
        combustion_geometry = (
            component_id == "combustion"
            and artifact.get("kind") == "combustion_geometry_preview"
            and run.get("kind") == "combustion_visualization"
        )
        combustion_simulation = (
            component_id == "combustion" and str(run.get("kind") or "") == "combustion_simulation"
        )
        scheme_index = run.get("scheme_index") if combustion_geometry else None
        candidates.append(
            (
                artifact,
                {
                    "artifact_id": artifact["artifact_id"],
                    "path": _artifact_url(str(artifact["artifact_id"])),
                    "label": (
                        "Pareto 分布图" if artifact.get("kind") == "overall_pareto_plot" else _characteristic_gallery_label(component_id)
                        if characteristic
                        else (
                            f"方案{int(scheme_index)}"
                            if isinstance(scheme_index, int)
                            else artifact.get("name") or artifact.get("kind") or "Artifact"
                        )
                    ),
                    "type": (
                        "design" if artifact.get("kind") == "overall_pareto_plot" else "characteristic"
                        if characteristic
                        else (
                            "optimization"
                            if optimization
                            else (
                                "visualization"
                                if combustion_geometry
                                else (
                                    "simulation"
                                    if combustion_simulation
                                    else artifact.get("kind") or "visualization"
                                )
                            )
                        )
                    ),
                    "json_artifact_id": scene.get("artifact_id") if scene else None,
                    "jsonPath": (_artifact_url(str(scene["artifact_id"])) if scene else None),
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


def _chat_image_artifacts(services, session_id: str, component_id: str | None = None) -> list[dict]:
    """Restore images whose persisted artifact contract is chat-only."""

    artifacts = services.container.session_repository.list_artifacts(session_id=session_id)
    component_by_run = (
        _component_by_run(services, session_id) if component_id in COMPONENT_IDS else {}
    )
    result = []
    for artifact in artifacts:
        if (
            component_id in COMPONENT_IDS
            and component_by_run.get(str(artifact.get("run_id") or ""), "compressor")
            != component_id
        ):
            continue
        kind = str(artifact.get("kind") or "")
        if not (kind == "b2b_contour" or kind.endswith("_b2b_postprocess_file")):
            continue
        if artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES or artifact.get("is_directory"):
            continue
        media_type = str(artifact.get("media_type") or "")
        name = str(artifact.get("name") or "")
        if not (
            media_type.startswith("image/")
            or name.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp"))
        ):
            continue
        artifact_id = str(artifact.get("artifact_id") or "")
        if not artifact_id or services.artifacts.resolve_artifact(artifact_id) is None:
            continue
        result.append(
            {
                "artifact_id": artifact_id,
                "path": _artifact_url(artifact_id),
                "label": name or "二维流场云图",
                "turn_id": artifact.get("turn_id"),
            }
        )
    return result


def _state_chat_image_artifacts(services, component_state: object, verified_ids=None) -> list[dict]:
    """Restore chat-only images explicitly selected from an existing run."""

    if not isinstance(component_state, dict):
        return []
    history = component_state.get("chat_image_history")
    if not isinstance(history, list):
        return []
    result: list[dict] = []
    for image in history:
        if not isinstance(image, dict):
            continue
        artifact_id = str(image.get("artifact_id") or "")
        if not artifact_id or (artifact_id not in verified_ids if verified_ids is not None
                               else services.artifacts.resolve_artifact(artifact_id) is None):
            continue
        result.append(
            {
                "artifact_id": artifact_id,
                "path": _artifact_url(artifact_id),
                "label": image.get("label") or "流场云图",
                "turn_id": image.get("turn_id"),
            }
        )
    return result


def _merge_chat_images(*groups: list[dict]) -> list[dict]:
    merged: list[dict] = []
    seen: set[str] = set()
    for group in groups:
        for image in group:
            artifact_id = str(image.get("artifact_id") or "")
            if not artifact_id or artifact_id in seen:
                continue
            seen.add(artifact_id)
            merged.append(image)
    return merged


def _interactive_artifacts(
    services, session_id: str, component_id: str | None = None
) -> list[dict]:
    from engine_agent.web.services.artifacts import viewer_artifact_type

    public_url = services.artifacts.visualization_public_base_url()
    result = []
    component_by_run = (
        _component_by_run(services, session_id) if component_id in COMPONENT_IDS else {}
    )
    for artifact in services.container.session_repository.list_artifacts(session_id=session_id):
        if (
            component_id in COMPONENT_IDS
            and component_by_run.get(str(artifact.get("run_id") or ""), "compressor")
            != component_id
        ):
            continue
        viz_type = viewer_artifact_type(artifact)
        if not viz_type or artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES:
            continue
        artifact_id = str(artifact["artifact_id"])
        if services.artifacts.resolve_artifact(artifact_id) is None:
            continue
        kind = str(artifact.get("kind") or "")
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
        runtime_state = services.state.get_or_create_state(session_id).get("state")
        session_state = runtime_state if isinstance(runtime_state, dict) else memory.current_state
        compressor_workspace, _component_workspaces = select_component_workspace(
            session_state, "compressor"
        )
        solution_state = session_state
        if compressor_workspace.get("design_tasks"):
            solution_state = compressor_workspace
        elif compressor_workspace:
            rebuilt = _compressor_artifact_solution_state(
                services.engineering_results.list_artifacts(session_id=session_id),
                compressor_workspace,
            )
            if rebuilt:
                solution_state = rebuilt
        solutions = []
        for task_id, task_info in solution_state.get("design_tasks", {}).items():
            task_solutions = {
                "task_id": task_id,
                "timestamp": task_info.get("timestamp", ""),
                "targets": task_info.get("targets", {}),
                "schemes": [],
            }
            for scheme_index in range(1, int(task_info.get("scheme_count", 0)) + 1):
                scheme_key = f"{task_id}::{scheme_index}"
                version_state = solution_state.get("scheme_versions", {}).get(scheme_key, {})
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
                                "params_22d": parameters,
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
        if services.engineering is not None and sessions:
            sizes = services.engineering.call("host_web_session_sizes", {
                "context_ids": [item["session_id"] for item in sessions]})
            for item in sessions:
                item.update(sizes[item["session_id"]])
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
        targets = [str(item["session_id"]) for item in summaries if item.get("status") == "trashed"]
        manager = _trash_manager(services)
        purged_session_ids = []
        reclaimed_bytes = 0
        failures = []
        warnings = []
        for target in targets:
            conversation_lock = services.background_tasks.conversation_lock(target)
            if not conversation_lock.acquire(blocking=False):
                failures.append({"session_id": target, "message": "会话仍有活动对话，请稍后清理"})
                continue
            lifecycle_lock = None
            try:
                lock = services.background_tasks.session_lifecycle_lock(target)
                if not lock.acquire(blocking=False):
                    failures.append({"session_id": target, "message": "会话正在读取或维护，请稍后清理"})
                    continue
                lifecycle_lock = lock
                with services.background_tasks._lock:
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
            finally:
                if lifecycle_lock is not None:
                    lifecycle_lock.release()
                conversation_lock.release()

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
    # 只与本会话的回收站/归档协调，不等待覆盖整轮模型调用的对话锁。
    lifecycle_lock = None
    try:
        session_id = validate_session_id(session_id)
        lock = services.background_tasks.session_lifecycle_lock(session_id)
        lock.acquire()
        lifecycle_lock = lock
        background_restore = any(
            task["status"] in {"queued", "running", "waiting", "stopping"}
            for task in services.container.session_repository.list_tasks(session_id=session_id)
        )
        session_metadata = services.container.session_repository.get_session_metadata(session_id)
        if session_metadata is None:
            return jsonify({"status": "error", "message": "会话不存在"}), 404
        if session_metadata.get("status") == "trashed":
            return jsonify({"status": "error", "message": "会话位于回收站，请先恢复"}), 409
        memory = services.container.session_registry.get(session_id)
        if memory is None:
            return jsonify({"status": "error", "message": "会话状态损坏"}), 500
        snapshot = memory.snapshot()
        memory_state = snapshot["current_state"]
        checkpoint = services.container.session_repository.get_checkpoint(session_id)
        if background_restore:
            # 后台任务的等待位置属于任务图；主窗口刷新只恢复已完成数据和对话。
            checkpoint = None
        restored_state = (
            checkpoint.get("state")
            if checkpoint
            else {
                "task_results": {},
                "design_params": memory_state.get("design_params"),
                "evaluation_results": memory_state.get("evaluation_results"),
                "component_id": memory_state.get("component_id", "compressor"),
                "component_state": memory_state.get("component_state", {}),
                "waiting_for_user": False,
                "workflow_status": memory_state.get("workflow_status"),
                "issues": memory_state.get("issues", []),
            }
        )
        restored_state = dict(restored_state)
        restored_state["full_access_mode"] = bool(memory_state.get("full_access_mode", False))
        if memory_state.get("native_checkpointing"):
            restored_state["component_id"] = "chief"
            restored_state["workspace_component_id"] = (
                memory_state.get("workspace_component_id") or "performance"
            )
        memory_workspaces = memory_state.get("component_workspaces")
        if isinstance(memory_workspaces, dict):
            checkpoint_workspaces = dict(restored_state.get("component_workspaces") or {})
            restored_state["component_workspaces"] = (
                {**checkpoint_workspaces, **memory_workspaces}
                if memory_state.get("native_checkpointing")
                else {**memory_workspaces, **checkpoint_workspaces}
            )
        restored_state.setdefault("active_design_ref", memory_state.get("active_design_ref"))
        restored_state.setdefault(
            "selected_scheme_indices",
            memory_state.get("selected_scheme_indices", []),
        )
        restored_state.setdefault(
            "performance_by_scheme",
            memory_state.get("performance_by_scheme", {}),
        )
        latest_component_id = str(
            snapshot.get("current_state", {}).get("component_id")
            or restored_state.get("component_id")
            or "compressor"
        )
        requested_component_id = (
            str(request.args.get("component_id") or latest_component_id).strip().lower()
        )
        if requested_component_id == "chief":
            requested_component_id = str(
                restored_state.get("workspace_component_id") or "performance"
            )
        if requested_component_id not in COMPONENT_IDS:
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": "component_id 必须是 compressor、performance、turbine 或 combustion",
                    }
                ),
                400,
            )
        selected_workspace, _component_workspaces = select_component_workspace(
            restored_state, requested_component_id
        )
        # Backward-compatible sessions have only the latest top-level snapshot.
        if not selected_workspace and requested_component_id == latest_component_id:
            selected_workspace = restored_state
        design_tasks = snapshot.get("current_state", {}).get("design_tasks", {})
        conversation_count = len(snapshot.get("conversation_history", []))
        simulation_runs = [
            item
            for item in project_simulation_runs(services, session_id)
            if item.get("component_id") == requested_component_id
        ]
        if services.engineering is not None:
            component_state = selected_workspace.get("component_state") or {}
            image_ids = [item["artifact_id"] for item in component_state.get("chat_image_history", [])
                         if isinstance(item, dict) and isinstance(item.get("artifact_id"), str)]
            projected = services.engineering.call("host_web_gallery", {"context_id": session_id,
                "component": requested_component_id, "state_image_ids": image_ids})
            gallery_images = projected["gallery"]
            chat_images = _merge_chat_images(projected["chat_images"], _state_chat_image_artifacts(
                services, component_state, set(projected["state_image_ids"])))
            session_metadata["artifact_bytes"] = projected["artifact_bytes"]
            interactive_visualizations = [] if simulation_runs else projected["interactive"]
        else:
            gallery_images = _artifact_gallery(
                services,
                session_id,
                requested_component_id,
            )
            chat_images = _merge_chat_images(
                _chat_image_artifacts(
                    services,
                    session_id,
                    requested_component_id,
                ),
                _state_chat_image_artifacts(
                    services,
                    selected_workspace.get("component_state"),
                ),
            )
            interactive_visualizations = (
                []
                if simulation_runs
                else _interactive_artifacts(
                    services,
                    session_id,
                    requested_component_id,
                )
            )
        return jsonify(
            _sanitize_public_payload(
                {
                    "status": "success",
                    "session_id": session_id,
                    "component_id": requested_component_id,
                    "last_routed_component_id": latest_component_id,
                    "planning_mode": restored_state.get(
                        "planning_mode",
                        snapshot.get("current_state", {}).get("planning_mode", "fast"),
                    ),
                    "full_access_mode": bool(restored_state["full_access_mode"]),
                    "component_state": selected_workspace.get("component_state") or {},
                    "design_params": selected_workspace.get("design_params"),
                    "conversation_history": snapshot.get("conversation_history", []),
                    "collaboration_log": restored_state.get("collaboration_log", []),
                    "task_count": len(snapshot.get("task_executions", [])),
                    "design_count": len(design_tasks),
                    "has_design": (
                        selected_workspace.get("design_params") is not None
                        or bool((selected_workspace.get("component_state") or {}).get("designs"))
                    ),
                    "has_evaluation": (selected_workspace.get("evaluation_results") is not None),
                    "has_optimization": (selected_workspace.get("optimization_result") is not None),
                    "gallery_images": gallery_images,
                    "chat_images": chat_images,
                    "interactive_visualizations": interactive_visualizations,
                    "simulation_runs": simulation_runs,
                    "session_status": session_metadata.get("status"),
                    "last_turn_status": session_metadata.get("last_turn_status"),
                    "workflow_status": restored_state.get("workflow_status"),
                    "issues": restored_state.get("issues", []),
                    "artifact_bytes": int(session_metadata.get("artifact_bytes") or 0),
                    "continuation": _checkpoint_continuation(checkpoint),
                    "message": (f"会话已恢复，包含 " f"{conversation_count} 条对话记录"),
                }
            )
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500

    finally:
        if lifecycle_lock is not None:
            lifecycle_lock.release()


@blueprint.route("/api/sessions/<session_id>/archive", methods=["POST"])
def archive_session(session_id):
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    conversation_lock = None
    lifecycle_lock = None
    try:
        session_id = validate_session_id(session_id)
        lock = services.background_tasks.conversation_lock(session_id)
        if not lock.acquire(blocking=False):
            return system_busy_response()
        conversation_lock = lock
        lock = services.background_tasks.session_lifecycle_lock(session_id)
        if not lock.acquire(blocking=False):
            return system_busy_response()
        lifecycle_lock = lock
        if services.engineering is not None:
            _trash_manager(services).set_status(session_id, "archived")
        if not services.container.session_repository.archive_session(session_id):
            return jsonify({"status": "error", "message": "会话不存在或已归档"}), 404
        services.state.clear_runtime_state(session_id)
        return jsonify(
            {"status": "success", "session_id": session_id, "session_status": "archived"}
        )
    except SessionTrashError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 409
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    finally:
        if lifecycle_lock is not None:
            lifecycle_lock.release()
        if conversation_lock is not None:
            conversation_lock.release()
        services.state.end_exclusive()


@blueprint.route("/api/sessions/<session_id>", methods=["DELETE"])
def remove_session(session_id):
    services = get_web_services()
    data = request.get_json(silent=True)
    if data is None and not request.get_data():
        data = {}
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "请求体必须是 JSON 对象"}), 400
    if not services.state.begin_exclusive():
        return system_busy_response()
    conversation_lock = None
    lifecycle_lock = None
    try:
        session_id = validate_session_id(session_id)
        lock = services.background_tasks.conversation_lock(session_id)
        if not lock.acquire(blocking=False):
            return system_busy_response()
        conversation_lock = lock
        lock = services.background_tasks.session_lifecycle_lock(session_id)
        if not lock.acquire(blocking=False):
            return system_busy_response()
        lifecycle_lock = lock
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
        manager = _trash_manager(services)
        with services.background_tasks._lock:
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
        if lifecycle_lock is not None:
            lifecycle_lock.release()
        if conversation_lock is not None:
            conversation_lock.release()
        services.state.end_exclusive()


@blueprint.route("/api/sessions/<session_id>/untrash", methods=["POST"])
def untrash_session(session_id):
    services = get_web_services()
    if not services.state.begin_exclusive():
        return system_busy_response()
    conversation_lock = None
    lifecycle_lock = None
    try:
        session_id = validate_session_id(session_id)
        lock = services.background_tasks.conversation_lock(session_id)
        if not lock.acquire(blocking=False):
            return system_busy_response()
        conversation_lock = lock
        lock = services.background_tasks.session_lifecycle_lock(session_id)
        if not lock.acquire(blocking=False):
            return system_busy_response()
        lifecycle_lock = lock
        manager = _trash_manager(services)
        with services.background_tasks._lock:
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
        if lifecycle_lock is not None:
            lifecycle_lock.release()
        if conversation_lock is not None:
            conversation_lock.release()
        services.state.end_exclusive()


@blueprint.route("/api/sessions/save", methods=["POST"])
def manual_save_session():
    services = get_web_services()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "请求体必须是 JSON 对象"}), 400
    if not services.state.begin_exclusive():
        return system_busy_response()
    try:
        session_id = validate_session_id(data.get("session_id", "default"))
        if "full_access_mode" in data and not isinstance(data["full_access_mode"], bool):
            return jsonify({"status": "error", "message": "full_access_mode 必须是布尔值"}), 400
        registry = services.container.session_registry
        with registry.session(session_id) as memory, memory._lock:
            previous = memory.current_state.get("full_access_mode")
            if "full_access_mode" in data:
                memory.current_state["full_access_mode"] = data["full_access_mode"]
            try:
                registry.save(session_id)
                if services.engineering is not None and "full_access_mode" in data:
                    services.engineering.call("context_create", {"context_id": session_id})
                    services.engineering.call("host_set_full_access", {
                        "context_id": session_id, "enabled": data["full_access_mode"]})
            except Exception:
                if previous is None:
                    memory.current_state.pop("full_access_mode", None)
                else:
                    memory.current_state["full_access_mode"] = previous
                if services.engineering is not None:
                    registry.save(session_id)
                raise
            mode = bool(memory.current_state.get("full_access_mode", False))
        return jsonify(
            {
                "status": "success",
                "message": "会话已保存",
                "session_id": session_id,
                "full_access_mode": mode,
            }
        )
    except ValueError as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
    except Exception as exc:
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500
    finally:
        services.state.end_exclusive()


__all__ = ["blueprint"]
