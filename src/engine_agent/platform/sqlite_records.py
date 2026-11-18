"""SQLite 连接、事务与工程 Run、Artifact、事件记录。"""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Mapping
from uuid import uuid4

from engine_agent.core.identifiers import validate_session_id
from .record_codec import CheckpointCodec


SCHEMA_VERSION = 1
SQLITE_BUSY_TIMEOUT_MS = 5000
ARTIFACT_ROLES = frozenset({"input", "intermediate", "result", "log", "cache"})
SUCCESSFUL_RUN_STATUSES = ("succeeded", "recovered")


def run_records_schema(context_reference: str, turn_reference: str = "") -> str:
    """Build the shared run schema with foreign keys local to its database."""
    return f"""
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    turn_id TEXT,
    execution_id TEXT,
    design_task_id TEXT,
    parent_run_id TEXT,
    scheme_index INTEGER,
    design_version INTEGER,
    attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    input_path TEXT,
    work_path TEXT,
    result_path TEXT,
    logs_path TEXT,
    metadata_json TEXT,
    error_json TEXT,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES {context_reference} ON DELETE CASCADE,
    {turn_reference}
    FOREIGN KEY (parent_run_id) REFERENCES runs(run_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    turn_id TEXT,
    execution_id TEXT,
    run_id TEXT,
    design_task_id TEXT,
    scheme_index INTEGER,
    design_version INTEGER,
    kind TEXT NOT NULL,
    role TEXT NOT NULL
        CHECK (role IN ('input', 'intermediate', 'result', 'log', 'cache')),
    name TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    media_type TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),
    sha256 TEXT,
    is_directory INTEGER NOT NULL DEFAULT 0 CHECK (is_directory IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'published',
    retention_class TEXT NOT NULL DEFAULT 'session',
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES {context_reference} ON DELETE CASCADE,
    {turn_reference}
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS run_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    stage TEXT,
    status TEXT,
    detail_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (session_id) REFERENCES {context_reference} ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_session_status
    ON runs(session_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_latest_success
    ON runs(design_task_id, scheme_index, design_version, kind, status, finished_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_runs_design_attempt
    ON runs(session_id, design_task_id, scheme_index, design_version, kind, attempt)
    WHERE design_task_id IS NOT NULL
      AND scheme_index IS NOT NULL
      AND design_version IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_runs_parent
    ON runs(parent_run_id, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_artifacts_session
    ON artifacts(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_artifacts_run
    ON artifacts(run_id, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_run_events_run
    ON run_events(run_id, created_at ASC);
"""


class SessionRepositoryError(RuntimeError):
    """Base error for SQLite session persistence."""


class UnsupportedSchemaVersionError(SessionRepositoryError):
    """Raised when a database was created by a newer or unknown schema."""


class RevisionConflictError(SessionRepositoryError):
    """Raised when optimistic revision validation rejects a stale writer."""


class RepositoryNotActiveError(SessionRepositoryError):
    """Raised when a Unit of Work method is called outside its context."""


class _Unset:
    pass


UNSET = _Unset()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _timestamp(value: Any, *, default: str | None = None) -> str | None:
    if value is None:
        return default
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ValueError("时间字段必须是非空 ISO 字符串、date 或 datetime")


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空字符串")
    if len(value) > 255:
        raise ValueError(f"{field} 长度不能超过 255")
    return value.strip()


def _strict_json_dumps(value: Any, *, label: str) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{label} 必须是严格 JSON 数据: {exc}") from exc


def _strict_json_loads(payload: str, *, label: str) -> Any:
    try:
        return json.loads(payload, parse_constant=lambda value: (_ for _ in ()).throw(
            ValueError(f"不允许 {value}")
        ))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise SessionRepositoryError(f"数据库中的 {label} JSON 无效: {exc}") from exc


