from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sqlite3

import pytest

from engine_agent.agents.session.repository import SqliteSessionRepository
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform import run_manager as run_manager_module
from engine_agent.platform.run_manager import (
    PublicationMoveError,
    RunManager,
    RunStateError,
)


def _run_manager(tmp_path: Path, *, kind: str = "cfd"):
    paths = RuntimePaths(tmp_path, tmp_path / "var" / "runtime")
    paths.ensure_layout()
    repository = SqliteSessionRepository(paths.state_db, runtime_root=paths.data_dir)
    repository.begin_turn("session-run-manager", "turn_0001")
    manager = RunManager(paths, repository)
    context = manager.start(
        session_id="session-run-manager",
        turn_id="turn_0001",
        execution_id="exec_0001",
        design_task_id="task_20260721_120000",
        scheme_index=1,
        design_version=1,
        kind=kind,
    )
    return paths, repository, manager, context


def _publish(manager: RunManager, context, source: Path):
    return manager.publish_from_work(
        context,
        source,
        session_id="session-run-manager",
        turn_id="turn_0001",
        execution_id="exec_0001",
        kind="cfd",
    )


def test_publish_commits_marker_manifest_and_prevents_second_publication(tmp_path):
    paths, repository, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "bundle")
    source.mkdir()
    (source / "answer.res").write_bytes(b"result")
    (source / "solver.log").write_text("complete", encoding="utf-8")
    (source / "notes.txt").write_text("not registered separately", encoding="utf-8")

    records = _publish(manager, context, source)

    assert repository.get_run(context.run_id)["status"] == "succeeded"
    assert len(records) == 3
    assert {record.role for record in records} == {"result", "log"}
    assert all(manager.verify_artifact_record(record.to_record()).exists() for record in records)
    marker_path = manager.completion_marker_path(context.run_id)
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["run_id"] == context.run_id
    assert marker["result_relative_path"].endswith("/result/bundle")
    assert marker["size_bytes"] == records[0].size_bytes
    assert marker["sha256"] == records[0].sha256
    assert not manager.publication_lock_path(context.run_id).exists()
    assert list(marker_path.parent.glob(".completion.*.tmp")) == []

    second = paths.run_dir(context.run_id, "work", "second.res")
    second.write_bytes(b"second")
    with pytest.raises(RunStateError, match="completion marker|must be running"):
        _publish(manager, context, second)
    assert second.read_bytes() == b"second"


def _permission_error(winerror: int) -> PermissionError:
    error = PermissionError(f"simulated WinError {winerror}")
    error.winerror = winerror
    return error


