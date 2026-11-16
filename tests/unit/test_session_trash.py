import sqlite3

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.sqlite import SqliteSaver

from engine_agent.agents.session import SqliteSessionRepository
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.run_manager import RunManager
from engine_agent.platform.session_trash import SessionTrashError, SessionTrashManager
from engine_agent.platform.native_checkpoints import delete_native_thread


def _published_session(tmp_path):
    runtime = RuntimePaths(tmp_path, tmp_path / 'var' / 'runtime')
    runtime.ensure_layout()
    repository = SqliteSessionRepository(
        runtime.state_db,
        runtime_root=runtime.data_dir,
    )
    repository.begin_turn('session_1', 'turn_1')
    manager = RunManager(runtime, repository)
    context = manager.start(
        session_id='session_1',
        turn_id='turn_1',
        execution_id='execution_1',
        design_task_id='design_task_1',
        scheme_index=1,
        design_version=1,
        kind='cfd',
    )
    result = context.work_path(runtime, 'flow')
    result.mkdir()
    (result / 'flow.csv').write_text('flow', encoding='utf-8')
    records = manager.publish_from_work(
        context,
        result,
        session_id='session_1',
        turn_id='turn_1',
        execution_id='execution_1',
        kind='cfd',
    )
    return runtime, repository, context, records


def test_session_trash_moves_manifest_and_run_recoverably(tmp_path):
    runtime, repository, context, records = _published_session(tmp_path)
    assets = tmp_path / 'var' / 'assets'
    assets.mkdir(parents=True)
    sentinel = assets / 'keep.bin'
    sentinel.write_bytes(b'asset')
    manager = SessionTrashManager(runtime, repository)

    assert manager.trash('session_1') is True

    summary = repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    )[0]
    assert summary['status'] == 'trashed'
    assert summary['artifact_bytes'] == 0
    assert summary['total_artifact_bytes'] == 4
    artifact = repository.get_artifact(records[0].artifact_id)
    assert artifact['status'] == 'trashed'
    assert artifact['relative_path'].startswith('trash/session_1/runs/')
    assert not runtime.run_dir(context.run_id).exists()
    assert (runtime.data_dir / artifact['relative_path']).is_dir()
    assert sentinel.read_bytes() == b'asset'

    assert manager.untrash('session_1') is True

    restored_summary = repository.get_session_summary('session_1')
    assert restored_summary['artifact_bytes'] == restored_summary['total_artifact_bytes'] == 4

    restored = repository.get_artifact(records[0].artifact_id)
    assert restored['status'] == 'ready'
    assert restored['retention_class'] == 'successful_result'
    assert 'trash_previous_retention_class' not in restored['metadata']
    assert restored['relative_path'].startswith(f'runs/{context.run_id}/result/')
    assert runtime.run_dir(context.run_id).is_dir()
    assert (runtime.data_dir / restored['relative_path'] / 'flow.csv').read_text(
        encoding='utf-8'
    ) == 'flow'
    assert sentinel.read_bytes() == b'asset'


def test_session_trash_restores_archived_status(tmp_path):
    runtime, repository, _context, _records = _published_session(tmp_path)
    manager = SessionTrashManager(runtime, repository)
    assert repository.archive_session('session_1') is True

    manager.trash('session_1')
    manager.untrash('session_1')

    summaries = repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    )
    assert summaries[0]['status'] == 'archived'


def test_session_trash_purge_removes_exact_trash_and_database_cascade(tmp_path):
    runtime, repository, context, records = _published_session(tmp_path)
    assets = tmp_path / 'var' / 'assets'
    assets.mkdir(parents=True)
    sentinel = assets / 'keep.bin'
    sentinel.write_bytes(b'asset')
    manager = SessionTrashManager(runtime, repository)
    (runtime.run_dir(context.run_id) / 'logs' / 'unregistered.log').write_bytes(b'logs')
    manager.trash('session_1')
    summary = repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    )[0]
    actual_bytes = sum(
        path.stat().st_size
        for path in (runtime.trash_dir / 'session_1').rglob('*')
        if path.is_file()
    )
    assert actual_bytes > summary['total_artifact_bytes']

    result = manager.purge('session_1')

    assert result == {
        'session_id': 'session_1',
        'reclaimed_bytes': actual_bytes,
        'warning': '',
    }
    assert repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    ) == []
    assert repository.get_run(context.run_id) is None
    assert repository.get_artifact(records[0].artifact_id) is None
    assert not (runtime.trash_dir / 'session_1').exists()
    assert sentinel.read_bytes() == b'asset'


def test_purge_missing_trash_directory_reports_zero_bytes(tmp_path):
    runtime = RuntimePaths(tmp_path, tmp_path / 'var' / 'runtime')
    runtime.ensure_layout()
    repository = SqliteSessionRepository(runtime.state_db, runtime_root=runtime.data_dir)
    repository.save_artifact(
        artifact_id='a_0000000000000001', session_id='session_missing',
        execution_id='exec_missing', role='result', kind='missing', name='missing.csv',
        relative_path='runs/r_0000000000000001/result/missing.csv', size_bytes=1024,
    )
    manager = SessionTrashManager(runtime, repository)
    manager.trash('session_missing')
    assert repository.get_session_summary('session_missing')['total_artifact_bytes'] == 1024
    assert manager.purge('session_missing')['reclaimed_bytes'] == 0


