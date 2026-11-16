from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3

import pytest

from engine_agent.agents.session.repository import SqliteSessionRepository
from engine_agent.platform.maintenance import StorageMaintenance, StorageSafetyError
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.run_manager import RunManager
from engine_agent.tooling.contracts import RunContext

NOW = datetime(2026, 7, 21, 12, 0, tzinfo=timezone.utc)


def _storage(tmp_path: Path):
    paths = RuntimePaths(tmp_path, tmp_path / "var" / "runtime")
    paths.ensure_layout()
    repository = SqliteSessionRepository(paths.state_db, runtime_root=paths.data_dir)
    manager = RunManager(paths, repository)
    maintenance = StorageMaintenance(paths, repository, run_manager=manager, now=lambda: NOW)
    return paths, repository, manager, maintenance


def _save_run(
    paths: RuntimePaths,
    repository: SqliteSessionRepository,
    run_id: str,
    *,
    status: str = "running",
    finished_at: datetime | None = None,
    metadata: dict | None = None,
    attempt: int = 1,
    kind: str = "cfd",
    scheme_index: int = 1,
    design_version: int = 1,
    error: str | None = None,
) -> RunContext:
    root = paths.run_dir(run_id)
    for area in ("input", "work", "result", "logs"):
        (root / area).mkdir(parents=True, exist_ok=True)
    repository.save_run(
        run_id=run_id,
        session_id="session-maintenance",
        execution_id="exec-maintenance",
        design_task_id="task_20260721_120000",
        scheme_index=scheme_index,
        design_version=design_version,
        attempt=attempt,
        kind=kind,
        status=status,
        error=error,
        input_path=(root / "input").relative_to(paths.data_dir),
        work_path=(root / "work").relative_to(paths.data_dir),
        result_path=(root / "result").relative_to(paths.data_dir),
        logs_path=(root / "logs").relative_to(paths.data_dir),
        started_at=NOW - timedelta(days=10),
        finished_at=finished_at,
        metadata=metadata,
    )
    return RunContext(
        run_id=run_id,
        design_task_id="task_20260721_120000",
        scheme_index=scheme_index,
        design_version=design_version,
        attempt=attempt,
    )


def _age(path: Path, age: timedelta) -> None:
    timestamp = (NOW - age).timestamp()
    os.utime(path, (timestamp, timestamp))


def test_inspect_reports_database_retention_drift_and_orphan_directories(tmp_path):
    paths, repository, manager, maintenance = _storage(tmp_path)
    context = _save_run(paths, repository, "r_0000000000000001")
    result = paths.run_dir(context.run_id, "result", "answer.csv")
    result.write_bytes(b"abc")
    manager.register_existing(
        result,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=context,
        role="result",
        kind="cfd",
        retention="successful_result",
    )
    repository.save_artifact(
        artifact_id="a_0000000000000002",
        session_id="session-maintenance",
        execution_id="exec-maintenance",
        run_id=context.run_id,
        design_task_id=context.design_task_id,
        scheme_index=1,
        design_version=1,
        kind="log",
        role="log",
        name="missing.log",
        relative_path=f"runs/{context.run_id}/logs/missing.log",
        size_bytes=9,
        sha256="0" * 64,
        status="ready",
        retention_class="diagnostic",
    )
    paths.run_dir("r_0000000000000009").mkdir()
    paths.design_dir("d_0000000000000009").mkdir()

    report = maintenance.inspect()

    assert report["database"]["table_counts"]["runs"] == 1
    assert report["database"]["status_counts"]["runs"] == {"running": 1}
    assert report["retention_bytes"] == {"successful_result": 3}
    assert report["retention_declared_bytes"]["diagnostic"] == 9
    assert [item["artifact_id"] for item in report["missing_files"]] == ["a_0000000000000002"]
    assert report["unregistered_directories"] == {
        "runs": ["runs/r_0000000000000009"],
        "designs": ["designs/d_0000000000000009"],
    }


