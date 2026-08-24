from pathlib import Path

import pytest

from engine_agent.agents.session import SqliteSessionRepository
from engine_agent.platform.artifacts import ArtifactCategory, RuntimeArtifactStore
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.run_manager import RunManager


def _store(tmp_path):
    runtime = RuntimePaths(tmp_path, tmp_path / 'var' / 'runtime')
    runtime.ensure_layout()
    repository = SqliteSessionRepository(
        runtime.state_db,
        runtime_root=runtime.data_dir,
    )
    manager = RunManager(runtime, repository)
    geometry_root = runtime.data_dir / 'components' / 'compressor' / 'geometry_generate'
    store = RuntimeArtifactStore(
        runtime,
        repository,
        manager,
        component_categories={'geometry': ArtifactCategory(geometry_root)},
    )
    return store, runtime, repository


def test_publish_creates_immutable_run_and_manifest_url(tmp_path):
    store, runtime, repository = _store(tmp_path)
    source = tmp_path / 'result image.png'
    source.write_bytes(b'image-v1')
    repository.begin_turn('session_1', 'turn_1')
    repository.begin_turn('session_1', 'turn_2')

    first_url = store.publish(
        source,
        session_id='session_1',
        execution_id='execution_1',
        turn_id='turn_1',
        category='images',
    )
    source.write_bytes(b'image-v2')
    second_url = store.publish(
        source,
        session_id='session_1',
        execution_id='execution_2',
        turn_id='turn_2',
        category='images',
    )

    assert first_url.startswith('/api/artifacts/a_')
    assert second_url.startswith('/api/artifacts/a_')
    assert first_url != second_url
    artifacts = repository.list_artifacts(session_id='session_1')
    assert len(artifacts) == 2
    first_path = runtime.data_dir / artifacts[0]['relative_path']
    second_path = runtime.data_dir / artifacts[1]['relative_path']
    assert first_path.read_bytes() == b'image-v1'
    assert second_path.read_bytes() == b'image-v2'
    assert artifacts[0]['run_id'] != artifacts[1]['run_id']
    assert all(item['retention_class'] == 'successful_result' for item in artifacts)


def test_runtime_source_is_still_registered_in_manifest(tmp_path):
    store, runtime, repository = _store(tmp_path)
    source = runtime.cache_dir / 'already-runtime.json'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('{}', encoding='utf-8')
    repository.begin_turn('session_1', 'turn_1')

    url = store.publish(
        source,
        session_id='session_1',
        execution_id='execution_1',
        turn_id='turn_1',
        category='geometry',
    )

    artifact_id = url.rsplit('/', 1)[-1]
    record = repository.get_artifact(artifact_id)
    assert record is not None
    assert record['relative_path'].startswith('runs/r_')
    assert (runtime.data_dir / record['relative_path']).read_text(encoding='utf-8') == '{}'
    assert source.is_file()


def test_register_existing_directory_creates_logical_artifact(tmp_path):
    store, runtime, repository = _store(tmp_path)
    directory = runtime.runs_dir / 'r_0000000000000001' / 'external-result'
    directory.mkdir(parents=True)
    (directory / 'flow.csv').write_text('x', encoding='utf-8')
    repository.begin_turn('session_1', 'turn_1')

    record = store.register_existing(
        directory,
        session_id='session_1',
        execution_id='execution_1',
        turn_id='turn_1',
        role='result',
        kind='cfd',
    )

    stored = repository.get_artifact(record.artifact_id)
    assert stored is not None
    assert stored['is_directory'] is True
    assert stored['size_bytes'] == 1
    assert stored['relative_path'] == 'runs/r_0000000000000001/external-result'


def test_publish_rejects_traversal_symlink_and_invalid_identity(tmp_path):
    store, _runtime, _repository = _store(tmp_path)
    source = tmp_path / 'source.txt'
    source.write_text('first', encoding='utf-8')

    with pytest.raises(ValueError, match='session_id'):
        store.publish(
            source,
            session_id='../escape',
            execution_id='execution_1',
            category='images',
        )
    with pytest.raises(ValueError, match='name'):
        store.publish(
            source,
            session_id='session_1',
            execution_id='execution_1',
            category='images',
            name='../escape.txt',
        )

    link = tmp_path / 'linked.txt'
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        return
    with pytest.raises(ValueError, match='non-symlink'):
        store.publish(
            link,
            session_id='session_1',
            execution_id='execution_1',
            category='images',
        )
