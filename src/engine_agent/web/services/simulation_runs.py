"""Durable browser projection for independent CFD and structural runs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


from .artifacts import viewer_artifact_type

_VISIBLE_ARTIFACT_STATUSES = frozenset({"ready", "published", "available"})
_COMPUTATION_STATUS = {
    "pending": "pending",
    "running": "running",
    "waiting": "waiting",
    "succeeded": "completed",
    "recovered": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "interrupted",
    "stopped": "cancelled",
}
_STOP_EVENT_STATUS = {
    "stop_requested": "stopping",
    "stop_signal_sent": "stopping",
    "stop_confirmed": "confirmed",
    "stop_failed": "failed",
}


def _detail(event: Mapping[str, Any]) -> dict[str, Any]:
    value = event.get("detail")
    return dict(value) if isinstance(value, Mapping) else {}


def _computation_status(
    run: Mapping[str, Any],
    metadata: Mapping[str, Any],
) -> str:
    persisted_status = str(run.get("status") or "")
    domain_status = str(metadata.get("domain_status") or "").strip().lower()
    if persisted_status in {"succeeded", "recovered"}:
        if domain_status in {"error", "failed", "failure"}:
            return "failed"
        if domain_status in {"stopped", "cancelled", "canceled"}:
            return "cancelled"
        if domain_status == "partial":
            return "partial"
    return _COMPUTATION_STATUS.get(
        persisted_status,
        persisted_status or "unknown",
    )


def _stop_projection(
    event: Mapping[str, Any] | None,
    *,
    default_timeout_seconds: float = 60.0,
    run: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if event is None:
        return {
            "status": "idle",
            "state": "idle",
            "event_type": "",
            "mode": None,
            "usable": None,
            "result_file_valid": None,
            "stop_confirm_timeout_seconds": float(default_timeout_seconds),
            "message": "",
            "updated_at": None,
        }

    event_type = str(event.get("event_type") or "")
    detail = _detail(event)
    state = str(detail.get("stop_state") or event.get("status") or "")
    status = _STOP_EVENT_STATUS.get(event_type, "idle")
    if event_type == "stop_failed" and state != "stop_error":
        status = "stopping"
    message = str(detail.get("message") or detail.get("error") or "")
    if (
        status == "stopping"
        and run is not None
        and run.get("kind") in {"turbine_simulation", "turbine_characteristic"}
        and run.get("status") in {"succeeded", "failed", "cancelled"}
    ):
        status = "confirmed"
        state = "ended"
        message = "涡轮计算已结束，停止等待已完成；结果状态见计算记录。"
    usable = detail.get("usable")
    result_file_valid = detail.get("result_file_valid")
    timeout = detail.get("stop_confirm_timeout_seconds", default_timeout_seconds)
    return {
        "status": status,
        "state": state,
        "event_type": event_type,
        "mode": detail.get("stop_mode"),
        "usable": usable if isinstance(usable, bool) else None,
        "result_file_valid": (result_file_valid if isinstance(result_file_valid, bool) else None),
        "stop_confirm_timeout_seconds": float(timeout) if timeout is not None else None,
        "message": message,
        "updated_at": event.get("created_at"),
    }


def _performance_projection(
    services: Any,
    *,
    session_id: str,
    run_id: str,
    analysis_type: str,
) -> dict[str, float]:
    """Read CFD performance through the trusted run Artifact boundary."""

    if analysis_type != "cfd":
        return {}
    from engine_agent.engineering.compressor.cfd.performance import resolve_cfd_performance_artifact

    try:
        return resolve_cfd_performance_artifact(
            services.container.run_manager,
            session_id=session_id,
            run_id=run_id,
        )
    except (OSError, TypeError, ValueError):
        return {}


def _analysis_type_for_run(kind: str, metadata: Mapping[str, Any]) -> str:
    explicit = str(metadata.get("analysis_type") or "").strip().lower()
    if explicit in {"cfd", "structural", "characteristic"}:
        return explicit
    if kind.endswith("_structural") or kind == "structural":
        return "structural"
    if kind.endswith("_characteristic") or kind == "characteristic":
        return "characteristic"
    if kind.endswith("_simulation") or kind == "cfd":
        return "cfd"
    return explicit or kind


def _is_presentation_artifact(
    artifact: Mapping[str, Any],
    analysis_type: str,
) -> bool:
    return viewer_artifact_type(artifact) == analysis_type or (
        analysis_type == "characteristic" and artifact.get("is_directory")
        and artifact.get("kind") == analysis_type
    )


def _result_view_projection(
    artifacts: list[Mapping[str, Any]],
    analysis_type: str,
) -> dict[str, str]:
    """Expose one safe static result image when no directory Viewer exists."""

    if analysis_type == "structural":
        return {}
    ranked: list[tuple[int, Mapping[str, Any]]] = []
    for artifact in artifacts:
        if artifact.get("is_directory") or artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES:
            continue
        name = str(artifact.get("name") or artifact.get("relative_path") or "").casefold()
        kind = str(artifact.get("kind") or "").casefold()
        if not name.endswith(".png"):
            continue
        if analysis_type == "characteristic":
            if "characteristic" not in name and "characteristic" not in kind:
                continue
            priority = 20 if "100" in name else 10
        else:
            if "performance_history" in name:
                priority = 20
            elif "convergence" in name or "residual" in name:
                priority = 10
            else:
                continue
        ranked.append((priority, artifact))
    if not ranked:
        return {}
    artifact = max(ranked, key=lambda item: item[0])[1]
    artifact_id = str(artifact.get("artifact_id") or "")
    if not artifact_id:
        return {}
    return {
        "artifact_id": artifact_id,
        "url": f"/api/artifacts/{artifact_id}",
        "label": "特性图" if analysis_type == "characteristic" else "CFD 结果图",
    }


def project_simulation_runs(
    services: Any, session_id: str, *, turn_id: str | None = None
) -> list[dict[str, Any]]:
    """Project persisted run/events/artifacts into refresh-safe UI cards."""

    client = getattr(services.container, "engineering", None)
    if client is not None:
        return client.call("host_web_simulations", {"context_id": session_id, "turn_id": turn_id})["items"]
    repository = services.container.session_repository
    projected: list[dict[str, Any]] = []
    for run in repository.list_runs(session_id=session_id):
        if turn_id is not None and run.get("turn_id") != turn_id:
            continue
        metadata = run.get("metadata")
        metadata = dict(metadata) if isinstance(metadata, Mapping) else {}
        kind = str(run.get("kind") or "")
        analysis_type = _analysis_type_for_run(kind, metadata)
        if analysis_type not in {"cfd", "structural", "characteristic"}:
            continue
        run_id = str(run["run_id"])
        events = repository.list_run_events(run_id)
        artifacts = repository.list_artifacts(run_id=run_id)
        presentation_artifact = next(
            (
                item
                for item in reversed(artifacts)
                if _is_presentation_artifact(item, analysis_type)
                and item.get("status") in _VISIBLE_ARTIFACT_STATUSES
            ),
            None,
        )

        monitor_event = None
        presentation_event = None
        stop_event = None
        for event in events:
            event_type = str(event.get("event_type") or "")
            if event_type in {"monitor_ready", "monitor_started", "monitor_stopped"}:
                monitor_event = event
            if event_type in {"presentation_ready", "presentation_unavailable"}:
                presentation_event = event
            if event_type in _STOP_EVENT_STATUS:
                stop_event = event

        monitor_detail = _detail(monitor_event or {})
        monitor_projection = services.monitor_activation.project(
            run,
            monitor_detail,
        )
        monitor_id = str(monitor_projection.pop("monitor_id") or "")
        presentation_detail = _detail(presentation_event or {})
        reported_id = str(presentation_detail.get("artifact_id") or "")
        artifact_id = reported_id or str((presentation_artifact or {}).get("artifact_id") or "")
        if reported_id and analysis_type != "characteristic":
            reported_artifact = next(
                (item for item in artifacts if item.get("artifact_id") == reported_id), None
            ) or repository.get_artifact(reported_id)
            if (
                not reported_artifact
                or reported_artifact.get("session_id") != session_id
                or not _is_presentation_artifact(reported_artifact, analysis_type)
                or reported_artifact.get("status") not in _VISIBLE_ARTIFACT_STATUSES
            ):
                artifact_id = str((presentation_artifact or {}).get("artifact_id") or "")
                presentation_event = None
                presentation_detail = {}
        viewer_status = str(
            presentation_detail.get("viewer_status")
            or (
                "ready"
                if presentation_event
                and presentation_event.get("event_type") == "presentation_ready"
                else (
                    "unavailable"
                    if presentation_event
                    and presentation_event.get("event_type") == "presentation_unavailable"
                    else (
                        "pending"
                        if run.get("status") == "running"
                        else "ready" if artifact_id else "none"
                    )
                )
            )
        )
        visualization_url = ""
        if artifact_id:
            visualization_url = services.artifacts.visualization_url(
                artifact_id,
                session_id=session_id,
            )
        performance = _performance_projection(
            services,
            session_id=session_id,
            run_id=run_id,
            analysis_type=analysis_type,
        )
        result_view = _result_view_projection(artifacts, analysis_type)
        projected.append(
            {
                "run_id": run_id,
                "component_id": str(metadata.get("component_id") or "compressor"),
                "monitor_id": monitor_id,
                "analysis_type": analysis_type,
                "scheme_index": int(run.get("scheme_index") or 1),
                "version": int(run.get("design_version") or 1),
                "performance": performance,
                "result_view": result_view,
                "target_task": str(
                    presentation_detail.get("target_task")
                    or monitor_detail.get("target_task")
                    or metadata.get("target_task")
                    or f"{analysis_type}_visualization"
                ),
                "computation": {
                    "status": _computation_status(run, metadata),
                    "message": str(run.get("error") or ""),
                    "started_at": run.get("started_at"),
                    "finished_at": run.get("finished_at"),
                },
                "stop": _stop_projection(
                    stop_event,
                    run=run,
                    default_timeout_seconds=float(
                        getattr(
                            getattr(services.container, "settings", None),
                            "cfx_stop_confirm_timeout_seconds",
                            60.0,
                        )
                    ),
                ),
                "monitor": monitor_projection,
                "presentation": {
                    "status": viewer_status,
                    "artifact_id": artifact_id,
                    "visualization_url": visualization_url,
                    "retryable": bool(
                        presentation_detail.get("retryable") or viewer_status == "unavailable"
                    ),
                    "message": str(presentation_detail.get("message") or ""),
                },
            }
        )
    projected.sort(
        key=lambda item: (
            str(item["computation"].get("started_at") or ""),
            item["run_id"],
        ),
        reverse=True,
    )
    return projected


__all__ = ["project_simulation_runs"]