def test_publish_retries_transient_windows_directory_move(tmp_path, monkeypatch):
    paths, repository, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "bundle")
    source.mkdir()
    (source / "answer.res").write_bytes(b"result")
    original_replace = run_manager_module.os.replace
    attempts = 0
    sleeps = []

    def flaky_replace(raw_source, raw_destination):
        nonlocal attempts
        if Path(raw_source) == source:
            attempts += 1
            if attempts == 1:
                raise _permission_error(5)
            if attempts == 2:
                raise _permission_error(32)
        return original_replace(raw_source, raw_destination)

    monkeypatch.setattr(run_manager_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(run_manager_module.os, "replace", flaky_replace)
    monkeypatch.setattr(run_manager_module.time, "sleep", sleeps.append)

    records = _publish(manager, context, source)

    assert attempts == 3
    assert sleeps == [0.1, 0.2]
    assert records[0].relative_path.endswith("/result/bundle")
    retries = [
        event
        for event in repository.list_run_events(context.run_id)
        if event["event_type"] == "publication_retry"
    ]
    assert [event["detail"]["winerror"] for event in retries] == [5, 32]
    assert [event["detail"]["next_attempt"] for event in retries] == [2, 3]


def test_publish_exhausts_windows_retries_without_partial_result(tmp_path, monkeypatch):
    paths, repository, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "bundle")
    source.mkdir()
    (source / "answer.res").write_bytes(b"result")
    sleeps = []
    attempts = 0

    def blocked_replace(raw_source, raw_destination):
        nonlocal attempts
        if Path(raw_source) == source:
            attempts += 1
            raise _permission_error(5)
        raise AssertionError(f"unexpected replace: {raw_source} -> {raw_destination}")

    monkeypatch.setattr(run_manager_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(run_manager_module.os, "replace", blocked_replace)
    monkeypatch.setattr(run_manager_module.time, "sleep", sleeps.append)

    with pytest.raises(PublicationMoveError, match="after 6 attempts") as caught:
        _publish(manager, context, source)

    assert caught.value.winerror == 5
    assert caught.value.attempts == 6
    assert attempts == 6
    assert sleeps == [0.1, 0.2, 0.4, 0.8, 1.6]
    assert source.is_dir()
    assert list(context.result_dir(paths).iterdir()) == []
    assert not manager.publication_lock_path(context.run_id).exists()
    assert repository.get_run(context.run_id)["status"] == "running"


def test_publish_does_not_retry_nontransient_replace_error(tmp_path, monkeypatch):
    paths, _, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "bundle")
    source.mkdir()
    (source / "answer.res").write_bytes(b"result")
    sleeps = []
    attempts = 0

    def invalid_replace(raw_source, raw_destination):
        nonlocal attempts
        attempts += 1
        raise _permission_error(123)

    monkeypatch.setattr(run_manager_module, "_IS_WINDOWS", True)
    monkeypatch.setattr(run_manager_module.os, "replace", invalid_replace)
    monkeypatch.setattr(run_manager_module.time, "sleep", sleeps.append)

    with pytest.raises(PermissionError, match="WinError 123"):
        _publish(manager, context, source)

    assert attempts == 1
    assert sleeps == []
    assert source.is_dir()
    assert list(context.result_dir(paths).iterdir()) == []
    assert not manager.publication_lock_path(context.run_id).exists()


def test_publish_atomically_promotes_staged_and_registers_every_bundle_file(tmp_path):
    paths, repository, manager, context = _run_manager(tmp_path)
    staged_path = paths.run_dir(context.run_id, "input", "presentation", "flow.csv")
    staged_path.parent.mkdir(parents=True)
    staged_path.write_text("x,y\n1,2\n", encoding="utf-8")
    staged = manager.register_existing(
        staged_path,
        session_id="session-run-manager",
        turn_id="turn_0001",
        execution_id="exec_0001",
        run_context=context,
        role="result",
        kind="cfd_file",
        retention="successful_result",
        status="staged",
    )
    assert repository.get_artifact(staged.artifact_id)["status"] == "staged"

    source = paths.run_dir(context.run_id, "work", "bundle")
    source.mkdir()
    (source / "result.json").write_text("{}", encoding="utf-8")
    (source / "notes.txt").write_text("explicit output", encoding="utf-8")
    (source / "engineering" / "cfd").mkdir(parents=True)
    (source / "engineering" / "cfd" / "flow.dat").write_text("flow", encoding="utf-8")
    records = manager.publish_from_work(
        context,
        source,
        session_id="session-run-manager",
        turn_id="turn_0001",
        execution_id="exec_0001",
        kind="cfd",
        include_all_files=True,
        logical_directories={"engineering/cfd": "cfd"},
    )

    assert repository.get_run(context.run_id)["status"] == "succeeded"
    assert repository.get_artifact(staged.artifact_id)["status"] == "ready"
    assert {record.name for record in records} == {
        "bundle",
        "cfd",
        "flow.dat",
        "result.json",
        "notes.txt",
    }
    assert any(record.name == "cfd" and record.kind == "cfd" for record in records)
    marker = json.loads(manager.completion_marker_path(context.run_id).read_text("utf-8"))
    assert marker["include_all_files"] is True


def test_publish_registers_explicit_files_without_manifesting_junk_files(tmp_path):
    paths, repository, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "bundle")
    source.mkdir()
    (source / "result.json").write_text("{}", encoding="utf-8")
    (source / "summary.txt").write_text("summary", encoding="utf-8")
    for index in range(200):
        (source / f"temporary-{index:03}.tmp").write_text("junk", encoding="utf-8")

    records = manager.publish_from_work(
        context,
        source,
        session_id="session-run-manager",
        turn_id="turn_0001",
        execution_id="exec_0001",
        kind="cfd",
        include_key_files=True,
        include_all_files=False,
        explicit_files={
            "result.json": "cfd_result_json",
            "summary.txt": {"kind": "summary", "role": "result"},
        },
    )

    assert {record.name for record in records} == {"bundle", "result.json", "summary.txt"}
    assert len(repository.list_artifacts(run_id=context.run_id)) == 3
    assert all(not record.name.endswith(".tmp") for record in records)


