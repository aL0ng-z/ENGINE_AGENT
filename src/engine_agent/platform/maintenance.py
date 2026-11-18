"""Safe inspection, reconciliation, and retention for runtime storage."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
from typing import Any, Callable, Mapping

from engine_agent.tooling.contracts import RunContext
from engine_agent.core.artifact_accounting import non_overlapping_artifacts

from .paths import RuntimePaths, validate_run_id
from .run_manager import ArtifactRecord, RunManager
from .session_trash import SessionTrashManager

_STATUS_COLUMNS = {
    "sessions": "status",
    "turns": "status",
    "checkpoints": "stage",
    "runs": "status",
    "artifacts": "status",
    "run_events": "status",
}
_FAILED_RUN_STATUSES = frozenset({"failed", "cancelled", "canceled", "interrupted", "stopped"})
_SUCCESSFUL_RUN_STATUSES = frozenset({"succeeded", "recovered"})
_COMPLETION_MARKER_FORMAT = "engine-agent-run-completion"
_COMPLETION_MARKER_VERSION = 1
_DESIGN_PROMOTION_MARKER = ".design-promotion.json"
_PRESENTATION_MANIFEST = "presentation.json"
_PRESENTATION_SCHEMA = "engine-agent-presentation"
_PRESENTATION_SCHEMA_VERSION = 1
_KEY_RESULT_SUFFIXES = frozenset(
    {
        ".csv",
        ".geomturbo",
        ".dat",
        ".def",
        ".res",
        ".cgns",
        ".plt",
        ".json",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".log",
        ".out",
    }
)
_SOLVER_METADATA_KEYS = frozenset(
    {
        "solver_active",
        "solver_pid",
        "solver_executable",
        "solver_work_dir",
        "solver_marker",
    }
)


class StorageSafetyError(RuntimeError):
    """Raised before a maintenance operation could cross a safe path boundary."""


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """The deliberately conservative default local-retention policy."""

    scene_age: timedelta = timedelta(minutes=15)
    scene_limit: int = 64
    successful_work_age: timedelta = timedelta(hours=24)
    failed_run_age: timedelta = timedelta(days=7)
    diagnostics_age: timedelta = timedelta(days=30)
    trash_age: timedelta = timedelta(days=7)


class StorageMaintenance:
    """Operate on SQLite manifests and their strictly contained runtime files."""

    def __init__(
        self,
        runtime_paths: RuntimePaths,
        repository: Any,
        *,
        run_manager: RunManager | None = None,
        policy: RetentionPolicy | None = None,
        now: Callable[[], datetime] | None = None,
        viewer_launcher: Callable[..., Any] | None = None,
        viewer_port: int = 9000,
    ) -> None:
        self.runtime_paths = runtime_paths
        self.repository = repository
        self.run_manager = run_manager or RunManager(runtime_paths, repository)
        self.policy = policy or RetentionPolicy()
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.viewer_launcher = viewer_launcher
        self.viewer_port = int(viewer_port)
        self._root = runtime_paths.data_dir
        self._assets = (runtime_paths.project_root / "var" / "assets").resolve(strict=False)

    # Public operations -----------------------------------------------------
    def inspect(self) -> dict[str, Any]:
        """Return a stable JSON-compatible storage inventory without mutation."""

        self._validate_runtime_root()
        artifacts = self.repository.list_artifacts()
        runs = self.repository.list_runs()
        database = self._database_inventory()
        agent_inventory = {}
        if self.runtime_paths.owner == "engineering":
            agent_db = self._root.parent / "agent" / "state.sqlite3"
            if agent_db.is_file():
                connection = sqlite3.connect(agent_db.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    counts = {table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                              for table in ("sessions", "turns", "checkpoints", "agent_tasks")}
                    agent_inventory["agent_database"] = {"table_counts": counts}
                finally:
                    connection.close()

        declared: Counter[str] = Counter()
        present: Counter[str] = Counter()
        present_artifacts = []
        missing: list[dict[str, Any]] = []
        registered_designs: set[str] = set()
        for artifact in artifacts:
            relative = str(artifact["relative_path"])
            parts = Path(relative).parts
            if len(parts) >= 2 and parts[0].lower() == "designs":
                registered_designs.add(parts[1])
            path = self._contained(relative)
            if path.exists():
                self._reject_link(path)
                present_artifacts.append(artifact)
            else:
                missing.append(
                    {
                        "artifact_id": str(artifact["artifact_id"]),
                        "relative_path": self._relative(path),
                        "status": str(artifact.get("status") or ""),
                    }
                )

        for totals, records in ((declared, artifacts), (present, present_artifacts)):
            for artifact in non_overlapping_artifacts(records):
                retention = str(
                    artifact.get("retention_class") or artifact.get("retention") or "unspecified"
                )
                totals[retention] += max(0, int(artifact.get("size_bytes") or 0))

        registered_runs = {str(run["run_id"]) for run in runs}
        for run in runs:
            metadata = run.get("metadata")
            if isinstance(metadata, Mapping):
                for key in ("design_id", "storage_id"):
                    value = metadata.get(key)
                    if isinstance(value, str):
                        registered_designs.add(value)

        orphan_runs = [
            self._relative(path)
            for path in self._children(self.runtime_paths.runs_dir)
            if path.is_dir() and path.name not in registered_runs
        ]
        orphan_designs = [
            self._relative(path)
            for path in self._children(self.runtime_paths.designs_dir)
            if path.is_dir() and path.name not in registered_designs
        ]
        return {
            "operation": "inspect",
            "runtime_root": str(self._root),
            "database": database,
            **agent_inventory,
            "retention_bytes": dict(sorted(present.items())),
            "retention_declared_bytes": dict(sorted(declared.items())),
            "missing_files": sorted(missing, key=lambda item: item["artifact_id"]),
            "unregistered_directories": {
                "runs": sorted(orphan_runs),
                "designs": sorted(orphan_designs),
            },
        }

    def reconcile(self) -> dict[str, Any]:
        """Repair missing manifests and recover atomically published run results."""

        self._validate_runtime_root()
        artifacts = self.repository.list_artifacts()
        marked_missing: list[str] = []
        missing_records = []
        for artifact in artifacts:
            path = self._contained(str(artifact["relative_path"]))
            if not path.exists() and artifact.get("status") != "missing":
                missing_records.append(artifact)
                marked_missing.append(str(artifact["artifact_id"]))
            elif path.exists():
                self._reject_link(path)
        if missing_records:
            with self.repository.unit_of_work() as uow:
                for artifact in missing_records:
                    metadata = dict(artifact.get("metadata") or {})
                    metadata["missing_from_status"] = artifact.get("status")
                    uow.save_artifact(
                        artifact_id=artifact["artifact_id"],
                        status="missing",
                        metadata=metadata,
                    )

        recovered_runs: list[str] = []
        failed_publications: list[str] = []
        registered_artifacts: list[str] = []
        cleaned_design_promotions: list[str] = []
        for recovery_status in ("running", "interrupted"):
            for run in self.repository.list_runs(status=recovery_status):
                if run.get("kind") == "agent_task":
                    continue  # 后台任务只保存业务状态/图线程，没有工程发布目录。
                recovered = self._recover_published_run(run)
                if recovered is None:
                    current = self.repository.get_run(run["run_id"])
                    if current and current["status"] == "failed":
                        failed_publications.append(str(run["run_id"]))
                    cleaned = self.rollback_incomplete_design_promotion(run)
                    if cleaned is not None:
                        cleaned_design_promotions.append(cleaned)
                    continue
                recovered_runs.append(str(run["run_id"]))
                registered_artifacts.extend(record.artifact_id for record in recovered)
                self._clear_design_promotion_marker(run)

        report = {
            "operation": "reconcile",
            "marked_missing": sorted(marked_missing),
            "registered_artifacts": sorted(registered_artifacts),
            "recovered_runs": sorted(recovered_runs),
            "changed": (
                len(marked_missing)
                + len(registered_artifacts)
                + len(recovered_runs)
                + len(failed_publications)
                + len(cleaned_design_promotions)
            ),
        }
        if cleaned_design_promotions:
            report["cleaned_design_promotions"] = sorted(cleaned_design_promotions)
        if failed_publications:
            report["failed_publications"] = sorted(failed_publications)
        return report

    def recover_visualizations(
        self,
        *,
        session_id: str,
        run_ids: list[str] | tuple[str, ...],
        apply: bool = False,
    ) -> dict[str, Any]:
        """Recover Viewer snapshots from failed calculation runs without rerunning solvers."""

        self._validate_runtime_root()
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("session_id is required")
        source_ids = [validate_run_id(value) for value in run_ids]
        if not source_ids:
            raise ValueError("at least one --run-id is required")
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("--run-id values must be unique")

        validated = [
            self._validate_visualization_recovery_source(session_id, run_id)
            for run_id in source_ids
        ]
        identities = {
            (
                item["run"]["design_task_id"],
                int(item["run"]["scheme_index"]),
                int(item["run"]["design_version"]),
            )
            for item in validated
        }
        if len(identities) != 1:
            raise StorageSafetyError(
                "recovery sources must belong to the same design, scheme and version"
            )

        items: list[dict[str, Any]] = []
        for source in validated:
            existing = self._existing_visualization_recovery(source)
            if not apply:
                items.append(
                    self._visualization_recovery_report(
                        source,
                        existing=existing,
                        action="reuse" if existing else "copy_and_publish",
                    )
                )
                continue
            recovered = existing or self._apply_visualization_recovery(source)
            presentation = self._activate_recovered_visualization(recovered)
            items.append(
                {
                    **self._visualization_recovery_report(
                        source,
                        existing=recovered,
                        action="reused" if existing else "published",
                    ),
                    "presentation": presentation,
                }
            )
        return {
            "operation": "recover-visualizations",
            "session_id": session_id,
            "dry_run": not apply,
            "items": items,
            "source_bytes": sum(int(item["artifact"]["size_bytes"]) for item in validated),
        }

    def _validate_visualization_recovery_source(
        self,
        session_id: str,
        run_id: str,
    ) -> dict[str, Any]:
        run = self.repository.get_run(run_id)
        if run is None or run.get("session_id") != session_id:
            raise StorageSafetyError(f"run does not belong to session: {run_id}")
        kind = str(run.get("kind") or "")
        if kind not in {"cfd", "structural"}:
            raise StorageSafetyError(f"run is not CFD/structural: {run_id}")
        if run.get("status") not in {"failed", "interrupted"}:
            raise StorageSafetyError(f"source run must be failed/interrupted: {run_id}")
        candidates = [
            artifact
            for artifact in self.repository.list_artifacts(run_id=run_id)
            if artifact.get("is_directory")
            and artifact.get("kind") == kind
            and artifact.get("status") in {"staged", "ready", "published", "available"}
        ]
        if len(candidates) > 1:
            raise StorageSafetyError(
                f"source run has multiple {kind} directory Artifacts: {run_id}"
            )
        if candidates:
            artifact = candidates[0]
            for key, expected in (
                ("session_id", session_id),
                ("scheme_index", int(run["scheme_index"])),
                ("design_version", int(run["design_version"])),
            ):
                actual = artifact.get(key)
                if key in {"scheme_index", "design_version"}:
                    actual = int(actual or 0)
                if actual != expected:
                    raise StorageSafetyError(f"source Artifact {key} does not match run: {run_id}")
            path = self.run_manager.verify_artifact_record(artifact)
            signature = self._presentation_signature(path, kind)
            return {
                "run": run,
                "artifact": artifact,
                "path": path,
                "kind": kind,
                "signature": signature,
                "source_mode": "legacy_artifact",
            }
        return self._validate_publication_presentation_candidate(run, kind)

    def _presentation_signature(self, path: Path, kind: str) -> dict[str, Any]:
        files = [
            child for child in self._walk_files(path) if child != path / _PRESENTATION_MANIFEST
        ]
        names = [child.name.casefold() for child in files if child.parent == path]
        signature = {
            "file_count": len(files),
            "flow_csv_count": sum(name.endswith("_flow.csv") for name in names),
            "plt_count": sum(name.endswith(".plt") for name in names),
            "has_performance": "performance.txt" in names,
        }
        if kind == "cfd" and (signature["flow_csv_count"] < 1 or not signature["has_performance"]):
            raise StorageSafetyError("CFD presentation signature is incomplete")
        if kind == "structural" and signature["plt_count"] < 1:
            raise StorageSafetyError("structural presentation signature is incomplete")
        return signature

    def _presentation_payload_digest(
        self,
        path: Path,
    ) -> tuple[int, str]:
        safe = self._contained(path)
        digest = hashlib.sha256()
        total = 0
        files = [
            child for child in self._walk_files(safe) if child != safe / _PRESENTATION_MANIFEST
        ]
        for child in sorted(files, key=lambda item: item.relative_to(safe).as_posix()):
            size, child_digest = self._file_digest(child)
            total += size
            relative = child.relative_to(safe).as_posix()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(str(size).encode("ascii"))
            digest.update(b"\0")
            digest.update(child_digest.encode("ascii"))
            digest.update(b"\n")
        return total, digest.hexdigest()

    def _validate_publication_presentation_candidate(
        self,
        run: Mapping[str, Any],
        kind: str,
    ) -> dict[str, Any]:
        publication = self._canonical_run_area(run, "work") / "publication"
        if not publication.is_dir():
            raise StorageSafetyError(
                f"source run has no recoverable publication candidate: {run['run_id']}"
            )
        manifests = [
            path for path in self._walk_files(publication) if path.name == _PRESENTATION_MANIFEST
        ]
        if len(manifests) != 1:
            raise StorageSafetyError(
                "publication candidate must contain exactly one presentation.json"
            )
        manifest_path = manifests[0]
        if manifest_path.stat().st_size > 256 * 1024:
            raise StorageSafetyError("presentation manifest is too large")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise StorageSafetyError("presentation manifest is not valid JSON") from exc
        if not isinstance(manifest, Mapping):
            raise StorageSafetyError("presentation manifest must be an object")
        expected = {
            "schema": _PRESENTATION_SCHEMA,
            "version": _PRESENTATION_SCHEMA_VERSION,
            "run_id": run["run_id"],
            "kind": kind,
            "design_task_id": run["design_task_id"],
            "scheme_index": int(run["scheme_index"]),
            "design_version": int(run["design_version"]),
        }
        for key, value in expected.items():
            actual = manifest.get(key)
            if key in {"version", "scheme_index", "design_version"}:
                try:
                    actual = int(actual)
                except (TypeError, ValueError):
                    pass
            if actual != value:
                raise StorageSafetyError(f"presentation manifest {key} does not match source run")
        presentation = manifest_path.parent
        signature = self._presentation_signature(presentation, kind)
        declared_signature = manifest.get("signature")
        if not isinstance(declared_signature, Mapping) or dict(declared_signature) != signature:
            raise StorageSafetyError("presentation signature does not match manifest")
        payload = manifest.get("payload")
        if not isinstance(payload, Mapping):
            raise StorageSafetyError("presentation payload digest is missing")
        actual_size, actual_digest = self._presentation_payload_digest(presentation)
        if (
            int(payload.get("size_bytes") or -1) != actual_size
            or payload.get("sha256") != actual_digest
        ):
            raise StorageSafetyError("presentation payload checksum does not match manifest")
        size_bytes, sha256 = self._digest(presentation)
        artifact = {
            "artifact_id": None,
            "size_bytes": size_bytes,
            "sha256": sha256,
            "is_directory": True,
        }
        return {
            "run": run,
            "artifact": artifact,
            "path": presentation,
            "kind": kind,
            "signature": signature,
            "source_mode": "publication_candidate",
        }

    def _existing_visualization_recovery(
        self,
        source: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        source_run = source["run"]
        source_artifact = source["artifact"]
        kind = str(source["kind"])
        source_mode = str(source.get("source_mode") or "legacy_artifact")
        recovery_kind = f"{kind}_presentation_recovery"
        for run in self.repository.list_runs(
            session_id=str(source_run["session_id"]),
            kind=recovery_kind,
        ):
            metadata = run.get("metadata")
            if (
                run.get("status") not in _SUCCESSFUL_RUN_STATUSES
                or not isinstance(metadata, Mapping)
                or metadata.get("recovery_source_run_id") != source_run["run_id"]
                or (
                    metadata.get("recovery_source_mode") not in {None, source_mode}
                    if source_mode == "legacy_artifact"
                    else metadata.get("recovery_source_mode") != source_mode
                )
                or metadata.get("recovery_source_artifact_id") != source_artifact["artifact_id"]
                or metadata.get("recovery_source_sha256") != source_artifact["sha256"]
                or int(metadata.get("recovery_source_size_bytes") or -1)
                != int(source_artifact["size_bytes"])
                or run.get("design_task_id") != source_run["design_task_id"]
                or int(run.get("scheme_index") or 0) != int(source_run["scheme_index"])
                or int(run.get("design_version") or 0) != int(source_run["design_version"])
            ):
                continue
            artifact = next(
                (
                    item
                    for item in self.repository.list_artifacts(run_id=str(run["run_id"]))
                    if item.get("is_directory")
                    and item.get("kind") == kind
                    and item.get("status") in {"ready", "published", "available"}
                    and item.get("sha256") == source_artifact["sha256"]
                    and int(item.get("size_bytes") or -1) == int(source_artifact["size_bytes"])
                ),
                None,
            )
            if artifact is None:
                continue
            path = self.run_manager.verify_artifact_record(artifact)
            return {"run": run, "artifact": artifact, "path": path, "kind": kind}
        return None

    def _apply_visualization_recovery(
        self,
        source: Mapping[str, Any],
    ) -> dict[str, Any]:
        source_run = source["run"]
        source_artifact = source["artifact"]
        kind = str(source["kind"])
        source_mode = str(source.get("source_mode") or "legacy_artifact")
        recovery_kind = f"{kind}_presentation_recovery"
        related = self.repository.list_runs(
            session_id=str(source_run["session_id"]),
            kind=recovery_kind,
        )
        attempt = (
            max(
                (
                    int(item.get("attempt") or 1)
                    for item in related
                    if item.get("design_task_id") == source_run["design_task_id"]
                    and int(item.get("scheme_index") or 0) == int(source_run["scheme_index"])
                    and int(item.get("design_version") or 0) == int(source_run["design_version"])
                ),
                default=0,
            )
            + 1
        )
        context = self.run_manager.start(
            session_id=str(source_run["session_id"]),
            turn_id=source_run.get("turn_id"),
            execution_id=f"recovery_{str(source_run['run_id'])[2:]}",
            design_task_id=str(source_run["design_task_id"]),
            scheme_index=int(source_run["scheme_index"]),
            design_version=int(source_run["design_version"]),
            kind=recovery_kind,
            attempt=attempt,
            parent_run_id=None,
            metadata={
                "analysis_type": kind,
                "target_task": f"{kind}_visualization",
                "recovery_source_run_id": source_run["run_id"],
                "recovery_source_mode": source_mode,
                "recovery_source_artifact_id": source_artifact["artifact_id"],
                "recovery_source_sha256": source_artifact["sha256"],
                "recovery_source_size_bytes": int(source_artifact["size_bytes"]),
                "presentation_recovery": True,
            },
        )
        bundle = context.work_path(
            self.runtime_paths,
            "presentation_recovery_bundle",
        )
        presentation = bundle / kind
        try:
            bundle.mkdir(parents=True, exist_ok=False)
            shutil.copytree(source["path"], presentation)
            copied_digest = self._digest(presentation)
            expected_digest = (
                int(source_artifact["size_bytes"]),
                str(source_artifact["sha256"]),
            )
            if copied_digest != expected_digest:
                raise StorageSafetyError("copied presentation checksum changed")
            records = self.run_manager.publish_from_work(
                context,
                bundle,
                session_id=str(source_run["session_id"]),
                turn_id=source_run.get("turn_id"),
                execution_id=f"recovery_{str(source_run['run_id'])[2:]}",
                kind=recovery_kind,
                name="presentation_recovery",
                retention="successful_result",
                include_key_files=True,
                include_all_files=False,
                logical_directories={kind: kind},
            )
            artifact = next(
                record for record in records if record.kind == kind and record.is_directory
            )
            return {
                "run": self.repository.get_run(context.run_id),
                "artifact": artifact.to_record(),
                "path": self.run_manager.verify_artifact_record(artifact.to_record()),
                "kind": kind,
            }
        except Exception as exc:
            current = self.repository.get_run(context.run_id)
            if current is not None and current.get("status") == "running":
                self.run_manager.transition(
                    context.run_id,
                    "failed",
                    error=f"presentation recovery failed: {exc}",
                    stage="terminal",
                )
            raise

    def _activate_recovered_visualization(
        self,
        recovered: Mapping[str, Any],
    ) -> dict[str, Any]:
        run = recovered["run"]
        artifact = recovered["artifact"]
        kind = str(recovered["kind"])
        if self.viewer_launcher is None:
            started = False
            message = "展示快照已恢复，请从 Web 界面激活 Viewer"
        else:
            try:
                started = bool(
                    self.viewer_launcher(
                        port=self.viewer_port,
                        artifact_id=str(artifact["artifact_id"]),
                    )
                )
            except Exception as exc:
                started = False
                message = f"Viewer 启动异常: {exc}"
            else:
                message = "Viewer 已就绪" if started else "Viewer 暂不可用"
        detail = {
            "run_id": run["run_id"],
            "analysis_type": kind,
            "viz_type": kind,
            "scheme_index": int(run["scheme_index"]),
            "version": int(run["design_version"]),
            "target_task": f"{kind}_visualization",
            "artifact_id": artifact["artifact_id"],
            "visualization_url": (
                f"http://127.0.0.1:{self.viewer_port}/" f"?artifact_id={artifact['artifact_id']}"
                if started
                else ""
            ),
            "viewer_status": "ready" if started else "unavailable",
            "retryable": not started,
            "message": message,
        }
        event_type = "presentation_ready" if started else "presentation_unavailable"
        event_status = "ready" if started else "unavailable"
        presentation_events = [
            event
            for event in self.repository.list_run_events(str(run["run_id"]))
            if event.get("event_type") in {"presentation_ready", "presentation_unavailable"}
        ]
        previous = presentation_events[-1] if presentation_events else None
        if not (
            previous is not None
            and previous.get("event_type") == event_type
            and previous.get("status") == event_status
            and previous.get("detail") == detail
        ):
            self.repository.add_run_event(
                str(run["run_id"]),
                event_type,
                session_id=str(run["session_id"]),
                stage="presentation",
                status=event_status,
                detail=detail,
            )
        return detail

    @staticmethod
    def _visualization_recovery_report(
        source: Mapping[str, Any],
        *,
        existing: Mapping[str, Any] | None,
        action: str,
    ) -> dict[str, Any]:
        run = source["run"]
        artifact = source["artifact"]
        result = {
            "source_run_id": run["run_id"],
            "source_artifact_id": artifact["artifact_id"],
            "source_mode": str(source.get("source_mode") or "legacy_artifact"),
            "analysis_type": source["kind"],
            "scheme_index": int(run["scheme_index"]),
            "version": int(run["design_version"]),
            "source_status": run["status"],
            "source_error": run.get("error"),
            "size_bytes": int(artifact["size_bytes"]),
            "sha256": artifact["sha256"],
            "signature": dict(source["signature"]),
            "action": action,
        }
        if existing is not None:
            result.update(
                recovery_run_id=existing["run"]["run_id"],
                artifact_id=existing["artifact"]["artifact_id"],
            )
        return result

    def _design_promotion_marker(self, run: Mapping[str, Any]) -> Path:
        return self._canonical_run_area(run, "work") / _DESIGN_PROMOTION_MARKER

    def _clear_design_promotion_marker(self, run: Mapping[str, Any]) -> None:
        marker = self._contained(self._design_promotion_marker(run))
        if marker.exists():
            self._reject_link(marker)
            if not marker.is_file():
                raise StorageSafetyError("design promotion marker is not a regular file")
            marker.unlink()

    def rollback_incomplete_design_promotion(self, run: Mapping[str, Any]) -> str | None:
        """Remove an atomically complete but uncommitted design promotion."""

        marker = self._contained(self._design_promotion_marker(run))
        if not marker.exists():
            return None
        self._reject_link(marker)
        if not marker.is_file() or marker.stat().st_size > 64 * 1024:
            return None
        completion = self._contained(self.run_manager.completion_marker_path(str(run["run_id"])))
        if completion.exists():
            return None
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if isinstance(payload, dict) and payload.get("version") == 2:
            return self._rollback_incomplete_design_batch_promotion(run, payload, marker)
        required = {
            "format",
            "version",
            "run_id",
            "design_task_id",
            "scheme_index",
            "design_version",
            "destination_relative_path",
            "size_bytes",
            "sha256",
            "identity_relative_path",
            "identity_existed",
            "destination_existed",
            "identity_size_bytes",
            "identity_sha256",
            "identity_temporary_relative_path",
        }
        if not isinstance(payload, dict) or not required.issubset(payload):
            return None
        if (
            payload.get("format") != "engine-agent-design-promotion"
            or payload.get("version") != 1
            or payload.get("run_id") != run.get("run_id")
            or payload.get("design_task_id") != run.get("design_task_id")
            or payload.get("scheme_index") != int(run["scheme_index"])
            or payload.get("design_version") != int(run["design_version"])
            or type(payload.get("size_bytes")) is not int
            or not isinstance(payload.get("sha256"), str)
            or type(payload.get("identity_existed")) is not bool
            or type(payload.get("destination_existed")) is not bool
            or type(payload.get("identity_size_bytes")) is not int
            or not isinstance(payload.get("identity_sha256"), str)
        ):
            return None
        storage_id = (
            "d_" + hashlib.sha256(str(run["design_task_id"]).encode("utf-8")).hexdigest()[:16]
        )
        expected_relative = Path(
            "designs",
            storage_id,
            f"scheme_{int(run['scheme_index']):04d}",
            f"v{int(run['design_version']):04d}",
        ).as_posix()
        if payload.get("destination_relative_path") != expected_relative:
            return None
        expected_identity_relative = Path("designs", storage_id, "design.json").as_posix()
        if payload.get("identity_relative_path") != expected_identity_relative:
            return None
        expected_identity_temporary = Path(
            "designs", storage_id, f".design.json.{run['run_id']}.tmp"
        ).as_posix()
        if payload.get("identity_temporary_relative_path") != expected_identity_temporary:
            return None
        destination = self._contained(expected_relative)
        expected_digest = (int(payload["size_bytes"]), payload["sha256"])
        identity_path = self._contained(expected_identity_relative)
        task_dir = identity_path.parent
        remove_identity = False
        if not payload["identity_existed"]:
            committed_artifacts = [
                artifact
                for artifact in self.repository.list_artifacts()
                if artifact.get("status") in {"ready", "published", "available"}
                and str(artifact.get("relative_path") or "").startswith(f"designs/{storage_id}/")
                and str(artifact.get("run_id") or "") != str(run["run_id"])
            ]
            physical_versions = (
                [
                    child
                    for scheme in self._children(task_dir)
                    if scheme.is_dir() and scheme.name.startswith("scheme_")
                    for child in self._children(scheme)
                    if child.is_dir() and child.name.startswith("v") and child != destination
                ]
                if task_dir.exists()
                else []
            )
            if not committed_artifacts and not physical_versions and identity_path.exists():
                self._reject_link(identity_path)
                expected_identity = (
                    int(payload["identity_size_bytes"]),
                    payload["identity_sha256"],
                )
                if not identity_path.is_file() or self._digest(identity_path) != expected_identity:
                    return None
                remove_identity = True
        if os.path.lexists(destination):
            self._reject_link(destination)
            if not payload["destination_existed"]:
                if not destination.is_dir() or self._digest(destination) != expected_digest:
                    return None
                self._remove(destination)
        temporary = destination.parent / f".{destination.name}.{run['run_id']}.tmp"
        if os.path.lexists(temporary):
            self._remove(temporary)
        affected = [
            artifact
            for artifact in self.repository.list_artifacts(run_id=str(run["run_id"]))
            if str(artifact.get("relative_path") or "") == expected_relative
            or str(artifact.get("relative_path") or "") == expected_identity_relative
            or str(artifact.get("relative_path") or "").startswith(expected_relative + "/")
        ]
        if affected:
            with self.repository.unit_of_work() as uow:
                for artifact in affected:
                    metadata = dict(artifact.get("metadata") or {})
                    metadata["missing_from_status"] = artifact.get("status")
                    metadata["design_promotion_rolled_back"] = True
                    uow.save_artifact(
                        artifact_id=artifact["artifact_id"],
                        status="missing",
                        metadata=metadata,
                    )
        if remove_identity:
            identity_path.unlink()
        identity_temporary = self._contained(expected_identity_temporary)
        if os.path.lexists(identity_temporary):
            self._reject_link(identity_temporary)
            if not identity_temporary.is_file():
                return None
            identity_temporary.unlink()
        for candidate in (destination.parent, task_dir):
            if candidate.exists() and candidate.is_dir() and not self._children(candidate):
                candidate.rmdir()
        marker.unlink()
        return expected_relative

    def _rollback_incomplete_design_batch_promotion(
        self,
        run: Mapping[str, Any],
        payload: Mapping[str, Any],
        marker: Path,
    ) -> str | None:
        """Strictly roll back an uncommitted task-wide design batch rename."""

        required = {
            "format",
            "version",
            "run_id",
            "design_task_id",
            "scheme_index",
            "design_version",
            "scheme_count",
            "destination_relative_path",
            "temporary_relative_path",
            "size_bytes",
            "sha256",
            "destination_existed",
        }
        if not required.issubset(payload):
            return None
        if (
            payload.get("format") != "engine-agent-design-promotion"
            or payload.get("version") != 2
            or payload.get("run_id") != run.get("run_id")
            or payload.get("design_task_id") != run.get("design_task_id")
            or payload.get("scheme_index") != int(run["scheme_index"])
            or payload.get("design_version") != int(run["design_version"])
            or type(payload.get("scheme_count")) is not int
            or int(payload["scheme_count"]) < 1
            or type(payload.get("size_bytes")) is not int
            or not isinstance(payload.get("sha256"), str)
            or type(payload.get("destination_existed")) is not bool
        ):
            return None
        storage_id = (
            "d_" + hashlib.sha256(str(run["design_task_id"]).encode("utf-8")).hexdigest()[:16]
        )
        expected_relative = Path("designs", storage_id).as_posix()
        expected_temporary = Path("designs", f".{storage_id}.{run['run_id']}.tmp").as_posix()
        if (
            payload.get("destination_relative_path") != expected_relative
            or payload.get("temporary_relative_path") != expected_temporary
        ):
            return None
        destination = self._contained(expected_relative)
        temporary = self._contained(expected_temporary)
        expected_digest = (int(payload["size_bytes"]), payload["sha256"])
        if os.path.lexists(destination):
            self._reject_link(destination)
            if not destination.is_dir() or self._digest(destination) != expected_digest:
                return None
            if not payload["destination_existed"]:
                self._remove(destination)
        if os.path.lexists(temporary):
            self._reject_link(temporary)
            if not temporary.is_dir():
                return None
            self._remove(temporary)
        affected = [
            artifact
            for artifact in self.repository.list_artifacts(run_id=str(run["run_id"]))
            if str(artifact.get("relative_path") or "") == expected_relative
            or str(artifact.get("relative_path") or "").startswith(expected_relative + "/")
        ]
        if affected:
            with self.repository.unit_of_work() as uow:
                for artifact in affected:
                    metadata = dict(artifact.get("metadata") or {})
                    metadata["missing_from_status"] = artifact.get("status")
                    metadata["design_promotion_rolled_back"] = True
                    uow.save_artifact(
                        artifact_id=artifact["artifact_id"],
                        status="missing",
                        metadata=metadata,
                    )
        marker.unlink()
        return expected_relative

    def prune(self, *, apply: bool = False, retain_sessions: frozenset[str] = frozenset()) -> dict[str, Any]:
        """Plan retention cleanup, applying it only when explicitly requested."""

        self._validate_runtime_root()
        candidates, skipped = self._prune_candidates()
        removed: list[str] = []
        skipped_apply: list[dict[str, Any]] = []
        purge_sessions = [sid for sid in self.expired_trash_sessions() if sid not in retain_sessions]
        if retain_sessions:
            protected = {self._relative(self.runtime_paths.trash_dir / sid) for sid in retain_sessions}
            candidates = [item for item in candidates if item["path"] not in protected]
            skipped.extend({"session_id": sid, "reason": "agent_session_under_retention"}
                           for sid in sorted(retain_sessions))
        purged_sessions: list[str] = []
        if apply:
            session_trash_paths = {
                self._relative(self.runtime_paths.trash_dir / session_id)
                for session_id in purge_sessions
            }
            for candidate in candidates:
                if candidate["path"] in session_trash_paths:
                    # 已登记会话须先清图和业务记录，再删除文件；与 Web 共用顺序。
                    continue
                path = self._contained(candidate["path"])
                if not path.exists():
                    continue
                if candidate["category"] == "terminal_run":
                    current = self.repository.get_run(str(candidate["run_id"]))
                    if (
                        current is None
                        or str(current.get("status") or "") not in _FAILED_RUN_STATUSES
                    ):
                        skipped_apply.append(
                            {
                                "run_id": str(candidate["run_id"]),
                                "path": candidate["path"],
                                "reason": "run_status_changed_before_apply",
                            }
                        )
                        continue
                    safe, reason = self._solver_prune_safety(current)
                    if not safe:
                        skipped_apply.append(
                            {
                                "run_id": str(candidate["run_id"]),
                                "path": candidate["path"],
                                "reason": reason,
                            }
                        )
                        continue
                    run_artifacts = self.repository.list_artifacts(run_id=str(candidate["run_id"]))
                else:
                    run_artifacts = []
                self._remove(path)
                removed.append(candidate["path"])
                if candidate["category"] == "terminal_run":
                    self._mark_terminal_run_artifacts_pruned(
                        run_id=str(candidate["run_id"]),
                        run_root=path,
                        artifacts=run_artifacts,
                    )
            for session_id in purge_sessions:
                trash_path = self._contained(self.runtime_paths.trash_dir / session_id)
                had_files = trash_path.exists()
                result = SessionTrashManager(self.runtime_paths, self.repository).purge(session_id)
                purged_sessions.append(session_id)
                if result["warning"]:
                    skipped_apply.append({"session_id": session_id, "reason": result["warning"]})
                elif had_files:
                    removed.append(self._relative(trash_path))
        return {
            "operation": "prune",
            "dry_run": not apply,
            "candidate_count": len(candidates),
            "candidate_bytes": sum(item["size_bytes"] for item in candidates),
            "candidates": candidates,
            "removed": removed,
            "skipped": [*skipped, *skipped_apply],
            "purge_sessions": purge_sessions,
            "purged_sessions": purged_sessions,
        }

    def expired_trash_sessions(self, repository=None) -> list[str]:
        cutoff = self._utc_now() - self.policy.trash_age
        expired = []
        source = self.repository if repository is None else repository
        for session in source.list_sessions(
            include_archived=True,
            include_trashed=True,
        ):
            if session.get("status") != "trashed":
                continue
            value = session.get("trashed_at")
            if not isinstance(value, str) or not value:
                continue
            try:
                timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
            timestamp = timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).astimezone(
                timezone.utc
            )
            if timestamp <= cutoff:
                expired.append(str(session["session_id"]))
        return sorted(expired)

    # Inspection -----------------------------------------------------------
    def _database_inventory(self) -> dict[str, Any]:
        database_path = self._contained(Path(self.repository.database_path))
        self._reject_link(database_path)
        counts: dict[str, int] = {}
        statuses: dict[str, dict[str, int]] = {}
        connection = sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            existing = {
                str(row[0])
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            columns = _STATUS_COLUMNS
            if self.runtime_paths.owner == "engineering":
                columns = {"contexts": "status", "calls": "state", "call_events": None,
                           "runs": "status", "artifacts": "status", "run_events": "status"}
            for table, column in columns.items():
                if table not in existing:
                    counts[table] = 0
                    statuses[table] = {}
                    continue
                counts[table] = int(
                    connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                )
                if column is None:
                    continue
                rows = connection.execute(
                    f'SELECT "{column}", COUNT(*) FROM "{table}" '
                    f'GROUP BY "{column}" ORDER BY "{column}"'
                )
                statuses[table] = {
                    ("null" if value is None else str(value)): int(count) for value, count in rows
                }
        finally:
            connection.close()
        files = [database_path, Path(f"{database_path}-wal"), Path(f"{database_path}-shm")]
        size = 0
        for path in files:
            safe = self._contained(path)
            if safe.exists():
                self._reject_link(safe)
                size += safe.stat().st_size
        return {
            "relative_path": self._relative(database_path),
            "schema_version": version,
            "size_bytes": size,
            "table_counts": counts,
            "status_counts": statuses,
        }

    # Reconciliation -------------------------------------------------------
    def _recover_published_run(self, run: Mapping[str, Any]) -> tuple[ArtifactRecord, ...] | None:
        run_id = validate_run_id(str(run["run_id"]))
        configured = self._canonical_run_area(run, "result")
        if not configured.exists() or not configured.is_dir():
            return None

        marker_path = self._contained(self.run_manager.completion_marker_path(run_id))
        if not marker_path.exists():
            # 无完成标记的半发布结果不能恢复为成功；保留文件供诊断，解除遗留锁。
            lock = self._contained(self.run_manager.publication_lock_path(run_id))
            if lock.exists():
                self._reject_link(lock)
                self.repository.update_run(
                    run_id, status="failed", error="publication interrupted before completion marker",
                    finished_at=self._utc_now().isoformat(),
                )
                self.run_manager.clear_publication_lock(run_id)
            return None
        self._reject_link(marker_path)
        if not marker_path.is_file() or marker_path.stat().st_size > 64 * 1024:
            return None
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if not isinstance(marker, dict):
            return None

        required = {
            "format",
            "version",
            "run_id",
            "session_id",
            "turn_id",
            "execution_id",
            "design_task_id",
            "scheme_index",
            "design_version",
            "attempt",
            "parent_run_id",
            "kind",
            "retention_class",
            "include_key_files",
            "include_all_files",
            "logical_directories",
            "explicit_files",
            "result_relative_path",
            "size_bytes",
            "sha256",
            "is_directory",
            "completed_at",
        }
        if not required.issubset(marker):
            return None
        if (
            marker.get("format") != _COMPLETION_MARKER_FORMAT
            or marker.get("version") != _COMPLETION_MARKER_VERSION
            or type(marker.get("include_key_files")) is not bool
            or type(marker.get("include_all_files")) is not bool
            or not isinstance(marker.get("logical_directories"), dict)
            or not isinstance(marker.get("explicit_files"), dict)
            or type(marker.get("is_directory")) is not bool
            or type(marker.get("size_bytes")) is not int
            or int(marker["size_bytes"]) < 0
            or not isinstance(marker.get("completed_at"), str)
            or not marker["completed_at"]
        ):
            return None
        try:
            datetime.fromisoformat(marker["completed_at"].replace("Z", "+00:00"))
        except ValueError:
            return None
        domain_status = marker.get("domain_status")
        if domain_status is not None and (
            not isinstance(domain_status, str) or not domain_status.strip()
        ):
            return None
        if isinstance(domain_status, str):
            domain_status = domain_status.strip().lower()
        digest = marker.get("sha256")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or digest != digest.lower()
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            return None

        identity = {
            "run_id": run_id,
            "session_id": run.get("session_id"),
            "turn_id": run.get("turn_id"),
            "execution_id": run.get("execution_id"),
            "design_task_id": run.get("design_task_id"),
            "scheme_index": int(run["scheme_index"]),
            "design_version": int(run["design_version"]),
            "attempt": int(run.get("attempt") or 1),
            "parent_run_id": run.get("parent_run_id"),
            "kind": run.get("kind"),
        }
        if any(marker.get(key) != value for key, value in identity.items()):
            return None
        retention = marker.get("retention_class")
        relative = marker.get("result_relative_path")
        if not isinstance(retention, str) or not retention or not isinstance(relative, str):
            return None
        try:
            result_path = self._contained(relative)
        except StorageSafetyError:
            return None
        if result_path.parent != configured or not result_path.exists():
            return None
        if self._children(configured) != [result_path]:
            return None
        self._reject_link(result_path)
        if result_path.is_dir() != marker["is_directory"]:
            return None
        if not result_path.is_dir() and not result_path.is_file():
            return None
        actual_size, actual_digest = self._digest(result_path)
        if actual_size != marker["size_bytes"] or actual_digest != digest:
            return None

        existing = self.repository.list_artifacts(run_id=run_id)
        staged = [item for item in existing if item.get("status") == "staged"]
        invalidated_staged = [
            item
            for item in existing
            if item.get("status") == "missing"
            and (item.get("metadata") or {}).get("missing_from_status") == "staged"
        ]
        if invalidated_staged:
            return None
        for artifact in staged:
            try:
                self.run_manager.verify_artifact_record(artifact)
            except (FileNotFoundError, OSError, TypeError, ValueError):
                return None
        by_path = {str(item["relative_path"]): item for item in existing}
        context = RunContext(
            run_id=run_id,
            design_task_id=str(run["design_task_id"]),
            scheme_index=int(run["scheme_index"]),
            design_version=int(run["design_version"]),
            attempt=int(run.get("attempt") or 1),
            parent_run_id=run.get("parent_run_id"),
        )
        new_records: list[ArtifactRecord] = []
        candidates = [(result_path, "result", str(run["kind"]), {})]
        for relative_value, logical_kind in sorted(marker["logical_directories"].items()):
            relative_path = Path(relative_value) if isinstance(relative_value, str) else Path("..")
            if (
                not isinstance(relative_value, str)
                or not relative_value
                or relative_path.is_absolute()
                or ".." in relative_path.parts
                or relative_path == Path(".")
                or not isinstance(logical_kind, str)
                or not logical_kind
            ):
                return None
            try:
                logical_path = self._contained(result_path / relative_path)
            except StorageSafetyError:
                return None
            if not logical_path.is_dir():
                return None
            candidates.append((logical_path, "result", logical_kind, {}))
        for relative_value, description in sorted(marker["explicit_files"].items()):
            relative_path = Path(relative_value) if isinstance(relative_value, str) else Path("..")
            if (
                not isinstance(relative_value, str)
                or not relative_value
                or relative_path.is_absolute()
                or ".." in relative_path.parts
                or relative_path == Path(".")
                or not isinstance(description, dict)
                or not isinstance(description.get("kind"), str)
                or not description.get("kind")
                or description.get("role")
                not in {"input", "intermediate", "result", "log", "cache"}
                or not isinstance(description.get("metadata", {}), dict)
            ):
                return None
            try:
                explicit_path = self._contained(result_path / relative_path)
            except StorageSafetyError:
                return None
            if not explicit_path.is_file():
                return None
            candidates.append(
                (
                    explicit_path,
                    description["role"],
                    description["kind"],
                    dict(description.get("metadata") or {}),
                )
            )
        if result_path.is_dir():
            for child in sorted(
                self._walk_files(result_path),
                key=lambda item: item.relative_to(result_path).as_posix(),
            ):
                suffix = child.suffix.lower()
                if marker["include_all_files"] or suffix in _KEY_RESULT_SUFFIXES:
                    candidates.append(
                        (
                            child,
                            "log" if suffix in {".log", ".out"} else "result",
                            f"{run['kind']}_file",
                            {},
                        )
                    )
        seen_candidates: set[str] = set()
        for path, role, artifact_kind, artifact_metadata in candidates:
            relative = self._relative(path)
            if relative in by_path or relative in seen_candidates:
                continue
            seen_candidates.add(relative)
            new_records.append(
                self.run_manager.describe_artifact(
                    path,
                    session_id=str(run["session_id"]),
                    turn_id=run.get("turn_id"),
                    execution_id=str(run["execution_id"]),
                    run_context=context,
                    role=role,
                    kind=artifact_kind,
                    retention=retention,
                    metadata={
                        **artifact_metadata,
                        "reconciled": True,
                        "completion_marker": self._relative(marker_path),
                    },
                )
            )

        run_metadata = dict(run.get("metadata") or {})
        if domain_status is not None:
            run_metadata["domain_status"] = domain_status
            run_metadata["publication_status"] = "recovered"
        with self.repository.unit_of_work() as uow:
            for record in new_records:
                uow.save_artifact(record.to_record())
            for artifact in staged:
                uow.save_artifact(
                    artifact_id=artifact["artifact_id"],
                    status="ready",
                )
            uow.save_run(
                run_id=run_id,
                status="recovered",
                error=None,
                finished_at=self._utc_now().isoformat(),
                metadata=run_metadata,
                expected_revision=int(run["revision"]),
            )
            uow.add_run_event(
                run_id,
                "reconciled",
                session_id=run["session_id"],
                stage="terminal",
                status=domain_status or "recovered",
                detail={
                    "completion_marker": self._relative(marker_path),
                    "registered_artifacts": len(new_records),
                    **({"publication_status": "recovered"} if domain_status is not None else {}),
                },
            )
        try:
            self.run_manager.clear_publication_lock(run_id)
        except ValueError as exc:
            raise StorageSafetyError(str(exc)) from exc
        return tuple(new_records)

    def _artifact_is_verified(self, artifact: Mapping[str, Any]) -> bool:
        try:
            self.run_manager.verify_artifact_record(artifact)
        except (FileNotFoundError, OSError, TypeError, ValueError):
            return False
        return True

    def _has_verified_primary_result(
        self,
        run: Mapping[str, Any],
        artifacts: list[Mapping[str, Any]],
    ) -> bool:
        """Require the directory manifest immediately below canonical result/."""

        result_area = self._canonical_run_area(run, "result")
        primary = []
        for artifact in artifacts:
            if (
                artifact.get("role") != "result"
                or artifact.get("status") not in {"ready", "published", "available"}
                or artifact.get("is_directory") is not True
            ):
                continue
            try:
                artifact_path = self._contained(str(artifact["relative_path"]))
            except (KeyError, StorageSafetyError):
                continue
            if artifact_path.parent == result_area:
                primary.append(artifact)
        return bool(primary) and all(self._artifact_is_verified(item) for item in primary)

    def _mark_terminal_run_artifacts_pruned(
        self,
        *,
        run_id: str,
        run_root: Path,
        artifacts: list[Mapping[str, Any]],
    ) -> None:
        updates: list[tuple[Mapping[str, Any], str]] = []
        for artifact in artifacts:
            try:
                artifact_path = self._contained(str(artifact["relative_path"]))
                artifact_path.relative_to(run_root)
            except (KeyError, StorageSafetyError, ValueError):
                if artifact.get("status") == "staged":
                    updates.append((artifact, "abandoned"))
                continue
            updates.append((artifact, "missing"))
        if not updates:
            return
        with self.repository.unit_of_work() as uow:
            for artifact, status in updates:
                metadata = dict(artifact.get("metadata") or {})
                metadata.update(
                    {
                        "terminal_run_pruned": True,
                        "terminal_run_id": run_id,
                    }
                )
                uow.save_artifact(
                    artifact_id=artifact["artifact_id"],
                    status=status,
                    metadata=metadata,
                )

    # Retention ------------------------------------------------------------
    def _prune_candidates(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        now = self._utc_now()
        candidates: dict[str, dict[str, Any]] = {}
        skipped: list[dict[str, Any]] = []

        scenes = self._children(self.runtime_paths.scenes_dir)
        fresh = []
        for path in scenes:
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if now - modified >= self.policy.scene_age:
                self._add_candidate(candidates, path, "scene_expired")
            else:
                fresh.append(path)
        fresh.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        for path in fresh[self.policy.scene_limit :]:
            self._add_candidate(candidates, path, "scene_limit")

        artifacts_by_run: dict[str, list[Mapping[str, Any]]] = {}
        for artifact in self.repository.list_artifacts():
            run_id = artifact.get("run_id")
            if run_id:
                artifacts_by_run.setdefault(str(run_id), []).append(artifact)
        for run in self.repository.list_runs():
            if run.get("kind") == "agent_task":
                continue  # 不能把 task_* 任务记录当作 r_* 工程目录清理。
            status = str(run.get("status") or "")
            age = now - self._run_timestamp(run)
            if status in _SUCCESSFUL_RUN_STATUSES and age >= self.policy.successful_work_age:
                run_artifacts = artifacts_by_run.get(str(run["run_id"]), [])
                if self._has_verified_primary_result(run, run_artifacts):
                    work = self._canonical_run_area(run, "work")
                    if work.exists():
                        self._add_candidate(candidates, work, "successful_work")
            elif status in _FAILED_RUN_STATUSES and age >= self.policy.failed_run_age:
                run_root = self.runtime_paths.run_dir(validate_run_id(str(run["run_id"])))
                run_root = self._contained(run_root)
                safe, reason = self._solver_prune_safety(run)
                if not safe:
                    skipped.append(
                        {
                            "run_id": str(run["run_id"]),
                            "path": self._relative(run_root),
                            "reason": reason,
                        }
                    )
                    continue
                protected = any(
                    item.get("role") == "result"
                    and (item.get("retention_class") or item.get("retention"))
                    == "successful_result"
                    and item.get("status") in {"ready", "published", "available"}
                    for item in artifacts_by_run.get(str(run["run_id"]), [])
                )
                if run_root.exists() and not protected:
                    self._add_candidate(candidates, run_root, "terminal_run")
                    candidates[self._relative(run_root)]["run_id"] = str(run["run_id"])

        self._add_aged_children(
            candidates,
            self.runtime_paths.diagnostics_dir,
            self.policy.diagnostics_age,
            "diagnostics_expired",
            now,
        )
        self._add_trash_candidates(candidates, now)
        return (
            sorted(candidates.values(), key=lambda item: (item["category"], item["path"])),
            sorted(skipped, key=lambda item: (item["reason"], item["path"])),
        )

    @staticmethod
    def _solver_prune_safety(run: Mapping[str, Any]) -> tuple[bool, str]:
        metadata = run.get("metadata")
        if not isinstance(metadata, Mapping):
            return True, ""
        present = sorted(key for key in _SOLVER_METADATA_KEYS if key in metadata)
        if not present:
            return True, ""
        return (
            False,
            "solver_metadata_requires_manual_inactive_confirmation:" + ",".join(present),
        )

    def _add_trash_candidates(
        self,
        candidates: dict[str, dict[str, Any]],
        now: datetime,
    ) -> None:
        registered = {
            str(session["session_id"]): session
            for session in self.repository.list_sessions(
                include_archived=True,
                include_trashed=True,
            )
            if session.get("status") == "trashed"
        }
        cutoff = now - self.policy.trash_age
        for path in self._children(self.runtime_paths.trash_dir):
            session = registered.get(path.name)
            if session is not None:
                value = session.get("trashed_at")
                if not isinstance(value, str) or not value:
                    continue
                try:
                    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    continue
                timestamp = timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).astimezone(
                    timezone.utc
                )
                if timestamp <= cutoff:
                    self._add_candidate(candidates, path, "trash_expired")
                continue
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if now - modified >= self.policy.trash_age:
                self._add_candidate(candidates, path, "trash_expired")

    def _canonical_run_area(self, run: Mapping[str, Any], area: str) -> Path:
        run_id = validate_run_id(str(run["run_id"]))
        expected = self.runtime_paths.run_dir(run_id, area)
        configured = self._contained(str(run.get(f"{area}_path") or self._relative(expected)))
        if configured != expected:
            raise StorageSafetyError(f"run {run_id} {area}_path is not canonical")
        return configured

    def _add_aged_children(
        self,
        candidates: dict[str, dict[str, Any]],
        directory: Path,
        maximum_age: timedelta,
        category: str,
        now: datetime,
    ) -> None:
        for path in self._children(directory):
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if now - modified >= maximum_age:
                self._add_candidate(candidates, path, category)

    def _add_candidate(
        self, candidates: dict[str, dict[str, Any]], path: Path, category: str
    ) -> None:
        relative = self._relative(self._contained(path))
        candidates.setdefault(
            relative,
            {"category": category, "path": relative, "size_bytes": self._size(path)},
        )

    # Safe filesystem primitives ------------------------------------------
    def _validate_runtime_root(self) -> None:
        if self._root == self._assets or self._is_beneath(self._root, self._assets):
            raise StorageSafetyError("runtime root must never be var/assets")
        if not self._root.exists() or not self._root.is_dir():
            raise StorageSafetyError(f"runtime root is not a directory: {self._root}")
        self._reject_link(self._root)

    @staticmethod
    def _is_beneath(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
        except ValueError:
            return False
        return True

    @staticmethod
    def _is_link_or_reparse(path: Path) -> bool:
        info = os.lstat(path)
        attributes = getattr(info, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return stat.S_ISLNK(info.st_mode) or bool(attributes & reparse)

    def _reject_link(self, path: Path) -> None:
        if os.path.lexists(path) and self._is_link_or_reparse(path):
            raise StorageSafetyError(f"symlink/reparse point is forbidden: {path}")

    def _contained(self, value: str | os.PathLike[str] | Path) -> Path:
        supplied = Path(value)
        if not supplied.is_absolute() and (supplied.drive or ".." in supplied.parts):
            raise StorageSafetyError(f"runtime-relative path escapes containment: {value}")
        candidate = supplied if supplied.is_absolute() else self._root / supplied
        candidate = Path(os.path.abspath(candidate))
        if not self._is_beneath(candidate, self._root):
            raise StorageSafetyError(f"path is outside runtime: {candidate}")
        if candidate == self._root:
            raise StorageSafetyError("path must identify an entry below the runtime root")
        if candidate == self._assets or self._is_beneath(candidate, self._assets):
            raise StorageSafetyError(f"path enters protected assets: {candidate}")
        relative = candidate.relative_to(self._root)
        cursor = self._root
        self._reject_link(cursor)
        for part in relative.parts:
            cursor = cursor / part
            if os.path.lexists(cursor):
                self._reject_link(cursor)
            else:
                break
        return candidate

    def _relative(self, path: Path) -> str:
        return self._contained(path).relative_to(self._root).as_posix()

    def _children(self, directory: Path) -> list[Path]:
        safe = self._contained(directory)
        if not safe.exists():
            return []
        self._reject_link(safe)
        if not safe.is_dir():
            raise StorageSafetyError(f"expected runtime directory: {safe}")
        result = []
        with os.scandir(safe) as entries:
            for entry in entries:
                path = safe / entry.name
                self._reject_link(path)
                result.append(path)
        return sorted(result, key=lambda path: path.name)

    def _walk_files(self, path: Path) -> list[Path]:
        safe = self._contained(path)
        self._reject_link(safe)
        if safe.is_file():
            return [safe]
        if not safe.is_dir():
            raise StorageSafetyError(f"unsupported runtime entry: {safe}")
        files: list[Path] = []
        for child in self._children(safe):
            if child.is_dir():
                files.extend(self._walk_files(child))
            elif child.is_file():
                files.append(child)
            else:
                raise StorageSafetyError(f"unsupported runtime entry: {child}")
        return files

    @staticmethod
    def _file_digest(path: Path) -> tuple[int, str]:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
        return size, digest.hexdigest()

    def _digest(self, path: Path) -> tuple[int, str]:
        safe = self._contained(path)
        if safe.is_file():
            return self._file_digest(safe)
        digest = hashlib.sha256()
        total = 0
        files = sorted(self._walk_files(safe), key=lambda item: item.relative_to(safe).as_posix())
        for child in files:
            size, child_digest = self._file_digest(child)
            total += size
            relative = child.relative_to(safe).as_posix()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(str(size).encode("ascii"))
            digest.update(b"\0")
            digest.update(child_digest.encode("ascii"))
            digest.update(b"\n")
        return total, digest.hexdigest()

    def _size(self, path: Path) -> int:
        safe = self._contained(path)
        if safe.is_file():
            return safe.stat().st_size
        return sum(child.stat().st_size for child in self._walk_files(safe))

    def _remove(self, path: Path) -> None:
        safe = self._contained(path)
        if safe == self._root:
            raise StorageSafetyError("refusing to remove the runtime root")
        self._reject_link(safe)
        if safe.is_dir():
            for child in self._children(safe):
                self._remove(child)
            safe.rmdir()
        else:
            safe.unlink()

    def _run_timestamp(self, run: Mapping[str, Any]) -> datetime:
        for key in ("finished_at", "updated_at", "created_at"):
            value = run.get(key)
            if isinstance(value, str) and value:
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    continue
                return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(timezone.utc)
        return self._utc_now()

    def _utc_now(self) -> datetime:
        value = self._now()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


StorageMaintenanceService = StorageMaintenance


__all__ = [
    "RetentionPolicy",
    "StorageMaintenance",
    "StorageMaintenanceService",
    "StorageSafetyError",
]
