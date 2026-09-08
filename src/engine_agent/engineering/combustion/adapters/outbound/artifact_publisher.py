"""燃烧室后处理产物解析的出站适配器。"""

from __future__ import annotations

from typing import Any

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionRunInput,
)
from engine_agent.tooling.contracts import ExecutionContext


def _resolve_postprocess_artifact(
    context: ExecutionContext,
    run_id: str,
    artifact_name: str,
) -> dict[str, Any] | None:
    """Resolve one published Fluent image by managed run identity."""

    safe_run_id = CombustionRunInput(run_id=run_id).run_id
    allowed_names = {
        "mid_total_temperature.png",
        "surface_fields.png",
        "residuals.png",
        "performance_history.png",
    }
    normalized_name = str(artifact_name or "").strip().casefold()
    if normalized_name not in allowed_names:
        raise ValueError("unsupported combustion postprocess artifact")
    repository = context.metadata.get("session_repository")
    if repository is None or not callable(getattr(repository, "list_artifacts", None)):
        raise RuntimeError("session artifact repository is unavailable")
    for artifact in repository.list_artifacts(run_id=safe_run_id):
        if artifact.get("session_id") != context.session_id:
            continue
        if str(artifact.get("name") or "").casefold() != normalized_name:
            continue
        if artifact.get("status") != "ready" or artifact.get("is_directory"):
            continue
        artifact_id = str(artifact.get("artifact_id") or "")
        if not artifact_id:
            continue
        return {
            "artifact_id": artifact_id,
            "url": f"/api/artifacts/{artifact_id}",
            "name": artifact.get("name"),
            "kind": artifact.get("kind"),
            "run_id": safe_run_id,
        }
    return None