def test_characteristic_publish_registers_solver_out_as_replayable_log(tmp_path):
    paths, repository, manager, context = _run_manager(
        tmp_path,
        kind="characteristic",
    )
    source = paths.run_dir(context.run_id, "work", "bundle")
    source.mkdir()
    (source / "result.json").write_text("{}", encoding="utf-8")
    (source / "point_6000.out").write_text("CFD Solver finished\n", encoding="utf-8")

    records = manager.publish_from_work(
        context,
        source,
        session_id="session-run-manager",
        turn_id="turn_0001",
        execution_id="exec_0001",
        kind="characteristic",
        include_key_files=True,
        include_all_files=False,
        explicit_files={"result.json": "characteristic_result_json"},
    )

    out_record = next(record for record in records if record.name == "point_6000.out")
    assert out_record.kind == "characteristic_file"
    assert out_record.role == "log"
    assert out_record.status == "ready"
    assert manager.verify_artifact_record(out_record.to_record()).is_file()
    assert repository.get_artifact(out_record.artifact_id)["run_id"] == context.run_id


def test_publish_rejects_identity_context_and_noncanonical_paths_before_move(tmp_path):
    paths, repository, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "answer.res")
    source.write_bytes(b"result")

    wrong_arguments = (
        {
            "session_id": "session-other",
            "turn_id": "turn_0001",
            "execution_id": "exec_0001",
        },
        {
            "session_id": "session-run-manager",
            "turn_id": "turn_other",
            "execution_id": "exec_0001",
        },
        {
            "session_id": "session-run-manager",
            "turn_id": "turn_0001",
            "execution_id": "exec_other",
        },
    )
    for arguments in wrong_arguments:
        with pytest.raises(RunStateError, match="identity mismatch"):
            manager.publish_from_work(context, source, kind="cfd", **arguments)
        assert source.exists()
        assert not manager.publication_lock_path(context.run_id).exists()

    wrong_context = replace(context, design_version=2)
    with pytest.raises(RunStateError, match="identity mismatch"):
        _publish(manager, wrong_context, source)
    assert source.exists()

    with sqlite3.connect(repository.database_path) as connection:
        connection.execute(
            "UPDATE runs SET work_path = result_path WHERE run_id = ?",
            (context.run_id,),
        )
    with pytest.raises(RunStateError, match="work_path is not canonical"):
        _publish(manager, context, source)
    assert source.exists()


def test_publish_rejects_preexisting_result_and_reparse_descendants(tmp_path):
    paths, _, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "answer.res")
    source.write_bytes(b"result")
    paths.run_dir(context.run_id, "result", "orphan.res").write_bytes(b"orphan")

    with pytest.raises(RunStateError, match="result directory is not empty"):
        _publish(manager, context, source)
    assert source.exists()

    paths2, _, manager2, context2 = _run_manager(tmp_path / "reparse")
    bundle = paths2.run_dir(context2.run_id, "work", "bundle")
    bundle.mkdir()
    target = tmp_path / "outside.txt"
    target.write_text("outside", encoding="utf-8")
    link = bundle / "linked.res"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this Windows account cannot create symlinks")
    with pytest.raises(ValueError, match="symlink/reparse"):
        _publish(manager2, context2, bundle)