def test_purge_cleanup_failure_keeps_warning_and_zero_reclaimed_bytes(tmp_path, monkeypatch):
    runtime, repository, _, _ = _published_session(tmp_path)
    manager = SessionTrashManager(runtime, repository)
    manager.trash('session_1')

    def fail_remove(_path):
        raise PermissionError('file still open')

    monkeypatch.setattr(manager, '_remove', fail_remove)
    result = manager.purge('session_1')
    assert result['reclaimed_bytes'] == 0
    assert 'PermissionError' in result['warning']
    assert repository.get_session_metadata('session_1') is None
    assert list(runtime.trash_dir.glob('.purging-*'))


def test_session_trash_purge_rejects_reparse_descendant_before_database_delete(
    tmp_path,
    monkeypatch,
):
    runtime, repository, _context, _records = _published_session(tmp_path)
    manager = SessionTrashManager(runtime, repository)
    manager.trash('session_1')
    suspicious = runtime.trash_dir / 'session_1' / 'suspicious'
    suspicious.write_text('do not traverse', encoding='utf-8')
    original = manager._is_reparse
    monkeypatch.setattr(
        manager,
        '_is_reparse',
        lambda path: path.name == 'suspicious' or original(path),
    )

    with pytest.raises(SessionTrashError, match='reparse'):
        manager.purge('session_1')

    summary = repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    )[0]
    assert summary['status'] == 'trashed'
    assert suspicious.is_file()


def _save_graph_state(saver, session_id, namespace=""):
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"messages": ["private design"]}
    config = saver.put(
        {"configurable": {"thread_id": session_id, "checkpoint_ns": namespace}},
        checkpoint,
        {"source": "input", "step": 0, "parents": {}},
        {},
    )
    saver.put_writes(config, [("messages", "tool result")], "tool-1")
    return config


def test_native_threads_survive_trash_restore_but_purge_removes_all_namespaces(tmp_path):
    runtime, repository, _, _ = _published_session(tmp_path)
    repository.save_run(run_id="task_background", session_id="session_1", kind="agent_task", status="waiting")
    manager = SessionTrashManager(runtime, repository)
    with SqliteSaver.from_conn_string(str(runtime.graph_state_db)) as saver:
        own = [_save_graph_state(saver, "session_1", ns) for ns in ("", "chief:child")]
        own.extend(_save_graph_state(saver, "task_background", ns) for ns in ("", "chief:child"))
        other = _save_graph_state(saver, "other_session")
        manager.trash("session_1")
        manager.untrash("session_1")
        assert all(saver.get_tuple(config) is not None for config in own)

        manager.trash("session_1")
        manager.purge("session_1")

        assert all(saver.get_tuple(config) is None for config in own)
        assert saver.get_tuple(other) is not None
        assert saver.conn.execute(
            "SELECT count(*) FROM writes WHERE thread_id = ?", ("session_1",)
        ).fetchone()[0] == 0
        assert saver.conn.execute(
            "SELECT count(*) FROM writes WHERE thread_id = ?", ("task_background",)
        ).fetchone()[0] == 0
        assert saver.conn.execute(
            "SELECT count(*) FROM writes WHERE thread_id = ?", ("other_session",)
        ).fetchone()[0] == 1
    delete_native_thread(runtime.graph_state_db, "session_1")  # 重试清理不需要模型。
    absent = runtime.state_dir / "absent.sqlite3"
    delete_native_thread(absent, "session_1")
    assert not absent.exists()


def test_native_checkpoint_failure_preserves_trashed_session_and_files(tmp_path):
    runtime, repository, _, _ = _published_session(tmp_path)
    manager = SessionTrashManager(runtime, repository)
    manager.trash("session_1")
    runtime.graph_state_db.write_bytes(b"invalid sqlite database")

    with pytest.raises(sqlite3.DatabaseError):
        manager.purge("session_1")

    assert repository.get_session_metadata("session_1")["status"] == "trashed"
    assert list((runtime.trash_dir / "session_1").rglob("flow.csv"))
    assert not list(runtime.trash_dir.glob(".purging-*"))


def test_business_purge_failure_can_retry_after_native_thread_was_deleted(tmp_path, monkeypatch):
    runtime, repository, _, _ = _published_session(tmp_path)
    manager = SessionTrashManager(runtime, repository)
    manager.trash("session_1")
    with SqliteSaver.from_conn_string(str(runtime.graph_state_db)) as saver:
        config = _save_graph_state(saver, "session_1")
        original = repository.purge_trashed_session
        monkeypatch.setattr(repository, "purge_trashed_session", lambda _session: False)
        with pytest.raises(SessionTrashError, match="rejected"):
            manager.purge("session_1")
        assert saver.get_tuple(config) is None
        assert (runtime.trash_dir / "session_1").is_dir()
        monkeypatch.setattr(repository, "purge_trashed_session", original)
        manager.purge("session_1")
    assert repository.get_session_metadata("session_1") is None
