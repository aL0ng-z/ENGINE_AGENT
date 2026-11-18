"""SQLite-backed session, checkpoint, run, and artifact repository."""

from __future__ import annotations

from datetime import datetime
import sqlite3
from typing import Any, Dict, List, Mapping, Optional

from engine_agent.core.artifact_accounting import non_overlapping_artifacts
from engine_agent.core.identifiers import validate_session_id
from engine_agent.platform.sqlite_records import (
    ARTIFACT_ROLES, SCHEMA_VERSION, SQLITE_BUSY_TIMEOUT_MS, SUCCESSFUL_RUN_STATUSES, UNSET,
    RevisionConflictError, RunRecordsRepository, RunRecordsUnitOfWork, SessionRepositoryError,
    SqliteRepository, SqliteUnitOfWork, UnsupportedSchemaVersionError, _Unset, _identifier,
    _strict_json_dumps, _strict_json_loads, _timestamp, _utc_now, run_records_schema,
)
from .codec import validate_checkpoint_stage
from .model import ConversationMemory


SESSION_STATUSES = frozenset({"active", "archived", "trashed"})
TERMINAL_TURN_STATUSES = frozenset(
    {"succeeded", "partial", "failed", "stopped", "interrupted", "terminal"}
)

_CHAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    memory_json TEXT NOT NULL,
    engineering_context_id TEXT GENERATED ALWAYS AS (session_id) VIRTUAL,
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

CREATE INDEX IF NOT EXISTS idx_turns_session_started
    ON turns(session_id, started_at DESC);
"""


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


class ChatRepository(SqliteRepository):
    """Session, turn, checkpoint and background task queries."""

    has_local_artifacts = False
    task_source = "agent_tasks"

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
            ).fetchall() if self.has_local_artifacts else []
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
                SELECT s.status, s.updated_at,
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
            ).fetchall() if self.has_local_artifacts else []
        finally:
            connection.close()
        if row is None:
            return None
        return {
            "status": str(row["status"]),
            **({"engineering_context_id": safe_id, "updated_at": row["updated_at"]}
               if not self.has_local_artifacts else {}),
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

    def conversation_task_rows(self, session_id: str, terminal_limit: int) -> list[dict]:
        """对话只消费活动任务和最近的终态，旧任务只计数。"""
        rows = self._fetch_all(
            f"""
            WITH ranked AS (
                SELECT run_id, created_at, status IN ('queued','running','waiting','stopping') AS active,
                       row_number() OVER (
                           PARTITION BY status IN ('queued','running','waiting','stopping')
                           ORDER BY created_at DESC, run_id DESC
                       ) AS position,
                       count(*) OVER (
                           PARTITION BY status IN ('queued','running','waiting','stopping')
                       ) AS group_size
                FROM {self.task_source} WHERE session_id = ?
            )
            SELECT r.run_id AS task_id, r.turn_id, r.status, r.metadata_json,
                   CASE WHEN active THEN 0 ELSE max(group_size - ?, 0) END AS omitted
            FROM ranked JOIN {self.task_source} r USING (run_id)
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

    def get_task(self, task_id):
        row = self._fetch_one(f"SELECT * FROM {self.task_source} WHERE run_id=?", (task_id,))
        return self._task_record(row) if row is not None else None

    def list_tasks(self, session_id=None, *, status=None):
        where = []
        args = []
        if session_id is not None:
            where.append("session_id=?")
            args.append(validate_session_id(session_id))
        if status is not None:
            where.append("status=?")
            args.append(status)
        filters = "WHERE " + " AND ".join(where) if where else ""
        rows = self._fetch_all(f"SELECT * FROM {self.task_source} {filters} ORDER BY created_at DESC,run_id DESC", args)
        return [self._task_record(row) for row in rows]

    def update_task(self, task_id, **fields):
        with self.unit_of_work() as uow:
            return uow.save_task(task_id=task_id, **fields)

    def _task_record(self, row):
        record = dict(row)
        record["metadata"] = self._decode_optional(record.pop("metadata_json"))
        return record

    def updated_agent_tasks(self, session_id: str, since: str) -> list[dict]:
        rows = self._fetch_all(
            f"""
            SELECT * FROM {self.task_source} WHERE session_id = :session_id
                AND (julianday(updated_at) >= julianday(:since)
                     OR status IN ('queued','running','stopping')
                     OR julianday(:since) IS NULL
                     OR julianday(:since) > julianday('now'))
            ORDER BY created_at DESC, run_id DESC
            """,
            {"session_id": validate_session_id(session_id), "since": since},
        )
        return [self._task_record(row) for row in rows]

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

    def _turn_record(self, row: sqlite3.Row) -> Dict[str, Any]:
        result = dict(row)
        result["error"] = self._decode_optional(result.pop("error_json"))
        return result