def test_published_bundle_and_child_manifests_count_each_byte_once(tmp_path):
    paths, repository, manager, maintenance = _storage(tmp_path)
    context = _save_run(paths, repository, "r_0000000000000011")
    bundle = context.work_path(paths, "bundle")
    (bundle / "flow").mkdir(parents=True)
    payload_bytes = 1024 * 1024
    (bundle / "flow" / "answer.res").write_bytes(b"x" * payload_bytes)
    records = manager.publish_from_work(
        context,
        bundle,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        kind="cfd",
        logical_directories={"flow": "flow_directory"},
    )
    assert len(records) == 3  # 主目录、逻辑目录、可下载文件都仍保持登记。
    file_record = next(item for item in records if not item.is_directory)
    manager.register_existing(
        paths.data_dir / file_record.relative_path,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=context,
        role="result",
        kind="download_alias",
        retention="diagnostic",
    )

    summary = repository.get_session_summary("session-maintenance")
    assert summary["artifact_bytes"] == summary["total_artifact_bytes"] == payload_bytes
    assert repository.get_session_metadata("session-maintenance")["artifact_bytes"] == payload_bytes
    report = maintenance.inspect()
    assert report["retention_bytes"] == report["retention_declared_bytes"] == {
        "successful_result": payload_bytes
    }

    repository.save_artifact(
        artifact_id="a_0000000000000011",
        session_id="session-maintenance",
        execution_id="exec-maintenance",
        role="log",
        kind="missing_log",
        name="missing.log",
        relative_path=f"runs/{context.run_id}/logs/missing.log",
        size_bytes=7,
        status="missing",
        retention_class="diagnostic",
    )
    report = maintenance.inspect()
    assert report["retention_bytes"] == {"successful_result": payload_bytes}
    assert report["retention_declared_bytes"] == {
        "successful_result": payload_bytes, "diagnostic": 7
    }
    assert repository.get_session_summary("session-maintenance")["total_artifact_bytes"] == payload_bytes + 7


class _CrashBeforeSqliteCommit:
    def __enter__(self):
        raise RuntimeError("simulated power loss before SQLite commit")

    def __exit__(self, *_args):
        return False


