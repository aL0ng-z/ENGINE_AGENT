from __future__ import annotations

from importlib import import_module
import os
from pathlib import Path
import time

import pytest

from engine_agent.agents.session import ConversationMemory, SqliteSessionRepository
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.platform.public_payload import PUBLIC_PATH_REDACTION
from engine_agent.platform.run_manager import RunManager

viewer_module = import_module("engine_agent.viewer.app")


class FakeProcessor:
    folder_path = "C:/server/secret/source"
    height_keys = ["0.5"]
    scalar_variables = ["Pressure"]
    performance_data = {}
    stress_stats = {}
    default_height = "0.5"
    default_variable = "Pressure"
    meshes = {"0.5": object()}

    @staticmethod
    def export_html(filepath, _settings):
        Path(filepath).write_text("<html>scene ready</html>", encoding="utf-8")


class RecordRepository:
    def __init__(self, record):
        self.record = record

    def get_artifact(self, _artifact_id):
        return dict(self.record) if self.record is not None else None


def _settings(tmp_path: Path, name: str = "runtime") -> Settings:
    return Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": str(tmp_path / name)},
        project_root=tmp_path,
        warn_legacy=False,
    )


def _runtime(
    tmp_path: Path,
    *,
    name: str = "runtime",
    repository=None,
):
    settings = _settings(tmp_path, name)
    paths = RuntimePaths.from_settings(settings)
    runtime = viewer_module.ViewerRuntime.from_settings(
        settings,
        paths,
        repository=repository,
    )
    return runtime, paths


def _publish_directory(
    runtime,
    relative_path: str = "designs/d_0123456789abcdef/scheme_0001/v0001",
    *,
    artifact_id: str = "a_0123456789abcdef",
    status: str = "published",
    role: str = "result",
    kind: str = "viewer_dataset",
) -> Path:
    directory = runtime.runtime_paths.data_dir / relative_path
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "source.dat").write_text("immutable source", encoding="utf-8")
    if runtime.repository.load("viewer-session") is None:
        runtime.repository.save("viewer-session", ConversationMemory().snapshot())
    record = RunManager(runtime.runtime_paths, runtime.repository).describe_artifact(
        directory,
        session_id="viewer-session",
        turn_id=None,
        execution_id="viewer-execution",
        run_context=None,
        role=role,
        kind=kind,
        retention="successful_result",
    )
    payload = record.to_record()
    payload.update({"artifact_id": artifact_id, "status": status})
    runtime.repository.save_artifact(payload)
    return directory.resolve()


def test_viewer_runtime_injects_repository_or_builds_it_from_state_db(tmp_path):
    settings = _settings(tmp_path, "injected")
    paths = RuntimePaths.from_settings(settings)
    repository = SqliteSessionRepository(paths.state_db, runtime_root=paths.data_dir)

    injected = viewer_module.ViewerRuntime.from_settings(
        settings,
        paths,
        repository=repository,
    )
    automatic, automatic_paths = _runtime(tmp_path, name="automatic")
    configured_settings = Settings.from_env(
        {
            "ENGINE_AGENT_DATA_DIR": str(tmp_path / "configured"),
            "ENGINE_AGENT_VIZ_START_TIMEOUT_SECONDS": "21",
        },
        project_root=tmp_path,
        warn_legacy=False,
    )
    configured = viewer_module.ViewerRuntime.from_settings(configured_settings)

    assert injected.repository is repository
    assert isinstance(automatic.repository, SqliteSessionRepository)
    assert automatic.repository.database_path == automatic_paths.state_db
    assert automatic.repository.runtime_root == automatic_paths.data_dir
    assert automatic.scene_dir == automatic_paths.cache_dir / "scenes"
    assert automatic.viewer_start_timeout_seconds == 15
    assert configured.viewer_start_timeout_seconds == 21


def test_directory_artifact_resolves_strictly_beneath_runtime(tmp_path):
    runtime, _ = _runtime(tmp_path)
    directory = _publish_directory(runtime)

    assert viewer_module.resolve_artifact_directory("a_0123456789abcdef", runtime) == directory


def test_directory_artifact_is_unavailable_after_content_drift(tmp_path):
    runtime, _ = _runtime(tmp_path)
    directory = _publish_directory(runtime)
    (directory / "source.dat").write_text("tampered", encoding="utf-8")

    with pytest.raises(viewer_module.ArtifactResolutionError, match="unavailable"):
        viewer_module.resolve_artifact_directory("a_0123456789abcdef", runtime)


