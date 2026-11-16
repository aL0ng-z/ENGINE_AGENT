from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from engine_agent.agents.session import ConversationMemory
from engine_agent.agents.session.registry import SessionRegistry
from engine_agent.agents.session.repository import (
    RevisionConflictError,
    SCHEMA_VERSION,
    SqliteSessionRepository,
)
from engine_agent.agents.session.store import atomic_write_json


def _repository(tmp_path):
    runtime = tmp_path / "runtime"
    return SqliteSessionRepository(
        runtime / "state" / "engine_agent.sqlite3",
        runtime_root=runtime,
    )


def _memory(text: str = "hello") -> ConversationMemory:
    memory = ConversationMemory()
    memory.add_user_message(text, turn_id="turn_1")
    return memory


def test_sqlite_schema_v1_and_required_pragmas(tmp_path):
    repository = _repository(tmp_path)
    connection = repository._connect()
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"sessions", "turns", "checkpoints", "runs", "artifacts", "run_events"} <= tables
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        run_indexes = {
            row["name"]: bool(row["unique"])
            for row in connection.execute("PRAGMA index_list(runs)")
        }
        assert run_indexes["uq_runs_design_attempt"] is True
    finally:
        connection.close()


def test_unit_of_work_rolls_back_all_records(tmp_path):
    repository = _repository(tmp_path)

    with pytest.raises(RuntimeError, match="rollback"):
        with repository.unit_of_work() as uow:
            uow.save_memory("session-1", _memory(), expected_revision=0)
            uow.begin_turn("session-1", "turn_1")
            uow.save_checkpoint("session-1", {"messages": []}, "accepted")
            raise RuntimeError("rollback")

    assert repository.load("session-1") is None
    assert repository.get_turn("turn_1") is None
    assert repository.get_checkpoint("session-1") is None


def test_atomic_uow_revision_run_artifact_and_latest_queries(tmp_path):
    repository = _repository(tmp_path)
    memory = _memory()
    with repository.unit_of_work() as uow:
        assert uow.save_memory("session-1", memory, expected_revision=0) == 1
        uow.begin_turn("session-1", "turn_1", status="running")
        assert uow.save_checkpoint(
            "session-1",
            {"messages": [], "pending_agent": "simulation"},
            "before_tool",
            expected_revision=0,
        ) == 1
        assert uow.save_run(
            run_id="r_0123456789abcdef",
            session_id="session-1",
            turn_id="turn_1",
            execution_id="exec_1",
            design_task_id="task_1",
            scheme_index=1,
            design_version=2,
            attempt=1,
            kind="cfd",
            status="succeeded",
            input_path="runs/r_0123456789abcdef/input",
            work_path="runs/r_0123456789abcdef/work",
            result_path="runs/r_0123456789abcdef/result",
            logs_path="runs/r_0123456789abcdef/logs",
        ) == 1
        uow.save_artifact(
            artifact_id="a_0123456789abcdef",
            session_id="session-1",
            turn_id="turn_1",
            execution_id="exec_1",
            run_id="r_0123456789abcdef",
            design_task_id="task_1",
            scheme_index=1,
            design_version=2,
            role="result",
            kind="cfd_result",
            name="result.csv",
            relative_path="runs/r_0123456789abcdef/result/result.csv",
            size_bytes=123,
            sha256="0" * 64,
            retention="successful_result",
        )
        uow.add_run_event("r_0123456789abcdef", "completed", stage="terminal")

    checkpoint = repository.get_checkpoint("session-1")
    artifact = repository.get_artifact("a_0123456789abcdef")
    latest = repository.latest_successful_run("task_1", 1, 2, "cfd")
    metadata = repository.get_session_metadata("session-1")
    summary = repository.list()[0]
    assert checkpoint["revision"] == 1
    assert artifact["scheme_index"] == 1
    assert artifact["design_version"] == 2
    assert artifact["retention_class"] == "successful_result"
    assert latest["run_id"] == "r_0123456789abcdef"
    assert metadata == {
        "status": "active",
        "last_turn_status": "running",
        "artifact_bytes": 123,
    }
    assert repository.get_session_status("session-1") == "active"
    assert repository.get_session_metadata("missing-session") is None
    assert summary["last_turn_status"] == "running"
    assert summary["artifact_bytes"] == 123
    assert summary["total_artifact_bytes"] == 123
    assert summary["continuation"]["stage"] == "before_tool"

    stale = _memory("stale")
    with pytest.raises(RevisionConflictError):
        with repository.unit_of_work() as uow:
            uow.save_memory("session-1", stale, expected_revision=1)
            uow.save_checkpoint(
                "session-1",
                {"messages": []},
                "after_tool",
                expected_revision=0,
            )
    assert repository.load("session-1")["conversation_history"][0]["content"] == "hello"