def test_reconcile_recovers_only_marker_verified_result_and_is_idempotent(tmp_path, monkeypatch):
    paths, repository, manager, maintenance = _storage(tmp_path)
    context = _save_run(paths, repository, "r_0000000000000010")
    published = paths.run_dir(context.run_id, "work", "published")
    published.mkdir()
    (published / "answer.res").write_bytes(b"committed-before-sqlite")
    (published / "solver.log").write_text("complete", encoding="utf-8")
    (published / "solver.out").write_text("CFD Solver finished", encoding="utf-8")
    (published / "notes.txt").write_text("not a key result", encoding="utf-8")
    staged_path = paths.run_dir(context.run_id, "input", "presentation.csv")
    staged_path.write_text("staged", encoding="utf-8")
    staged = manager.register_existing(
        staged_path,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=context,
        role="result",
        kind="presentation",
        retention="successful_result",
        status="staged",
    )
    repository.save_artifact(
        artifact_id="a_0000000000000010",
        session_id="session-maintenance",
        execution_id="exec-maintenance",
        run_id=context.run_id,
        design_task_id=context.design_task_id,
        scheme_index=1,
        design_version=1,
        kind="log",
        role="log",
        name="gone.log",
        relative_path=f"runs/{context.run_id}/logs/gone.log",
        size_bytes=1,
        sha256="0" * 64,
        status="ready",
        retention_class="diagnostic",
    )

    with monkeypatch.context() as context_patch:
        context_patch.setattr(
            repository,
            "unit_of_work",
            lambda: _CrashBeforeSqliteCommit(),
        )
        with pytest.raises(RuntimeError, match="power loss"):
            manager.publish_from_work(
                context,
                published,
                session_id="session-maintenance",
                turn_id=None,
                execution_id="exec-maintenance",
                kind="cfd",
                include_all_files=False,
                explicit_files={"notes.txt": "notes"},
                domain_status="partial",
            )

    marker = manager.completion_marker_path(context.run_id)
    lock = manager.publication_lock_path(context.run_id)
    assert marker.is_file() and lock.is_file()
    assert json.loads(marker.read_text(encoding="utf-8"))["domain_status"] == "partial"
    assert repository.get_run(context.run_id)["status"] == "running"

    first = maintenance.reconcile()

    assert first["recovered_runs"] == [context.run_id]
    assert first["marked_missing"] == ["a_0000000000000010"]
    assert len(first["registered_artifacts"]) == 5
    recovered_run = repository.get_run(context.run_id)
    assert recovered_run["status"] == "recovered"
    assert recovered_run["metadata"]["domain_status"] == "partial"
    assert recovered_run["metadata"]["publication_status"] == "recovered"
    terminal_event = repository.list_run_events(context.run_id)[-1]
    assert terminal_event["status"] == "partial"
    assert terminal_event["detail"]["publication_status"] == "recovered"
    assert repository.get_artifact("a_0000000000000010")["status"] == "missing"
    assert repository.get_artifact(staged.artifact_id)["status"] == "ready"
    recovered = repository.list_artifacts(run_id=context.run_id)
    recovered_paths = {item["relative_path"] for item in recovered}
    assert any(path.endswith("result/published") for path in recovered_paths)
    assert any(path.endswith("published/answer.res") for path in recovered_paths)
    assert any(path.endswith("published/solver.log") for path in recovered_paths)
    assert any(path.endswith("published/solver.out") for path in recovered_paths)
    assert any(path.endswith("published/notes.txt") for path in recovered_paths)
    assert not lock.exists()

    second = maintenance.reconcile()
    assert second == {
        "operation": "reconcile",
        "marked_missing": [],
        "registered_artifacts": [],
        "recovered_runs": [],
        "changed": 0,
    }


def test_reconcile_leaves_unmarked_or_checksum_failed_results_running(tmp_path, monkeypatch):
    paths, repository, manager, maintenance = _storage(tmp_path)
    unmarked = _save_run(paths, repository, "r_0000000000000011")
    paths.run_dir(unmarked.run_id, "result", "orphan.res").write_bytes(b"orphan")

    tampered = _save_run(paths, repository, "r_0000000000000012", attempt=2)
    source = paths.run_dir(tampered.run_id, "work", "answer.res")
    source.write_bytes(b"verified-at-publication")
    with monkeypatch.context() as context_patch:
        context_patch.setattr(
            repository,
            "unit_of_work",
            lambda: _CrashBeforeSqliteCommit(),
        )
        with pytest.raises(RuntimeError, match="power loss"):
            manager.publish_from_work(
                tampered,
                source,
                session_id="session-maintenance",
                turn_id=None,
                execution_id="exec-maintenance",
                kind="cfd",
            )
    paths.run_dir(tampered.run_id, "result", "answer.res").write_bytes(b"tampered")

    report = maintenance.reconcile()

    assert report["recovered_runs"] == []
    assert repository.get_run(unmarked.run_id)["status"] == "running"
    assert repository.get_run(tampered.run_id)["status"] == "running"
    assert repository.list_artifacts(run_id=unmarked.run_id) == []
    assert repository.list_artifacts(run_id=tampered.run_id) == []