class SqliteRepository:
    """SQLite connections and strict serialization shared by each owner."""

    schema: str

    def __init__(
        self,
        database_path: str | os.PathLike[str],
        *,
        runtime_root: str | os.PathLike[str] | None = None,
        checkpoint_codec: CheckpointCodec | None = None,
    ) -> None:
        self.database_path = Path(database_path).expanduser().resolve(strict=False)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        if runtime_root is None:
            runtime_root = (
                self.database_path.parent.parent
                if self.database_path.parent.name == "state"
                else self.database_path.parent
            )
        self.runtime_root = Path(runtime_root).expanduser().resolve(strict=False)
        self.checkpoint_codec = checkpoint_codec or CheckpointCodec(self.runtime_root)
        self._schema_lock = threading.Lock()
        self._initialize_schema()

    @property
    def session_uri_prefix(self) -> str:
        return f"sqlite:///{self.database_path.as_posix()}#session="

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            os.fspath(self.database_path),
            timeout=SQLITE_BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def _initialize_schema(self) -> None:
        with self._schema_lock:
            connection = self._connect()
            try:
                journal_mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                if str(journal_mode).lower() != "wal":
                    raise SessionRepositoryError(
                        f"SQLite 无法启用 WAL，实际模式为 {journal_mode!r}"
                    )
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version not in (0, SCHEMA_VERSION):
                    raise UnsupportedSchemaVersionError(
                        f"不支持的 SQLite schema version: {version}"
                    )
                connection.executescript(self.schema)
                if version == 0:
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                configured = {
                    "foreign_keys": int(connection.execute("PRAGMA foreign_keys").fetchone()[0]),
                    "synchronous": int(connection.execute("PRAGMA synchronous").fetchone()[0]),
                    "busy_timeout": int(connection.execute("PRAGMA busy_timeout").fetchone()[0]),
                    "user_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
                }
                if configured != {
                    "foreign_keys": 1,
                    "synchronous": 2,
                    "busy_timeout": SQLITE_BUSY_TIMEOUT_MS,
                    "user_version": SCHEMA_VERSION,
                }:
                    raise SessionRepositoryError(f"SQLite PRAGMA 配置失败: {configured}")
            finally:
                connection.close()

    def _fetch_one(self, sql: str, parameters: Any = ()) -> sqlite3.Row | None:
        connection = self._connect()
        try:
            return connection.execute(sql, parameters).fetchone()
        finally:
            connection.close()

    def _fetch_all(self, sql: str, parameters: Any = ()) -> list[sqlite3.Row]:
        connection = self._connect()
        try:
            return list(connection.execute(sql, parameters).fetchall())
        finally:
            connection.close()

    def _decode_optional(self, payload: str | None) -> Any:
        return None if payload is None else self.checkpoint_codec.loads(payload)



