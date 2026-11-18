"""工程服务专有的 SQLite 上下文、调用、进度和工程记录。"""

from __future__ import annotations

import json
from uuid import uuid4

from engine_agent.platform.sqlite_records import (
    RunRecordsRepository,
    RunRecordsUnitOfWork,
    _identifier,
    _strict_json_dumps,
    _utc_now,
    run_records_schema,
)
from engine_agent.core.identifiers import validate_session_id


_SCHEMA = """
CREATE TABLE IF NOT EXISTS contexts (
    context_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','archived','trashed')),
    pre_trash_status TEXT,
    trashed_at TEXT,
    full_access INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS context_operations (
    context_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    status TEXT NOT NULL,
    response TEXT NOT NULL,
    PRIMARY KEY(context_id,operation_id)
);
CREATE TABLE IF NOT EXISTS calls (
    call_id TEXT PRIMARY KEY,
    context_id TEXT NOT NULL REFERENCES contexts(context_id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments TEXT NOT NULL,
    input_refs TEXT NOT NULL,
    constraints TEXT NOT NULL,
    resolved_inputs TEXT NOT NULL,
    effective_config TEXT NOT NULL,
    state TEXT NOT NULL,
    result TEXT,
    run_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(context_id,request_id)
);
CREATE TABLE IF NOT EXISTS call_events (
    cursor INTEGER PRIMARY KEY,
    call_id TEXT NOT NULL REFERENCES calls(call_id) ON DELETE CASCADE,
    event TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_call_events_cursor ON call_events(call_id,cursor);
"""


def _json(value):
    return _strict_json_dumps(value, label="MCP")


def _call(row):
    if row is None:
        return None
    record = dict(row)
    for field in ("arguments", "input_refs", "constraints", "resolved_inputs", "effective_config", "result", "run_ids"):
        if record[field] is not None:
            record[field] = json.loads(record[field])
    return record


def _context(row):
    if row is None:
        return None
    return {**dict(row), "full_access": bool(row["full_access"])}


class EngineeringUnitOfWork(RunRecordsUnitOfWork):

    def _ensure_session(self, session_id):
        context_id = validate_session_id(session_id)
        row = self.connection.execute("SELECT status FROM contexts WHERE context_id=?", (context_id,)).fetchone()
        if row is None or row["status"] != "active":
            raise ValueError("工程上下文不存在或已归档")
        return context_id

    def _validate_turn_session(self, turn_id, session_id, *, label):
        # turn_id 由聊天数据库持有，只作为来源标识保存。
        if turn_id is not None:
            _identifier(turn_id, "turn_id")

    def trash_session(self, session_id):
        self.repository._require_idle(self.connection, session_id)
        return self.connection.execute(
            "UPDATE contexts SET pre_trash_status=status,status='trashed',trashed_at=?,updated_at=? "
            "WHERE context_id=? AND status<>'trashed'", (_utc_now(), _utc_now(), session_id)
        ).rowcount > 0

    def untrash_session(self, session_id):
        return self.connection.execute(
            "UPDATE contexts SET status=COALESCE(pre_trash_status,'active'),pre_trash_status=NULL,trashed_at=NULL,updated_at=? "
            "WHERE context_id=? AND status='trashed'", (_utc_now(), session_id)
        ).rowcount > 0


