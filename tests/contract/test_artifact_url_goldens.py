"""Golden browser contracts for manifest-backed public artifacts."""

from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from engine_agent.bootstrap import create_application_container
from engine_agent.platform import Settings
from engine_agent.web import STATIC_ROOT
from engine_agent.web.app import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GOLDEN = json.loads(
    (PROJECT_ROOT / "tests" / "golden" / "artifact_urls.json").read_text(encoding="utf-8")
)


def _application(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    application = create_app(
        {"TESTING": True},
        container=container,
        initialize=False,
    )
    return settings, container, application


def test_artifact_url_golden_publish_manifest_and_http_serving(tmp_path):
    _settings, container, application = _application(tmp_path)
    client = application.test_client()

    for contract in GOLDEN["artifacts"]:
        source = tmp_path / "contract-sources" / contract["category"] / contract["name"]
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(contract["content"], encoding="utf-8")

        url = container.artifact_store.publish(
            source,
            session_id="golden-session",
            execution_id="exec-golden",
            category=contract["category"],
        )
        assert re.fullmatch(GOLDEN["url_pattern"], url)
        artifact_id = url.rsplit("/", 1)[-1]
        manifest = container.session_repository.get_artifact(artifact_id)
        assert manifest is not None
        assert manifest["kind"] == contract["kind"]
        assert manifest["role"] == contract["role"]
        assert manifest["name"] == contract["name"]
        target = container.runtime_paths.data_dir / manifest["relative_path"]
        assert target.read_text(encoding="utf-8") == contract["content"]

        response = client.get(url)
        try:
            assert response.status_code == 200
            assert response.get_data(as_text=True) == contract["content"]
        finally:
            response.close()


def test_directory_artifact_returns_viewer_artifact_id_url(tmp_path):
    _settings, container, application = _application(tmp_path)
    result = container.runtime_paths.runs_dir / "r_0000000000000001" / "result" / "cfd"
    result.mkdir(parents=True)
    (result / "surface.vtu").write_bytes(b"mesh")
    artifact = container.artifact_store.register_existing(
        result,
        session_id="golden-directory",
        execution_id="exec-directory",
        role="result",
        kind="cfd",
    )

    response = application.test_client().get(artifact.download_url)
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["artifact"] == {
        "artifact_id": artifact.artifact_id,
        "is_directory": True,
        "kind": "cfd",
        "name": "cfd",
        "role": "result",
        "sha256": artifact.sha256,
        "size_bytes": 4,
    }
    query = parse_qs(urlsplit(payload["visualization_url"]).query)
    assert query == {
        "artifact_id": [artifact.artifact_id],
        "session_id": ["golden-directory"],
    }
    assert "folder" not in query


def test_static_contract_serves_only_packaged_assets(tmp_path):
    _settings, container, application = _application(tmp_path)
    response = application.test_client().get(GOLDEN["packaged_static"]["url"])
    try:
        assert response.status_code == 200
        assert response.data == (STATIC_ROOT / GOLDEN["packaged_static"]["source"]).read_bytes()
    finally:
        response.close()

    legacy_image = container.runtime_paths.data_dir / "outputs" / "images" / "golden-session" / "flow.png"
    legacy_image.parent.mkdir(parents=True, exist_ok=True)
    legacy_image.write_bytes(b"must-not-be-served")
    for url in GOLDEN["legacy_generated_routes"]:
        blocked = application.test_client().get(url)
        assert blocked.status_code == 404, url
        assert blocked.data != b"must-not-be-served", url


def test_artifact_ids_reject_invalid_or_missing_records(tmp_path):
    _settings, _container, application = _application(tmp_path)
    client = application.test_client()
    for url in [*GOLDEN["invalid_cases"], *GOLDEN["missing_cases"]]:
        response = client.get(url)
        try:
            assert response.status_code == 404, url
        finally:
            response.close()