class RunRecordsRepository(SqliteRepository):
    """Engineering Run, Artifact and event queries."""

    def save_run(self, record: Mapping[str, Any] | None = None, **fields: Any) -> int:
        with self.unit_of_work() as uow:
            return uow.save_run(record, **fields)

    def update_run(self, run_id: str, **fields: Any) -> int:
        fields["run_id"] = run_id
        return self.save_run(fields)

    def get_run(self, run_id: str) -> Dict[str, Any] | None:
        row = self._fetch_one("SELECT * FROM runs WHERE run_id = ?", (_identifier(run_id, "run_id"),))
        return None if row is None else self._run_record(row)

    def list_runs(
        self,
        *,
        session_id: str | None = None,
        status: str | None = None,
        design_task_id: str | None = None,
        kind: str | None = None,
    ) -> List[Dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        for column, value in (
            ("session_id", validate_session_id(session_id) if session_id is not None else None),
            ("status", status),
            ("design_task_id", design_task_id),
            ("kind", kind),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                parameters.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._fetch_all(
            f"SELECT * FROM runs {where} ORDER BY created_at DESC, run_id DESC",
            parameters,
        )
        return [self._run_record(row) for row in rows]

    def latest_successful_run(
        self,
        design_task_id: str,
        scheme_index: int,
        design_version: int,
        kind: str,
        *,
        session_id: str | None = None,
    ) -> Dict[str, Any] | None:
        clauses = [
            "design_task_id = ?",
            "scheme_index = ?",
            "design_version = ?",
            "kind = ?",
            "status IN (?, ?)",
        ]
        parameters: list[Any] = [
            _identifier(design_task_id, "design_task_id"),
            int(scheme_index),
            int(design_version),
            _identifier(kind, "kind"),
            *SUCCESSFUL_RUN_STATUSES,
        ]
        if session_id is not None:
            clauses.append("session_id = ?")
            parameters.append(validate_session_id(session_id))
        row = self._fetch_one(
            f"""
            SELECT * FROM runs
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(finished_at, updated_at, created_at) DESC,
                     attempt DESC,
                     run_id DESC
            LIMIT 1
            """,
            parameters,
        )
        return None if row is None else self._run_record(row)

    def save_artifact(self, record: Mapping[str, Any] | None = None, **fields: Any) -> None:
        with self.unit_of_work() as uow:
            uow.save_artifact(record, **fields)

    def get_artifact(self, artifact_id: str) -> Dict[str, Any] | None:
        row = self._fetch_one(
            "SELECT * FROM artifacts WHERE artifact_id = ?",
            (_identifier(artifact_id, "artifact_id"),),
        )
        return None if row is None else self._artifact_record(row)

    def list_artifacts(
        self,
        *,
        session_id: str | None = None,
        run_id: str | None = None,
    ) -> List[Dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            parameters.append(validate_session_id(session_id))
        if run_id is not None:
            clauses.append("run_id = ?")
            parameters.append(_identifier(run_id, "run_id"))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._fetch_all(
            f"SELECT * FROM artifacts {where} ORDER BY created_at ASC, artifact_id ASC",
            parameters,
        )
        return [self._artifact_record(row) for row in rows]

    def add_run_event(self, run_id: str, event_type: str, **fields: Any) -> str:
        with self.unit_of_work() as uow:
            return uow.add_run_event(run_id, event_type, **fields)

    def list_run_events(self, run_id: str) -> List[Dict[str, Any]]:
        rows = self._fetch_all(
            "SELECT * FROM run_events WHERE run_id = ? ORDER BY created_at ASC, event_id ASC",
            (_identifier(run_id, "run_id"),),
        )
        return [self._event_record(row) for row in rows]

    def _run_record(self, row: sqlite3.Row) -> Dict[str, Any]:
        result = dict(row)
        result["metadata"] = self._decode_optional(result.pop("metadata_json"))
        result["error"] = self._decode_optional(result.pop("error_json"))
        return result

    def _artifact_record(self, row: sqlite3.Row) -> Dict[str, Any]:
        result = dict(row)
        result["is_directory"] = bool(result["is_directory"])
        result["metadata"] = self._decode_optional(result.pop("metadata_json"))
        return result

    def _event_record(self, row: sqlite3.Row) -> Dict[str, Any]:
        result = dict(row)
        result["detail"] = self._decode_optional(result.pop("detail_json"))
        return result


class SqliteUnitOfWork(AbstractContextManager):
    """One explicit SQLite transaction."""

    def __init__(self, repository: SqliteRepository) -> None:
        self.repository = repository
        self._connection: sqlite3.Connection | None = None

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RepositoryNotActiveError("SessionUnitOfWork 尚未进入 transaction context")
        return self._connection

    def __enter__(self) -> "SqliteUnitOfWork":
        if self._connection is not None:
            raise RepositoryNotActiveError("SessionUnitOfWork 不能重复进入")
        self._connection = self.repository._connect()
        self._connection.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        connection = self._connection
        self._connection = None
        if connection is None:
            return False
        try:
            if exc_type is None:
                connection.commit()
            else:
                connection.rollback()
        finally:
            connection.close()
        return False

    def _encode_optional(self, value: Any) -> str | None:
        return None if value is None else self.repository.checkpoint_codec.dumps(value)



class RunRecordsUnitOfWork(SqliteUnitOfWork):
    """Transactional writes to engineering records."""

    _RUN_IMMUTABLE_FIELDS = frozenset(
        {
            "turn_id",
            "execution_id",
            "design_task_id",
            "parent_run_id",
            "scheme_index",
            "design_version",
            "attempt",
            "kind",
            "input_path",
            "work_path",
            "result_path",
            "logs_path",
        }
    )
    _ARTIFACT_IMMUTABLE_FIELDS = frozenset(
        {
            "turn_id",
            "execution_id",
            "run_id",
            "design_task_id",
            "scheme_index",
            "design_version",
            "kind",
            "role",
            "name",
            "media_type",
            "size_bytes",
            "sha256",
            "is_directory",
        }
    )
    _RUN_DESIGN_FIELDS = (
        "design_task_id",
        "scheme_index",
        "design_version",
        "kind",
    )
    _ARTIFACT_RUN_IDENTITY_FIELDS = (
        "turn_id",
        "execution_id",
        "design_task_id",
        "scheme_index",
        "design_version",
    )

    _RUN_FIELDS = frozenset(
        {
            "run_id",
            "session_id",
            "turn_id",
            "execution_id",
            "design_task_id",
            "parent_run_id",
            "scheme_index",
            "design_version",
            "attempt",
            "kind",
            "status",
            "input_path",
            "work_path",
            "result_path",
            "logs_path",
            "metadata",
            "error",
            "started_at",
            "finished_at",
            "expected_revision",
            "revision",
            "created_at",
            "updated_at",
        }
    )
    _ARTIFACT_FIELDS = frozenset(
        {
            "artifact_id",
            "session_id",
            "turn_id",
            "execution_id",
            "run_id",
            "design_task_id",
            "scheme_index",
            "design_version",
            "kind",
            "role",
            "name",
            "relative_path",
            "media_type",
            "size_bytes",
            "sha256",
            "is_directory",
            "status",
            "retention",
            "retention_class",
            "metadata",
            "created_at",
            "updated_at",
        }
    )

    @staticmethod
    def _merge_record(
        record: Mapping[str, Any] | None,
        fields: Mapping[str, Any],
        *,
        allowed: frozenset[str],
        label: str,
    ) -> dict[str, Any]:
        if record is not None and not isinstance(record, Mapping):
            raise TypeError(f"{label} record 必须是 Mapping")
        values = dict(record or {})
        values.update(fields)
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"{label} 包含未知字段: {', '.join(sorted(unknown))}")
        return values

    @staticmethod
    def _discard_unchanged_identity(
        prepared: dict[str, Any],
        row: sqlite3.Row,
        immutable_fields: frozenset[str],
        *,
        label: str,
    ) -> None:
        """Reject identity rewrites while accepting complete, unchanged records."""

        for field in immutable_fields:
            if field not in prepared:
                continue
            if prepared[field] != row[field]:
                raise ValueError(f"不能改变既有 {label} 的 {field}")
            prepared.pop(field)

    def _validate_new_run_identity(
        self,
        *,
        run_id: str,
        session_id: str,
        kind: str,
        prepared: Mapping[str, Any],
    ) -> None:
        turn_id = prepared.get("turn_id")
        self._validate_turn_session(turn_id, session_id, label="run")

        attempt = int(prepared.get("attempt", 1))
        parent_run_id = prepared.get("parent_run_id")
        if parent_run_id is not None:
            parent = self.connection.execute(
                "SELECT * FROM runs WHERE run_id = ?",
                (parent_run_id,),
            ).fetchone()
            if parent is None:
                raise ValueError(f"parent run 不存在: {parent_run_id}")
            if parent["session_id"] != session_id:
                raise ValueError("parent run 与 session_id 归属不一致")
            candidate_identity = {
                "design_task_id": prepared.get("design_task_id"),
                "scheme_index": prepared.get("scheme_index"),
                "design_version": prepared.get("design_version"),
                "kind": kind,
            }
            mismatches = [
                field
                for field in self._RUN_DESIGN_FIELDS
                if candidate_identity[field] != parent[field]
            ]
            if mismatches:
                raise ValueError(
                    "parent run 设计身份不一致: " + ", ".join(mismatches)
                )
            if attempt <= int(parent["attempt"]):
                raise ValueError("retry attempt 必须大于 parent run 的 attempt")

        design_task_id = prepared.get("design_task_id")
        scheme_index = prepared.get("scheme_index")
        design_version = prepared.get("design_version")
        if (
            design_task_id is None
            or scheme_index is None
            or design_version is None
        ):
            return
        duplicate = self.connection.execute(
            """
            SELECT run_id FROM runs
            WHERE session_id = ? AND design_task_id = ?
              AND scheme_index = ? AND design_version = ?
              AND kind = ? AND attempt = ? AND run_id <> ?
            """,
            (
                session_id,
                design_task_id,
                scheme_index,
                design_version,
                kind,
                attempt,
                run_id,
            ),
        ).fetchone()
        if duplicate is not None:
            raise ValueError(
                "同一设计版本、kind 与 attempt 已存在 run: "
                f"{duplicate['run_id']}"
            )

    def _validate_new_artifact_identity(
        self,
        *,
        session_id: str,
        prepared: Mapping[str, Any],
    ) -> None:
        turn_id = prepared.get("turn_id")
        self._validate_turn_session(turn_id, session_id, label="artifact")

        run_id = prepared.get("run_id")
        if run_id is None:
            return
        run = self.connection.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if run is None:
            raise ValueError(f"artifact run_id 不存在: {run_id}")
        if run["session_id"] != session_id:
            raise ValueError("artifact run_id 与 session_id 归属不一致")
        mismatches = [
            field
            for field in self._ARTIFACT_RUN_IDENTITY_FIELDS
            if prepared.get(field) != run[field]
        ]
        if mismatches == ["scheme_index"] and run["kind"] == "design":
            raw_metadata = prepared.get("metadata_json")
            try:
                metadata = (
                    self.repository.checkpoint_codec.loads(raw_metadata)
                    if raw_metadata
                    else None
                )
            except (TypeError, ValueError):
                metadata = None
            batch_scheme = metadata.get("design_batch_scheme") if isinstance(metadata, dict) else None
            if (
                type(batch_scheme) is int
                and batch_scheme == prepared.get("scheme_index")
                and batch_scheme >= 1
            ):
                mismatches = []
        if mismatches:
            raise ValueError(
                "artifact 与 run 身份不一致: " + ", ".join(mismatches)
            )

    def save_run(self, record: Mapping[str, Any] | None = None, **fields: Any) -> int:
        values = self._merge_record(
            record,
            fields,
            allowed=self._RUN_FIELDS,
            label="run",
        )
        run_id = _identifier(values.pop("run_id", None), "run_id")
        expected_revision = values.pop("expected_revision", None)
        record_revision = values.pop("revision", None)
        if expected_revision is None and record_revision is not None:
            expected_revision = int(record_revision)
        supplied_created_at = values.pop("created_at", UNSET)
        values.pop("updated_at", None)
        row = self.connection.execute(
            "SELECT * FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        now = _utc_now()
        if row is None:
            if expected_revision not in (None, 0):
                raise RevisionConflictError(
                    f"run {run_id} revision 不存在，期望 {expected_revision}"
                )
            session_id = self._ensure_session(values.pop("session_id", None))
            kind = _identifier(values.pop("kind", None), "kind")
            prepared = self._prepare_run_fields(values)
            self._validate_new_run_identity(
                run_id=run_id,
                session_id=session_id,
                kind=kind,
                prepared=prepared,
            )
            status = prepared.pop("status", "pending")
            if status in SUCCESSFUL_RUN_STATUSES or status in {"failed", "stopped", "interrupted"}:
                prepared.setdefault("finished_at", now)
            columns = [
                "run_id",
                "session_id",
                "kind",
                "status",
                "revision",
                "created_at",
                "updated_at",
                *prepared.keys(),
            ]
            parameters = [run_id, session_id, kind, status, 1, now, now, *prepared.values()]
            placeholders = ", ".join("?" for _ in columns)
            self.connection.execute(
                f"INSERT INTO runs({', '.join(columns)}) VALUES ({placeholders})",
                parameters,
            )
            return 1
        current_revision = int(row["revision"])
        if expected_revision is not None and expected_revision != current_revision:
            raise RevisionConflictError(
                f"run {run_id} revision 冲突: 当前 {current_revision}，期望 {expected_revision}"
            )
        if "session_id" in values:
            session_id = validate_session_id(values.pop("session_id"))
            if session_id != row["session_id"]:
                raise ValueError("不能改变既有 run 的 session_id")
        if supplied_created_at is not UNSET:
            if _timestamp(supplied_created_at) != row["created_at"]:
                raise ValueError("不能改变既有 run 的 created_at")
        prepared = self._prepare_run_fields(values)
        self._discard_unchanged_identity(
            prepared,
            row,
            self._RUN_IMMUTABLE_FIELDS,
            label="run",
        )
        status = prepared.get("status")
        if (
            status in SUCCESSFUL_RUN_STATUSES
            or status in {"failed", "stopped", "interrupted"}
        ) and "finished_at" not in prepared:
            prepared["finished_at"] = now
        revision = current_revision + 1
        assignments = [f"{column} = ?" for column in prepared]
        parameters = list(prepared.values())
        assignments.extend(["revision = ?", "updated_at = ?"])
        parameters.extend([revision, now, run_id])
        self.connection.execute(
            f"UPDATE runs SET {', '.join(assignments)} WHERE run_id = ?",
            parameters,
        )
        return revision

    def _prepare_run_fields(self, values: Mapping[str, Any]) -> dict[str, Any]:
        prepared: dict[str, Any] = {}
        for key, value in values.items():
            if key in {"input_path", "work_path", "result_path", "logs_path"}:
                prepared[key] = None if value is None else self._relative_path(value, field=key)
            elif key == "metadata":
                prepared["metadata_json"] = self._encode_optional(value)
            elif key == "error":
                prepared["error_json"] = self._encode_optional(value)
            elif key in {"started_at", "finished_at"}:
                prepared[key] = _timestamp(value)
            elif key in {"scheme_index", "design_version", "attempt"}:
                if value is None and key != "attempt":
                    prepared[key] = None
                    continue
                number = int(value)
                if number < 1:
                    raise ValueError(f"{key} 必须是正整数")
                prepared[key] = number
            elif key in {
                "turn_id",
                "execution_id",
                "design_task_id",
                "parent_run_id",
            }:
                prepared[key] = None if value is None else _identifier(value, key)
            elif key in {"kind", "status"}:
                prepared[key] = _identifier(value, key)
            else:
                prepared[key] = value
        return prepared

    def save_artifact(
        self,
        record: Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> None:
        values = self._merge_record(
            record,
            fields,
            allowed=self._ARTIFACT_FIELDS,
            label="artifact",
        )
        if "retention" in values:
            if "retention_class" in values and values["retention_class"] != values["retention"]:
                raise ValueError("retention 与 retention_class 不一致")
            values["retention_class"] = values.pop("retention")
        artifact_id = _identifier(values.pop("artifact_id", None), "artifact_id")
        supplied_created_at = values.pop("created_at", UNSET)
        values.pop("updated_at", None)
        row = self.connection.execute(
            "SELECT * FROM artifacts WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        now = _utc_now()
        if row is None:
            session_id = self._ensure_session(values.pop("session_id", None))
            required = {
                "kind": _identifier(values.pop("kind", None), "kind"),
                "role": _identifier(values.pop("role", None), "role"),
                "name": _identifier(values.pop("name", None), "name"),
                "relative_path": self._relative_path(
                    values.pop("relative_path", None),
                    field="relative_path",
                ),
            }
            if required["role"] not in ARTIFACT_ROLES:
                raise ValueError(f"非法 artifact role: {required['role']}")
            prepared = self._prepare_artifact_fields(values)
            self._validate_new_artifact_identity(
                session_id=session_id,
                prepared=prepared,
            )
            columns = [
                "artifact_id",
                "session_id",
                *required.keys(),
                "created_at",
                "updated_at",
                *prepared.keys(),
            ]
            parameters = [
                artifact_id,
                session_id,
                *required.values(),
                _timestamp(
                    None if supplied_created_at is UNSET else supplied_created_at,
                    default=now,
                ),
                now,
                *prepared.values(),
            ]
            placeholders = ", ".join("?" for _ in columns)
            self.connection.execute(
                f"INSERT INTO artifacts({', '.join(columns)}) VALUES ({placeholders})",
                parameters,
            )
            return
        if "session_id" in values:
            session_id = validate_session_id(values.pop("session_id"))
            if session_id != row["session_id"]:
                raise ValueError("不能改变既有 artifact 的 session_id")
        if supplied_created_at is not UNSET:
            if _timestamp(supplied_created_at) != row["created_at"]:
                raise ValueError("不能改变既有 artifact 的 created_at")
        prepared = self._prepare_artifact_fields(values)
        self._discard_unchanged_identity(
            prepared,
            row,
            self._ARTIFACT_IMMUTABLE_FIELDS,
            label="artifact",
        )
        if not prepared:
            return
        assignments = [f"{column} = ?" for column in prepared]
        parameters = [*prepared.values(), now, artifact_id]
        self.connection.execute(
            f"UPDATE artifacts SET {', '.join(assignments)}, updated_at = ? "
            "WHERE artifact_id = ?",
            parameters,
        )

    def _prepare_artifact_fields(self, values: Mapping[str, Any]) -> dict[str, Any]:
        prepared: dict[str, Any] = {}
        for key, value in values.items():
            if key == "created_at":
                continue
            if key == "relative_path":
                prepared[key] = self._relative_path(value, field=key)
            elif key == "metadata":
                prepared["metadata_json"] = self._encode_optional(value)
            elif key in {"scheme_index", "design_version"}:
                if value is None:
                    prepared[key] = None
                    continue
                number = int(value)
                if number < 1:
                    raise ValueError(f"{key} 必须是正整数")
                prepared[key] = number
            elif key == "size_bytes":
                size = int(value)
                if size < 0:
                    raise ValueError("size_bytes 不能为负数")
                prepared[key] = size
            elif key == "is_directory":
                prepared[key] = 1 if bool(value) else 0
            elif key == "sha256":
                if value is not None:
                    digest = str(value).lower()
                    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                        raise ValueError("sha256 必须是 64 位十六进制字符串")
                    prepared[key] = digest
                else:
                    prepared[key] = None
            elif key in {"turn_id", "execution_id", "run_id", "design_task_id"}:
                prepared[key] = None if value is None else _identifier(value, key)
            elif key in {"kind", "role", "name", "status", "retention_class"}:
                prepared[key] = _identifier(value, key)
                if key == "role" and prepared[key] not in ARTIFACT_ROLES:
                    raise ValueError(f"非法 artifact role: {prepared[key]}")
            else:
                prepared[key] = value
        return prepared

    def add_run_event(
        self,
        run_id: str,
        event_type: str,
        *,
        session_id: str | None = None,
        stage: str | None = None,
        status: str | None = None,
        detail: Any = None,
        event_id: str | None = None,
        created_at: str | datetime | None = None,
    ) -> str:
        safe_run = _identifier(run_id, "run_id")
        row = self.connection.execute(
            "SELECT session_id FROM runs WHERE run_id = ?",
            (safe_run,),
        ).fetchone()
        if row is None:
            raise ValueError(f"run 不存在: {safe_run}")
        owning_session = row["session_id"]
        if session_id is not None and validate_session_id(session_id) != owning_session:
            raise ValueError("run_event session_id 与 run 归属不一致")
        safe_event = _identifier(event_id or f"e_{uuid4().hex[:16]}", "event_id")
        self.connection.execute(
            """
            INSERT INTO run_events(
                event_id, run_id, session_id, event_type,
                stage, status, detail_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                safe_event,
                safe_run,
                owning_session,
                _identifier(event_type, "event_type"),
                stage,
                status,
                self._encode_optional(detail),
                _timestamp(created_at, default=_utc_now()),
            ),
        )
        return safe_event

    def _relative_path(self, value: Any, *, field: str) -> str:
        if value is None:
            raise ValueError(f"{field} 不能为空")
        candidate = Path(value).expanduser()
        if candidate.is_absolute():
            resolved = candidate.resolve(strict=False)
            try:
                relative = resolved.relative_to(self.repository.runtime_root)
            except ValueError as exc:
                raise ValueError(f"{field} 必须位于 runtime 根目录内") from exc
        else:
            if candidate.drive or any(part == ".." for part in candidate.parts):
                raise ValueError(f"{field} 不能越过 runtime 根目录")
            resolved = (self.repository.runtime_root / candidate).resolve(strict=False)
            try:
                relative = resolved.relative_to(self.repository.runtime_root)
            except ValueError as exc:
                raise ValueError(f"{field} 不能越过 runtime 根目录") from exc
        if relative == Path("."):
            raise ValueError(f"{field} 不能指向 runtime 根目录")
        return relative.as_posix()