class EngineeringRepository(RunRecordsRepository):
    schema = _SCHEMA + run_records_schema("contexts(context_id)")

    def unit_of_work(self):
        return EngineeringUnitOfWork(self)

    def create_context(self, context_id=None):
        key = validate_session_id(context_id if context_id is not None else f"ctx_{uuid4().hex[:16]}")
        now = _utc_now()
        with self.unit_of_work() as uow:
            uow.connection.execute(
                "INSERT INTO contexts(context_id,created_at,updated_at) VALUES (?,?,?) "
                "ON CONFLICT(context_id) DO NOTHING", (key, now, now)
            )
            return _context(uow.connection.execute("SELECT * FROM contexts WHERE context_id=?", (key,)).fetchone())

    def get_context(self, context_id):
        return _context(self._fetch_one("SELECT * FROM contexts WHERE context_id=?", (context_id,)))

    def list_sessions(self, *, include_trashed=False, include_archived=False):
        rows = self._fetch_all(
            "SELECT *, context_id AS session_id FROM contexts WHERE (? OR status<>'trashed') "
            "AND (? OR status<>'archived') ORDER BY updated_at DESC", (include_trashed, include_archived)
        )
        return [_context(row) for row in rows]

    @staticmethod
    def _require_idle(db, context_id):
        if db.execute(
            "SELECT 1 FROM calls WHERE context_id=? AND state IN ('queued','running','awaiting_confirmation') LIMIT 1",
            (context_id,)
        ).fetchone():
            raise ValueError("工程上下文存在待完成的调用")

    def lifecycle_operation(self, context_id, operation_id):
        row = self._fetch_one(
            "SELECT status,response FROM context_operations WHERE context_id=? AND operation_id=?",
            (context_id, operation_id),
        )
        return (row["status"], json.loads(row["response"])) if row else None

    def record_lifecycle_operation(self, context_id, operation_id, status, response):
        with self.unit_of_work() as uow:
            uow.connection.execute(
                "INSERT INTO context_operations(context_id,operation_id,status,response) VALUES(?,?,?,?)",
                (context_id, operation_id, status, _json(response)),
            )

    def set_context_status(self, context_id, status):
        if status not in {"active", "archived", "trashed"}:
            raise ValueError("无效的工程上下文状态")
        with self.unit_of_work() as uow:
            self._require_idle(uow.connection, context_id)
            if not uow.connection.execute(
                "UPDATE contexts SET status=?,updated_at=? WHERE context_id=?", (status, _utc_now(), context_id)
            ).rowcount:
                raise ValueError("未知的工程上下文")
        return self.get_context(context_id)

    def purge_trashed_session(self, context_id):
        with self.unit_of_work() as uow:
            return bool(uow.connection.execute(
                "DELETE FROM contexts WHERE context_id=? AND status='trashed'", (context_id,)
            ).rowcount)

    def set_full_access(self, context_id, enabled):
        if type(enabled) is not bool:
            raise ValueError("full_access 必须为布尔值")
        with self.unit_of_work() as uow:
            if not uow.connection.execute(
                "UPDATE contexts SET full_access=?,updated_at=? WHERE context_id=? AND status='active'",
                (enabled, _utc_now(), context_id)
            ).rowcount:
                raise ValueError("未知或不可写的工程上下文")
        return self.get_context(context_id)

    def accept_call(self, context_id, request_id, tool_name, arguments, input_refs, constraints=None,
                    *, resolved_inputs=None, effective_config=None, state="queued"):
        """按稳定请求号原子认领；重放只比较客户端输入，不重新取当前默认值。"""
        request_id = _identifier(request_id, "request_id")
        identity = (tool_name, _json(arguments), _json(input_refs), _json(constraints or {}))
        with self.unit_of_work() as uow:
            db = uow.connection
            row = db.execute("SELECT * FROM calls WHERE context_id=? AND request_id=?", (context_id, request_id)).fetchone()
            if row is not None:
                if tuple(row[k] for k in ("tool_name", "arguments", "input_refs", "constraints")) != identity:
                    raise ValueError("request_id conflict: 同一请求号的工具、参数、引用或约束发生变化")
                return _call(row), False
            uow._ensure_session(context_id)
            call_id = f"call_{uuid4().hex[:24]}"
            now = _utc_now()
            db.execute(
                "INSERT INTO calls(call_id,context_id,request_id,tool_name,arguments,input_refs,constraints,"
                "resolved_inputs,effective_config,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (call_id, context_id, request_id, *identity, _json(resolved_inputs if resolved_inputs is not None else arguments),
                 _json(effective_config or {}), state, now, now)
            )
            return _call(db.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()), True

    def get_call(self, context_id, *, call_id=None, request_id=None):
        if bool(call_id) == bool(request_id):
            raise ValueError("需要提供 call_id 或 request_id 其中一个")
        column = "call_id" if call_id else "request_id"
        return _call(self._fetch_one(f"SELECT * FROM calls WHERE context_id=? AND {column}=?",
                                     (context_id, call_id or request_id)))

    def update_call(self, call_id, state, *, result=None, run_ids=None, expected_state=None):
        now = _utc_now()
        with self.unit_of_work() as uow:
            db = uow.connection
            changed = db.execute(
                "UPDATE calls SET state=?, result=COALESCE(?,result), run_ids=COALESCE(?,run_ids), updated_at=?, "
                "started_at=CASE WHEN ?='running' THEN COALESCE(started_at,?) ELSE started_at END, "
                "finished_at=CASE WHEN ? NOT IN ('running','queued','awaiting_confirmation') THEN ? ELSE NULL END "
                "WHERE call_id=? AND (? IS NULL OR state=?)",
                (state, _json(result) if result is not None else None, _json(run_ids) if run_ids is not None else None,
                 now, state, now, state, now, call_id, expected_state, expected_state)
            ).rowcount
            if not changed:
                raise ValueError("调用不存在或状态已经变化")
            return _call(db.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone())

    def add_call_event(self, call_id, event):
        with self.unit_of_work() as uow:
            return uow.connection.execute(
                "INSERT INTO call_events(call_id,event,created_at) VALUES(?,?,?)", (call_id, _json(event), _utc_now())
            ).lastrowid

    def list_call_events(self, context_id, call_id, after=0):
        if self.get_call(context_id, call_id=call_id) is None:
            raise ValueError("未知的调用")
        rows = self._fetch_all("SELECT * FROM call_events WHERE call_id=? AND cursor>? ORDER BY cursor", (call_id, after))
        return [{**json.loads(row["event"]), "cursor": row["cursor"], "call_id": call_id, "created_at": row["created_at"]}
                for row in rows]

    def mark_running_interrupted(self, *, reason="engineering_restart"):
        with self.unit_of_work() as uow:
            rows = uow.connection.execute("SELECT run_id FROM runs WHERE status='running'").fetchall()
            for row in rows:
                uow.save_run(run_id=row["run_id"], status="interrupted", error={"reason": reason})
                uow.add_run_event(row["run_id"], "interrupted", stage="terminal", detail={"reason": reason})
            return {"runs": len(rows)}

    def recover_calls(self):
        now = _utc_now()
        result = _json({"status": "error", "message": "工程服务中断", "data": {}, "artifacts": {}})
        with self.unit_of_work() as uow:
            db = uow.connection
            rows = db.execute("SELECT call_id,context_id FROM calls WHERE state IN ('queued','running')").fetchall()
            for row in rows:
                run_ids = [r[0] for r in db.execute("SELECT run_id FROM runs WHERE session_id=? AND execution_id=?",
                                                     (row["context_id"], row["call_id"]))]
                db.execute("UPDATE calls SET state='interrupted',result=?,run_ids=?,finished_at=?,updated_at=? WHERE call_id=?",
                           (result, _json(run_ids), now, now, row["call_id"]))
            return len(rows)
