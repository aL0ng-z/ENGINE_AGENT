"""Shared managed-run helpers for non-compressor engineering components.

The compressor owns a richer versioned-design lifecycle.  Overall performance,
turbine, and combustor tools still use the same canonical RunManager and Artifact
contracts, but their source pipelines operate on one self-contained output bundle.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Mapping

from engine_agent.platform.run_manager import ArtifactRecord, RunManager
from engine_agent.platform.design_identity import design_task_id_for_execution
from engine_agent.tooling.contracts import ExecutionContext, RunContext


@dataclass(frozen=True, slots=True)
class ComponentRun:
    """One canonical component attempt and its private writable bundle."""

    component_id: str
    kind: str
    manager: RunManager
    execution: ExecutionContext
    run_context: RunContext
    bundle_dir: Path

    @property
    def run_id(self) -> str:
        return self.run_context.run_id


def begin_component_run(
    context: ExecutionContext,
    *,
    component_id: str,
    kind: str,
    design_task_id: str | None = None,
    scheme_index: int = 1,
    design_version: int = 1,
    metadata: Mapping[str, Any] | None = None,
    run_context: RunContext | None = None,
) -> ComponentRun:
    """Allocate an immutable platform run and a private work bundle."""

    manager = context.metadata.get("run_manager")
    if not isinstance(manager, RunManager):
        raise RuntimeError("component execution requires the application RunManager")
    run_kind = f"{component_id}_{kind}"
    run_context = run_context or manager.start(
        session_id=context.session_id,
        turn_id=context.turn_id,
        execution_id=context.execution_id,
        design_task_id=design_task_id
        or (
            design_task_id_for_execution(
                context.execution_id, tool_call_id=context.metadata["tool_call_id"]
            )
            if context.metadata.get("tool_call_id")
            else context.execution_id
        ),
        scheme_index=scheme_index,
        design_version=design_version,
        kind=run_kind,
        metadata={"component_id": component_id, **dict(metadata or {})},
    )
    bundle_dir = run_context.work_path(manager.runtime_paths, "bundle")
    bundle_dir.mkdir(parents=True, exist_ok=False)
    return ComponentRun(
        component_id=component_id,
        kind=run_kind,
        manager=manager,
        execution=context,
        run_context=run_context,
        bundle_dir=bundle_dir,
    )


def fail_component_run(run: ComponentRun, error: BaseException | str) -> None:
    """Best-effort terminal failure transition that preserves diagnostics."""

    message = str(error) or type(error).__name__
    current = run.manager.repository.get_run(run.run_id)
    if current is not None and current.get("status") == "running":
        run.manager.transition(
            run.run_id,
            "failed",
            error=message,
            event_type="failed",
            stage="terminal",
        )


def publish_component_run(
    run: ComponentRun,
    *,
    result_name: str,
    domain_status: str = "success",
    explicit_files: Mapping[str, Mapping[str, Any] | str] | None = None,
    logical_directories: Mapping[str, str] | None = None,
    include_all_files: bool = False,
    result_metadata: Mapping[str, Any] | None = None,
) -> tuple[ArtifactRecord, ...]:
    """Atomically publish a component bundle through the canonical manifest."""

    if result_metadata is not None:
        (run.bundle_dir / "result_source.json").write_text(
            json.dumps(dict(result_metadata), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        explicit_files = {**dict(explicit_files or {}), "result_source.json": "result_provenance"}
    return run.manager.publish_from_work(
        run.run_context,
        run.bundle_dir,
        session_id=run.execution.session_id,
        turn_id=run.execution.turn_id,
        execution_id=run.execution.execution_id,
        kind=run.kind,
        name=result_name,
        include_key_files=True,
        include_all_files=include_all_files,
        explicit_files=explicit_files,
        logical_directories=logical_directories,
        domain_status=domain_status,
    )


def artifact_payload(records: tuple[ArtifactRecord, ...]) -> list[dict[str, Any]]:
    """Return browser-safe identifiers without exposing local paths."""

    return [
        {
            "artifact_id": record.artifact_id,
            "name": record.name or Path(record.relative_path).name,
            "kind": record.kind,
            "role": record.role,
            "url": record.download_url,
            "size_bytes": record.size_bytes,
            "is_directory": record.is_directory,
        }
        for record in records
    ]


def artifact_url_for_name(
    records: tuple[ArtifactRecord, ...],
    name: str,
) -> str | None:
    """Find the first published child artifact with the requested basename."""

    for record in records:
        if (record.name or Path(record.relative_path).name) == name:
            return record.download_url
    return None


__all__ = [
    "ComponentRun",
    "artifact_payload",
    "artifact_url_for_name",
    "begin_component_run",
    "fail_component_run",
    "publish_component_run",
]
