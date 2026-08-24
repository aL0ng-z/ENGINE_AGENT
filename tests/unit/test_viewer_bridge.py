from __future__ import annotations

from engine_agent.platform import RuntimePaths, Settings
from engine_agent.viewer.launcher import build_packaged_viewer_launcher


def _settings(tmp_path, component: str) -> Settings:
    return Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": str(tmp_path / component)},
        project_root=tmp_path,
        warn_legacy=False,
    )


def test_built_viewer_launcher_reuses_only_its_own_lazy_runtime(monkeypatch, tmp_path):
    from engine_agent.viewer import app as viewer_app

    calls = []

    def start(**kwargs):
        calls.append(kwargs)
        return "started"

    monkeypatch.setattr(viewer_app, "start_visualization_server_background", start)
    first_settings = _settings(tmp_path, "first")
    second_settings = _settings(tmp_path, "second")
    first_repository = object()
    second_repository = object()
    first = build_packaged_viewer_launcher(
        first_settings,
        RuntimePaths.from_settings(first_settings),
        repository=first_repository,
    )
    second = build_packaged_viewer_launcher(
        second_settings,
        RuntimePaths.from_settings(second_settings),
        repository=second_repository,
    )

    assert first(port=9001, artifact_id="a_1111111111111111") == "started"
    assert first(port=9002, artifact_id="a_2222222222222222") == "started"
    assert second(port=9010, artifact_id="a_3333333333333333") == "started"

    assert calls[0]["viewer_runtime"] is calls[1]["viewer_runtime"]
    assert calls[0]["viewer_runtime"] is not calls[2]["viewer_runtime"]
    assert calls[0]["viewer_runtime"].runtime_paths != calls[2]["viewer_runtime"].runtime_paths
    assert calls[0]["viewer_runtime"].repository is first_repository
    assert calls[2]["viewer_runtime"].repository is second_repository
    assert calls[0]["artifact_id"] == "a_1111111111111111"
