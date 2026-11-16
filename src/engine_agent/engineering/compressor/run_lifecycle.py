"""Invocation-scoped run lifecycle for compressor engineering work."""

from __future__ import annotations
from engine_agent.tooling.contracts import ToolSpec
from .capabilities import missing_cfd_configuration
from .domain.identity import _RUN_KINDS

from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Any
from urllib.parse import quote
import uuid

from engine_agent.tooling.contracts import (
    ExecutionCancelled,
    ExecutionContext,
    RunContext,
    TaskResult,
    TaskStatus,
)
from engine_agent.platform.design_identity import design_task_id_for_execution

from .optimization.artifacts import FilesystemOptimizationArtifactWriter
from .geometry.assembly import read_centrifugal_row_periodicities
from .paths import (
    DesignVersionConflictError,
    design_storage_id,
)
from .visualization.artifacts import FilesystemVisualizationArtifactWriter

_MAX_RESULT_BYTES = 8 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")
_TERMINAL_STATUSES = frozenset({"succeeded", "recovered", "failed", "cancelled", "interrupted"})
_PATH_KEY_NAMES = frozenset({"folder", "source_file", "scheme_csv_paths"})
_DESIGN_PROMOTION_MARKER = ".design-promotion.json"
_PRESENTATION_MANIFEST = "presentation.json"
_PRESENTATION_SCHEMA = "engine-agent-presentation"
_PRESENTATION_SCHEMA_VERSION = 1
_DEFERRED_PROGRESS_STAGES = frozenset(
    {
        "generated",
        "optimization_scheme_complete",
        "simulation_complete",
        "visualization_image",
        "visualization_interactive",
        "visualization_pending",
    }
)
_CFD_FLOW_DOMAIN_ROWS = {
    "impeller": "impeller",
    "diffuser_radial": "diff_rad",
    "diffuser_axial": "diff_ax",
}


@dataclass(frozen=True, slots=True)
class RunIdentity:
    design_task_id: str
    scheme_index: int
    design_version: int
    kind: str


def _run_identity_data(
    run_context: RunContext,
    identity: RunIdentity,
) -> dict[str, Any]:
    """Return the authoritative public identity for one managed run."""

    return {
        "run_id": run_context.run_id,
        "design_task_id": identity.design_task_id,
        "scheme_index": identity.scheme_index,
        "design_version": identity.design_version,
        "kind": identity.kind,
    }


def _result_with_run_identity(
    result: TaskResult,
    run_context: RunContext,
    identity: RunIdentity,
) -> TaskResult:
    """Attach the durable run identity before result publication or return."""

    if not isinstance(result, TaskResult):
        raise TypeError(f"managed tool returned {type(result).__name__}, expected TaskResult")
    return TaskResult(
        result.status,
        message=result.message,
        data={**dict(result.data), **_run_identity_data(run_context, identity)},
        artifacts=result.artifacts,
    )


def _publishes_partial_result(result: TaskResult) -> bool:
    """Return whether a partial computation explicitly preserves its artifacts.

    Partial engineering results are not published implicitly: callers must opt in
    after producing a self-consistent, resumable snapshot.  This also lets a
    cancellation-aware handler return completed work even though the shared
    cancellation token is already set.
    """

    return (
        result.status is TaskStatus.PARTIAL
        and isinstance(result.data, Mapping)
        and result.data.get("publish_partial") is True
    )


def _emit_engineering_run_event(
    progress: Any,
    run_context: RunContext,
    identity: RunIdentity,
    *,
    stage: str,
    status: str,
    progress_value: float,
    message: str,
) -> None:
    """Best-effort lifecycle observability must never change computation status."""

    try:
        progress.emit(
            {
                "stage": stage,
                "status": status,
                "progress": progress_value,
                "message": message,
                **_run_identity_data(run_context, identity),
                "analysis_type": identity.kind,
                "version": identity.design_version,
            }
        )
    except Exception as exc:
        print(
            f"[RunLifecycle] failed to emit {stage} "
            f"(run_id={run_context.run_id}): {type(exc).__name__}"
        )


@dataclass(frozen=True, slots=True)
class _StagedArtifact:
    token: str
    category: str
    name: str
    path: Path


@dataclass(frozen=True, slots=True)
class _PromotedDesignVersion:
    source: Path
    destination: Path
    identity: RunIdentity
    created: bool


class BufferedProgressSink:
    """Stream safe progress while holding commit-dependent presentation events."""

    def __init__(
        self,
        target: Any,
        *,
        defaults: Mapping[str, Any] | None = None,
        repository: Any | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        self.target = target
        self.defaults = dict(defaults or {})
        self.repository = repository
        self.session_id = session_id
        self.run_id = run_id
        self.events: list[dict[str, Any]] = []
        self.presentation_outcomes: list[dict[str, Any]] = []

    def emit(self, event: Mapping[str, Any]) -> None:
        prepared = {
            **self.defaults,
            **dict(event),
        }
        prepared.setdefault("event_id", f"progress_{uuid.uuid4().hex}")
        if prepared.get("stage") in {"visualization_start", "visualization_image"}:
            prepared.setdefault("generation_id", self.run_id or prepared["event_id"])
        if self._must_defer(prepared):
            self.events.append(prepared)
            return
        self._emit(prepared)

    def flush(self, replacements: Mapping[str, str] | None = None) -> None:
        mapping = dict(replacements or {})
        for event in self.events:
            if event.get("stage") == "visualization_pending":
                continue
            self._emit(_replace_tokens(event, mapping))
        self.events.clear()

    def discard(self) -> None:
        """Drop commit-dependent events after a failed/cancelled publication."""

        self.events.clear()

    def report_publication_error(self, message: str) -> None:
        self._emit(
            {
                **self.defaults,
                "event_id": f"progress_{uuid.uuid4().hex}",
                "stage": "simulation_error",
                "progress": 0,
                "message": message,
                "error_code": "artifact_publication_failed",
            }
        )

    def presentation_requests(self) -> tuple[dict[str, Any], ...]:
        """Return buffered presentation requests without exposing their source paths."""

        return tuple(
            dict(event) for event in self.events if event.get("stage") == "visualization_pending"
        )

    def activate_presentations(
        self,
        launcher: Any,
        *,
        published_presentations: Mapping[str, Any],
        presentation_sink: Any | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """Resolve buffered presentation requests after their Artifacts are ready."""

        outcomes: list[dict[str, Any]] = []
        for event in self.events:
            if event.get("stage") != "visualization_pending":
                continue
            viz_type = str(event.get("viz_type") or self.defaults.get("analysis_type") or "")
            source_value = event.get("presentation_path")
            source_key = (
                os.fspath(Path(os.path.abspath(source_value)))
                if isinstance(source_value, (str, os.PathLike))
                else ""
            )
            published = published_presentations.get(source_key)
            artifact_id = (
                str(
                    published.artifact_id
                    if hasattr(published, "artifact_id")
                    else published.get("artifact_id")
                )
                if published is not None
                else ""
            )
            base_url = str(event.get("viewer_base_url") or "").rstrip("/")
            visualization_url = (
                f"{base_url}/?artifact_id={quote(artifact_id, safe='')}"
                if base_url and artifact_id
                else ""
            )
            registration_error = ""
            if not artifact_id:
                registration_error = "已发布结果中缺少对应的可视化目录 Artifact"
            try:
                port = int(event.get("viewer_port") or 9000)
                started = bool(artifact_id and launcher(port=port, artifact_id=artifact_id))
            except Exception as exc:
                started = False
                failure_message = f"Viewer 启动异常: {exc}"
            else:
                failure_message = registration_error or "Viewer 未能加载已发布的可视化数据"

            if started:
                outcome = {
                    "status": "ready",
                    "viewer_status": "ready",
                    "artifact_id": artifact_id,
                    "visualization_url": visualization_url,
                    "viz_type": viz_type,
                    "retryable": False,
                    "message": (
                        "结构强度可视化服务已就绪"
                        if viz_type == "structural"
                        else "流场可视化服务已就绪"
                    ),
                }
                event.update(
                    stage="visualization_interactive",
                    progress=99,
                    message=outcome["message"],
                    viewer_status="ready",
                    retryable=False,
                )
            else:
                outcome = {
                    "status": "unavailable",
                    "viewer_status": "unavailable",
                    "artifact_id": artifact_id,
                    "visualization_url": "",
                    "viz_type": viz_type,
                    "retryable": not bool(registration_error),
                    "message": failure_message,
                }
                event.update(
                    stage="visualization_unavailable",
                    progress=99,
                    message=failure_message,
                    visualization_url="",
                    viewer_status="unavailable",
                    retryable=not bool(registration_error),
                    error_code=(
                        "presentation_registration_failed"
                        if registration_error
                        else "viewer_unavailable"
                    ),
                )

            finalize = getattr(presentation_sink, "finalize", None)
            if callable(finalize) and artifact_id:
                try:
                    finalized = finalize({**event, **outcome})
                    if (
                        started
                        and isinstance(finalized, Mapping)
                        and finalized.get("visualization_url")
                    ):
                        visualization_url = str(finalized["visualization_url"])
                        outcome["visualization_url"] = visualization_url
                        event["visualization_url"] = visualization_url
                except Exception as exc:
                    outcome.setdefault("warnings", []).append(f"可视化历史记录失败: {exc}")
            event.pop("presentation_path", None)
            event.pop("viewer_base_url", None)
            event["artifact_id"] = artifact_id
            if started:
                event["visualization_url"] = visualization_url
            outcomes.append(outcome)

        self.presentation_outcomes = outcomes
        return tuple(outcomes)

    @staticmethod
    def _contains_pending_reference(value: Any) -> bool:
        if isinstance(value, str):
            return value.startswith(("artifact-pending://", "artifact-manifest://"))
        if isinstance(value, Mapping):
            return any(
                BufferedProgressSink._contains_pending_reference(item) for item in value.values()
            )
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(BufferedProgressSink._contains_pending_reference(item) for item in value)
        return False

    @staticmethod
    def _has_commit_dependent_location(event: Mapping[str, Any]) -> bool:
        for key, value in event.items():
            key_text = str(key)
            if (
                key_text.endswith(("_path", "_paths", "_dir", "_folder"))
                or key_text in _PATH_KEY_NAMES
            ) and value not in (None, ""):
                return True
        return False

    def _must_defer(self, event: Mapping[str, Any]) -> bool:
        return (
            str(event.get("stage") or "") in _DEFERRED_PROGRESS_STAGES
            or self._contains_pending_reference(event)
            or self._has_commit_dependent_location(event)
        )

    def _emit(self, event: Mapping[str, Any]) -> None:
        payload = dict(event)
        self.target.emit(payload)
        self._record_run_event(payload)

    def _record_run_event(self, event: Mapping[str, Any]) -> None:
        if self.repository is None or self.run_id is None:
            return
        stage = str(event.get("stage") or "")
        if stage == "engineering_run_started":
            description = ("engineering_run_started", "engineering", "running")
        elif stage == "engineering_run_completed":
            description = (
                "engineering_run_completed",
                "terminal",
                str(event.get("status") or "unknown"),
            )
        else:
            mapping = {
                "solver_monitor_ready": (
                    "monitor_ready",
                    "monitor",
                    "ready",
                ),
                "simulation_solve_start": ("monitor_started", "monitor", "running"),
                "simulation_solve_end": (
                    "monitor_stopped",
                    "monitor",
                    str(event.get("solve_status") or "finished"),
                ),
                "visualization_interactive": (
                    "presentation_ready",
                    "presentation",
                    "ready",
                ),
                "visualization_unavailable": (
                    "presentation_unavailable",
                    "presentation",
                    "unavailable",
                ),
            }
            description = mapping.get(stage)
        if description is None:
            return
        event_type, event_stage, status = description
        detail = {
            key: value
            for key, value in event.items()
            if key
            in {
                "analysis_type",
                "artifact_id",
                "design_task_id",
                "design_version",
                "error_code",
                "kind",
                "message",
                "monitor_id",
                "retryable",
                "run_id",
                "scheme_index",
                "solve_status",
                "status",
                "target_task",
                "version",
                "viewer_status",
                "visualization_url",
                "viz_type",
                "web_monitor_port",
                "web_monitor_url",
            }
        }
        try:
            self.repository.add_run_event(
                self.run_id,
                event_type,
                session_id=self.session_id,
                stage=event_stage,
                status=status,
                detail=detail,
            )
        except Exception as exc:
            print(f"[RunProgress] 记录 run_event 失败: {exc}")


class StagingArtifactStore:
    """Copy invocation artifacts into work without completing the run early."""

    def __init__(self, runtime_paths: Any, run_context: RunContext) -> None:
        self.runtime_paths = runtime_paths
        self.run_context = run_context
        self.bundle_dir = run_context.work_path(runtime_paths, "publication")
        self.artifact_dir = self.bundle_dir / "artifacts"
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self.staged: list[_StagedArtifact] = []

    @staticmethod
    def _validate_source(source: Path) -> Path:
        candidate = source.expanduser().resolve()
        if not os.path.lexists(candidate):
            raise FileNotFoundError(candidate)
        info = os.lstat(candidate)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse):
            raise ValueError(f"artifact source must not be a link or reparse point: {candidate}")
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"artifact source must be a regular file: {candidate}")
        return candidate

    @staticmethod
    def _safe_name(value: str) -> str:
        name = Path(value).name
        if name != value or value in {"", ".", ".."}:
            raise ValueError(f"invalid artifact name: {value!r}")
        normalized = _SAFE_NAME.sub("_", name).strip("._")
        if not normalized:
            raise ValueError(f"invalid artifact name: {value!r}")
        return normalized[:180]

    def publish(
        self,
        source: Path,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str,
        category: str,
        name: str | None = None,
        run_context: RunContext | None = None,
        **_kwargs: Any,
    ) -> str:
        del session_id, execution_id, turn_id
        if run_context != self.run_context:
            raise ValueError("staged artifact run_context does not match the active run")
        source_path = self._validate_source(Path(source))
        target_name = self._safe_name(name or source_path.name)
        target = self.artifact_dir / target_name
        if target.exists():
            target = self.artifact_dir / (
                f"{Path(target_name).stem}-{uuid.uuid4().hex[:8]}{Path(target_name).suffix}"
            )
        shutil.copyfile(source_path, target)
        token = f"artifact-pending://{uuid.uuid4().hex}"
        self.staged.append(
            _StagedArtifact(token=token, category=str(category), name=target.name, path=target)
        )
        return token