def test_session_sizes_deduplicate_paths_without_collapsing_sibling_prefixes(tmp_path):
    repository = _repository(tmp_path)
    entries = [
        ("runs/example/result/a", True, 10, "ready"),
        ("runs/example/result/a/child.csv", False, 10, "ready"),
        ("runs/example/result/./a/child.csv", False, 10, "ready"),
        ("runs/example/result/ab/other.csv", False, 4, "ready"),
        ("runs/example/result/b.csv", False, 3, "ready"),
        ("runs/example/result/b.csv", False, 3, "ready"),
        ("trash/session-size/trash.csv", False, 2, "trashed"),
    ]
    for index, (path, directory, size, status) in enumerate(entries, start=1):
        repository.save_artifact(
            artifact_id=f"a_{index:016x}",
            session_id="session-size",
            execution_id="exec-size",
            role="result",
            kind="size-test",
            name=f"item-{index}",
            relative_path=path,
            is_directory=directory,
            size_bytes=size,
            status=status,
        )

    summary = repository.get_session_summary("session-size")
    assert summary["artifact_bytes"] == 17
    assert summary["total_artifact_bytes"] == 19
    assert repository.get_session_metadata("session-size")["artifact_bytes"] == 17
    assert repository.list(session_id="absent") == []


def test_waiting_checkpoint_pending_action_survives_repository_restart(tmp_path):
    state = {
        "waiting_for_user": True,
        "user_question": "是否继续执行优化和结构校核？",
        "pending_agent": "coordinator",
        "pending_action": {
            "kind": "execute_task_plan",
            "task_queue": ["optimize", "simulate"],
            "task_contexts": {
                "optimize": "优化方案3",
                "simulate": "对方案3执行结构强度校核",
            },
            "task_subtypes": {"simulate": "structural"},
            "task_conditions": {"optimize": "若效率低于0.9"},
            "selected_scheme_indices": [3],
            "source_turn_id": "turn-source",
        },
    }
    writer = _repository(tmp_path)

    assert writer.save_checkpoint("session-waiting", state, "waiting") == 1

    restored = _repository(tmp_path).get_checkpoint("session-waiting")
    assert restored is not None
    assert restored["stage"] == "waiting"
    assert restored["state"] == state


def test_parent_run_round_trip_startup_interrupt_and_archive_lifecycle(tmp_path):
    repository = _repository(tmp_path)
    repository.save("session-1", _memory().snapshot())
    repository.begin_turn("session-1", "turn_1", status="running")
    repository.save_run(
        run_id="r_1111111111111111",
        session_id="session-1",
        kind="cfd",
        status="succeeded",
        design_task_id="task_1",
        scheme_index=1,
        design_version=1,
    )
    repository.save_run(
        run_id="r_2222222222222222",
        session_id="session-1",
        turn_id="turn_1",
        parent_run_id="r_1111111111111111",
        kind="cfd",
        status="running",
        design_task_id="task_1",
        scheme_index=1,
        design_version=1,
        attempt=2,
    )

    counts = repository.mark_running_interrupted()

    assert counts == {"turns": 1, "runs": 1}
    assert repository.get_turn("turn_1")["status"] == "interrupted"
    child = repository.get_run("r_2222222222222222")
    assert child["status"] == "interrupted"
    assert child["parent_run_id"] == "r_1111111111111111"
    assert repository.list_run_events(child["run_id"])[0]["event_type"] == "interrupted"
    assert repository.archive_session("session-1") is True
    assert repository.list() == []
    assert repository.trash_session("session-1") is True
    assert repository.untrash_session("session-1") is True
    assert repository.list(include_archived=True)[0]["status"] == "archived"


def test_startup_interrupts_an_accepted_turn_without_touching_waiting(tmp_path):
    repository = _repository(tmp_path)
    repository.begin_turn('session-1', 'turn_accepted', status='accepted')
    repository.begin_turn('session-1', 'turn_waiting', status='waiting')

    counts = repository.mark_running_interrupted()

    assert counts == {'turns': 1, 'runs': 0}
    assert repository.get_turn('turn_accepted')['status'] == 'interrupted'
    assert repository.get_turn('turn_waiting')['status'] == 'waiting'