class SqliteAgentRepository(ChatRepository):
    """Web-owned chat store including tasks and their recoverable graph thread IDs."""

    schema = _CHAT_SCHEMA + """
    CREATE TABLE IF NOT EXISTS turn_calls (
        turn_id TEXT NOT NULL REFERENCES turns(turn_id) ON DELETE CASCADE,
        call_id TEXT NOT NULL,
        request_id TEXT,
        cursor INTEGER NOT NULL,
        PRIMARY KEY(turn_id,call_id)
    );
    CREATE TABLE IF NOT EXISTS agent_tasks (
        task_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
        turn_id TEXT NOT NULL REFERENCES turns(turn_id) ON DELETE CASCADE,
        status TEXT NOT NULL,
        metadata_json TEXT,
        revision INTEGER NOT NULL DEFAULT 1,
        started_at TEXT,
        finished_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_agent_tasks_session ON agent_tasks(session_id, created_at DESC);
    """
    task_source = "(SELECT task_id AS run_id,* FROM agent_tasks)"

    def call_cursors(self, turn_id):
        return {row["call_id"]: row["cursor"] for row in self._fetch_all(
            "SELECT call_id,cursor FROM turn_calls WHERE turn_id=?", (turn_id,)
        )}

    def save_call_progress(self, turn_id, event):
        with self.unit_of_work() as uow:
            uow.connection.execute(
                "INSERT INTO turn_calls(turn_id,call_id,request_id,cursor) VALUES(?,?,?,?) "
                "ON CONFLICT(turn_id,call_id) DO UPDATE SET cursor=MAX(cursor,excluded.cursor), "
                "request_id=COALESCE(excluded.request_id,request_id)",
                (turn_id, event["call_id"], event.get("request_id"), event["cursor"])
            )

    def pending_foreground_turns(self):
        rows = self._fetch_all(
            "SELECT c.state_json,t.turn_id FROM checkpoints c JOIN turns t USING(session_id) "
            "WHERE c.stage='accepted' AND t.status IN ('accepted','running') "
            "AND NOT EXISTS (SELECT 1 FROM agent_tasks a WHERE a.turn_id=t.turn_id)"
        )
        states = []
        for row in rows:
            state = self.checkpoint_codec.loads(row["state_json"])
            if state.get("turn_id") == row["turn_id"]:
                states.append(state)
        return states

    def unit_of_work(self):
        return AgentUnitOfWork(self)


class SqliteSessionRepository(ChatRepository, RunRecordsRepository):
    """Combined store used by embedded engineering clients."""

    schema = _CHAT_SCHEMA + run_records_schema(
        "sessions(session_id)", "FOREIGN KEY (turn_id) REFERENCES turns(turn_id) ON DELETE SET NULL,"
    )
    has_local_artifacts = True
    task_source = "(SELECT * FROM runs WHERE kind = 'agent_task')"


class ChatUnitOfWork(SqliteUnitOfWork):
    """Transactional writes to chat records."""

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

class AgentUnitOfWork(ChatUnitOfWork):

    def save_task(self, *, task_id, session_id=None, turn_id=None, status=None, metadata=None,
                  started_at=UNSET, finished_at=UNSET):
        task_id = _identifier(task_id, "task_id")
        db = self.connection
        row = db.execute("SELECT * FROM agent_tasks WHERE task_id=?", (task_id,)).fetchone()
        now = _utc_now()
        if row is None:
            safe_session = validate_session_id(session_id)
            self._validate_turn_session(_identifier(turn_id, "turn_id"), safe_session, label="task")
            db.execute(
                "INSERT INTO agent_tasks(task_id,session_id,turn_id,status,metadata_json,started_at,finished_at,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)", (task_id, safe_session, turn_id, status or "queued", self._encode_optional(metadata),
                    None if started_at is UNSET else started_at, None if finished_at is UNSET else finished_at, now, now)
            )
            return 1
        if (session_id is not None and session_id != row["session_id"]) or (turn_id is not None and turn_id != row["turn_id"]):
            raise ValueError("后台任务归属不可改变")
        db.execute(
            "UPDATE agent_tasks SET status=?,metadata_json=?,started_at=?,finished_at=?,revision=revision+1,updated_at=? WHERE task_id=?",
            (status or row["status"], row["metadata_json"] if metadata is None else self._encode_optional(metadata),
             row["started_at"] if started_at is UNSET else started_at,
             row["finished_at"] if finished_at is UNSET else finished_at, now, task_id)
        )
        return row["revision"] + 1

    def mark_running_interrupted(self, *, reason="application_restart"):
        # A background task may still own a live remote call. Its graph thread
        # resumes separately, whereas incomplete foreground turns have no worker.
        now = _utc_now()
        count = self.connection.execute(
            "UPDATE turns SET status='interrupted',error_json=?,finished_at=?,updated_at=? "
            "WHERE status IN ('accepted','running') AND turn_id NOT IN (SELECT turn_id FROM agent_tasks)",
            (self._encode_optional({"reason": reason}), now, now)
        ).rowcount
        return {"turns": count, "runs": 0}


class SessionUnitOfWork(ChatUnitOfWork, RunRecordsUnitOfWork):
    """Atomic writes in the embedded, combined store."""

    def save_task(self, *, task_id, **fields):
        if "session_id" in fields:
            fields["kind"] = "agent_task"
        return self.save_run(run_id=task_id, **fields)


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
    "SqliteAgentRepository",
    "UnsupportedSchemaVersionError",
]