def _write_design_manifest(path: Path, identity: RunIdentity, manager: Any) -> None:
    artifacts = []
    for child in sorted(path.rglob("*"), key=lambda item: item.as_posix()):
        if not child.is_file() or child.name == "manifest.json":
            continue
        size, digest = manager._file_digest(child)
        artifacts.append(
            {
                "name": child.relative_to(path).as_posix(),
                "size_bytes": size,
                "sha256": digest,
            }
        )
    payload = {
        "schema_version": 2,
        "parameter_contract": "centrifugal-22d-v1",
        "design_storage_id": design_storage_id(identity.design_task_id),
        "design_task_id": identity.design_task_id,
        "scheme_index": identity.scheme_index,
        "design_version": identity.design_version,
        "relative_path": Path(
            "designs",
            design_storage_id(identity.design_task_id),
            f"scheme_{identity.scheme_index:04d}",
            f"v{identity.design_version:04d}",
        ).as_posix(),
        "status": "succeeded",
        "artifacts": artifacts,
    }
    (path / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _ensure_staged_design_identity(path: Path, identity: RunIdentity, manager: Any) -> bytes:
    payload = (
        json.dumps(
            {
                "schema_version": 2,
                "parameter_contract": "centrifugal-22d-v1",
                "design_storage_id": design_storage_id(identity.design_task_id),
                "design_task_id": identity.design_task_id,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    path = manager._lexical_runtime_path(path)
    if os.path.lexists(path):
        manager._validate_entry(path)
        if not path.is_file() or path.read_bytes() != payload:
            raise DesignVersionConflictError(
                f"staged design identity conflicts with run identity: {path}"
            )
        return payload
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    manager._validate_entry(path)
    return payload


def _publish_task_identity(
    source: Path, destination: Path, *, temporary: Path, manager: Any
) -> None:
    if not source.is_file():
        return
    payload = source.read_bytes()
    destination = manager._lexical_runtime_path(destination)
    temporary = manager._lexical_runtime_path(temporary)
    destination.parent.mkdir(parents=True, exist_ok=True)
    manager._lexical_runtime_path(destination)
    manager._lexical_runtime_path(temporary)
    if destination.exists():
        if destination.read_bytes() != payload:
            raise DesignVersionConflictError(
                f"immutable design identity already exists: {destination}"
            )
        return
    if os.path.lexists(temporary):
        manager._reject_link_or_reparse(temporary)
        temporary.unlink()
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if destination.read_bytes() != payload:
                raise DesignVersionConflictError(
                    f"immutable design identity already exists: {destination}"
                )
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if os.path.lexists(temporary):
            manager._reject_link_or_reparse(temporary)
            temporary.unlink()


def _promote_staged_design_version(
    manager: Any,
    staging: StagingArtifactStore,
    identity: RunIdentity,
) -> tuple[Path | None, bool]:
    """Atomically promote a complete staged design directory after handler success."""

    if identity.kind != "design":
        return None, False
    try:
        storage_id = design_storage_id(identity.design_task_id)
    except ValueError:
        return None, False
    staged_task = staging.bundle_dir / "designs" / storage_id
    source = staged_task / f"scheme_{identity.scheme_index:04d}" / f"v{identity.design_version:04d}"
    if not source.is_dir():
        return None, False
    manager._validate_entry(source)
    _write_design_manifest(source, identity, manager)
    destination_task = Path(manager.runtime_paths.designs_dir) / storage_id
    destination = (
        destination_task / f"scheme_{identity.scheme_index:04d}" / f"v{identity.design_version:04d}"
    )
    source_digest = manager._directory_digest(source)
    identity_source = staged_task / "design.json"
    identity_payload = _ensure_staged_design_identity(identity_source, identity, manager)
    identity_destination = destination_task / "design.json"
    identity_temporary = destination_task / (f".design.json.{staging.run_context.run_id}.tmp")
    version_temporary = destination.parent / (
        f".{destination.name}.{staging.run_context.run_id}.tmp"
    )
    destination_task = manager._lexical_runtime_path(destination_task)
    destination = manager._lexical_runtime_path(destination)
    identity_destination = manager._lexical_runtime_path(identity_destination)
    identity_temporary = manager._lexical_runtime_path(identity_temporary)
    version_temporary = manager._lexical_runtime_path(version_temporary)
    identity_existed = identity_destination.is_file()
    destination_existed = os.path.lexists(destination)
    marker_path = staging.run_context.work_path(manager.runtime_paths, _DESIGN_PROMOTION_MARKER)
    marker_payload = {
        "format": "engine-agent-design-promotion",
        "version": 1,
        "run_id": staging.run_context.run_id,
        "design_task_id": identity.design_task_id,
        "scheme_index": identity.scheme_index,
        "design_version": identity.design_version,
        "source_relative_path": source.relative_to(manager.runtime_paths.data_dir).as_posix(),
        "destination_relative_path": destination.relative_to(
            manager.runtime_paths.data_dir
        ).as_posix(),
        "size_bytes": source_digest[0],
        "sha256": source_digest[1],
        "identity_relative_path": identity_destination.relative_to(
            manager.runtime_paths.data_dir
        ).as_posix(),
        "identity_existed": identity_existed,
        "destination_existed": destination_existed,
        "identity_size_bytes": len(identity_payload),
        "identity_sha256": hashlib.sha256(identity_payload).hexdigest(),
        "identity_temporary_relative_path": identity_temporary.relative_to(
            manager.runtime_paths.data_dir
        ).as_posix(),
    }
    encoded = (
        json.dumps(marker_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    temporary_marker = marker_path.with_name(f".{marker_path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary_marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary_marker, marker_path)
    _publish_task_identity(
        identity_source,
        identity_destination,
        temporary=identity_temporary,
        manager=manager,
    )
    if destination.exists():
        manager._validate_entry(destination)
        if manager._directory_digest(destination) != source_digest:
            raise DesignVersionConflictError(
                f"immutable design version already exists: {destination}"
            )
        return destination, False
    manager._lexical_runtime_path(destination.parent)
    destination.parent.mkdir(parents=True, exist_ok=True)
    manager._lexical_runtime_path(destination)
    manager._lexical_runtime_path(version_temporary)
    if os.path.lexists(version_temporary):
        manager._reject_link_or_reparse(version_temporary)
        shutil.rmtree(version_temporary)
    shutil.copytree(source, version_temporary)
    manager._validate_entry(version_temporary)
    if manager._directory_digest(version_temporary) != source_digest:
        manager._reject_link_or_reparse(version_temporary)
        shutil.rmtree(version_temporary)
        raise RuntimeError("staged design copy checksum mismatch")
    try:
        os.replace(version_temporary, destination)
        return destination, True
    except OSError:
        if destination.is_dir() and manager._directory_digest(destination) == source_digest:
            if os.path.lexists(version_temporary):
                manager._reject_link_or_reparse(version_temporary)
                shutil.rmtree(version_temporary)
            return destination, False
        if os.path.lexists(version_temporary):
            manager._reject_link_or_reparse(version_temporary)
            shutil.rmtree(version_temporary)
        raise


def _design_batch_count(result: TaskResult, identity: RunIdentity) -> int | None:
    """Return a validated production design batch size, if this is a batch result."""

    if identity.kind != "design" or not isinstance(result.data, Mapping):
        return None
    raw_count = result.data.get("scheme_count")
    if raw_count is None:
        return None
    if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 1:
        raise ValueError("design result scheme_count must be a positive integer")
    if result.data.get("task_id") != identity.design_task_id:
        raise ValueError("design result task_id does not match the managed run identity")
    return raw_count


def _validate_staged_design_batch(
    manager: Any,
    staging: StagingArtifactStore,
    identity: RunIdentity,
    result: TaskResult,
    scheme_count: int,
) -> tuple[Path, tuple[tuple[RunIdentity, Path, Path], ...]]:
    """Validate every v1 scheme and its returned references before publication."""

    if identity.scheme_index != 1:
        raise ValueError("a design batch run must use scheme_index=1 as its source identity")
    storage_id = design_storage_id(identity.design_task_id)
    staged_task = staging.bundle_dir / "designs" / storage_id
    manager._validate_entry(staged_task)
    expected_scheme_names = {f"scheme_{index:04d}" for index in range(1, scheme_count + 1)}
    actual_scheme_names = {child.name for child in staged_task.iterdir() if child.is_dir()}
    if actual_scheme_names != expected_scheme_names:
        raise ValueError(
            "design batch must contain exactly schemes 1..scheme_count; "
            f"expected={sorted(expected_scheme_names)}, actual={sorted(actual_scheme_names)}"
        )
    unexpected_files = [
        child.name
        for child in staged_task.iterdir()
        if child.is_file() and child.name != "design.json"
    ]
    if unexpected_files:
        raise ValueError(f"unexpected files at design batch root: {sorted(unexpected_files)}")

    returned_paths = result.data.get("scheme_csv_paths", {})
    if not isinstance(returned_paths, Mapping) or len(returned_paths) != scheme_count:
        raise ValueError("design result must return one scheme_csv_paths entry per scheme")
    versions: list[tuple[RunIdentity, Path, Path]] = []
    destination_task = Path(manager.runtime_paths.designs_dir) / storage_id
    for scheme_index in range(1, scheme_count + 1):
        scheme_dir = staged_task / f"scheme_{scheme_index:04d}"
        version_name = f"v{identity.design_version:04d}"
        version_dirs = {child.name for child in scheme_dir.iterdir() if child.is_dir()}
        if version_dirs != {version_name}:
            raise ValueError(
                f"scheme {scheme_index} must contain exactly {version_name}: "
                f"{sorted(version_dirs)}"
            )
        scheme_identity = RunIdentity(
            design_task_id=identity.design_task_id,
            scheme_index=scheme_index,
            design_version=identity.design_version,
            kind=identity.kind,
        )
        source = scheme_dir / version_name
        manager._validate_entry(source)
        expected_csv = source / f"scheme{scheme_index}_v{identity.design_version}.csv"
        if not expected_csv.is_file():
            raise ValueError(f"design batch is missing canonical CSV: {expected_csv.name}")
        returned = returned_paths.get(scheme_index, returned_paths.get(str(scheme_index)))
        if returned is None or Path(os.path.abspath(os.fspath(returned))) != Path(
            os.path.abspath(expected_csv)
        ):
            raise ValueError(f"scheme {scheme_index} result CSV does not match its staged version")
        _write_design_manifest(source, scheme_identity, manager)
        destination = destination_task / f"scheme_{scheme_index:04d}" / version_name
        versions.append((scheme_identity, source, destination))

    first_source = versions[0][1]
    csv_path = result.data.get("csv_path")
    csv_dir = result.data.get("csv_dir")
    if Path(os.path.abspath(os.fspath(csv_path))) != Path(
        os.path.abspath(first_source / f"scheme1_v{identity.design_version}.csv")
    ):
        raise ValueError("design result csv_path does not identify scheme 1")
    if Path(os.path.abspath(os.fspath(csv_dir))) != Path(os.path.abspath(first_source)):
        raise ValueError("design result csv_dir does not identify scheme 1 version directory")
    _ensure_staged_design_identity(staged_task / "design.json", identity, manager)
    manager._validate_entry(staged_task)
    return staged_task, tuple(versions)


def _promote_staged_design_batch(
    manager: Any,
    staging: StagingArtifactStore,
    identity: RunIdentity,
    result: TaskResult,
    scheme_count: int,
) -> tuple[_PromotedDesignVersion, ...]:
    """Atomically publish a complete, manifest-validated Top-k design task."""

    staged_task, versions = _validate_staged_design_batch(
        manager, staging, identity, result, scheme_count
    )
    storage_id = design_storage_id(identity.design_task_id)
    destination_task = manager._lexical_runtime_path(
        Path(manager.runtime_paths.designs_dir) / storage_id
    )
    temporary = manager._lexical_runtime_path(
        Path(manager.runtime_paths.designs_dir) / f".{storage_id}.{staging.run_context.run_id}.tmp"
    )
    source_digest = manager._directory_digest(staged_task)
    destination_existed = os.path.lexists(destination_task)
    marker_path = staging.run_context.work_path(manager.runtime_paths, _DESIGN_PROMOTION_MARKER)
    marker_payload = {
        "format": "engine-agent-design-promotion",
        "version": 2,
        "run_id": staging.run_context.run_id,
        "design_task_id": identity.design_task_id,
        "scheme_index": identity.scheme_index,
        "design_version": identity.design_version,
        "scheme_count": scheme_count,
        "source_relative_path": staged_task.relative_to(manager.runtime_paths.data_dir).as_posix(),
        "destination_relative_path": destination_task.relative_to(
            manager.runtime_paths.data_dir
        ).as_posix(),
        "temporary_relative_path": temporary.relative_to(manager.runtime_paths.data_dir).as_posix(),
        "size_bytes": source_digest[0],
        "sha256": source_digest[1],
        "destination_existed": destination_existed,
    }
    encoded = (
        json.dumps(marker_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    temporary_marker = marker_path.with_name(f".{marker_path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary_marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary_marker, marker_path)

    created = False
    if destination_existed:
        manager._validate_entry(destination_task)
        if (
            not destination_task.is_dir()
            or manager._directory_digest(destination_task) != source_digest
        ):
            raise DesignVersionConflictError(
                f"immutable design task already exists: {destination_task}"
            )
    else:
        if os.path.lexists(temporary):
            manager._reject_link_or_reparse(temporary)
            shutil.rmtree(temporary)
        shutil.copytree(staged_task, temporary)
        manager._validate_entry(temporary)
        if manager._directory_digest(temporary) != source_digest:
            shutil.rmtree(temporary)
            raise RuntimeError("staged design batch copy checksum mismatch")
        try:
            os.replace(temporary, destination_task)
            created = True
        except OSError:
            if (
                destination_task.is_dir()
                and manager._directory_digest(destination_task) == source_digest
            ):
                if os.path.lexists(temporary):
                    shutil.rmtree(temporary)
            else:
                if os.path.lexists(temporary):
                    shutil.rmtree(temporary)
                raise

    return tuple(
        _PromotedDesignVersion(
            source=source,
            destination=destination,
            identity=scheme_identity,
            created=created,
        )
        for scheme_identity, source, destination in versions
    )


def _promote_staged_design_versions(
    manager: Any,
    staging: StagingArtifactStore,
    identity: RunIdentity,
    result: TaskResult,
) -> tuple[_PromotedDesignVersion, ...]:
    batch_count = _design_batch_count(result, identity)
    if batch_count is not None:
        return _promote_staged_design_batch(manager, staging, identity, result, batch_count)
    destination, created = _promote_staged_design_version(manager, staging, identity)
    if destination is None:
        return ()
    source = (
        staging.bundle_dir
        / "designs"
        / design_storage_id(identity.design_task_id)
        / f"scheme_{identity.scheme_index:04d}"
        / f"v{identity.design_version:04d}"
    )
    return (
        _PromotedDesignVersion(
            source=source,
            destination=destination,
            identity=identity,
            created=created,
        ),
    )


def _clear_design_promotion_marker(manager: Any, run_context: RunContext) -> None:
    marker = run_context.work_path(manager.runtime_paths, _DESIGN_PROMOTION_MARKER)
    if os.path.lexists(marker):
        manager._reject_link_or_reparse(marker)
        marker.unlink()


def _rollback_design_promotion(manager: Any, run_context: RunContext) -> None:
    """Use the same marker validator as startup reconciliation for immediate rollback."""

    marker = run_context.work_path(manager.runtime_paths, _DESIGN_PROMOTION_MARKER)
    if not os.path.lexists(marker):
        return
    run = manager.repository.get_run(run_context.run_id)
    if run is None:
        raise RuntimeError("cannot roll back design promotion for a missing run")
    from engine_agent.platform.maintenance import StorageMaintenance

    rolled_back = StorageMaintenance(
        manager.runtime_paths,
        manager.repository,
        run_manager=manager,
    ).rollback_incomplete_design_promotion(run)
    if rolled_back is None and os.path.lexists(marker):
        raise RuntimeError("design promotion marker failed strict rollback validation")


def _replace_tokens(value: Any, replacements: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        return replacements.get(value, value)
    if isinstance(value, list):
        return [_replace_tokens(item, replacements) for item in value]
    if isinstance(value, tuple):
        return tuple(_replace_tokens(item, replacements) for item in value)
    if isinstance(value, Path):
        raw = os.fspath(value)
        return replacements.get(raw, replacements.get(value.as_posix(), value.as_posix()))
    if isinstance(value, Mapping):
        return {str(key): _replace_tokens(item, replacements) for key, item in value.items()}
    return value


def _is_path_key(key: str | None) -> bool:
    return bool(
        key
        and (
            key in _PATH_KEY_NAMES
            or key.endswith("_path")
            or key.endswith("_paths")
            or key.endswith("_dir")
        )
    )


def _logical_result_directories(bundle_dir: Path) -> dict[str, str]:
    engineering = bundle_dir / "engineering"
    if not engineering.is_dir():
        return {}
    result = {"engineering": "engineering"}
    categories = {
        "cfd_results": "cfd",
        "structural_results": "structural",
        "geomturbo_files": "geomturbo",
        "characteristic_results": "characteristic",
    }
    for name, kind in categories.items():
        category = engineering / name
        if not category.is_dir():
            continue
        populated = {child.parent for child in category.rglob("*") if child.is_file()}
        most_specific = {
            directory
            for directory in populated
            if not any(other != directory and directory in other.parents for other in populated)
        }
        selected_directories = set(most_specific or {category})
        if name == "characteristic_results":
            # A multi-speed characteristic run writes combined files in the
            # scheme root and per-speed files below it.  Keep both the existing
            # most-specific directories and the public scheme-level directory
            # returned by characteristic_line_tool.
            for directory in populated:
                relative = directory.relative_to(category)
                if len(relative.parts) == 2:
                    scheme_root = directory
                elif len(relative.parts) > 2:
                    scheme_root = category.joinpath(*relative.parts[:2])
                else:
                    continue
                if scheme_root.is_dir():
                    selected_directories.add(scheme_root)
        for directory in sorted(selected_directories, key=lambda item: item.as_posix()):
            result[directory.relative_to(bundle_dir).as_posix()] = kind
    return result


def _presentation_payload_digest(directory: Path) -> tuple[int, str, list[Path]]:
    """Hash one presentation directory without including its self-describing manifest."""

    digest = hashlib.sha256()
    total = 0
    files: list[Path] = []
    manifest = directory / _PRESENTATION_MANIFEST
    for child in sorted(directory.rglob("*"), key=lambda item: item.as_posix()):
        if child == manifest:
            continue
        info = os.lstat(child)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse):
            raise ValueError(f"presentation directory contains a symlink/reparse point: {child}")
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"unsupported presentation entry: {child}")
        child_digest = hashlib.sha256()
        size = 0
        with child.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                child_digest.update(chunk)
        relative = child.relative_to(directory).as_posix()
        total += size
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\0")
        digest.update(child_digest.hexdigest().encode("ascii"))
        digest.update(b"\n")
        files.append(child)
    return total, digest.hexdigest(), files


def _write_presentation_manifest(
    directory: Path,
    *,
    run_context: RunContext,
    viz_type: str,
) -> None:
    """Write an identity-bound recovery manifest beside clean Viewer data."""

    total, digest, files = _presentation_payload_digest(directory)
    direct_names = [child.name.casefold() for child in files if child.parent == directory]
    signature = {
        "file_count": len(files),
        "flow_csv_count": sum(name.endswith("_flow.csv") for name in direct_names),
        "plt_count": sum(name.endswith(".plt") for name in direct_names),
        "has_performance": "performance.txt" in direct_names,
    }
    if viz_type == "structural" and signature["plt_count"] < 1:
        raise ValueError("structural presentation requires at least one .plt file")
    if viz_type == "cfd" and (signature["flow_csv_count"] < 1 or not signature["has_performance"]):
        raise ValueError("CFD presentation requires *_flow.csv and performance.txt")
    domain_periodicities: dict[str, int] = {}
    blade_periodicity: int | None = None
    if viz_type == "cfd":
        mesh_directory = directory.parent / "mesh"
        geomturbo_files = sorted(mesh_directory.glob("*.geomTurbo"))
        if geomturbo_files:
            row_periodicities = read_centrifugal_row_periodicities(geomturbo_files[0])
            domain_periodicities = {
                domain: row_periodicities[row]
                for row, domain in _CFD_FLOW_DOMAIN_ROWS.items()
                if row in row_periodicities
            }
    elif viz_type == "structural":
        geomturbo_files = sorted(directory.glob("scheme*_scaled.geomTurbo"))
        if not geomturbo_files:
            geomturbo_files = sorted(directory.glob("*.geomTurbo"))
        for geomturbo_file in geomturbo_files:
            try:
                candidate = read_centrifugal_row_periodicities(geomturbo_file).get("impeller")
            except (OSError, UnicodeError, ValueError):
                continue
            if candidate is not None:
                blade_periodicity = int(candidate)
                break
    payload = {
        "schema": _PRESENTATION_SCHEMA,
        "version": _PRESENTATION_SCHEMA_VERSION,
        "run_id": run_context.run_id,
        "kind": viz_type,
        "design_task_id": run_context.design_task_id,
        "scheme_index": run_context.scheme_index,
        "design_version": run_context.design_version,
        "payload": {
            "size_bytes": total,
            "sha256": digest,
        },
        "signature": signature,
    }
    if domain_periodicities:
        payload["domain_periodicities"] = domain_periodicities
    if blade_periodicity is not None:
        payload["blade_periodicity"] = int(blade_periodicity)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    target = directory / _PRESENTATION_MANIFEST
    if target.exists():
        if target.read_text(encoding="utf-8") != encoded:
            raise RuntimeError(f"presentation manifest conflicts with existing file: {target}")
        return
    # Keep the atomic sibling short enough for Windows workspaces that still
    # enforce MAX_PATH; the destination name and exclusive create retain safety.
    temporary = directory / f".p.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def _prepare_presentation_directories(
    bundle_dir: Path,
    run_context: RunContext,
    requests: tuple[Mapping[str, Any], ...],
    logical_directories: dict[str, str],
) -> dict[str, str]:
    """Validate pending presentation sources and make them explicit publish records."""

    prepared: dict[str, str] = {}
    for request in requests:
        viz_type = str(request.get("viz_type") or "")
        if viz_type not in {"cfd", "structural"}:
            raise ValueError(f"invalid managed presentation type: {viz_type!r}")
        raw_source = request.get("presentation_path")
        if not isinstance(raw_source, (str, os.PathLike)):
            raise ValueError("managed presentation request requires presentation_path")
        source = Path(os.path.abspath(raw_source))
        try:
            relative = source.relative_to(bundle_dir)
        except ValueError as exc:
            raise ValueError("managed presentation source must be inside publication") from exc
        if not source.is_dir():
            raise ValueError(f"managed presentation source is not a directory: {source}")
        relative_value = relative.as_posix()
        existing_kind = logical_directories.get(relative_value)
        if existing_kind is not None and existing_kind != viz_type:
            raise ValueError(
                f"presentation directory kind conflict: {relative_value} "
                f"({existing_kind!r} != {viz_type!r})"
            )
        _write_presentation_manifest(
            source,
            run_context=run_context,
            viz_type=viz_type,
        )
        logical_directories[relative_value] = viz_type
        prepared[os.fspath(source)] = relative_value
    return prepared


def _sanitize_result_paths(
    value: Any,
    *,
    runtime_root: Path,
    bundle_dir: Path,
    staged_urls: Mapping[str, str],
    logical_directories: Mapping[str, str],
    deferred: dict[str, str],
    replacements: dict[str, str],
    key: str | None = None,
) -> Any:
    if isinstance(value, Mapping):
        return {
            str(child_key): _sanitize_result_paths(
                child,
                runtime_root=runtime_root,
                bundle_dir=bundle_dir,
                staged_urls=staged_urls,
                logical_directories=logical_directories,
                deferred=deferred,
                replacements=replacements,
                key=str(child_key),
            )
            for child_key, child in value.items()
        }
    if isinstance(value, list):
        return [
            _sanitize_result_paths(
                child,
                runtime_root=runtime_root,
                bundle_dir=bundle_dir,
                staged_urls=staged_urls,
                logical_directories=logical_directories,
                deferred=deferred,
                replacements=replacements,
                key=key,
            )
            for child in value
        ]
    if isinstance(value, tuple):
        return tuple(
            _sanitize_result_paths(
                child,
                runtime_root=runtime_root,
                bundle_dir=bundle_dir,
                staged_urls=staged_urls,
                logical_directories=logical_directories,
                deferred=deferred,
                replacements=replacements,
                key=key,
            )
            for child in value
        )
    raw = os.fspath(value) if isinstance(value, Path) else value
    if not isinstance(raw, str) or raw.startswith(("/api/", "artifact-pending://")):
        return value
    candidate = Path(raw)
    if not candidate.is_absolute():
        return raw
    absolute = Path(os.path.abspath(candidate))
    normalized = os.fspath(absolute)
    direct_url = staged_urls.get(normalized)
    if direct_url is not None:
        replacements[raw] = direct_url
        replacements[normalized] = direct_url
        return direct_url
    try:
        relative = absolute.relative_to(bundle_dir)
    except ValueError:
        try:
            absolute.relative_to(runtime_root)
        except ValueError:
            if _is_path_key(key):
                raise ValueError(f"unmanifested absolute result path: {key}={raw!r}")
            return raw
        raise ValueError(f"unmanifested runtime result path: {key or '<value>'}={raw!r}")
    relative_value = relative.as_posix()
    if absolute.is_dir() and relative_value not in logical_directories:
        raise ValueError(f"unmanifested result directory: {key or '<value>'}={raw!r}")
    if not absolute.is_file() and not absolute.is_dir():
        raise ValueError(f"result path does not exist: {key or '<value>'}={raw!r}")
    token = f"artifact-manifest://{uuid.uuid4().hex}"
    deferred[token] = relative_value
    replacements[raw] = token
    replacements[normalized] = token
    return token


def _monitor_replay_file_metadata(
    data: Mapping[str, Any],
    *,
    bundle_dir: Path,
) -> dict[str, dict[str, Any]]:
    """Bind managed characteristic solver outputs to their monitor cases."""

    cases = data.get("convergence_cases")
    if not isinstance(cases, list):
        return {}
    monitor_id = data.get("monitor_id")
    metadata_by_relative: dict[str, dict[str, Any]] = {}
    for case in cases:
        if not isinstance(case, Mapping):
            continue
        case_id = case.get("case_id")
        raw_path = case.get("out_file")
        if not isinstance(case_id, str) or not case_id or not isinstance(raw_path, (str, Path)):
            continue
        candidate = Path(os.path.abspath(raw_path))
        try:
            relative = candidate.relative_to(bundle_dir)
        except ValueError:
            continue
        if not candidate.is_file() or candidate.suffix.lower() != ".out":
            continue
        metadata: dict[str, Any] = {"monitor_case_id": case_id}
        if isinstance(monitor_id, str) and monitor_id:
            metadata["monitor_id"] = monitor_id
        metadata_by_relative[relative.as_posix()] = metadata
    return metadata_by_relative


def _json_value(value: Any, *, path: str, active: set[int]) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path}: non-finite numbers are forbidden")
        return value
    if isinstance(value, Enum):
        return _json_value(value.value, path=path, active=active)
    if isinstance(value, Path):
        return value.as_posix()
    if type(value).__module__.startswith("numpy"):
        if hasattr(value, "item") and not hasattr(value, "shape"):
            return _json_value(value.item(), path=path, active=active)
        if hasattr(value, "tolist"):
            return _json_value(value.tolist(), path=path, active=active)
    if isinstance(value, (list, tuple)):
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path}: cyclic result graph")
        active.add(identity)
        try:
            return [
                _json_value(item, path=f"{path}[{index}]", active=active)
                for index, item in enumerate(value)
            ]
        finally:
            active.remove(identity)
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path}: cyclic result graph")
        active.add(identity)
        try:
            result: dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError(f"{path}: JSON object keys must be strings")
                result[key] = _json_value(item, path=f"{path}.{key}", active=active)
            return result
        finally:
            active.remove(identity)
    raise TypeError(f"{path}: unsupported result type {type(value).__name__}")


def _encode_result_document(
    result: TaskResult,
    *,
    tool_name: str,
    run_context: RunContext,
    pending_paths: Mapping[str, str],
) -> str:
    raw = _replace_tokens(result.to_dict(), pending_paths)
    document = {
        "schema": "engine-agent-engineering-result",
        "version": 1,
        "tool": tool_name,
        "run_id": run_context.run_id,
        "result": raw,
    }
    try:
        normalized = _json_value(document, path="$", active=set())
        encoded = (
            json.dumps(
                normalized,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        )
        if len(encoded.encode("utf-8")) > _MAX_RESULT_BYTES:
            raise ValueError("engineering result JSON exceeds 8 MiB")
        return encoded
    except (TypeError, ValueError) as exc:
        keys = sorted(str(key) for key in result.data) if isinstance(result.data, Mapping) else []
        summary = {
            "schema": "engine-agent-engineering-result",
            "version": 1,
            "tool": tool_name,
            "run_id": run_context.run_id,
            "status": result.status.value,
            "message": result.message,
            "result_keys": keys,
            "truncated": True,
            "reason": type(exc).__name__,
        }
        return (
            json.dumps(
                summary,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        )


def infer_run_identity(
    tool_name: str, payload: Any, context: ExecutionContext, kind: str
) -> RunIdentity:
    values = payload.model_dump(mode="python") if hasattr(payload, "model_dump") else dict(payload)
    metadata = context.metadata
    scheme_index = (
        values.get("scheme_index") or values.get("scheme_idx") or metadata.get("scheme_index") or 1
    )
    design_version = (
        values.get("design_version")
        or values.get("version")
        or metadata.get("design_version")
        or metadata.get("version")
        or 1
    )
    payload_design_task_id = values.get("design_task_id")
    if not payload_design_task_id and kind != "optimization":
        payload_design_task_id = values.get("task_id")
    design_task_id = payload_design_task_id or metadata.get("design_task_id")
    if not design_task_id:
        manager = metadata.get("run_manager")
        repository = getattr(manager, "repository", None)
        list_runs = getattr(repository, "list_runs", None)
        waiting = []
        if callable(list_runs):
            waiting = [
                run
                for run in list_runs(session_id=context.session_id, kind=kind)
                if run.get("status") == "waiting"
                and run.get("scheme_index") == int(scheme_index)
                and run.get("design_version") == int(design_version)
            ]
        if len(waiting) == 1:
            design_task_id = waiting[0]["design_task_id"]
        else:
            design_task_id = context.execution_id
    del tool_name
    return RunIdentity(
        design_task_id=str(design_task_id),
        scheme_index=int(scheme_index),
        design_version=int(design_version),
        kind=kind,
    )


def _start_or_retry(manager: Any, context: ExecutionContext, identity: RunIdentity) -> RunContext:
    if context.run_context is not None:
        return context.run_context
    repository = manager.repository
    run_metadata = {
        "tool": identity.kind,
        **dict(context.metadata.get("design_version_provenance") or {}),
    }
    prior = []
    list_runs = getattr(repository, "list_runs", None)
    if callable(list_runs):
        related = list_runs(
            session_id=context.session_id,
            design_task_id=identity.design_task_id,
            kind=identity.kind,
        )
        waiting = [
            run
            for run in related
            if run.get("scheme_index") == identity.scheme_index
            and run.get("design_version") == identity.design_version
            and run.get("status") == "waiting"
        ]
        if len(waiting) > 1:
            raise RuntimeError("multiple waiting runs exist for one engineering identity")
        if waiting:
            return manager.resume_waiting(
                waiting[0]["run_id"],
                session_id=context.session_id,
                design_task_id=identity.design_task_id,
                scheme_index=identity.scheme_index,
                design_version=identity.design_version,
                kind=identity.kind,
            )
        prior = [
            run
            for run in related
            if run.get("scheme_index") == identity.scheme_index
            and run.get("design_version") == identity.design_version
            and run.get("status") in _TERMINAL_STATUSES
        ]
    if prior:
        parent = max(prior, key=lambda run: (run.get("started_at") or "", run["run_id"]))
        if parent.get("status") in {"succeeded", "recovered"}:
            return manager.rerun(
                parent["run_id"],
                turn_id=context.turn_id,
                execution_id=context.execution_id,
                metadata=run_metadata,
            )
        return manager.retry(
            parent["run_id"],
            turn_id=context.turn_id,
            execution_id=context.execution_id,
            metadata=run_metadata,
        )
    return manager.start(
        session_id=context.session_id,
        turn_id=context.turn_id,
        execution_id=context.execution_id,
        design_task_id=identity.design_task_id,
        scheme_index=identity.scheme_index,
        design_version=identity.design_version,
        kind=identity.kind,
        metadata=run_metadata,
    )


def _transition_if_running(manager: Any, run_id: str, status: str, error: str) -> None:
    current = manager.repository.get_run(run_id)
    if current is not None and current.get("status") == "running":
        manager.transition(run_id, status, error=error, stage="terminal")


def _register_existing_once(
    manager: Any,
    path: Path,
    *,
    context: ExecutionContext,
    run_context: RunContext,
    kind: str,
    role: str = "result",
    status: str = "ready",
    artifact_identity: Mapping[str, Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> Any:
    relative = path.resolve().relative_to(manager.runtime_paths.data_dir).as_posix()
    existing = manager.repository.list_artifacts(run_id=run_context.run_id)
    for artifact in existing:
        if artifact.get("relative_path") == relative and artifact.get("kind") == kind:
            return artifact
    return manager.register_existing(
        path,
        session_id=context.session_id,
        turn_id=context.turn_id,
        execution_id=context.execution_id,
        run_context=run_context,
        role=role,
        kind=kind,
        retention="successful_result",
        status=status,
        artifact_identity=artifact_identity,
        metadata=metadata,
    )


def _register_run_sidecars(
    manager: Any,
    context: ExecutionContext,
    run_context: RunContext,
    identity: RunIdentity,
    *,
    status: str = "staged",
) -> None:
    """Stage stable input/log sidecars so publication promotes them transactionally."""

    input_manifest = run_context.input_path(manager.runtime_paths, "manifest.json")
    if input_manifest.is_file():
        _register_existing_once(
            manager,
            input_manifest,
            context=context,
            run_context=run_context,
            kind=f"{identity.kind}_input_manifest",
            role="input",
            status=status,
        )
    logs_root = run_context.logs_path(manager.runtime_paths)
    kind_logs = logs_root / identity.kind
    logs = (
        kind_logs
        if kind_logs.is_dir() and any(child.is_file() for child in kind_logs.rglob("*"))
        else logs_root
    )
    if logs.is_dir() and any(child.is_file() for child in logs.rglob("*")):
        _register_existing_once(
            manager,
            logs,
            context=context,
            run_context=run_context,
            kind=f"{identity.kind}_logs",
            role="log",
            status=status,
        )


def _register_terminal_run_sidecars(
    manager: Any,
    context: ExecutionContext,
    run_context: RunContext,
    identity: RunIdentity,
) -> None:
    """Keep failed/cancelled command diagnostics addressable as artifacts."""

    try:
        _register_run_sidecars(
            manager,
            context,
            run_context,
            identity,
            status="ready",
        )
    except Exception as exc:
        print(f"[RunLifecycle] terminal sidecar registration failed: {exc}")


def _register_design_artifacts(
    manager: Any,
    context: ExecutionContext,
    run_context: RunContext,
    promoted: tuple[_PromotedDesignVersion, ...],
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    if not promoted:
        return None, {}
    first = promoted[0]
    identity_path = first.destination.parents[1] / "design.json"
    if identity_path.is_file():
        identity_relative = (
            identity_path.resolve().relative_to(manager.runtime_paths.data_dir).as_posix()
        )
        usable_identity = None
        for artifact in manager.repository.list_artifacts():
            if (
                artifact.get("relative_path") == identity_relative
                and artifact.get("kind") == "design_identity"
                and artifact.get("status") in {"ready", "published", "available"}
            ):
                try:
                    manager.verify_artifact_record(artifact)
                except (OSError, TypeError, ValueError):
                    continue
                usable_identity = artifact
                break
        if usable_identity is None:
            _register_existing_once(
                manager,
                identity_path,
                context=context,
                run_context=run_context,
                kind="design_identity",
                status="staged",
            )
    refs: list[dict[str, Any]] = []
    source_urls: dict[str, str] = {}
    for item in promoted:
        artifact_identity = {
            "design_task_id": item.identity.design_task_id,
            "scheme_index": item.identity.scheme_index,
            "design_version": item.identity.design_version,
        }
        root_record = _register_existing_once(
            manager,
            item.destination,
            context=context,
            run_context=run_context,
            kind="design_version",
            status="staged",
            artifact_identity=artifact_identity,
        )
        root_id = (
            root_record.artifact_id
            if hasattr(root_record, "artifact_id")
            else root_record["artifact_id"]
        )
        root_url = f"/api/artifacts/{root_id}"
        source_urls[os.fspath(Path(os.path.abspath(item.source)))] = root_url
        refs.append(
            {
                "scheme_index": item.identity.scheme_index,
                "design_version": item.identity.design_version,
                "artifact_id": root_id,
            }
        )
        for child in sorted(item.destination.rglob("*"), key=lambda entry: entry.as_posix()):
            if not child.is_file() or child.suffix.lower() not in {
                ".csv",
                ".geomturbo",
                ".dat",
                ".json",
            }:
                continue
            artifact_kind = (
                "design_manifest"
                if child.name == "manifest.json"
                else "geomturbo" if child.suffix.lower() == ".geomturbo" else "design_file"
            )
            record = _register_existing_once(
                manager,
                child,
                context=context,
                run_context=run_context,
                kind=artifact_kind,
                status="staged",
                artifact_identity=artifact_identity,
            )
            artifact_id = (
                record.artifact_id if hasattr(record, "artifact_id") else record["artifact_id"]
            )
            source_child = item.source / child.relative_to(item.destination)
            source_urls[os.fspath(Path(os.path.abspath(source_child)))] = (
                f"/api/artifacts/{artifact_id}"
            )
    return (
        {
            "design_task_id": first.identity.design_task_id,
            "schemes": refs,
        },
        source_urls,
    )


def _finalize_success(
    manager: Any,
    context: ExecutionContext,
    run_context: RunContext,
    identity: RunIdentity,
    tool_name: str,
    result: TaskResult,
    staging: StagingArtifactStore,
    presentation_requests: tuple[Mapping[str, Any], ...],
) -> tuple[TaskResult, dict[str, str], dict[str, Any]]:
    runtime_root = Path(manager.runtime_paths.data_dir).resolve()
    bundle_dir = staging.bundle_dir.resolve()
    logical_directories = _logical_result_directories(bundle_dir)
    try:
        presentation_sources = _prepare_presentation_directories(
            bundle_dir,
            run_context,
            presentation_requests,
            logical_directories,
        )
        _register_run_sidecars(manager, context, run_context, identity)
        promoted_designs = _promote_staged_design_versions(manager, staging, identity, result)
        design_ref, design_source_urls = _register_design_artifacts(
            manager,
            context,
            run_context,
            promoted_designs,
        )
        enriched_data = dict(result.data)
        if design_ref is not None:
            enriched_data["design_ref"] = design_ref
        enriched_result = TaskResult(
            result.status,
            message=result.message,
            data=enriched_data,
            artifacts=result.artifacts,
        )
        monitor_replay_metadata = _monitor_replay_file_metadata(
            enriched_result.data,
            bundle_dir=bundle_dir,
        )

        staged_urls: dict[str, str] = dict(design_source_urls)
        for artifact in manager.repository.list_artifacts(run_id=run_context.run_id):
            if artifact.get("status") != "staged":
                continue
            staged_path = Path(os.path.abspath(runtime_root / str(artifact["relative_path"])))
            staged_urls[os.fspath(staged_path)] = f"/api/artifacts/{artifact['artifact_id']}"

        deferred: dict[str, str] = {}
        path_replacements: dict[str, str] = {}
        sanitized_result = TaskResult(
            enriched_result.status,
            message=enriched_result.message,
            data=_sanitize_result_paths(
                enriched_result.data,
                runtime_root=runtime_root,
                bundle_dir=bundle_dir,
                staged_urls=staged_urls,
                logical_directories=logical_directories,
                deferred=deferred,
                replacements=path_replacements,
            ),
            artifacts=_sanitize_result_paths(
                enriched_result.artifacts,
                runtime_root=runtime_root,
                bundle_dir=bundle_dir,
                staged_urls=staged_urls,
                logical_directories=logical_directories,
                deferred=deferred,
                replacements=path_replacements,
            ),
        )
        pending_paths = {
            item.token: Path("artifacts", item.name).as_posix() for item in staging.staged
        }
        result_path = staging.bundle_dir / "result.json"
        result_path.write_text(
            _encode_result_document(
                sanitized_result,
                tool_name=tool_name,
                run_context=run_context,
                pending_paths={**pending_paths, **deferred},
            ),
            encoding="utf-8",
            newline="\n",
        )
        explicit_files: dict[str, dict[str, Any]] = {
            "result.json": {
                "kind": f"{identity.kind}_result_json",
                "role": "result",
            }
        }
        for staged in staging.staged:
            explicit_files[Path("artifacts", staged.name).as_posix()] = {
                "kind": staged.category,
                "role": "result",
            }
        for relative_value in deferred.values():
            if (bundle_dir / relative_value).is_file():
                description: dict[str, Any] = {
                    "kind": f"{identity.kind}_file",
                    "role": (
                        "log"
                        if Path(relative_value).suffix.lower() in {".log", ".out"}
                        else "result"
                    ),
                }
                metadata = monitor_replay_metadata.get(relative_value)
                if metadata is not None:
                    description["metadata"] = metadata
                explicit_files.setdefault(relative_value, description)
        records = manager.publish_from_work(
            run_context,
            staging.bundle_dir,
            session_id=context.session_id,
            turn_id=context.turn_id,
            execution_id=context.execution_id,
            kind=identity.kind,
            name=identity.kind,
            retention="successful_result",
            include_key_files=True,
            include_all_files=False,
            logical_directories=logical_directories,
            explicit_files=explicit_files,
            domain_status=(result.status.value if result.status is TaskStatus.PARTIAL else None),
        )
        _clear_design_promotion_marker(manager, run_context)
    except Exception:
        marker = manager.completion_marker_path(run_context.run_id)
        if not marker.exists():
            _rollback_design_promotion(manager, run_context)
        raise
    root_record = records[0]
    final_root = manager.runtime_paths.data_dir / root_record.relative_path
    by_relative = {record.relative_path: record for record in records}
    published_presentations: dict[str, Any] = {}
    for source, relative_value in presentation_sources.items():
        final_path = final_root / relative_value
        relative = final_path.relative_to(manager.runtime_paths.data_dir).as_posix()
        record = by_relative.get(relative)
        if record is None:
            raise RuntimeError(
                f"published presentation manifest is missing expected directory: {relative}"
            )
        published_presentations[source] = record
    replacements: dict[str, str] = {}
    artifact_urls: dict[str, str] = {"run_result": root_record.download_url}
    for index, staged in enumerate(staging.staged, start=1):
        final_path = final_root / "artifacts" / staged.name
        relative = final_path.relative_to(manager.runtime_paths.data_dir).as_posix()
        record = by_relative.get(relative)
        if record is None:
            raise RuntimeError(f"published artifact manifest is missing expected file: {relative}")
        url = (
            record.download_url
            if hasattr(record, "download_url")
            else f"/api/artifacts/{record['artifact_id']}"
        )
        replacements[staged.token] = url
        key = _SAFE_NAME.sub("_", Path(staged.name).stem).strip("_") or f"artifact_{index}"
        while key in artifact_urls:
            key = f"{key}_{index}"
        artifact_urls[key] = url
    for token, relative_value in deferred.items():
        final_path = final_root / relative_value
        relative = final_path.relative_to(manager.runtime_paths.data_dir).as_posix()
        record = by_relative.get(relative)
        if record is None:
            raise RuntimeError(f"published artifact manifest is missing result path: {relative}")
        replacements[token] = record.download_url
    for raw_path, target in path_replacements.items():
        replacements[raw_path] = replacements.get(target, target)
    manifest_relative = (
        (final_root / "result.json").relative_to(manager.runtime_paths.data_dir).as_posix()
    )
    manifest_record = by_relative.get(manifest_relative)
    if manifest_record is None:
        raise RuntimeError(
            f"published artifact manifest is missing result.json: {manifest_relative}"
        )
    artifact_urls["result_manifest"] = (
        manifest_record.download_url
        if hasattr(manifest_record, "download_url")
        else f"/api/artifacts/{manifest_record['artifact_id']}"
    )
    return (
        TaskResult(
            enriched_result.status,
            message=enriched_result.message,
            data=_replace_tokens(enriched_result.data, replacements),
            artifacts={
                **_replace_tokens(enriched_result.artifacts, replacements),
                **artifact_urls,
            },
        ),
        replacements,
        published_presentations,
    )


def _result_with_presentations(
    result: TaskResult,
    outcomes: tuple[dict[str, Any], ...],
) -> TaskResult:
    """Expose presentation health without changing the computation status."""

    if not outcomes:
        return result
    data = dict(result.data)
    data["presentation"] = (
        dict(outcomes[0])
        if len(outcomes) == 1
        else {
            "status": (
                "ready" if all(item.get("status") == "ready" for item in outcomes) else "partial"
            ),
            "items": [dict(item) for item in outcomes],
        }
    )
    if len(outcomes) == 1 and isinstance(data.get("results"), Mapping):
        outcome = outcomes[0]
        step_name = (
            "structural_visualization"
            if outcome.get("viz_type") == "structural"
            else "cfd_visualization"
        )
        results = dict(data["results"])
        step = results.get(step_name)
        if isinstance(step, Mapping):
            results[step_name] = {
                **dict(step),
                "presentation": dict(outcome),
                "artifact_id": str(outcome.get("artifact_id") or ""),
                "visualization_url": str(outcome.get("visualization_url") or ""),
            }
            data["results"] = results
    warnings = list(data.get("warnings") or [])
    for outcome in outcomes:
        if outcome.get("status") != "ready":
            message = str(outcome.get("message") or "可视化 Viewer 暂不可用")
            if message not in warnings:
                warnings.append(message)
        for message in outcome.get("warnings") or []:
            warning = str(message)
            if warning and warning not in warnings:
                warnings.append(warning)
    if warnings:
        data["warnings"] = warnings
    return TaskResult(
        result.status,
        message=result.message,
        data=data,
        artifacts=result.artifacts,
    )


def invoke_managed_tool(
    runtime: Any,
    spec: Any,
    payload: Any,
    context: ExecutionContext,
    *,
    kind: str,
) -> TaskResult:
    """Invoke one writing tool with a durable run and one atomic publication."""

    manager = context.metadata.get("run_manager")
    repository = getattr(manager, "repository", None)
    if manager is None or repository is None:
        if context.metadata.get("allow_unmanaged_engineering") is True:
            with runtime.bind(context):
                return spec.handler(payload, context)
        raise RuntimeError(
            "writing compressor tools require a RunManager; "
            "set allow_unmanaged_engineering only in explicit low-level compatibility tests"
        )
    get_revision = getattr(repository, "get_session_revision", None)
    get_turn = getattr(repository, "get_turn", None)
    begin_turn = getattr(repository, "begin_turn", None)
    if not callable(get_revision) or not callable(get_turn) or not callable(begin_turn):
        raise RuntimeError("RunManager repository lacks required session/turn persistence APIs")
    turn = get_turn(context.turn_id)
    if turn is None:
        try:
            begin_turn(context.session_id, context.turn_id, status="running")
        except Exception:
            turn = get_turn(context.turn_id)
            if turn is None:
                raise
        else:
            turn = get_turn(context.turn_id)
    if turn is None or turn.get("session_id") != context.session_id:
        raise RuntimeError("engineering turn identity does not match the invocation session")
    if get_revision(context.session_id) is None:
        raise RuntimeError("engineering session was not persisted before run creation")

    identity = infer_run_identity(spec.name, payload, context, kind)
    run_context = _start_or_retry(manager, context, identity)
    persisted_run = manager.repository.get_run(run_context.run_id)
    if persisted_run is None:
        raise RuntimeError(f"managed run disappeared: {run_context.run_id}")
    staging = StagingArtifactStore(manager.runtime_paths, run_context)
    values = payload.model_dump(mode="python") if hasattr(payload, "model_dump") else dict(payload)
    target_task = str(
        values.get("target_task")
        or {
            "cfd": "cfd_visualization",
            "structural": "structural_visualization",
            "characteristic": "characteristic_analysis",
        }.get(identity.kind, spec.name)
    )
    progress = BufferedProgressSink(
        context.progress_sink,
        defaults={
            "run_id": run_context.run_id,
            "analysis_type": identity.kind,
            "scheme_index": identity.scheme_index,
            "version": identity.design_version,
            "target_task": target_task,
        },
        repository=repository,
        session_id=context.session_id,
        run_id=run_context.run_id,
    )
    _emit_engineering_run_event(
        progress,
        run_context,
        identity,
        stage="engineering_run_started",
        status="running",
        progress_value=0,
        message=f"{identity.kind} engineering run started",
    )
    managed_metadata = dict(context.metadata)
    generated_root = run_context.work_path(manager.runtime_paths, "generated")
    managed_metadata["optimization_artifact_writer"] = FilesystemOptimizationArtifactWriter(
        generated_root
    )
    managed_metadata["visualization_artifact_writer"] = FilesystemVisualizationArtifactWriter(
        generated_root / "visualization"
    )
    managed_metadata["run_scratch_root"] = run_context.work_path(
        manager.runtime_paths,
        "scratch",
    )
    managed_metadata["run_logs_root"] = run_context.logs_path(manager.runtime_paths)
    managed_metadata["compressor_paths"] = runtime.paths.for_geometry_root(
        staging.bundle_dir / "engineering",
        designs_root=staging.bundle_dir / "designs",
        allow_legacy=False,
    )
    managed = ExecutionContext(
        session_id=context.session_id,
        execution_id=str(persisted_run["execution_id"]),
        turn_id=str(persisted_run["turn_id"]),
        progress_sink=progress,
        cancellation_token=context.cancellation_token,
        artifact_store=staging,
        run_context=run_context,
        metadata=managed_metadata,
    )
    publication_started = False
    try:
        with runtime.bind(managed):
            managed.check_cancelled()
            result = _result_with_run_identity(
                spec.handler(payload, managed),
                run_context,
                identity,
            )
            publishes_partial = _publishes_partial_result(result)
            if not publishes_partial:
                managed.check_cancelled()
            if result.status is TaskStatus.SUCCESS or publishes_partial:
                publication_started = True
                presentation_requests = progress.presentation_requests()
                finalized, replacements, published_presentations = _finalize_success(
                    manager,
                    managed,
                    run_context,
                    identity,
                    spec.name,
                    result,
                    staging,
                    presentation_requests,
                )
                outcomes = progress.activate_presentations(
                    runtime.viewer_launcher,
                    published_presentations=published_presentations,
                    presentation_sink=managed_metadata.get("presentation_sink"),
                )
                finalized = _result_with_presentations(finalized, outcomes)
                progress.flush(replacements)
                _emit_engineering_run_event(
                    progress,
                    run_context,
                    identity,
                    stage="engineering_run_completed",
                    status="partial" if publishes_partial else "succeeded",
                    progress_value=100,
                    message=(
                        f"{identity.kind} engineering run published partial results"
                        if publishes_partial
                        else f"{identity.kind} engineering run succeeded"
                    ),
                )
                return finalized
            if result.status is not TaskStatus.WAITING_FOR_USER:
                _register_terminal_run_sidecars(
                    manager,
                    managed,
                    run_context,
                    identity,
                )
            if result.status is TaskStatus.STOPPED:
                _transition_if_running(manager, run_context.run_id, "cancelled", result.message)
            elif result.status is TaskStatus.WAITING_FOR_USER:
                manager.transition(
                    run_context.run_id, "waiting", error=result.message, stage="waiting"
                )
            else:
                _transition_if_running(manager, run_context.run_id, "failed", result.message)
            progress.discard()
            if result.status is not TaskStatus.WAITING_FOR_USER:
                terminal_status = "cancelled" if result.status is TaskStatus.STOPPED else "failed"
                _emit_engineering_run_event(
                    progress,
                    run_context,
                    identity,
                    stage="engineering_run_completed",
                    status=terminal_status,
                    progress_value=100,
                    message=result.message or f"{identity.kind} engineering run {terminal_status}",
                )
            return result
    except ExecutionCancelled as exc:
        _register_terminal_run_sidecars(
            manager,
            managed,
            run_context,
            identity,
        )
        _transition_if_running(manager, run_context.run_id, "cancelled", "execution cancelled")
        progress.discard()
        _emit_engineering_run_event(
            progress,
            run_context,
            identity,
            stage="engineering_run_completed",
            status="cancelled",
            progress_value=100,
            message=str(exc) or "execution cancelled",
        )
        raise
    except Exception as exc:
        _register_terminal_run_sidecars(
            manager,
            managed,
            run_context,
            identity,
        )
        marker = manager.completion_marker_path(run_context.run_id)
        if not marker.exists():
            _transition_if_running(manager, run_context.run_id, "failed", str(exc))
        if publication_started:
            try:
                progress.report_publication_error(f"结果发布失败: {exc}")
            except Exception:
                pass
        progress.discard()
        persisted = manager.repository.get_run(run_context.run_id)
        terminal_status = (
            str(persisted.get("status") or "failed") if isinstance(persisted, Mapping) else "failed"
        )
        _emit_engineering_run_event(
            progress,
            run_context,
            identity,
            stage="engineering_run_completed",
            status=terminal_status,
            progress_value=100,
            message=str(exc),
        )
        raise


def invoke_managed_operation(
    runtime: Any,
    context: ExecutionContext,
    *,
    name: str,
    kind: str,
    identity: Mapping[str, Any],
    operation: Any,
) -> Any:
    """Apply the same lifecycle to a request-bound component operation."""

    class _OperationSpec:
        def __init__(self) -> None:
            self.name = name

        @staticmethod
        def handler(_payload: Any, managed: ExecutionContext) -> TaskResult:
            value = operation(managed)
            raw_status = (
                str(value.get("status") or "").strip().lower() if isinstance(value, Mapping) else ""
            )
            status = {
                "error": TaskStatus.ERROR,
                "failed": TaskStatus.ERROR,
                "failure": TaskStatus.ERROR,
                "stopped": TaskStatus.STOPPED,
                "cancelled": TaskStatus.STOPPED,
                "canceled": TaskStatus.STOPPED,
                "waiting": TaskStatus.WAITING_FOR_USER,
                "waiting_for_user": TaskStatus.WAITING_FOR_USER,
            }.get(raw_status, TaskStatus.SUCCESS)
            message = (
                str(value.get("message") or value.get("error") or "")
                if isinstance(value, Mapping)
                else ""
            )
            return TaskResult(
                status,
                message=message,
                data={
                    "value": value,
                    **dict(managed.metadata.get("design_version_provenance") or {}),
                },
            )

    result = invoke_managed_tool(
        runtime,
        _OperationSpec(),
        dict(identity),
        context,
        kind=kind,
    )
    value = result.data.get("value")
    if isinstance(value, str) and value.startswith("/api/artifacts/"):
        artifact_id = value.rsplit("/", 1)[-1]
        artifact = context.metadata["run_manager"].repository.get_artifact(artifact_id)
        if artifact is None:
            raise RuntimeError(f"operation artifact disappeared: {artifact_id}")
        return context.metadata["run_manager"].verify_artifact_record(artifact)
    return value


__all__ = [
    "RunIdentity",
    "StagingArtifactStore",
    "infer_run_identity",
    "invoke_managed_operation",
    "invoke_managed_tool",
]


def _bind_source_design(runtime, spec, payload, context):
    """显式交接引用绑定到一次工具调用；新生成任务不继承旧方案。"""
    if spec.name not in {
        "compressor_preflight_tool",
        "blade_performance_evaluation_tool",
        "blade_optimization_tool",
        "compressor_geometry_tool",
        "geometry_preprocessing_tool",
        "cfd_simulation_tool",
        "structural_simulation_tool",
        "characteristic_line_tool",
    }:
        return payload, context
    references = context.metadata.get("input_refs") or {}
    reference = context.metadata.get("source_design_ref") or references.get(
        "compressor", references.get("source_design_ref", references.get("design_ref", references))
    )
    if (
        not reference
        and spec.name == "blade_optimization_tool"
        and getattr(payload, "design_task_id", None)
    ):
        reference = {
            "design_task_id": payload.design_task_id,
            "scheme_index": payload.scheme_index,
            "design_version": payload.design_version,
        }
    if not isinstance(reference, Mapping):
        return payload, context
    reference = dict(reference)
    schemes = reference.get("schemes")
    if isinstance(schemes, (list, tuple)):
        selected = getattr(payload, "scheme_index", None)
        candidates = [
            item for item in schemes if selected is None or item.get("scheme_index") == selected
        ]
        if len(candidates) != 1:
            raise ValueError("设计引用包含多个方案，请明确选择一个方案")
        reference.update(candidates[0])
    manager = context.metadata.get("run_manager")
    if manager is None:
        return payload, context
    artifact_id = reference.get("artifact_id")
    if artifact_id:
        record = manager.repository.get_artifact(str(artifact_id).rsplit("/", 1)[-1])
        if not record or record.get("session_id") != context.session_id:
            raise ValueError("来源设计不属于当前会话")
        for key in ("design_task_id", "scheme_index", "design_version"):
            if key in reference and reference[key] != record.get(key):
                raise ValueError(f"来源设计 {key} 与 Artifact 不一致")
            reference[key] = record.get(key)
    task_id = reference.get("design_task_id") or reference.get("task_id")
    scheme = reference.get("scheme_index")
    version = reference.get("design_version") or reference.get("version")
    if not task_id or scheme is None or version is None:
        return payload, context
    from .design.references import resolve_design_version_csv, read_design_version_params

    source = resolve_design_version_csv(
        runtime,
        manager,
        task_id,
        scheme,
        version,
        session_id=context.session_id,
    )
    fields = type(payload).model_fields
    updates = {}
    if "params_22d" in fields:
        parameters = read_design_version_params(
            runtime,
            manager,
            task_id,
            scheme,
            version,
            session_id=context.session_id,
        )
        expected = [parameters] if spec.name == "blade_performance_evaluation_tool" else parameters
        provided = getattr(payload, "params_22d", None)
        rows = provided if spec.name == "blade_performance_evaluation_tool" else [provided]
        same = (
            bool(provided)
            and len(rows) == 1
            and len(rows[0]) == len(parameters)
            and all(
                f"{actual:.12g}" == f"{stored:.12g}" for actual, stored in zip(rows[0], parameters)
            )
        )
        if provided and not same:
            if getattr(payload, "design_task_id", None):
                raise ValueError("显式设计版本与提供的参数不一致")
            # 完整显式参数优先，不把另外一组参数记录成旧方案的评估/几何。
            return payload, replace(
                context,
                metadata={
                    key: value
                    for key, value in context.metadata.items()
                    if key
                    not in {"source_design_ref", "design_task_id", "scheme_index", "design_version"}
                },
            )
        updates["params_22d"] = provided or expected
    identities = {
        "design_task_id": task_id,
        "task_id": task_id,
        "scheme_index": scheme,
        "design_version": version,
        "version": version,
    }
    for key, value in identities.items():
        if key not in fields or (key == "task_id" and spec.name == "blade_optimization_tool"):
            continue
        if key in payload.model_fields_set and getattr(payload, key) not in (None, value):
            raise ValueError(f"来源设计与参数 {key} 不一致")
        updates[key] = value
    for key in ("csv_path", "design_csv_path"):
        if key in fields:
            supplied = getattr(payload, key, None)
            if key in payload.model_fields_set and supplied:
                if (
                    not str(supplied).startswith("/api/artifacts/")
                    and Path(supplied).resolve() != source.resolve()
                ):
                    raise ValueError("显式 CSV 与来源设计不一致")
                updates[key] = supplied
            else:
                updates[key] = str(source)
    return payload.model_copy(update=updates), replace(
        context,
        metadata={
            **context.metadata,
            "design_task_id": task_id,
            "scheme_index": scheme,
            "design_version": version,
            "resolved_design_csv": True,
            "source_design_ref": {
                "design_task_id": task_id,
                "scheme_index": scheme,
                "design_version": version,
            },
        },
    )


def _resolve_design_csv_input(runtime, payload, context):
    """把正式工具收到的设计 Artifact 引用转换为同会话的可信 CSV。"""
    fields = getattr(type(payload), "model_fields", {})
    field = next((name for name in ("csv_path", "design_csv_path") if name in fields), None)
    if field is None:
        return payload, context
    reference = getattr(payload, field, None)
    if not isinstance(reference, str) or not reference.startswith("/api/artifacts/"):
        return payload, context
    manager = context.metadata.get("run_manager")
    if manager is None:
        raise ValueError("设计 Artifact 需要受管运行上下文")
    record = manager.repository.get_artifact(reference.rsplit("/", 1)[-1])
    if not record or record.get("session_id") != context.session_id:
        raise ValueError("设计 Artifact 不属于当前会话")
    from .design.references import resolve_design_version_csv

    task_id = record.get("design_task_id")
    scheme = record.get("scheme_index")
    version = record.get("design_version")
    updates = {}
    for name, value in (("task_id", task_id), ("scheme_index", scheme), ("version", version)):
        if name in fields:
            if name in payload.model_fields_set and getattr(payload, name) not in (None, value):
                raise ValueError(f"设计 Artifact 与 {name} 不一致")
            updates[name] = value
    source = resolve_design_version_csv(
        runtime,
        manager,
        task_id,
        scheme,
        version,
        session_id=context.session_id,
        legacy_reference=reference,
    )
    updates[field] = str(source)
    metadata = {
        **context.metadata,
        "design_task_id": task_id,
        "scheme_index": scheme,
        "design_version": version,
        "resolved_design_csv": True,
    }
    return payload.model_copy(update=updates), replace(context, metadata=metadata)


def _runtime_bound_spec(spec: ToolSpec, runtime) -> ToolSpec:
    """保证所有新旧 feature handler 都在同一请求级 runtime 中执行。"""

    def handler(payload: Any, context: ExecutionContext) -> TaskResult:
        if spec.name == "characteristic_line_tool" and not getattr(payload, "source_run_id", None):
            source_id = (context.metadata.get("input_refs") or {}).get("source_run_id")
            if source_id:
                payload = payload.model_copy(update={"source_run_id": source_id})
        if spec.name in {"cfd_simulation_tool", "structural_simulation_tool", "characteristic_line_tool"}:
            references = context.metadata.get("input_refs") or {}
            boundaries = references.get("overall_simulation_boundaries") or {}
            boundaries = boundaries.get("compressor", boundaries)
            overrides = {}
            for name, setting, factor in (
                ("inlet_total_pressure_pa", "cfx_inlet_total_pressure_atm", 1 / 101325),
                ("inlet_total_temperature_k", "cfx_inlet_total_temperature_k", 1),
                ("rotation_speed_rpm", "compressor_rotation_speed_rpm", 1),
            ):
                if name in boundaries:
                    value = float(boundaries[name])
                    if not math.isfinite(value) or value <= 0:
                        raise ValueError(f"总体工况 {name} 必须是正有限值")
                    overrides[setting] = value * factor
            if overrides:
                context = replace(
                    context,
                    metadata={
                        **context.metadata,
                        "compressor_settings": replace(
                            context.metadata.get("compressor_settings")
                            or context.metadata.get("settings")
                            or runtime.settings,
                            **overrides,
                        ),
                    },
                )
        if spec.name == "characteristic_line_tool" and getattr(payload, "source_run_id", None):
            manager = context.metadata.get("run_manager")
            source = (
                manager.repository.get_run(payload.source_run_id) if manager is not None else None
            )
            if (
                not source
                or source.get("session_id") != context.session_id
                or source.get("kind") != "cfd"
                or source.get("status") not in {"succeeded", "recovered"}
            ):
                raise ValueError("特性线来源必须是当前会话已发布的 CFD 运行")
            updates = {}
            for key, source_key in (
                ("task_id", "design_task_id"),
                ("scheme_index", "scheme_index"),
                ("version", "design_version"),
            ):
                value = source[source_key]
                if key in payload.model_fields_set and getattr(payload, key) not in (None, value):
                    raise ValueError(f"特性线来源与 {key} 不一致")
                updates[key] = value
            payload = payload.model_copy(update=updates)
        if spec.name == "blade_design_tool" and "design_task_id" in type(payload).model_fields:
            task_id = payload.design_task_id or design_task_id_for_execution(
                context.execution_id, tool_call_id=context.metadata.get("tool_call_id")
            )
            payload = payload.model_copy(update={"design_task_id": task_id})
        payload, context = _bind_source_design(runtime, spec, payload, context)
        payload, context = _resolve_design_csv_input(runtime, payload, context)
        if spec.name == "structural_simulation_tool" and payload.rotation_speed is None:
            from .cfd.published_inputs import published_cfd_inputs

            task_id = getattr(payload, "task_id", None) or context.metadata.get("design_task_id")
            scheme = getattr(payload, "scheme_index", None) or context.metadata.get("scheme_index")
            version = getattr(payload, "version", None) or context.metadata.get("design_version")
            refs = context.metadata.get("input_refs") or {}
            source_id = refs.get("source_run_id") or (refs.get("compressor") or {}).get("source_run_id")
            source = published_cfd_inputs(context, task_id, scheme, version, source_run_id=source_id) if task_id and scheme and version else None
            source_speed = ((source or {}).get("config") or {}).get("rotation_speed_rpm")
            if source_speed is not None:
                payload = payload.model_copy(update={"rotation_speed": source_speed})
        if (
            "params_22d" in type(payload).model_fields
            and not getattr(payload, "design_task_id", None)
            and not context.metadata.get("design_task_id")
        ):
            context = replace(
                context,
                metadata={
                    **context.metadata,
                    "design_task_id": design_task_id_for_execution(
                        context.execution_id, tool_call_id=context.metadata.get("tool_call_id")
                    ),
                },
            )
        if (
            spec.name == "cfd_simulation_tool"
            and spec.input_model.__name__ == "cfd_simulation_tool"
        ):
            missing = missing_cfd_configuration(runtime.config.settings)
            if missing:
                return TaskResult(
                    TaskStatus.ERROR,
                    message="external_prerequisite_missing",
                    data={
                        "status": "error",
                        "error": "external_prerequisite_missing",
                        "code": "external_prerequisite_missing",
                        "missing_configuration": missing,
                        "completed_steps": [],
                        "results": {},
                        "message": ("CFD 外部前置条件未满足，请配置：" + ", ".join(missing)),
                    },
                )
        kind = _RUN_KINDS.get(spec.name)
        if kind is not None:
            return invoke_managed_tool(runtime, spec, payload, context, kind=kind)
        with runtime.bind(context):
            return spec.handler(payload, context)

    return ToolSpec(
        name=spec.name,
        component=spec.component,
        capability=spec.capability,
        input_model=spec.input_model,
        handler=handler,
        description=spec.description,
    )