def test_artifact_allowlist_blocks_state_trash_runtime_and_generic_cache(tmp_path):
    paths, _, manager, context = _run_manager(tmp_path)
    forbidden = [
        paths.data_dir,
        paths.state_db,
        paths.trash_dir / "deleted.bin",
        paths.cache_dir / "generic.bin",
    ]
    forbidden[2].write_bytes(b"trash")
    forbidden[3].write_bytes(b"cache")
    for path in forbidden:
        with pytest.raises(ValueError, match="artifact path must be below"):
            manager.describe_artifact(
                path,
                session_id="session-run-manager",
                turn_id="turn_0001",
                execution_id="exec_0001",
                run_context=context,
                role="result",
                kind="test",
                retention="successful_result",
            )

    scene = paths.scenes_dir / "exec_0001" / "scene.html"
    scene.parent.mkdir()
    scene.write_text("scene", encoding="utf-8")
    scene_record = manager.describe_artifact(
        scene,
        session_id="session-run-manager",
        turn_id="turn_0001",
        execution_id="exec_0001",
        run_context=None,
        role="cache",
        kind="scene",
        retention="scene",
    )
    assert manager.verify_artifact_record(scene_record.to_record()) == scene

    forged = scene_record.to_record()
    forged["relative_path"] = paths.state_db.relative_to(paths.data_dir).as_posix()
    with pytest.raises(ValueError, match="artifact path must be below"):
        manager.verify_artifact_record(forged)


def test_verify_artifact_record_rejects_content_drift(tmp_path):
    paths, _, manager, context = _run_manager(tmp_path)
    source = paths.run_dir(context.run_id, "work", "answer.res")
    source.write_bytes(b"original")
    record = _publish(manager, context, source)[0]
    destination = paths.data_dir / record.relative_path
    destination.write_bytes(b"tampered")

    with pytest.raises(ValueError, match="checksum or size"):
        manager.verify_artifact_record(record.to_record())


def test_retry_requires_unsuccessful_terminal_parent_and_allocates_next_attempt(tmp_path):
    _, repository, manager, parent = _run_manager(tmp_path)

    with pytest.raises(RunStateError, match="unsuccessful terminal"):
        manager.retry(
            parent.run_id,
            turn_id="turn_0001",
            execution_id="exec_retry_1",
        )

    manager.transition(parent.run_id, "failed")
    second = manager.retry(
        parent.run_id,
        turn_id="turn_0001",
        execution_id="exec_retry_2",
    )
    assert second.attempt == 2
    manager.transition(second.run_id, "failed")

    third = manager.retry(
        parent.run_id,
        turn_id="turn_0001",
        execution_id="exec_retry_3",
    )
    assert third.attempt == 3
    assert repository.get_run(third.run_id)["parent_run_id"] == parent.run_id

    manager.transition(third.run_id, "succeeded")
    with pytest.raises(RunStateError, match="unsuccessful terminal"):
        manager.retry(
            third.run_id,
            turn_id="turn_0001",
            execution_id="exec_retry_4",
        )


def test_resume_waiting_preserves_run_and_rejects_identity_mismatch(tmp_path):
    _, repository, manager, context = _run_manager(tmp_path)
    manager.transition(context.run_id, "waiting")

    with pytest.raises(RunStateError, match="identity mismatch"):
        manager.resume_waiting(
            context.run_id,
            session_id="session-run-manager",
            design_task_id=context.design_task_id,
            scheme_index=1,
            design_version=2,
            kind="cfd",
        )
    resumed = manager.resume_waiting(
        context.run_id,
        session_id="session-run-manager",
        design_task_id=context.design_task_id,
        scheme_index=1,
        design_version=1,
        kind="cfd",
    )
    assert resumed == context
    assert repository.get_run(context.run_id)["status"] == "running"


def test_rerun_after_success_allocates_new_attempt(tmp_path):
    _, repository, manager, context = _run_manager(tmp_path)
    manager.transition(context.run_id, "succeeded")
    rerun = manager.rerun(
        context.run_id,
        turn_id="turn_0001",
        execution_id="exec_rerun",
    )
    assert rerun.run_id != context.run_id
    assert rerun.attempt == 2
    assert rerun.parent_run_id == context.run_id
    assert repository.get_run(context.run_id)["status"] == "succeeded"
    assert repository.get_run(rerun.run_id)["status"] == "running"


def test_start_unique_attempt_conflict_leaves_no_orphan_run_directory(tmp_path):
    paths, _, manager, context = _run_manager(tmp_path)
    before = {path.name for path in paths.runs_dir.iterdir()}
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        manager.start(
            session_id="session-run-manager",
            turn_id="turn_0001",
            execution_id="exec_conflict",
            design_task_id=context.design_task_id,
            scheme_index=1,
            design_version=1,
            kind="cfd",
            attempt=1,
        )
    assert {path.name for path in paths.runs_dir.iterdir()} == before
