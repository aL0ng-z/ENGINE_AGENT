import pytest

from engine_agent.agents.session import SqliteSessionRepository
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.run_manager import RunManager
from engine_agent.platform.session_trash import SessionTrashError, SessionTrashManager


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
    artifact = repository.get_artifact(records[0].artifact_id)
    assert artifact['status'] == 'trashed'
    assert artifact['relative_path'].startswith('trash/session_1/runs/')
    assert not runtime.run_dir(context.run_id).exists()
    assert (runtime.data_dir / artifact['relative_path']).is_dir()
    assert sentinel.read_bytes() == b'asset'

    assert manager.untrash('session_1') is True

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
    manager.trash('session_1')
    summary = repository.list_sessions(
        include_archived=True,
        include_trashed=True,
    )[0]

    result = manager.purge('session_1')

    assert result == {
        'session_id': 'session_1',
        'reclaimed_bytes': summary['total_artifact_bytes'],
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