def test_directory_artifact_rejects_verified_scene_cache(tmp_path):
    runtime, _ = _runtime(tmp_path)
    _publish_directory(
        runtime,
        relative_path="cache/scenes/viewer-case",
        role="cache",
        kind="cfd",
    )

    with pytest.raises(viewer_module.ArtifactResolutionError, match="unavailable"):
        viewer_module.resolve_artifact_directory("a_0123456789abcdef", runtime)


@pytest.mark.parametrize(
    "record",
    [
        {
            "status": "trashed",
            "is_directory": True,
            "relative_path": "datasets/case",
        },
        {
            "status": "published",
            "is_directory": False,
            "relative_path": "datasets/case/source.dat",
        },
        {
            "status": "published",
            "is_directory": True,
            "relative_path": "../server-secret",
        },
        {
            "status": "published",
            "is_directory": True,
            "relative_path": "C:/server/secret",
        },
        {
            "status": "published",
            "is_directory": True,
            "relative_path": "datasets/missing",
        },
        {
            "status": "published",
            "is_directory": True,
            "relative_path": "cache/scenes",
        },
    ],
)
def test_directory_artifact_rejects_unusable_records_without_path_disclosure(
    tmp_path,
    record,
):
    runtime, _ = _runtime(tmp_path, repository=RecordRepository(record))

    with pytest.raises(viewer_module.ArtifactResolutionError) as error:
        viewer_module.resolve_artifact_directory("a_0123456789abcdef", runtime)

    assert "server-secret" not in str(error.value)
    assert "C:/" not in str(error.value)
    assert str(runtime.runtime_paths.data_dir) not in str(error.value)


@pytest.mark.parametrize(
    "artifact_id",
    ["", "a_short", "A_0123456789abcdef", "a_0123456789abcdeg", "../secret"],
)
def test_directory_artifact_rejects_invalid_identifiers(tmp_path, artifact_id):
    runtime, _ = _runtime(tmp_path, repository=RecordRepository(None))

    with pytest.raises(viewer_module.ArtifactResolutionError, match="unavailable"):
        viewer_module.resolve_artifact_directory(artifact_id, runtime)


def test_public_viewer_entry_accepts_only_artifact_id_and_never_renders_source_path(
    monkeypatch,
    tmp_path,
):
    runtime, _ = _runtime(tmp_path)
    directory = _publish_directory(runtime)
    loaded = []

    def fake_load_folder(folder_path, supplied_runtime=None):
        loaded.append((Path(folder_path).resolve(), supplied_runtime))
        return FakeProcessor(), "flow_field"

    monkeypatch.setattr(viewer_module, "load_folder", fake_load_folder)
    application = viewer_module.create_app(
        {"TESTING": True},
        viewer_runtime=runtime,
    )
    client = application.test_client()

    response = client.get("/", query_string={"artifact_id": "a_0123456789abcdef"})

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "a_0123456789abcdef" in body
    assert os.fspath(directory) not in body
    assert FakeProcessor.folder_path not in body
    assert loaded == [(directory, runtime)]

    secret = os.fspath(tmp_path / "server-secret")
    legacy_get = client.get("/", query_string={"folder": secret})
    legacy_post = client.post("/", data={"folder_path": secret})
    assert legacy_get.status_code == 400
    assert legacy_post.status_code == 400
    assert secret not in legacy_get.get_data(as_text=True)
    assert secret not in legacy_post.get_data(as_text=True)
    assert client.post("/browse_folder", json={}).status_code == 404


def test_viewer_redacts_paths_from_artifact_errors_in_html_and_json(monkeypatch, tmp_path):
    runtime, _ = _runtime(tmp_path)
    secret = tmp_path / "Program Files" / "solver" / "case.res"

    def fail_load(*_args, **_kwargs):
        raise viewer_module.ArtifactResolutionError(f"failed at {secret}; retry")

    monkeypatch.setattr(viewer_module, "load_artifact", fail_load)
    client = viewer_module.create_app(
        {"TESTING": True},
        viewer_runtime=runtime,
    ).test_client()

    page = client.get("/", query_string={"artifact_id": "a_0123456789abcdef"})
    ready = client.post("/readyz", json={"artifact_id": "a_0123456789abcdef"})

    assert page.status_code == ready.status_code == 422
    assert str(secret) not in page.get_data(as_text=True)
    assert str(secret) not in ready.get_data(as_text=True)
    assert PUBLIC_PATH_REDACTION in page.get_data(as_text=True)
    assert PUBLIC_PATH_REDACTION in ready.get_data(as_text=True)