def test_visualization_recovery_is_transactional_and_idempotent(tmp_path):
    paths, repository, manager, _maintenance = _storage(tmp_path)
    sources = []
    for run_id, kind in (
        ("r_0000000000000013", "structural"),
        ("r_0000000000000014", "cfd"),
    ):
        context = _save_run(
            paths,
            repository,
            run_id,
            status="failed",
            kind=kind,
            scheme_index=4,
            design_version=2,
            error=f"{kind} atomic publication failed",
        )
        folder = context.input_path(paths, "presentation", kind)
        folder.mkdir(parents=True)
        if kind == "cfd":
            (folder / "0.5_flow.csv").write_text("x,y\n1,2\n", encoding="utf-8")
            (folder / "performance.txt").write_text("ok", encoding="utf-8")
        else:
            (folder / "tecplot.plt").write_bytes(b"plot")
        artifact = manager.register_existing(
            folder,
            session_id="session-maintenance",
            turn_id=None,
            execution_id="exec-maintenance",
            run_context=context,
            role="result",
            kind=kind,
            retention="successful_result",
            status="staged",
        )
        sources.append((context, artifact))

    viewer_calls = []

    def launch_viewer(**kwargs):
        assert repository.get_artifact(kwargs["artifact_id"])["status"] == "ready"
        viewer_calls.append(dict(kwargs))
        return True

    maintenance = StorageMaintenance(
        paths,
        repository,
        run_manager=manager,
        viewer_launcher=launch_viewer,
        viewer_port=9000,
        now=lambda: NOW,
    )
    source_ids = [context.run_id for context, _artifact in sources]

    dry_run = maintenance.recover_visualizations(
        session_id="session-maintenance",
        run_ids=source_ids,
    )
    assert dry_run["dry_run"] is True
    assert [item["action"] for item in dry_run["items"]] == [
        "copy_and_publish",
        "copy_and_publish",
    ]
    assert [item["source_mode"] for item in dry_run["items"]] == [
        "legacy_artifact",
        "legacy_artifact",
    ]
    assert [item["source_artifact_id"] for item in dry_run["items"]] == [
        artifact.artifact_id for _context, artifact in sources
    ]
    assert not any(
        (run.get("metadata") or {}).get("presentation_recovery")
        for run in repository.list_runs(session_id="session-maintenance")
    )

    first = maintenance.recover_visualizations(
        session_id="session-maintenance",
        run_ids=source_ids,
        apply=True,
    )
    first_ids = {
        item["source_run_id"]: (item["recovery_run_id"], item["artifact_id"])
        for item in first["items"]
    }
    assert [item["action"] for item in first["items"]] == ["published", "published"]
    assert all(item["presentation"]["viewer_status"] == "ready" for item in first["items"])
    assert len(viewer_calls) == 2
    first_event_counts = {
        recovery_run_id: len(repository.list_run_events(recovery_run_id))
        for recovery_run_id, _artifact_id in first_ids.values()
    }

    second = maintenance.recover_visualizations(
        session_id="session-maintenance",
        run_ids=source_ids,
        apply=True,
    )
    assert [item["action"] for item in second["items"]] == ["reused", "reused"]
    assert {
        item["source_run_id"]: (item["recovery_run_id"], item["artifact_id"])
        for item in second["items"]
    } == first_ids
    assert {
        recovery_run_id: len(repository.list_run_events(recovery_run_id))
        for recovery_run_id, _artifact_id in first_ids.values()
    } == first_event_counts
    recovery_runs = [
        run
        for run in repository.list_runs(session_id="session-maintenance")
        if (run.get("metadata") or {}).get("presentation_recovery")
    ]
    assert len(recovery_runs) == 2
    assert all(run["status"] == "succeeded" for run in recovery_runs)
    for source_context, source_artifact in sources:
        source_run = repository.get_run(source_context.run_id)
        assert source_run["status"] == "failed"
        assert repository.get_artifact(source_artifact.artifact_id)["status"] == "staged"