def test_registry_lazy_load_snapshot_and_concurrent_reads(tmp_path):
    repository = _repository(tmp_path)
    repository.save("session-1", _memory().snapshot())
    registry = SessionRegistry(repository)

    restored = registry.get("session-1")
    detached = restored.snapshot()
    detached["conversation_history"][0]["content"] = "changed"

    assert restored.conversation_history[0]["content"] == "hello"
    with ThreadPoolExecutor(max_workers=4) as executor:
        payloads = list(executor.map(repository.load, ["session-1"] * 8))
    assert {payload["conversation_history"][0]["content"] for payload in payloads} == {"hello"}


def test_manual_json_export_rejects_unknown_values(tmp_path):
    with pytest.raises(TypeError):
        atomic_write_json(tmp_path / "invalid.json", {"unknown": object()})
    assert not (tmp_path / "invalid.json").exists()

    target = tmp_path / "valid.json"
    atomic_write_json(target, {"ok": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}


def test_complete_records_preserve_immutable_identity_and_allow_mutable_updates(tmp_path):
    repository = _repository(tmp_path)
    repository.begin_turn("session-1", "turn_1", status="running")
    repository.begin_turn("session-1", "turn_2", status="running")
    run_id = "r_3333333333333333"
    repository.save_run(
        run_id=run_id,
        session_id="session-1",
        turn_id="turn_1",
        execution_id="exec_1",
        design_task_id="task_1",
        scheme_index=1,
        design_version=1,
        attempt=1,
        kind="cfd",
        input_path=f"runs/{run_id}/input",
        work_path=f"runs/{run_id}/work",
        result_path=f"runs/{run_id}/result",
        logs_path=f"runs/{run_id}/logs",
        metadata={"phase": "start"},
    )
    artifact_id = "a_3333333333333333"
    repository.save_artifact(
        artifact_id=artifact_id,
        session_id="session-1",
        turn_id="turn_1",
        execution_id="exec_1",
        run_id=run_id,
        design_task_id="task_1",
        scheme_index=1,
        design_version=1,
        kind="cfd_result",
        role="result",
        name="answer.res",
        relative_path=f"runs/{run_id}/result/answer.res",
        media_type="application/octet-stream",
        size_bytes=3,
        sha256="1" * 64,
        is_directory=False,
        status="ready",
        retention_class="successful_result",
    )

    complete_run = repository.get_run(run_id)
    next_revision = repository.save_run(complete_run)
    assert next_revision == complete_run["revision"] + 1
    complete_artifact = repository.get_artifact(artifact_id)
    repository.save_artifact(complete_artifact)

    run_rewrites = {
        "session_id": "session-2",
        "turn_id": "turn_2",
        "execution_id": "exec_2",
        "design_task_id": "task_2",
        "parent_run_id": "r_4444444444444444",
        "scheme_index": 2,
        "design_version": 2,
        "attempt": 2,
        "kind": "structural",
        "input_path": f"runs/{run_id}/result",
        "work_path": f"runs/{run_id}/result",
        "result_path": f"runs/{run_id}/work",
        "logs_path": f"runs/{run_id}/work",
        "created_at": "2000-01-01T00:00:00+00:00",
    }
    for field, value in run_rewrites.items():
        with pytest.raises(ValueError, match="不能改变既有 run"):
            repository.save_run(run_id=run_id, **{field: value})

    artifact_rewrites = {
        "session_id": "session-2",
        "turn_id": "turn_2",
        "execution_id": "exec_2",
        "run_id": "r_4444444444444444",
        "design_task_id": "task_2",
        "scheme_index": 2,
        "design_version": 2,
        "kind": "structural_result",
        "role": "log",
        "name": "other.res",
        "media_type": "text/plain",
        "size_bytes": 4,
        "sha256": "2" * 64,
        "is_directory": True,
        "created_at": "2000-01-01T00:00:00+00:00",
    }
    for field, value in artifact_rewrites.items():
        with pytest.raises(ValueError, match="不能改变既有 artifact"):
            repository.save_artifact(artifact_id=artifact_id, **{field: value})

    repository.save_artifact(
        artifact_id=artifact_id,
        relative_path=f"trash/session-1/runs/{run_id}/result/answer.res",
        status="trashed",
        retention_class="trash",
        metadata={"original": f"runs/{run_id}/result/answer.res"},
    )
    moved = repository.get_artifact(artifact_id)
    assert moved["status"] == "trashed"
    assert moved["retention_class"] == "trash"
    assert moved["relative_path"].startswith("trash/session-1/")


def test_run_identity_links_and_attempt_are_consistent(tmp_path):
    repository = _repository(tmp_path)
    repository.begin_turn("session-1", "turn_s1")
    repository.begin_turn("session-2", "turn_s2")

    with pytest.raises(ValueError, match="turn_id 与 session_id"):
        repository.save_run(
            run_id="r_4000000000000000",
            session_id="session-1",
            turn_id="turn_s2",
            design_task_id="task_1",
            scheme_index=1,
            design_version=1,
            kind="cfd",
        )

    repository.save_run(
        run_id="r_4000000000000001",
        session_id="session-1",
        turn_id="turn_s1",
        execution_id="exec_1",
        design_task_id="task_1",
        scheme_index=1,
        design_version=1,
        attempt=1,
        kind="cfd",
        status="succeeded",
    )
    with pytest.raises(ValueError, match="同一设计版本、kind 与 attempt"):
        repository.save_run(
            run_id="r_4000000000000002",
            session_id="session-1",
            design_task_id="task_1",
            scheme_index=1,
            design_version=1,
            attempt=1,
            kind="cfd",
        )
    with pytest.raises(ValueError, match="parent run 与 session_id"):
        repository.save_run(
            run_id="r_4000000000000003",
            session_id="session-2",
            parent_run_id="r_4000000000000001",
            design_task_id="task_1",
            scheme_index=1,
            design_version=1,
            attempt=2,
            kind="cfd",
        )
    with pytest.raises(ValueError, match="parent run 设计身份不一致"):
        repository.save_run(
            run_id="r_4000000000000004",
            session_id="session-1",
            parent_run_id="r_4000000000000001",
            design_task_id="task_other",
            scheme_index=1,
            design_version=1,
            attempt=2,
            kind="cfd",
        )
    with pytest.raises(ValueError, match="attempt 必须大于"):
        repository.save_run(
            run_id="r_4000000000000005",
            session_id="session-1",
            parent_run_id="r_4000000000000001",
            design_task_id="task_1",
            scheme_index=1,
            design_version=1,
            attempt=1,
            kind="cfd",
        )

    repository.save_run(
        run_id="r_4000000000000006",
        session_id="session-1",
        turn_id="turn_s1",
        execution_id="exec_1",
        parent_run_id="r_4000000000000001",
        design_task_id="task_1",
        scheme_index=1,
        design_version=1,
        attempt=2,
        kind="cfd",
    )


def test_artifact_links_must_match_turn_session_and_run_identity(tmp_path):
    repository = _repository(tmp_path)
    repository.begin_turn("session-1", "turn_s1")
    repository.begin_turn("session-1", "turn_s1_other")
    repository.begin_turn("session-2", "turn_s2")
    repository.save_run(
        run_id="r_5000000000000001",
        session_id="session-1",
        turn_id="turn_s1",
        execution_id="exec_1",
        design_task_id="task_1",
        scheme_index=1,
        design_version=1,
        kind="cfd",
    )

    base = {
        "session_id": "session-1",
        "turn_id": "turn_s1",
        "execution_id": "exec_1",
        "run_id": "r_5000000000000001",
        "design_task_id": "task_1",
        "scheme_index": 1,
        "design_version": 1,
        "kind": "cfd_result",
        "role": "result",
        "name": "answer.res",
        "relative_path": "runs/r_5000000000000001/result/answer.res",
    }
    with pytest.raises(ValueError, match="turn_id 与 session_id"):
        repository.save_artifact(
            artifact_id="a_5000000000000001",
            **{**base, "run_id": None, "turn_id": "turn_s2"},
        )
    with pytest.raises(ValueError, match="run_id 与 session_id"):
        repository.save_artifact(
            artifact_id="a_5000000000000002",
            **{**base, "session_id": "session-2", "turn_id": "turn_s2"},
        )
    with pytest.raises(ValueError, match="artifact 与 run 身份不一致"):
        repository.save_artifact(
            artifact_id="a_5000000000000003",
            **{**base, "turn_id": "turn_s1_other"},
        )
    with pytest.raises(ValueError, match="artifact 与 run 身份不一致"):
        repository.save_artifact(
            artifact_id="a_5000000000000004",
            **{**base, "design_version": 2},
        )

    repository.save_artifact(artifact_id="a_5000000000000005", **base)
    artifact = repository.get_artifact("a_5000000000000005")
    assert artifact["run_id"] == "r_5000000000000001"
    assert artifact["design_task_id"] == "task_1"