def test_ready_endpoint_accepts_artifact_id_and_rejects_server_paths(monkeypatch, tmp_path):
    runtime, _ = _runtime(tmp_path)
    _publish_directory(runtime)
    monkeypatch.setattr(
        viewer_module,
        "load_folder",
        lambda _folder, _runtime: (FakeProcessor(), "flow_field"),
    )
    client = viewer_module.create_app(
        {"TESTING": True},
        viewer_runtime=runtime,
    ).test_client()

    ready = client.post("/readyz", json={"artifact_id": "a_0123456789abcdef"})
    rejected = client.post("/readyz", json={"folder": "C:/server/secret"})

    assert ready.status_code == 200
    assert ready.get_json()["data_type"] == "flow_field"
    assert rejected.status_code == 400
    assert "C:/server/secret" not in rejected.get_data(as_text=True)


def test_session_history_proxy_strips_server_paths(monkeypatch, tmp_path):
    import requests

    runtime, _ = _runtime(tmp_path)

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {
                "status": "success",
                "history": [
                    {
                        "artifact_id": "a_0123456789abcdef",
                        "type": "cfd",
                        "timestamp": "2026-07-21T00:00:00Z",
                        "path": "C:/server/secret",
                        "folder_path": "C:/server/secret",
                        "visualization_url": "/?folder=C%3A%2Fserver%2Fsecret",
                    },
                    {
                        "artifact_id": "invalid",
                        "path": "C:/server/other-secret",
                    },
                ],
            }

    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs: Response())
    response = (
        viewer_module.create_app(
            {"TESTING": True},
            viewer_runtime=runtime,
        )
        .test_client()
        .get("/api/session_history")
    )

    assert response.status_code == 200
    assert response.get_json()["history"] == [
        {
            "artifact_id": "a_0123456789abcdef",
            "type": "cfd",
            "timestamp": "2026-07-21T00:00:00Z",
        }
    ]
    assert "C:/server/" not in response.get_data(as_text=True)
    assert "folder" not in response.get_data(as_text=True)


def test_create_and_render_cleanup_scenes_without_touching_source_artifact(
    tmp_path,
):
    runtime, _ = _runtime(tmp_path)
    source_directory = _publish_directory(runtime)
    source_file = source_directory / "source.dat"
    now = time.time()
    for index in range(66):
        scene = runtime.scene_dir / f"scene_{index}_{index:032x}.html"
        scene.write_text("old scene", encoding="utf-8")
        os.utime(scene, (now, now))

    application = viewer_module.create_app(
        {"TESTING": True},
        viewer_runtime=runtime,
    )

    assert len(list(runtime.scene_dir.glob("scene_*.html"))) == 64
    assert source_file.read_text(encoding="utf-8") == "immutable source"

    expired = runtime.scene_dir / f"scene_999_{'f' * 32}.html"
    expired.write_text("expired", encoding="utf-8")
    os.utime(
        expired,
        (
            now - runtime.scene_ttl_seconds - 1,
            now - runtime.scene_ttl_seconds - 1,
        ),
    )
    dataset_id = viewer_module._register_viewer_state(
        FakeProcessor(),
        "flow_field",
        runtime,
        artifact_id="a_0123456789abcdef",
    )

    response = application.test_client().post(
        "/render",
        json={
            "dataset_id": dataset_id,
            "locations": ["0.5"],
            "variable": "Pressure",
        },
    )

    assert response.status_code == 200
    assert not expired.exists()
    assert source_file.read_text(encoding="utf-8") == "immutable source"

    first_scene = runtime.scene_dir / Path(response.get_json()["url"]).name
    first_scene.unlink()
    regenerated = application.test_client().post(
        "/render",
        json={
            "dataset_id": dataset_id,
            "locations": ["0.5"],
            "variable": "Pressure",
        },
    )

    assert regenerated.status_code == 200
    assert (runtime.scene_dir / Path(regenerated.get_json()["url"]).name).is_file()
    assert source_file.read_text(encoding="utf-8") == "immutable source"


def test_viewer_template_builds_artifact_urls_only():
    template = (
        Path(viewer_module.__file__).resolve().parent / "templates" / "index.html"
    ).read_text(encoding="utf-8")

    assert 'name="artifact_id"' in template
    assert "new URLSearchParams({ artifact_id:" in template
    assert "folder_path" not in template
    assert "new URLSearchParams({ folder:" not in template
    assert 'max="{{ structural_blade_periodicity }}"' in template
    assert 'max="16"' not in template
    assert "[('MassOut', '流量'), ('PressRatio', '总压比'), ('IsEff2', '等熵效率')]" in template