def test_prune_is_dry_run_then_applies_all_retention_classes(tmp_path):
    paths, repository, manager, maintenance = _storage(tmp_path)
    success = _save_run(
        paths,
        repository,
        "r_0000000000000020",
        status="succeeded",
        finished_at=NOW - timedelta(hours=25),
    )
    work = paths.run_dir(success.run_id, "work")
    (work / "temporary.bin").write_bytes(b"work")
    result = paths.run_dir(success.run_id, "result", "bundle")
    result.mkdir()
    (result / "durable.res").write_bytes(b"result")
    manager.register_existing(
        result,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=success,
        role="result",
        kind="cfd",
        retention="successful_result",
    )
    recent = _save_run(
        paths,
        repository,
        "r_0000000000000022",
        status="succeeded",
        finished_at=NOW - timedelta(hours=23),
        attempt=3,
    )
    recent_work = paths.run_dir(recent.run_id, "work")
    (recent_work / "keep.bin").write_bytes(b"keep")
    recent_result = paths.run_dir(recent.run_id, "result", "bundle")
    recent_result.mkdir()
    (recent_result / "durable.res").write_bytes(b"recent")
    manager.register_existing(
        recent_result,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=recent,
        role="result",
        kind="cfd",
        retention="successful_result",
    )
    failed = _save_run(
        paths,
        repository,
        "r_0000000000000021",
        status="failed",
        finished_at=NOW - timedelta(days=8),
        attempt=2,
    )
    (paths.run_dir(failed.run_id, "work") / "failed.bin").write_bytes(b"failed")
    scene = paths.scenes_dir / "old.html"
    scene.write_text("scene", encoding="utf-8")
    diagnostic = paths.diagnostics_dir / "old.log"
    diagnostic.write_text("diagnostic", encoding="utf-8")
    trash = paths.trash_dir / "old-session"
    trash.mkdir()
    (trash / "data.bin").write_bytes(b"trash")
    _age(scene, timedelta(minutes=16))
    _age(diagnostic, timedelta(days=31))
    _age(trash, timedelta(days=8))

    planned = maintenance.prune()

    categories = {item["category"] for item in planned["candidates"]}
    assert categories == {
        "diagnostics_expired",
        "scene_expired",
        "successful_work",
        "terminal_run",
        "trash_expired",
    }
    assert planned["dry_run"] is True
    assert work.exists() and scene.exists() and result.exists()
    assert recent_work.exists()

    applied = maintenance.prune(apply=True)
    assert applied["dry_run"] is False
    assert not work.exists()
    assert not paths.run_dir(failed.run_id).exists()
    assert not scene.exists() and not diagnostic.exists() and not trash.exists()
    assert (result / "durable.res").read_bytes() == b"result"
    assert recent_work.exists()


def test_prune_requires_checksum_verified_result_before_removing_success_work(tmp_path):
    paths, repository, _, maintenance = _storage(tmp_path)
    context = _save_run(
        paths,
        repository,
        "r_0000000000000030",
        status="succeeded",
        finished_at=NOW - timedelta(days=2),
    )
    work = paths.run_dir(context.run_id, "work")
    (work / "keep.bin").write_bytes(b"keep")
    result = paths.run_dir(context.run_id, "result", "bundle")
    result.mkdir()
    bad = result / "bad.res"
    bad.write_bytes(b"original")
    good = result / "summary.txt"
    good.write_bytes(b"verified-child")
    manager = RunManager(paths, repository)
    manager.register_existing(
        result,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=context,
        role="result",
        kind="cfd",
        retention="successful_result",
    )
    manager.register_existing(
        good,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=context,
        role="result",
        kind="summary",
        retention="successful_result",
    )
    bad.write_bytes(b"tampered")

    report = maintenance.prune(apply=True)

    assert not any(item["category"] == "successful_work" for item in report["candidates"])
    assert work.exists() and result.exists()


