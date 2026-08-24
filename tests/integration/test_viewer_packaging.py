from pathlib import Path

import pytest

pytest.importorskip("flask")
pytest.importorskip("pyvista")


@pytest.mark.integration
def test_packaged_viewer_health_endpoint():
    from engine_agent.viewer.app import app

    response = app.test_client().get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {
        "service": "engine-agent-visualization-v3",
        "status": "ok",
    }


@pytest.mark.integration
def test_viewer_application_factory_returns_independent_apps():
    from importlib import import_module

    viewer_module = import_module("engine_agent.viewer.app")

    first = viewer_module.create_app({"TESTING": True})
    second = viewer_module.create_app({"TESTING": True})

    assert first is not second
    assert (
        first.extensions["engine_agent.viewer_runtime"]
        is not second.extensions["engine_agent.viewer_runtime"]
    )
    assert first.config["TESTING"] is True
    assert first.test_client().get("/healthz").status_code == 200


@pytest.mark.integration
def test_rendered_scene_url_is_served(monkeypatch, tmp_path):
    from importlib import import_module

    viewer_module = import_module("engine_agent.viewer.app")

    class FakeProcessor:
        meshes = {"0.5": object()}
        scalar_variables = ["Pressure"]

        @staticmethod
        def export_html(filepath, _settings):
            Path(filepath).write_text("<html>scene ready</html>", encoding="utf-8")

    from engine_agent.platform import RuntimePaths, Settings

    settings = Settings.from_env(
        {
            "ENGINE_AGENT_DATA_DIR": str(tmp_path / "runtime"),
        },
        project_root=tmp_path,
        warn_legacy=False,
    )
    runtime = viewer_module.ViewerRuntime.from_settings(
        settings,
        RuntimePaths.from_settings(settings),
    )
    runtime.scene_dir.mkdir(parents=True, exist_ok=True)
    application = viewer_module.create_app(
        {"TESTING": True},
        viewer_runtime=runtime,
    )
    dataset_id = viewer_module._register_viewer_state(
        FakeProcessor(),
        "flow_field",
        runtime,
    )

    render_response = application.test_client().post(
        "/render",
        json={
            "dataset_id": dataset_id,
            "locations": ["0.5"],
            "variable": "Pressure",
        },
    )

    assert render_response.status_code == 200
    scene_url = render_response.get_json()["url"]
    assert scene_url.startswith("/static/scene_")

    scene_response = application.test_client().get(scene_url)
    assert scene_response.status_code == 200
    assert scene_response.get_data(as_text=True) == "<html>scene ready</html>"


@pytest.mark.integration
def test_viewer_readyz_loads_the_requested_artifact_before_reporting_ready(monkeypatch):
    from importlib import import_module

    viewer_module = import_module("engine_agent.viewer.app")
    loaded = []

    def fake_load(artifact_id):
        loaded.append(artifact_id)
        return object(), "flow_field"

    monkeypatch.setattr(viewer_module, "load_artifact", fake_load)
    response = (
        viewer_module.create_app({"TESTING": True})
        .test_client()
        .post(
            "/readyz",
            json={"artifact_id": "a_0123456789abcdef"},
        )
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "data_type": "flow_field",
        "service": "engine-agent-visualization-v3",
        "status": "ok",
    }
    assert loaded == ["a_0123456789abcdef"]


@pytest.mark.integration
def test_one_viewer_instance_loads_cfd_and_structural_datasets_independently(
    monkeypatch,
):
    from importlib import import_module

    viewer_module = import_module("engine_agent.viewer.app")
    loaded = []
    data_types = {
        "a_1111111111111111": "flow_field",
        "a_2222222222222222": "structural",
    }

    def fake_load(artifact_id):
        loaded.append(artifact_id)
        return object(), data_types[artifact_id]

    monkeypatch.setattr(viewer_module, "load_artifact", fake_load)
    client = viewer_module.create_app({"TESTING": True}).test_client()
    responses = [
        client.post("/readyz", json={"artifact_id": artifact_id})
        for artifact_id in data_types
    ]

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.get_json()["data_type"] for response in responses] == [
        "flow_field",
        "structural",
    ]
    assert loaded == list(data_types)


@pytest.mark.integration
def test_viewer_readyz_rejects_an_artifact_that_cannot_be_loaded(monkeypatch):
    from importlib import import_module

    viewer_module = import_module("engine_agent.viewer.app")

    def reject_artifact(_artifact_id):
        raise viewer_module.ArtifactResolutionError("Artifact is unavailable")

    monkeypatch.setattr(viewer_module, "load_artifact", reject_artifact)
    response = (
        viewer_module.create_app({"TESTING": True})
        .test_client()
        .post(
            "/readyz",
            json={"artifact_id": "a_0123456789abcdef"},
        )
    )

    assert response.status_code == 422
    assert response.get_json()["status"] == "error"
    assert response.get_json()["message"] == "Artifact is unavailable"


@pytest.mark.integration
def test_background_viewer_reuse_requires_artifact_readiness(monkeypatch):
    from importlib import import_module

    viewer_module = import_module("engine_agent.viewer.app")
    monkeypatch.setattr(viewer_module, "_is_local_port_in_use", lambda _port: True)
    monkeypatch.setattr(viewer_module, "_probe_visualization_service", lambda _port: True)
    checked = []

    def reject_target(port, artifact_id):
        checked.append((port, artifact_id))
        return False

    monkeypatch.setattr(viewer_module, "_probe_visualization_artifact", reject_target)

    assert not viewer_module.start_visualization_server_background(
        port=9010,
        artifact_id="a_0123456789abcdef",
    )
    assert checked == [(9010, "a_0123456789abcdef")]


@pytest.mark.integration
def test_background_viewer_waits_for_an_already_binding_service(monkeypatch):
    from importlib import import_module

    viewer_module = import_module("engine_agent.viewer.app")
    monkeypatch.setattr(viewer_module, "_is_local_port_in_use", lambda _port: True)
    health_results = iter((False, False, True))
    health_checks = []

    def delayed_health(port):
        health_checks.append(port)
        return next(health_results)

    monkeypatch.setattr(viewer_module, "_probe_visualization_service", delayed_health)
    monkeypatch.setattr(viewer_module, "_probe_visualization_artifact", lambda *_args: True)
    monkeypatch.setattr(viewer_module.time, "sleep", lambda _seconds: None)

    assert viewer_module.start_visualization_server_background(
        port=9011,
        artifact_id="a_0123456789abcdef",
    )
    assert health_checks == [9011, 9011, 9011]
