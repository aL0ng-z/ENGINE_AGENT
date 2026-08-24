"""Run-attempt lifecycle and manifest-backed artifact publication."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from typing import Any, Mapping
import uuid

from engine_agent.tooling.contracts import RunContext

from .paths import RuntimePaths, generate_run_id, validate_design_id, validate_run_id

_ARTIFACT_ID = re.compile(r"^a_[0-9a-f]{16}$")
_ROLES = frozenset({"input", "intermediate", "result", "log", "cache"})
_TERMINAL_RUN_STATES = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
_TRANSITIONS = {
    "pending": frozenset({"running", "cancelled"}),
    "running": frozenset({"waiting", "succeeded", "failed", "cancelled", "interrupted"}),
    "waiting": frozenset({"running", "cancelled", "interrupted"}),
    "interrupted": frozenset({"succeeded", "failed"}),
    "succeeded": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}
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
_COMPLETION_MARKER_NAME = ".completion.json"
_PUBLICATION_LOCK_NAME = ".publishing.lock"
_COMPLETION_MARKER_FORMAT = "engine-agent-run-completion"
_COMPLETION_MARKER_VERSION = 1
_IS_WINDOWS = os.name == "nt"
_WINDOWS_PUBLICATION_RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8, 1.6)
_TRANSIENT_WINDOWS_REPLACE_ERRORS = frozenset({5, 32, 33})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def generate_artifact_id() -> str:
    return f"a_{uuid.uuid4().hex[:16]}"


def validate_artifact_id(value: str) -> str:
    if not isinstance(value, str) or not _ARTIFACT_ID.fullmatch(value):
        raise ValueError(f"invalid artifact_id: {value!r}")
    return value


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    artifact_id: str
    session_id: str
    turn_id: str | None
    execution_id: str
    run_id: str | None
    design_task_id: str | None
    scheme_index: int | None
    design_version: int | None
    role: str
    kind: str
    relative_path: str
    status: str
    retention_class: str
    size_bytes: int
    sha256: str
    is_directory: bool
    created_at: str
    name: str | None = None
    media_type: str | None = None
    metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        validate_artifact_id(self.artifact_id)
        if self.run_id is not None:
            validate_run_id(self.run_id)
        if self.role not in _ROLES:
            raise ValueError(f"invalid artifact role: {self.role!r}")
        relative = Path(self.relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("artifact relative_path must stay beneath runtime")
        if self.size_bytes < 0:
            raise ValueError("artifact size_bytes must be non-negative")
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("artifact sha256 must be a lowercase SHA-256 digest")

    @property
    def download_url(self) -> str:
        return f"/api/artifacts/{self.artifact_id}"

    @property
    def retention(self) -> str:
        """Compatibility alias for the manifest field name."""

        return self.retention_class

    def to_record(self) -> dict[str, Any]:
        record = asdict(self)
        record["metadata"] = dict(self.metadata or {})
        return record


class RunStateError(RuntimeError):
    """A requested run transition would violate the attempt state machine."""


class PublicationMoveError(PermissionError):
    """A transient Windows publication move remained blocked after all retries."""

    def __init__(self, message: str, *, winerror: int, attempts: int) -> None:
        super().__init__(message)
        self.winerror = winerror
        self.attempts = attempts


class RunManager:
    """Create immutable attempts and commit verified result manifests."""

    def __init__(self, runtime_paths: RuntimePaths, repository) -> None:
        self.runtime_paths = runtime_paths
        self.repository = repository

    def _run_paths(self, run_id: str) -> dict[str, Path]:
        root = self.runtime_paths.run_dir(run_id)
        return {name: root / name for name in ("input", "work", "result", "logs")}

    def _ensure_run_layout(self, run_id: str) -> dict[str, Path]:
        paths = self._run_paths(run_id)
        for path in paths.values():
            path.mkdir(parents=True, exist_ok=False)
        return paths

    def _discard_empty_run_layout(self, run_id: str) -> None:
        """Best-effort compensation for a failed run-row insertion."""

        safe_id = validate_run_id(run_id)
        root = self._lexical_runtime_path(self.runtime_paths.run_dir(safe_id))
        expected = self._run_paths(safe_id)
        for path in reversed(tuple(expected.values())):
            if not os.path.lexists(path):
                continue
            try:
                self._reject_link_or_reparse(path)
                path.rmdir()
            except (OSError, ValueError):
                return
        if os.path.lexists(root):
            try:
                self._reject_link_or_reparse(root)
                root.rmdir()
            except (OSError, ValueError):
                return

    def completion_marker_path(self, run_id: str) -> Path:
        """Return the marker written after a result move and before its DB commit."""

        return self.runtime_paths.run_dir(validate_run_id(run_id)) / _COMPLETION_MARKER_NAME

    def publication_lock_path(self, run_id: str) -> Path:
        return self.runtime_paths.run_dir(validate_run_id(run_id)) / _PUBLICATION_LOCK_NAME

    @staticmethod
    def _is_link_or_reparse(path: Path) -> bool:
        info = os.lstat(path)
        attributes = getattr(info, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return stat.S_ISLNK(info.st_mode) or bool(attributes & reparse)

    @classmethod
    def _reject_link_or_reparse(cls, path: Path) -> None:
        if os.path.lexists(path) and cls._is_link_or_reparse(path):
            raise ValueError(f"symlink/reparse point is forbidden: {path}")

    def _lexical_runtime_path(self, path: Path) -> Path:
        root = Path(os.path.abspath(self.runtime_paths.data_dir))
        candidate = Path(os.path.abspath(path.expanduser()))
        try:
            relative = candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"artifact path is outside runtime: {candidate}") from exc
        cursor = root
        self._reject_link_or_reparse(cursor)
        for part in relative.parts:
            cursor = cursor / part
            if os.path.lexists(cursor):
                self._reject_link_or_reparse(cursor)
            else:
                break
        return candidate

    def _validate_entry(self, path: Path) -> None:
        """Reject links, Windows reparse points, and non-file directory entries."""

        safe = self._lexical_runtime_path(path)
        if not os.path.lexists(safe):
            raise FileNotFoundError(safe)
        self._reject_link_or_reparse(safe)
        info = os.lstat(safe)
        if stat.S_ISREG(info.st_mode):
            return
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"artifact must be a regular file or directory: {safe}")
        with os.scandir(safe) as entries:
            children = sorted(entries, key=lambda entry: entry.name)
        for entry in children:
            child = safe / entry.name
            self._reject_link_or_reparse(child)
            child_info = os.lstat(child)
            if stat.S_ISDIR(child_info.st_mode):
                self._validate_entry(child)
            elif not stat.S_ISREG(child_info.st_mode):
                raise ValueError(f"unsupported artifact directory entry: {child}")

    def _assert_publish_identity(
        self,
        run_context: RunContext,
        *,
        session_id: str,
        turn_id: str | None,
        execution_id: str,
        kind: str,
    ) -> tuple[Mapping[str, Any], dict[str, Path]]:
        current = self.repository.get_run(validate_run_id(run_context.run_id))
        if current is None:
            raise KeyError(f"run not found: {run_context.run_id}")
        if current.get("status") != "running":
            raise RunStateError(
                f'run must be running before publication: {current.get("status")!r}'
            )
        expected = {
            "session_id": session_id,
            "turn_id": turn_id,
            "execution_id": execution_id,
            "design_task_id": run_context.design_task_id,
            "scheme_index": run_context.scheme_index,
            "design_version": run_context.design_version,
            "attempt": run_context.attempt,
            "parent_run_id": run_context.parent_run_id,
            "kind": kind,
        }
        mismatches = [
            key
            for key, value in expected.items()
            if current.get(key) != value
            and not (
                key in {"scheme_index", "design_version", "attempt"}
                and current.get(key) is not None
                and int(current[key]) == value
            )
        ]
        if mismatches:
            raise RunStateError(
                "run publication identity mismatch: " + ", ".join(sorted(mismatches))
            )

        paths = self._run_paths(run_context.run_id)
        for area in ("work", "result"):
            expected_relative = paths[area].relative_to(self.runtime_paths.data_dir).as_posix()
            stored = str(current.get(f"{area}_path") or "").replace("\\", "/")
            if stored != expected_relative:
                raise RunStateError(f"run {run_context.run_id} {area}_path is not canonical")
            self._validate_entry(paths[area])
            if not paths[area].is_dir():
                raise RunStateError(f"run {run_context.run_id} {area} is not a directory")
        return current, paths

    def _acquire_publication_lock(self, run_id: str) -> Path:
        marker = self.completion_marker_path(run_id)
        if os.path.lexists(marker):
            self._reject_link_or_reparse(marker)
            raise RunStateError(f"run already has a completion marker: {run_id}")
        lock = self.publication_lock_path(run_id)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        flags |= getattr(os, "O_BINARY", 0)
        try:
            descriptor = os.open(lock, flags, 0o600)
        except FileExistsError as exc:
            self._reject_link_or_reparse(lock)
            raise RunStateError(f"run publication is already in progress: {run_id}") from exc
        try:
            payload = f"pid={os.getpid()} started_at={_utc_now()}\n".encode("ascii")
            os.write(descriptor, payload)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return lock

    def clear_publication_lock(self, run_id: str) -> bool:
        lock = self.publication_lock_path(run_id)
        if not os.path.lexists(lock):
            return False
        self._reject_link_or_reparse(lock)
        if not lock.is_file():
            raise ValueError(f"publication lock is not a regular file: {lock}")
        lock.unlink()
        return True

    def _replace_publication_source(
        self,
        source: Path,
        destination: Path,
        *,
        run_context: RunContext,
        session_id: str,
    ) -> None:
        """Atomically move a result bundle with bounded Windows sharing retries."""

        attempts = len(_WINDOWS_PUBLICATION_RETRY_DELAYS) + 1
        for index in range(attempts):
            try:
                os.replace(source, destination)
                return
            except OSError as exc:
                winerror = int(getattr(exc, "winerror", 0) or 0)
                transient = _IS_WINDOWS and winerror in _TRANSIENT_WINDOWS_REPLACE_ERRORS
                if not transient:
                    raise
                if index >= len(_WINDOWS_PUBLICATION_RETRY_DELAYS):
                    source_relative = source.relative_to(self.runtime_paths.data_dir).as_posix()
                    destination_relative = destination.relative_to(
                        self.runtime_paths.data_dir
                    ).as_posix()
                    raise PublicationMoveError(
                        "publication move failed after "
                        f"{attempts} attempts (WinError {winerror}): "
                        f"{source_relative} -> {destination_relative}",
                        winerror=winerror,
                        attempts=attempts,
                    ) from exc
                delay = _WINDOWS_PUBLICATION_RETRY_DELAYS[index]
                try:
                    self.repository.add_run_event(
                        run_context.run_id,
                        "publication_retry",
                        session_id=session_id,
                        stage="publication",
                        status="retrying",
                        detail={
                            "attempt": index + 1,
                            "next_attempt": index + 2,
                            "max_attempts": attempts,
                            "delay_seconds": delay,
                            "winerror": winerror,
                        },
                    )
                except Exception:
                    pass
                time.sleep(delay)

    def _write_completion_marker(
        self,
        run_id: str,
        payload: Mapping[str, Any],
    ) -> Path:
        marker = self.completion_marker_path(run_id)
        if os.path.lexists(marker):
            self._reject_link_or_reparse(marker)
            raise RunStateError(f"run already has a completion marker: {run_id}")
        temporary = marker.parent / f".completion.{uuid.uuid4().hex}.tmp"
        encoded = (
            json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode("utf-8")
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        flags |= getattr(os, "O_BINARY", 0)
        descriptor = os.open(temporary, flags, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = -1
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, marker)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if os.path.lexists(temporary):
                self._reject_link_or_reparse(temporary)
                temporary.unlink()
        return marker

    def start(
        self,
        *,
        session_id: str,
        turn_id: str | None,
        execution_id: str,
        design_task_id: str,
        scheme_index: int,
        design_version: int,
        kind: str,
        attempt: int = 1,
        parent_run_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> RunContext:
        context = RunContext(
            run_id=generate_run_id(),
            design_task_id=design_task_id,
            scheme_index=scheme_index,
            design_version=design_version,
            attempt=attempt,
            parent_run_id=parent_run_id,
        )
        try:
            paths = self._ensure_run_layout(context.run_id)
            relative = {
                label: path.relative_to(self.runtime_paths.data_dir).as_posix()
                for label, path in paths.items()
            }
            with self.repository.unit_of_work() as uow:
                uow.save_run(
                    run_id=context.run_id,
                    session_id=session_id,
                    turn_id=turn_id,
                    execution_id=execution_id,
                    design_task_id=design_task_id,
                    scheme_index=scheme_index,
                    design_version=design_version,
                    attempt=attempt,
                    parent_run_id=parent_run_id,
                    kind=kind,
                    status="running",
                    input_path=relative["input"],
                    work_path=relative["work"],
                    result_path=relative["result"],
                    logs_path=relative["logs"],
                    metadata=dict(metadata or {}),
                    started_at=_utc_now(),
                )
                uow.add_run_event(context.run_id, "started", session_id=session_id, stage="running")
        except Exception:
            self._discard_empty_run_layout(context.run_id)
            raise
        return context

    def retry(
        self,
        parent_run_id: str,
        *,
        turn_id: str | None,
        execution_id: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> RunContext:
        parent = self.repository.get_run(validate_run_id(parent_run_id))
        if parent is None:
            raise KeyError(f"run not found: {parent_run_id}")
        parent_status = str(parent.get("status") or "")
        if parent_status not in {"failed", "cancelled", "interrupted", "stopped"}:
            raise RunStateError(
                f"only unsuccessful terminal runs may be retried: {parent_status!r}"
            )
        related = self.repository.list_runs(
            session_id=str(parent["session_id"]),
            design_task_id=str(parent["design_task_id"]),
            kind=str(parent["kind"]),
        )
        attempts = [
            int(run.get("attempt") or 1)
            for run in related
            if int(run.get("scheme_index") or 0) == int(parent["scheme_index"])
            and int(run.get("design_version") or 0) == int(parent["design_version"])
        ]
        next_attempt = max(attempts, default=0) + 1
        try:
            return self.start(
                session_id=parent["session_id"],
                turn_id=turn_id,
                execution_id=execution_id,
                design_task_id=parent["design_task_id"],
                scheme_index=int(parent["scheme_index"]),
                design_version=int(parent["design_version"]),
                kind=parent["kind"],
                attempt=next_attempt,
                parent_run_id=parent_run_id,
                metadata=metadata,
            )
        except sqlite3.IntegrityError as exc:
            raise RunStateError(
                "run retry attempt allocation conflicted with another retry; try again"
            ) from exc

    def resume_waiting(
        self,
        run_id: str,
        *,
        session_id: str,
        design_task_id: str,
        scheme_index: int,
        design_version: int,
        kind: str,
    ) -> RunContext:
        """Resume one waiting attempt without allocating a conflicting attempt."""

        safe_run_id = validate_run_id(run_id)
        run = self.repository.get_run(safe_run_id)
        if run is None:
            raise KeyError(f"run not found: {safe_run_id}")
        expected = {
            "session_id": session_id,
            "design_task_id": design_task_id,
            "scheme_index": scheme_index,
            "design_version": design_version,
            "kind": kind,
        }
        mismatches = [
            key
            for key, value in expected.items()
            if run.get(key) != value
            and not (
                key in {"scheme_index", "design_version"}
                and run.get(key) is not None
                and int(run[key]) == int(value)
            )
        ]
        if mismatches:
            raise RunStateError("waiting run identity mismatch: " + ", ".join(sorted(mismatches)))
        if run.get("status") != "waiting":
            raise RunStateError(f'run must be waiting before resume: {run.get("status")!r}')
        self.transition(
            safe_run_id,
            "running",
            event_type="resumed",
            stage="running",
        )
        return RunContext(
            run_id=safe_run_id,
            design_task_id=str(run["design_task_id"]),
            scheme_index=int(run["scheme_index"]),
            design_version=int(run["design_version"]),
            attempt=int(run.get("attempt") or 1),
            parent_run_id=run.get("parent_run_id"),
        )

    def rerun(
        self,
        parent_run_id: str,
        *,
        turn_id: str | None,
        execution_id: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> RunContext:
        """Create a new immutable attempt after a successful terminal run."""

        parent = self.repository.get_run(validate_run_id(parent_run_id))
        if parent is None:
            raise KeyError(f"run not found: {parent_run_id}")
        if str(parent.get("status") or "") not in {"succeeded", "recovered"}:
            raise RunStateError("rerun requires a successful terminal parent")
        related = self.repository.list_runs(
            session_id=str(parent["session_id"]),
            design_task_id=str(parent["design_task_id"]),
            kind=str(parent["kind"]),
        )
        attempts = [
            int(run.get("attempt") or 1)
            for run in related
            if int(run.get("scheme_index") or 0) == int(parent["scheme_index"])
            and int(run.get("design_version") or 0) == int(parent["design_version"])
        ]
        try:
            return self.start(
                session_id=parent["session_id"],
                turn_id=turn_id,
                execution_id=execution_id,
                design_task_id=parent["design_task_id"],
                scheme_index=int(parent["scheme_index"]),
                design_version=int(parent["design_version"]),
                kind=parent["kind"],
                attempt=max(attempts, default=0) + 1,
                parent_run_id=parent_run_id,
                metadata=metadata,
            )
        except sqlite3.IntegrityError as exc:
            raise RunStateError(
                "run rerun attempt allocation conflicted with another rerun; try again"
            ) from exc

    def transition(
        self,
        run_id: str,
        status: str,
        *,
        error: str | None = None,
        event_type: str | None = None,
        stage: str | None = None,
    ) -> None:
        run_id = validate_run_id(run_id)
        current = self.repository.get_run(run_id)
        if current is None:
            raise KeyError(f"run not found: {run_id}")
        current_status = str(current["status"])
        if status not in _TRANSITIONS.get(current_status, frozenset()):
            raise RunStateError(f"invalid run transition: {current_status} -> {status}")
        fields = dict(current)
        fields.update(status=status, error=error)
        if status in _TERMINAL_RUN_STATES:
            fields["finished_at"] = _utc_now()
        with self.repository.unit_of_work() as uow:
            uow.save_run(fields)
            uow.add_run_event(
                run_id,
                event_type or status,
                session_id=current.get("session_id"),
                stage=stage or status,
                detail=error,
            )

    @staticmethod
    def _file_digest(path: Path) -> tuple[int, str]:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
        return size, digest.hexdigest()

    @classmethod
    def _directory_digest(cls, path: Path) -> tuple[int, str]:
        digest = hashlib.sha256()
        total = 0
        for child in sorted(path.rglob("*"), key=lambda item: item.as_posix()):
            if cls._is_link_or_reparse(child):
                raise ValueError(f"artifact directory contains a symlink/reparse point: {child}")
            if not child.is_file():
                continue
            size, child_digest = cls._file_digest(child)
            total += size
            relative = child.relative_to(path).as_posix()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(str(size).encode("ascii"))
            digest.update(b"\0")
            digest.update(child_digest.encode("ascii"))
            digest.update(b"\n")
        return total, digest.hexdigest()

    def _contained_runtime_path(self, path: Path) -> Path:
        safe = self._lexical_runtime_path(path)
        if not os.path.lexists(safe):
            raise FileNotFoundError(safe)
        self._validate_entry(safe)
        return safe

    def _assert_artifact_area(self, path: Path, *, role: str) -> None:
        relative = path.relative_to(self.runtime_paths.data_dir)
        parts = relative.parts
        canonical_owned = False
        if len(parts) >= 2 and parts[0] == "designs":
            try:
                validate_design_id(parts[1])
                canonical_owned = True
            except ValueError:
                pass
        elif len(parts) >= 2 and parts[0] == "runs":
            try:
                validate_run_id(parts[1])
                canonical_owned = True
            except ValueError:
                pass
        allowed = bool(
            canonical_owned
            or len(parts) >= 3
            and parts[:2] == ("cache", "scenes")
            or len(parts) >= 2
            and parts[0] == "diagnostics"
            and role == "log"
        )
        if not allowed:
            raise ValueError(
                "artifact path must be below designs/, runs/, cache/scenes/, "
                "or diagnostics/ for log records"
            )

    def verify_artifact_record(self, record: Mapping[str, Any]) -> Path:
        """Resolve and checksum-verify a manifest record before serving it."""

        if not isinstance(record, Mapping):
            raise TypeError("artifact record must be a mapping")
        relative_value = record.get("relative_path")
        if not isinstance(relative_value, str) or not relative_value:
            raise ValueError("artifact record relative_path is required")
        relative = Path(relative_value)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("artifact record relative_path must stay beneath runtime")
        role = record.get("role")
        if role not in _ROLES:
            raise ValueError(f"invalid artifact role: {role!r}")
        candidate = self._lexical_runtime_path(self.runtime_paths.data_dir / relative)
        self._assert_artifact_area(candidate, role=str(role))
        path = self._contained_runtime_path(candidate)
        expected_directory = record.get("is_directory")
        if type(expected_directory) is not bool or path.is_dir() != expected_directory:
            raise ValueError("artifact record type does not match its runtime entry")
        expected_size = record.get("size_bytes")
        if type(expected_size) is not int or expected_size < 0:
            raise ValueError("artifact record size_bytes must be a non-negative integer")
        expected_digest = record.get("sha256")
        if not isinstance(expected_digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", expected_digest
        ):
            raise ValueError("artifact record sha256 must be a lowercase SHA-256 digest")
        actual_size, actual_digest = (
            self._directory_digest(path) if path.is_dir() else self._file_digest(path)
        )
        if actual_size != expected_size or actual_digest != expected_digest:
            raise ValueError("artifact record checksum or size does not match its runtime entry")
        return path

    def describe_artifact(
        self,
        path: Path,
        *,
        session_id: str,
        turn_id: str | None,
        execution_id: str,
        run_context: RunContext | None,
        role: str,
        kind: str,
        retention: str,
        status: str = "ready",
        metadata: Mapping[str, Any] | None = None,
        artifact_identity: Mapping[str, Any] | None = None,
    ) -> ArtifactRecord:
        if role not in _ROLES:
            raise ValueError(f"invalid artifact role: {role!r}")
        candidate = self._lexical_runtime_path(path)
        self._assert_artifact_area(candidate, role=role)
        resolved = self._contained_runtime_path(candidate)
        is_directory = resolved.is_dir()
        if not is_directory and not resolved.is_file():
            raise ValueError(f"artifact must be a regular file or directory: {resolved}")
        size, digest = (
            self._directory_digest(resolved) if is_directory else self._file_digest(resolved)
        )
        identity = {
            "design_task_id": run_context.design_task_id if run_context else None,
            "scheme_index": run_context.scheme_index if run_context else None,
            "design_version": run_context.design_version if run_context else None,
        }
        record_metadata = dict(metadata or {})
        if artifact_identity is not None:
            if run_context is None:
                raise ValueError("artifact_identity requires a source run")
            supplied = {
                "design_task_id": artifact_identity.get("design_task_id"),
                "scheme_index": artifact_identity.get("scheme_index"),
                "design_version": artifact_identity.get("design_version"),
            }
            if supplied["design_task_id"] != run_context.design_task_id:
                raise ValueError("batch artifact must keep the source run design_task_id")
            if int(supplied["design_version"] or 0) != run_context.design_version:
                raise ValueError("batch artifact must keep the source run design_version")
            if isinstance(supplied["scheme_index"], bool) or int(supplied["scheme_index"] or 0) < 1:
                raise ValueError("batch artifact scheme_index must be positive")
            identity = {
                "design_task_id": str(supplied["design_task_id"]),
                "scheme_index": int(supplied["scheme_index"]),
                "design_version": int(supplied["design_version"]),
            }
            record_metadata["design_batch_scheme"] = identity["scheme_index"]
        return ArtifactRecord(
            artifact_id=generate_artifact_id(),
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            run_id=run_context.run_id if run_context else None,
            design_task_id=identity["design_task_id"],
            scheme_index=identity["scheme_index"],
            design_version=identity["design_version"],
            role=role,
            kind=kind,
            relative_path=resolved.relative_to(self.runtime_paths.data_dir).as_posix(),
            status=status,
            retention_class=retention,
            size_bytes=size,
            sha256=digest,
            is_directory=is_directory,
            created_at=_utc_now(),
            name=resolved.name,
            media_type=None if is_directory else mimetypes.guess_type(resolved.name)[0],
            metadata=record_metadata,
        )

    def register_existing(
        self,
        path: Path,
        *,
        session_id: str,
        turn_id: str | None,
        execution_id: str,
        run_context: RunContext | None,
        role: str,
        kind: str,
        retention: str,
        status: str = "ready",
        metadata: Mapping[str, Any] | None = None,
        artifact_identity: Mapping[str, Any] | None = None,
    ) -> ArtifactRecord:
        """Register ownership even when the source already lives in runtime."""

        record = self.describe_artifact(
            path,
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            run_context=run_context,
            role=role,
            kind=kind,
            retention=retention,
            status=status,
            metadata=metadata,
            artifact_identity=artifact_identity,
        )
        self.repository.save_artifact(record.to_record())
        return record

    def publish_from_work(
        self,
        run_context: RunContext,
        source: Path,
        *,
        session_id: str,
        turn_id: str | None,
        execution_id: str,
        kind: str,
        name: str | None = None,
        retention: str = "successful_result",
        include_key_files: bool = True,
        include_all_files: bool = False,
        logical_directories: Mapping[str, str] | None = None,
        explicit_files: Mapping[str, Mapping[str, Any] | str] | None = None,
        domain_status: str | None = None,
    ) -> tuple[ArtifactRecord, ...]:
        if domain_status is not None:
            if not isinstance(domain_status, str) or not domain_status.strip():
                raise ValueError("domain_status must be a non-empty string")
            domain_status = domain_status.strip().lower()
        lock = self._acquire_publication_lock(run_context.run_id)
        moved = False
        committed = False
        try:
            current, paths = self._assert_publish_identity(
                run_context,
                session_id=session_id,
                turn_id=turn_id,
                execution_id=execution_id,
                kind=kind,
            )
            source_path = self._contained_runtime_path(source)
            work_root = self._lexical_runtime_path(paths["work"])
            try:
                source_relative = source_path.relative_to(work_root)
            except ValueError as exc:
                raise ValueError("run result source must be inside its work directory") from exc
            if not source_relative.parts:
                raise ValueError("the canonical work directory cannot itself be published")

            target_name = name or source_path.name
            if Path(target_name).name != target_name or target_name in {"", ".", ".."}:
                raise ValueError(f"invalid result name: {target_name!r}")
            destination = self._lexical_runtime_path(paths["result"] / target_name)
            if destination.parent != self._lexical_runtime_path(paths["result"]):
                raise ValueError("result destination escapes run result directory")
            with os.scandir(paths["result"]) as entries:
                if next(entries, None) is not None:
                    raise RunStateError(f"run result directory is not empty: {run_context.run_id}")
            if os.path.lexists(destination):
                self._reject_link_or_reparse(destination)
                raise FileExistsError(f"run results are immutable: {destination}")

            staged = [
                artifact
                for artifact in self.repository.list_artifacts(run_id=run_context.run_id)
                if artifact.get("status") == "staged"
            ]
            for artifact in staged:
                staged_path = self.verify_artifact_record(artifact)
                try:
                    staged_path.relative_to(source_path)
                except ValueError:
                    pass
                else:
                    raise RunStateError(
                        "staged manifest entries inside the publication source are forbidden"
                    )

            if logical_directories is not None and not isinstance(logical_directories, Mapping):
                raise TypeError("logical_directories must be a mapping")
            logical: dict[str, str] = {}
            for relative_value, logical_kind in (logical_directories or {}).items():
                if not isinstance(relative_value, str):
                    raise ValueError(f"invalid logical result directory: {relative_value!r}")
                relative = Path(relative_value)
                if (
                    not relative_value
                    or relative.is_absolute()
                    or ".." in relative.parts
                    or relative == Path(".")
                ):
                    raise ValueError(f"invalid logical result directory: {relative_value!r}")
                if not isinstance(logical_kind, str) or not logical_kind:
                    raise ValueError(f"invalid logical result kind: {logical_kind!r}")
                logical_source = self._contained_runtime_path(source_path / relative)
                if not logical_source.is_dir():
                    raise ValueError(f"logical result path must be a directory: {relative_value!r}")
                logical[relative.as_posix()] = logical_kind

            if explicit_files is not None and not isinstance(explicit_files, Mapping):
                raise TypeError("explicit_files must be a mapping")
            explicit: dict[str, dict[str, Any]] = {}
            for relative_value, description in (explicit_files or {}).items():
                if not isinstance(relative_value, str):
                    raise ValueError(f"invalid explicit result file: {relative_value!r}")
                relative = Path(relative_value)
                if (
                    not relative_value
                    or relative.is_absolute()
                    or ".." in relative.parts
                    or relative == Path(".")
                ):
                    raise ValueError(f"invalid explicit result file: {relative_value!r}")
                if isinstance(description, str):
                    explicit_kind, explicit_role = description, "result"
                    explicit_metadata: Mapping[str, Any] = {}
                elif isinstance(description, Mapping):
                    explicit_kind = description.get("kind")
                    explicit_role = description.get("role", "result")
                    metadata_value = description.get("metadata", {})
                    if not isinstance(metadata_value, Mapping):
                        raise ValueError(f"invalid explicit result metadata: {metadata_value!r}")
                    explicit_metadata = metadata_value
                else:
                    raise ValueError(f"invalid explicit result description: {description!r}")
                if not isinstance(explicit_kind, str) or not explicit_kind:
                    raise ValueError(f"invalid explicit result kind: {explicit_kind!r}")
                if explicit_role not in _ROLES:
                    raise ValueError(f"invalid explicit result role: {explicit_role!r}")
                explicit_source = self._contained_runtime_path(source_path / relative)
                if not explicit_source.is_file():
                    raise ValueError(f"explicit result path must be a file: {relative_value!r}")
                explicit[relative.as_posix()] = {
                    "kind": explicit_kind,
                    "role": str(explicit_role),
                    "metadata": dict(explicit_metadata),
                }

            self._replace_publication_source(
                source_path,
                destination,
                run_context=run_context,
                session_id=session_id,
            )
            moved = True
            self._validate_entry(destination)

            records = [
                self.describe_artifact(
                    destination,
                    session_id=session_id,
                    turn_id=turn_id,
                    execution_id=execution_id,
                    run_context=run_context,
                    role="result",
                    kind=kind,
                    retention=retention,
                )
            ]
            for relative_value, logical_kind in sorted(logical.items()):
                relative = Path(relative_value)
                logical_path = self._contained_runtime_path(destination / relative)
                if not logical_path.is_dir():
                    raise ValueError(f"logical result path must be a directory: {relative_value!r}")
                records.append(
                    self.describe_artifact(
                        logical_path,
                        session_id=session_id,
                        turn_id=turn_id,
                        execution_id=execution_id,
                        run_context=run_context,
                        role="result",
                        kind=logical_kind,
                        retention=retention,
                    )
                )
            recorded_files: set[str] = set()
            for relative_value, description in sorted(explicit.items()):
                child = self._contained_runtime_path(destination / relative_value)
                records.append(
                    self.describe_artifact(
                        child,
                        session_id=session_id,
                        turn_id=turn_id,
                        execution_id=execution_id,
                        run_context=run_context,
                        role=description["role"],
                        kind=description["kind"],
                        retention=retention,
                        metadata=description["metadata"],
                    )
                )
                recorded_files.add(relative_value)
            if destination.is_dir() and (include_key_files or include_all_files):
                for child in sorted(destination.rglob("*"), key=lambda item: item.as_posix()):
                    child_relative = child.relative_to(destination).as_posix()
                    if (
                        child.is_file()
                        and (include_all_files or child.suffix.lower() in _KEY_RESULT_SUFFIXES)
                        and child_relative not in recorded_files
                    ):
                        records.append(
                            self.describe_artifact(
                                child,
                                session_id=session_id,
                                turn_id=turn_id,
                                execution_id=execution_id,
                                run_context=run_context,
                                role=(
                                    "log" if child.suffix.lower() in {".log", ".out"} else "result"
                                ),
                                kind=f"{kind}_file",
                                retention=retention,
                            )
                        )

            result_record = records[0]
            marker_payload = {
                "format": _COMPLETION_MARKER_FORMAT,
                "version": _COMPLETION_MARKER_VERSION,
                "run_id": run_context.run_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "execution_id": execution_id,
                "design_task_id": run_context.design_task_id,
                "scheme_index": run_context.scheme_index,
                "design_version": run_context.design_version,
                "attempt": run_context.attempt,
                "parent_run_id": run_context.parent_run_id,
                "kind": kind,
                "retention_class": retention,
                "include_key_files": include_key_files,
                "include_all_files": include_all_files,
                "logical_directories": logical,
                "explicit_files": explicit,
                "result_relative_path": result_record.relative_path,
                "size_bytes": result_record.size_bytes,
                "sha256": result_record.sha256,
                "is_directory": result_record.is_directory,
                "domain_status": domain_status,
                "completed_at": _utc_now(),
            }
            self._write_completion_marker(run_context.run_id, marker_payload)

            run_metadata = dict(current.get("metadata") or {})
            if domain_status is not None:
                run_metadata["domain_status"] = domain_status
                run_metadata["publication_status"] = "succeeded"
            with self.repository.unit_of_work() as uow:
                for record in records:
                    uow.save_artifact(record.to_record())
                for artifact in staged:
                    uow.save_artifact(
                        artifact_id=artifact["artifact_id"],
                        status="ready",
                    )
                uow.save_run(
                    run_id=run_context.run_id,
                    status="succeeded",
                    finished_at=_utc_now(),
                    error=None,
                    metadata=run_metadata,
                    expected_revision=int(current["revision"]),
                )
                uow.add_run_event(
                    run_context.run_id,
                    "completed",
                    session_id=session_id,
                    stage="terminal",
                    status=domain_status or "succeeded",
                    detail=(
                        {"publication_status": "succeeded"} if domain_status is not None else None
                    ),
                )
            committed = True
            return tuple(records)
        finally:
            if committed or not moved:
                if os.path.lexists(lock):
                    self.clear_publication_lock(run_context.run_id)

    def latest_successful(
        self,
        *,
        session_id: str | None,
        design_task_id: str,
        scheme_index: int,
        design_version: int,
        kind: str,
    ) -> Mapping[str, Any] | None:
        return self.repository.latest_successful_run(
            design_task_id,
            scheme_index,
            design_version,
            kind,
            session_id=session_id,
        )


__all__ = [
    "ArtifactRecord",
    "PublicationMoveError",
    "RunManager",
    "RunStateError",
    "generate_artifact_id",
    "validate_artifact_id",
]