@pytest.mark.parametrize("expired_status", ["failed", "cancelled", "interrupted"])
def test_failed_run_staged_artifacts_do_not_block_seven_day_prune(tmp_path, expired_status):
    paths, repository, manager, maintenance = _storage(tmp_path)
    expired = _save_run(
        paths,
        repository,
        "r_0000000000000032",
        status=expired_status,
        finished_at=NOW - timedelta(days=7, seconds=1),
        attempt=4,
    )
    staged_inside = paths.run_dir(expired.run_id, "input", "presentation.csv")
    staged_inside.write_text("staged", encoding="utf-8")
    inside_record = manager.register_existing(
        staged_inside,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=expired,
        role="result",
        kind="presentation",
        retention="successful_result",
        status="staged",
    )
    staged_external = paths.design_dir("d_0000000000000032") / "scheme_0001" / "v0001"
    staged_external.mkdir(parents=True)
    (staged_external / "scheme.csv").write_text("design", encoding="utf-8")
    external_record = manager.register_existing(
        staged_external,
        session_id="session-maintenance",
        turn_id=None,
        execution_id="exec-maintenance",
        run_context=expired,
        role="result",
        kind="design_version",
        retention="successful_result",
        status="staged",
    )
    fresh = _save_run(
        paths,
        repository,
        "r_0000000000000033",
        status="interrupted",
        finished_at=NOW - timedelta(days=6, hours=23),
        attempt=5,
    )
    (paths.run_dir(fresh.run_id, "work") / "keep.bin").write_bytes(b"keep")

    planned = maintenance.prune()
    terminal_ids = {
        item.get("run_id") for item in planned["candidates"] if item["category"] == "terminal_run"
    }
    assert expired.run_id in terminal_ids
    assert fresh.run_id not in terminal_ids

    maintenance.prune(apply=True)
    assert not paths.run_dir(expired.run_id).exists()
    assert paths.run_dir(fresh.run_id).exists()
    assert repository.get_artifact(inside_record.artifact_id)["status"] == "missing"
    assert repository.get_artifact(external_record.artifact_id)["status"] == "abandoned"
    assert staged_external.exists()


def test_prune_skips_terminal_runs_with_solver_metadata(tmp_path):
    paths, repository, _, maintenance = _storage(tmp_path)
    context = _save_run(
        paths,
        repository,
        "r_0000000000000031",
        status="failed",
        finished_at=NOW - timedelta(days=8),
        metadata={
            "solver_active": False,
            "solver_pid": 4321,
            "solver_executable": "solver.exe",
        },
    )
    (paths.run_dir(context.run_id, "work") / "case.bin").write_bytes(b"case")

    report = maintenance.prune(apply=True)

    assert not any(
        item["category"] == "terminal_run" and item.get("run_id") == context.run_id
        for item in report["candidates"]
    )
    assert report["skipped"] == [
        {
            "run_id": context.run_id,
            "path": f"runs/{context.run_id}",
            "reason": (
                "solver_metadata_requires_manual_inactive_confirmation:"
                "solver_active,solver_executable,solver_pid"
            ),
        }
    ]
    assert paths.run_dir(context.run_id).exists()


def test_scene_limit_keeps_only_the_newest_64(tmp_path):
    paths, _, _, maintenance = _storage(tmp_path)
    for index in range(66):
        scene = paths.scenes_dir / f"scene-{index:02}.html"
        scene.write_text(str(index), encoding="utf-8")
        _age(scene, timedelta(minutes=1, seconds=index))

    report = maintenance.prune()

    limited = [item for item in report["candidates"] if item["category"] == "scene_limit"]
    assert [item["path"] for item in limited] == [
        "cache/scenes/scene-64.html",
        "cache/scenes/scene-65.html",
    ]


def test_registered_trash_uses_database_trashed_at_instead_of_mtime(tmp_path):
    paths, repository, _, maintenance = _storage(tmp_path)
    session_id = "session-fresh-trash"
    repository.begin_turn(session_id, "turn_fresh_trash")
    repository.trash_session(session_id)
    with sqlite3.connect(paths.state_db) as connection:
        connection.execute(
            "UPDATE sessions SET trashed_at = ? WHERE session_id = ?",
            (NOW.isoformat(), session_id),
        )
    trash = paths.trash_dir / session_id
    trash.mkdir()
    (trash / "data.bin").write_bytes(b"trash")
    _age(trash, timedelta(days=30))

    report = maintenance.prune(apply=True)

    assert not any(item["path"] == f"trash/{session_id}" for item in report["candidates"])
    assert trash.exists()
    assert session_id not in report["purge_sessions"]


