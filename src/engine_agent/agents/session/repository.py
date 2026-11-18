"""SQLite-backed session, checkpoint, run, and artifact repository."""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Mapping, Optional
from uuid import uuid4

from engine_agent.core.artifact_accounting import non_overlapping_artifacts

from .codec import CheckpointCodec, validate_checkpoint_stage
from .context import validate_session_id
from .model import ConversationMemory


SCHEMA_VERSION = 1
SQLITE_BUSY_TIMEOUT_MS = 5000
SESSION_STATUSES = frozenset({"active", "archived", "trashed"})
ARTIFACT_ROLES = frozenset({"input", "intermediate", "result", "log", "cache"})
SUCCESSFUL_RUN_STATUSES = ("succeeded", "recovered")
TERMINAL_TURN_STATUSES = frozenset(
    {"succeeded", "partial", "failed", "stopped", "interrupted", "terminal"}
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    memory_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived', 'trashed')),
    pre_trash_status TEXT,
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    conversation_count INTEGER NOT NULL DEFAULT 0 CHECK (conversation_count >= 0),
    task_count INTEGER NOT NULL DEFAULT 0 CHECK (task_count >= 0),
    design_count INTEGER NOT NULL DEFAULT 0 CHECK (design_count >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived_at TEXT,
    trashed_at TEXT
);

CREATE TABLE IF NOT EXISTS turns (
    turn_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    intent TEXT,
    error_json TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS checkpoints (
    session_id TEXT PRIMARY KEY,
    stage TEXT NOT NULL
        CHECK (stage IN ('accepted', 'planned', 'before_tool', 'after_tool', 'waiting', 'terminal')),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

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
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE,
    FOREIGN KEY (turn_id) REFERENCES turns(turn_id) ON DELETE SET NULL,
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
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE,
    FOREIGN KEY (turn_id) REFERENCES turns(turn_id) ON DELETE SET NULL,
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
    FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_turns_session_started
    ON turns(session_id, started_at DESC);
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


def _memory_document(memory: ConversationMemory | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(memory, ConversationMemory):
        snapshot = memory.snapshot()
    elif isinstance(memory, Mapping):
        snapshot = dict(memory)
    else:
        raise TypeError("memory 必须是 ConversationMemory 或 Mapping")
    encoded = _strict_json_dumps(snapshot, label="memory")
    decoded = _strict_json_loads(encoded, label="memory")
    if not isinstance(decoded, dict):
        raise TypeError("memory 根节点必须是对象")
    return decoded


class SqliteSessionRepository:
    """Single SQLite metadata source with one connection per transaction."""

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
                connection.executescript(_SCHEMA_SQL)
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

    def unit_of_work(self) -> "SessionUnitOfWork":
        return SessionUnitOfWork(self)

    def transaction(self) -> "SessionUnitOfWork":
        """Alias used by services that phrase persistence as a transaction."""

        return self.unit_of_work()

    # SessionStore compatibility -------------------------------------------------
    def save(self, session_id: str, payload: Mapping[str, Any]) -> str:
        with self.unit_of_work() as uow:
            uow.save_memory(session_id, payload)
        return f"{self.session_uri_prefix}{validate_session_id(session_id)}"

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        safe_id = validate_session_id(session_id)
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT memory_json FROM sessions WHERE session_id = ?",
                (safe_id,),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            return None
        value = _strict_json_loads(row["memory_json"], label="memory")
        if not isinstance(value, dict):
            raise SessionRepositoryError("数据库中的 memory 根节点不是对象")
        return value

    def list(
        self,
        *,
        include_archived: bool = False,
        include_trashed: bool = False,
        session_id: str | None = None,
    ) -> List[Dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if session_id is not None:
            clauses.append("s.session_id = ?")
            parameters.append(validate_session_id(session_id))
        if not include_archived:
            clauses.append("s.status <> 'archived'")
        if not include_trashed:
            clauses.append("s.status <> 'trashed'")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        connection = self._connect()
        try:
            connection.execute("BEGIN")
            rows = connection.execute(
                f"""
                SELECT s.*,
                       (SELECT t.status FROM turns AS t
                        WHERE t.session_id = s.session_id
                        ORDER BY t.started_at DESC, t.created_at DESC LIMIT 1)
                           AS last_turn_status,
                       c.stage AS checkpoint_stage,
                       c.revision AS checkpoint_revision,
                       c.state_json AS checkpoint_state_json
                FROM sessions AS s
                LEFT JOIN checkpoints AS c ON c.session_id = s.session_id
                {where}
                ORDER BY s.updated_at DESC
                """,
                parameters,
            ).fetchall()
            artifact_rows = connection.execute(
                f"""
                SELECT a.session_id, a.relative_path, a.size_bytes, a.is_directory, a.status
                FROM artifacts AS a JOIN sessions AS s ON s.session_id = a.session_id
                {where}
                """,
                parameters,
            ).fetchall()
        finally:
            connection.close()
        artifacts_by_session: dict[str, list[dict[str, Any]]] = {}
        for artifact in artifact_rows:
            artifacts_by_session.setdefault(artifact["session_id"], []).append(dict(artifact))
        summaries = []
        for row in rows:
            owned = artifacts_by_session.get(row["session_id"], [])
            sizes = {
                "artifact_bytes": sum(
                    item["size_bytes"]
                    for item in non_overlapping_artifacts(
                        item for item in owned if item["status"] != "trashed"
                    )
                ),
                "total_artifact_bytes": sum(
                    item["size_bytes"] for item in non_overlapping_artifacts(owned)
                ),
            }
            summaries.append(self._session_summary({**dict(row), **sizes}))
        return summaries

    def get_session_summary(self, session_id: str) -> Dict[str, Any] | None:
        """只解码目标会话，供历史和监控投影使用。"""
        rows = self.list(session_id=session_id, include_archived=True, include_trashed=True)
        return rows[0] if rows else None

    def list_sessions(
        self,
        *,
        include_archived: bool = False,
        include_trashed: bool = False,
    ) -> List[Dict[str, Any]]:
        return self.list(
            include_archived=include_archived,
            include_trashed=include_trashed,
        )

    def get_session_metadata(self, session_id: str) -> Dict[str, Any] | None:
        """Return lightweight lifecycle metadata without decoding saved state."""

        safe_id = validate_session_id(session_id)
        connection = self._connect()
        try:
            connection.execute("BEGIN")
            row = connection.execute(
                """
                SELECT s.status,
                       (SELECT t.status FROM turns AS t
                        WHERE t.session_id = s.session_id
                        ORDER BY t.started_at DESC, t.created_at DESC LIMIT 1)
                           AS last_turn_status
                FROM sessions AS s
                WHERE s.session_id = ?
                """,
                (safe_id,),
            ).fetchone()
            artifacts = connection.execute(
                """
                SELECT relative_path, size_bytes, is_directory FROM artifacts
                WHERE session_id = ? AND status <> 'trashed'
                """,
                (safe_id,),
            ).fetchall()
        finally:
            connection.close()
        if row is None:
            return None
        return {
            "status": str(row["status"]),
            "last_turn_status": row["last_turn_status"],
            "artifact_bytes": sum(
                item["size_bytes"]
                for item in non_overlapping_artifacts(dict(item) for item in artifacts)
            ),
        }

    def get_session_status(self, session_id: str) -> str | None:
        metadata = self.get_session_metadata(session_id)
        return None if metadata is None else str(metadata["status"])

    def _session_summary(self, row: Mapping[str, Any]) -> Dict[str, Any]:
        memory = _strict_json_loads(row["memory_json"], label="memory")
        history = memory.get("conversation_history", []) if isinstance(memory, dict) else []
        last_message = ""
        if isinstance(history, list):
            for message in reversed(history):
                if isinstance(message, dict) and message.get("role") == "user":
                    last_message = str(message.get("content", ""))[:80]
                    break
        continuation = None
        if row["checkpoint_stage"] is not None:
            state = self.checkpoint_codec.loads(row["checkpoint_state_json"])
            continuation = {
                "stage": row["checkpoint_stage"],
                "revision": row["checkpoint_revision"],
                "resumable": (
                    row["checkpoint_stage"] == "waiting"
                    and isinstance(state, Mapping)
                    and bool(state.get("native_checkpointing"))
                ),
            }
            if isinstance(state, Mapping):
                for key in (
                    "pending_agent",
                    "user_question",
                    "task_queue",
                    "current_task_index",
                ):
                    if key in state:
                        continuation[key] = state[key]
        return {
            "session_id": row["session_id"],
            "session_start_time": (
                memory.get("session_start_time", row["created_at"])
                if isinstance(memory, dict)
                else row["created_at"]
            ),
            "save_time": row["updated_at"],
            "conversation_count": row["conversation_count"],
            "task_count": row["task_count"],
            "design_count": row["design_count"],
            "last_message": last_message,
            "file_size_kb": round(len(row["memory_json"].encode("utf-8")) / 1024, 1),
            "status": row["status"],
            "archived_at": row["archived_at"],
            "trashed_at": row["trashed_at"],
            "revision": row["revision"],
            "last_turn_status": row["last_turn_status"],
            "artifact_bytes": row["artifact_bytes"],
            "total_artifact_bytes": row["total_artifact_bytes"],
            "continuation": continuation,
        }

    def delete(self, session_id: str) -> bool:
        return self.trash_session(session_id)

    def legacy_exists(self, session_id: str) -> bool:
        validate_session_id(session_id)
        return False

    # Convenience transaction methods ------------------------------------------
    def get_session_revision(self, session_id: str) -> int | None:
        row = self._fetch_one(
            "SELECT revision FROM sessions WHERE session_id = ?",
            (validate_session_id(session_id),),
        )
        return None if row is None else int(row["revision"])

    def begin_turn(self, session_id: str, turn_id: str, **fields: Any) -> None:
        with self.unit_of_work() as uow:
            uow.begin_turn(session_id, turn_id, **fields)

    def update_turn(self, turn_id: str, **fields: Any) -> bool:
        with self.unit_of_work() as uow:
            return uow.update_turn(turn_id, **fields)

    def get_turn(self, turn_id: str) -> Dict[str, Any] | None:
        row = self._fetch_one("SELECT * FROM turns WHERE turn_id = ?", (_identifier(turn_id, "turn_id"),))
        return None if row is None else self._turn_record(row)

    def save_checkpoint(
        self,
        session_id: str,
        state: Any,
        stage: str,
        *,
        expected_revision: int | None = None,
    ) -> int:
        with self.unit_of_work() as uow:
            return uow.save_checkpoint(
                session_id,
                state,
                stage,
                expected_revision=expected_revision,
            )

    def get_checkpoint(self, session_id: str) -> Dict[str, Any] | None:
        safe_id = validate_session_id(session_id)
        row = self._fetch_one(
            "SELECT * FROM checkpoints WHERE session_id = ?",
            (safe_id,),
        )
        if row is None:
            return None
        return {
            "session_id": row["session_id"],
            "stage": row["stage"],
            "revision": row["revision"],
            "state": self.checkpoint_codec.loads(row["state_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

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

    def conversation_task_rows(self, session_id: str, terminal_limit: int) -> list[dict]:
        """对话只消费活动任务和最近的终态，旧任务只计数。"""
        rows = self._fetch_all(
            """
            WITH ranked AS (
                SELECT run_id, created_at, status IN ('queued','running','waiting','stopping') AS active,
                       row_number() OVER (
                           PARTITION BY status IN ('queued','running','waiting','stopping')
                           ORDER BY created_at DESC, run_id DESC
                       ) AS position,
                       count(*) OVER (
                           PARTITION BY status IN ('queued','running','waiting','stopping')
                       ) AS group_size
                FROM runs WHERE session_id = ? AND kind = 'agent_task'
            )
            SELECT r.run_id AS task_id, r.turn_id, r.status, r.metadata_json,
                   CASE WHEN active THEN 0 ELSE max(group_size - ?, 0) END AS omitted
            FROM ranked JOIN runs r USING (run_id)
            WHERE active OR position <= ?
            ORDER BY ranked.created_at DESC, r.run_id DESC
            """,
            (validate_session_id(session_id), terminal_limit, terminal_limit),
        )
        summaries = []
        for row in rows:
            task = dict(row)
            metadata = self._decode_optional(task.pop("metadata_json")) or {}
            task["goal"] = metadata.get("goal", "")
            task["message"] = metadata.get("message", "")
            summaries.append(task)
        return summaries

    def updated_agent_tasks(self, session_id: str, since: str) -> list[dict]:
        rows = self._fetch_all(
            """
            SELECT * FROM runs WHERE session_id = :session_id AND kind = 'agent_task'
                AND (julianday(updated_at) >= julianday(:since)
                     OR status IN ('queued','running','stopping')
                     OR julianday(:since) IS NULL
                     OR julianday(:since) > julianday('now'))
            ORDER BY created_at DESC, run_id DESC
            """,
            {"session_id": validate_session_id(session_id), "since": since},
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

    def archive_session(self, session_id: str) -> bool:
        with self.unit_of_work() as uow:
            return uow.archive_session(session_id)

    def trash_session(self, session_id: str) -> bool:
        with self.unit_of_work() as uow:
            return uow.trash_session(session_id)

    def untrash_session(self, session_id: str) -> bool:
        with self.unit_of_work() as uow:
            return uow.untrash_session(session_id)

    def purge_trashed_session(self, session_id: str) -> bool:
        with self.unit_of_work() as uow:
            return uow.purge_trashed_session(session_id)

    def mark_running_interrupted(
        self,
        *,
        reason: str = "application_restart",
    ) -> Dict[str, int]:
        """Atomically mark work left running by a previous process as interrupted."""

        with self.unit_of_work() as uow:
            return uow.mark_running_interrupted(reason=reason)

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

    def _turn_record(self, row: sqlite3.Row) -> Dict[str, Any]:
        result = dict(row)
        result["error"] = self._decode_optional(result.pop("error_json"))
        return result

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


class SessionUnitOfWork(AbstractContextManager["SessionUnitOfWork"]):
    """One explicit SQLite transaction spanning all session metadata writes."""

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

    def __init__(self, repository: SqliteSessionRepository) -> None:
        self.repository = repository
        self._connection: sqlite3.Connection | None = None

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RepositoryNotActiveError("SessionUnitOfWork 尚未进入 transaction context")
        return self._connection

    def __enter__(self) -> "SessionUnitOfWork":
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

    def _ensure_session(self, session_id: str) -> str:
        safe_id = validate_session_id(session_id)
        if self.connection.execute(
            "SELECT 1 FROM sessions WHERE session_id = ?",
            (safe_id,),
        ).fetchone() is not None:
            return safe_id
        now = _utc_now()
        memory = ConversationMemory().snapshot()
        self.connection.execute(
            """
            INSERT INTO sessions(
                session_id, memory_json, status, revision,
                conversation_count, task_count, design_count,
                created_at, updated_at
            ) VALUES (?, ?, 'active', 0, 0, 0, 0, ?, ?)
            """,
            (safe_id, _strict_json_dumps(memory, label="memory"), now, now),
        )
        return safe_id

    def save_memory(
        self,
        session_id: str,
        memory: ConversationMemory | Mapping[str, Any],
        *,
        expected_revision: int | None = None,
        status: str | None = None,
    ) -> int:
        safe_id = validate_session_id(session_id)
        document = _memory_document(memory)
        encoded = _strict_json_dumps(document, label="memory")
        history = document.get("conversation_history", [])
        tasks = document.get("task_executions", [])
        state = document.get("current_state", {})
        counts = (
            len(history) if isinstance(history, list) else 0,
            len(tasks) if isinstance(tasks, list) else 0,
            len(state.get("design_tasks", {})) if isinstance(state, dict) else 0,
        )
        if status is not None and status not in SESSION_STATUSES:
            raise ValueError(f"非法 session status: {status}")
        row = self.connection.execute(
            "SELECT revision, status FROM sessions WHERE session_id = ?",
            (safe_id,),
        ).fetchone()
        now = _utc_now()
        if row is None:
            if expected_revision not in (None, 0):
                raise RevisionConflictError(
                    f"session {safe_id} revision 不存在，期望 {expected_revision}"
                )
            revision = 1
            created_at = str(document.get("session_start_time") or now)
            self.connection.execute(
                """
                INSERT INTO sessions(
                    session_id, memory_json, status, revision,
                    conversation_count, task_count, design_count,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    safe_id,
                    encoded,
                    status or "active",
                    revision,
                    *counts,
                    created_at,
                    now,
                ),
            )
            return revision
        current_revision = int(row["revision"])
        if expected_revision is not None and expected_revision != current_revision:
            raise RevisionConflictError(
                f"session {safe_id} revision 冲突: 当前 {current_revision}，期望 {expected_revision}"
            )
        revision = current_revision + 1
        self.connection.execute(
            """
            UPDATE sessions
            SET memory_json = ?, status = ?, revision = ?,
                conversation_count = ?, task_count = ?, design_count = ?, updated_at = ?
            WHERE session_id = ?
            """,
            (
                encoded,
                status or row["status"],
                revision,
                *counts,
                now,
                safe_id,
            ),
        )
        return revision

    def begin_turn(
        self,
        session_id: str,
        turn_id: str,
        *,
        status: str = "accepted",
        intent: str | None = None,
        started_at: str | datetime | None = None,
    ) -> None:
        safe_id = self._ensure_session(session_id)
        safe_turn = _identifier(turn_id, "turn_id")
        safe_status = _identifier(status, "turn status")
        now = _utc_now()
        self.connection.execute(
            """
            INSERT INTO turns(
                turn_id, session_id, status, intent, started_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                safe_turn,
                safe_id,
                safe_status,
                intent,
                _timestamp(started_at, default=now),
                now,
                now,
            ),
        )

    def update_turn(
        self,
        turn_id: str,
        *,
        status: str | None = None,
        intent: str | None | _Unset = UNSET,
        error: Any = UNSET,
        finished_at: str | datetime | None | _Unset = UNSET,
    ) -> bool:
        safe_turn = _identifier(turn_id, "turn_id")
        row = self.connection.execute(
            "SELECT status FROM turns WHERE turn_id = ?",
            (safe_turn,),
        ).fetchone()
        if row is None:
            return False
        assignments: list[str] = []
        parameters: list[Any] = []
        if status is not None:
            assignments.append("status = ?")
            parameters.append(_identifier(status, "turn status"))
        if intent is not UNSET:
            assignments.append("intent = ?")
            parameters.append(intent)
        if error is not UNSET:
            assignments.append("error_json = ?")
            parameters.append(self._encode_optional(error))
        if finished_at is not UNSET:
            assignments.append("finished_at = ?")
            parameters.append(_timestamp(finished_at))
        elif status in TERMINAL_TURN_STATUSES:
            assignments.append("finished_at = ?")
            parameters.append(_utc_now())
        assignments.append("updated_at = ?")
        parameters.append(_utc_now())
        parameters.append(safe_turn)
        self.connection.execute(
            f"UPDATE turns SET {', '.join(assignments)} WHERE turn_id = ?",
            parameters,
        )
        return True

    def save_checkpoint(
        self,
        session_id: str,
        state: Any,
        stage: str,
        *,
        expected_revision: int | None = None,
    ) -> int:
        safe_id = self._ensure_session(session_id)
        safe_stage = validate_checkpoint_stage(stage)
        state_json = self.repository.checkpoint_codec.dumps(state)
        row = self.connection.execute(
            "SELECT revision FROM checkpoints WHERE session_id = ?",
            (safe_id,),
        ).fetchone()
        now = _utc_now()
        if row is None:
            if expected_revision not in (None, 0):
                raise RevisionConflictError(
                    f"checkpoint {safe_id} revision 不存在，期望 {expected_revision}"
                )
            revision = 1
            self.connection.execute(
                """
                INSERT INTO checkpoints(
                    session_id, stage, revision, state_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (safe_id, safe_stage, revision, state_json, now, now),
            )
            return revision
        current_revision = int(row["revision"])
        if expected_revision is not None and expected_revision != current_revision:
            raise RevisionConflictError(
                f"checkpoint {safe_id} revision 冲突: 当前 {current_revision}，"
                f"期望 {expected_revision}"
            )
        revision = current_revision + 1
        self.connection.execute(
            """
            UPDATE checkpoints
            SET stage = ?, revision = ?, state_json = ?, updated_at = ?
            WHERE session_id = ?
            """,
            (safe_stage, revision, state_json, now, safe_id),
        )
        return revision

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

    def _validate_turn_session(
        self,
        turn_id: str | None,
        session_id: str,
        *,
        label: str,
    ) -> None:
        if turn_id is None:
            return
        row = self.connection.execute(
            "SELECT session_id FROM turns WHERE turn_id = ?",
            (turn_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"{label} turn_id 不存在: {turn_id}")
        if row["session_id"] != session_id:
            raise ValueError(f"{label} turn_id 与 session_id 归属不一致")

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

    def archive_session(self, session_id: str) -> bool:
        safe_id = validate_session_id(session_id)
        now = _utc_now()
        cursor = self.connection.execute(
            """
            UPDATE sessions
            SET status = 'archived', archived_at = ?, updated_at = ?
            WHERE session_id = ? AND status = 'active'
            """,
            (now, now, safe_id),
        )
        return cursor.rowcount > 0

    def trash_session(self, session_id: str) -> bool:
        safe_id = validate_session_id(session_id)
        now = _utc_now()
        cursor = self.connection.execute(
            """
            UPDATE sessions
            SET pre_trash_status = status, status = 'trashed',
                trashed_at = ?, updated_at = ?
            WHERE session_id = ? AND status <> 'trashed'
            """,
            (now, now, safe_id),
        )
        return cursor.rowcount > 0

    def untrash_session(self, session_id: str) -> bool:
        safe_id = validate_session_id(session_id)
        now = _utc_now()
        cursor = self.connection.execute(
            """
            UPDATE sessions
            SET status = CASE
                    WHEN pre_trash_status = 'archived' THEN 'archived'
                    ELSE 'active'
                END,
                pre_trash_status = NULL,
                trashed_at = NULL,
                updated_at = ?
            WHERE session_id = ? AND status = 'trashed'
            """,
            (now, safe_id),
        )
        return cursor.rowcount > 0

    def purge_trashed_session(self, session_id: str) -> bool:
        safe_id = validate_session_id(session_id)
        cursor = self.connection.execute(
            "DELETE FROM sessions WHERE session_id = ? AND status = 'trashed'",
            (safe_id,),
        )
        return cursor.rowcount > 0

    def mark_running_interrupted(
        self,
        *,
        reason: str = "application_restart",
    ) -> Dict[str, int]:
        safe_reason = _identifier(reason, "interrupt reason")
        now = _utc_now()
        encoded_error = self._encode_optional({"reason": safe_reason})
        turn_cursor = self.connection.execute(
            """
            UPDATE turns
            SET status = 'interrupted', error_json = ?, finished_at = ?, updated_at = ?
            WHERE status IN ('accepted', 'running')
            """,
            (encoded_error, now, now),
        )
        running_rows = self.connection.execute(
            "SELECT run_id, session_id FROM runs WHERE status = 'running'"
        ).fetchall()
        run_cursor = self.connection.execute(
            """
            UPDATE runs
            SET status = 'interrupted', error_json = ?, finished_at = ?,
                revision = revision + 1, updated_at = ?
            WHERE status = 'running'
            """,
            (encoded_error, now, now),
        )
        for row in running_rows:
            self.add_run_event(
                row["run_id"],
                "interrupted",
                session_id=row["session_id"],
                stage="terminal",
                detail={"reason": safe_reason},
                created_at=now,
            )
        return {"turns": turn_cursor.rowcount, "runs": run_cursor.rowcount}

    def _encode_optional(self, value: Any) -> str | None:
        return None if value is None else self.repository.checkpoint_codec.dumps(value)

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


__all__ = [
    "ARTIFACT_ROLES",
    "SCHEMA_VERSION",
    "SESSION_STATUSES",
    "SQLITE_BUSY_TIMEOUT_MS",
    "SUCCESSFUL_RUN_STATUSES",
    "RevisionConflictError",
    "SessionRepositoryError",
    "SessionUnitOfWork",
    "SqliteSessionRepository",
    "UnsupportedSchemaVersionError",
]