def test_expired_database_trash_is_removed_and_purged_even_with_fresh_mtime(tmp_path):
    paths, repository, _, maintenance = _storage(tmp_path)
    session_id = "session-expired-trash"
    repository.begin_turn(session_id, "turn_expired_trash")
    repository.trash_session(session_id)
    with sqlite3.connect(paths.state_db) as connection:
        connection.execute(
            "UPDATE sessions SET trashed_at = ? WHERE session_id = ?",
            ((NOW - timedelta(days=8)).isoformat(), session_id),
        )
    trash = paths.trash_dir / session_id
    trash.mkdir()
    (trash / "data.bin").write_bytes(b"trash")
    _age(trash, timedelta())

    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.sqlite import SqliteSaver

    config = {"configurable": {"thread_id": session_id, "checkpoint_ns": ""}}
    with SqliteSaver.from_conn_string(str(paths.graph_state_db)) as saver:
        saver.put(config, empty_checkpoint(), {"source": "input", "step": 0}, {})

    dry_run = maintenance.prune()
    assert dry_run["purged_sessions"] == []
    with SqliteSaver.from_conn_string(str(paths.graph_state_db)) as saver:
        assert saver.get_tuple(config) is not None

    report = maintenance.prune(apply=True)

    assert any(item["path"] == f"trash/{session_id}" for item in report["candidates"])
    assert report["purged_sessions"] == [session_id]
    assert not trash.exists()
    assert session_id not in {
        item["session_id"]
        for item in repository.list_sessions(include_archived=True, include_trashed=True)
    }
    with SqliteSaver.from_conn_string(str(paths.graph_state_db)) as saver:
        assert saver.get_tuple(config) is None


def test_prune_keeps_registered_trash_when_native_checkpoint_cleanup_fails(tmp_path):
    paths, repository, _, maintenance = _storage(tmp_path)
    session_id = "expired-graph-failure"
    repository.begin_turn(session_id, "turn_graph_failure")
    repository.trash_session(session_id)
    with sqlite3.connect(paths.state_db) as connection:
        connection.execute(
            "UPDATE sessions SET trashed_at = ? WHERE session_id = ?",
            ((NOW - timedelta(days=8)).isoformat(), session_id),
        )
    trash = paths.trash_dir / session_id
    trash.mkdir()
    (trash / "data.bin").write_bytes(b"keep until graph cleanup succeeds")
    paths.graph_state_db.write_bytes(b"invalid sqlite database")

    with pytest.raises(sqlite3.DatabaseError):
        maintenance.prune(apply=True)

    assert (trash / "data.bin").is_file()
    assert repository.get_session_metadata(session_id)["status"] == "trashed"


def test_maintenance_refuses_assets_as_runtime_root(tmp_path):
    paths = RuntimePaths(tmp_path, tmp_path / "var" / "assets")
    paths.ensure_layout()
    repository = SqliteSessionRepository(paths.state_db, runtime_root=paths.data_dir)

    with pytest.raises(StorageSafetyError, match="assets"):
        StorageMaintenance(paths, repository).inspect()


def test_maintenance_refuses_symlink_or_reparse_entries(tmp_path):
    paths, _, _, maintenance = _storage(tmp_path)
    target = tmp_path / "outside.txt"
    target.write_text("outside", encoding="utf-8")
    link = paths.scenes_dir / "linked.html"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this Windows account cannot create symlinks")

    with pytest.raises(StorageSafetyError, match="symlink/reparse"):
        maintenance.prune()
