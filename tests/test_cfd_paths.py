from pathlib import Path

import pytest

from engine_agent.engineering.compressor.cfd import step_support as cfd_tools
from engine_agent.engineering.compressor.paths import CFDPaths, VersionedPaths


@pytest.mark.parametrize(
    "task_id",
    ["../escape", "task_bad", "task_20260711_120000/escape", "", None],
)
def test_versioned_paths_reject_invalid_task_ids(task_id):
    with pytest.raises(ValueError):
        VersionedPaths.validate_components(task_id, 1, 1)


@pytest.mark.parametrize(
    "scheme,version",
    [(0, 1), (1, 0), (-1, 1), (1, 10000), ("1", 1), (True, 1), (1, False)],
)
def test_versioned_paths_reject_invalid_numeric_components(scheme, version):
    with pytest.raises(ValueError):
        VersionedPaths.validate_components("task_20260711_120000", scheme, version)


def test_versioned_path_is_contained_in_configured_root(monkeypatch, tmp_path):
    geometry_root = tmp_path / "geometry"
    designs_root = tmp_path / "runtime" / "designs"
    monkeypatch.setattr(VersionedPaths, "GEOMETRY_DIR", str(geometry_root))
    monkeypatch.setattr(VersionedPaths, "DESIGNS_DIR", str(designs_root))

    csv_path = Path(VersionedPaths.get_versioned_csv_path("task_20260711_120000", 2, 3)).resolve()

    assert (
        csv_path
        == (
            designs_root
            / VersionedPaths.get_design_storage_id("task_20260711_120000")
            / "scheme_0002"
            / "v0003"
            / "scheme2_v3.csv"
        ).resolve()
    )
    assert csv_path.parent.is_dir()


@pytest.mark.parametrize("speed", [0, -0.1, float("inf"), float("nan"), "1.0"])
def test_characteristic_path_rejects_invalid_speed(monkeypatch, tmp_path, speed):
    monkeypatch.setattr(VersionedPaths, "GEOMETRY_DIR", str(tmp_path / "geometry"))
    with pytest.raises(ValueError):
        VersionedPaths.get_characteristic_speed_dir("task_20260711_120000", 1, 1, speed)


def test_find_latest_geomturbo_supports_nested_and_legacy_layouts(monkeypatch, tmp_path):
    geometry_root = tmp_path / "geometry"
    monkeypatch.setattr(VersionedPaths, "GEOMETRY_DIR", str(geometry_root))
    task_id = "task_20260711_120000"

    nested_v2 = geometry_root / "geomturbo_files" / task_id / "scheme2_v2" / "scheme2_v2.geomTurbo"
    nested_v2.parent.mkdir(parents=True, exist_ok=True)
    nested_v2.write_text("nested-v2", encoding="utf-8")
    legacy_v3 = geometry_root / "geomturbo_files" / f"{task_id}_scheme2_v3.geomTurbo"
    legacy_v3.parent.mkdir(parents=True, exist_ok=True)
    legacy_v3.write_text("legacy-v3", encoding="utf-8")

    path, version = VersionedPaths.find_latest_geomturbo_legacy(task_id, 2)
    assert Path(path).resolve() == legacy_v3.resolve()
    assert version == 3

    nested_v4 = geometry_root / "geomturbo_files" / task_id / "scheme2_v4" / "scheme2_v4.geomTurbo"
    nested_v4.parent.mkdir(parents=True, exist_ok=True)
    nested_v4.write_text("nested-v4", encoding="utf-8")

    path, version = VersionedPaths.find_latest_geomturbo_legacy(task_id, 2)
    assert Path(path).resolve() == nested_v4.resolve()
    assert version == 4


def test_monitor_public_url_uses_actual_port():
    assert (
        cfd_tools._build_monitor_public_url("https://monitor.example.test/view", 54321)
        == "https://monitor.example.test:54321/view"
    )
    assert cfd_tools._build_monitor_public_url("http://[::1]", 5002) == "http://[::1]:5002"

    with pytest.raises(ValueError):
        cfd_tools._build_monitor_public_url("file:///tmp", 5001)


def test_cfd_paths_reject_traversal(monkeypatch, tmp_path):
    monkeypatch.setattr(CFDPaths, "CFD_RESULTS_DIR", str(tmp_path / "cfd"))

    with pytest.raises(ValueError):
        CFDPaths.get_task_dir("../../outside")
    with pytest.raises(ValueError):
        CFDPaths.get_post_dir("20260711_120000", 0)

    task_dir = Path(CFDPaths.get_task_dir("20260711_120000")).resolve()
    assert task_dir == (tmp_path / "cfd" / "task_20260711_120000").resolve()


def test_simulation_session_binding_is_validated():
    from engine_agent.engineering.compressor.context import current_engineering_context
    from engine_agent.engineering.compressor.component import build_compressor_runtime
    from engine_agent.platform import RuntimePaths, Settings
    from engine_agent.tooling import ExecutionContext

    settings = Settings.from_env({}, project_root=Path.cwd(), warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    context = ExecutionContext(session_id="session-1", task_id="task_20260720_190000")
    with runtime.bind(context):
        assert current_engineering_context().session_id == "session-1"
    with pytest.raises(ValueError):
        ExecutionContext(session_id="", task_id="task_20260720_190001")


def test_visualization_endpoint_uses_environment(monkeypatch):
    from engine_agent.engineering.compressor.component import build_compressor_runtime
    from engine_agent.platform import RuntimePaths, Settings
    from engine_agent.tooling import ExecutionContext

    def endpoint(environment):
        settings = Settings.from_env(environment, project_root=Path.cwd(), warn_legacy=False)
        runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
        with runtime.bind(
            ExecutionContext(
                session_id="visualization-endpoint",
                task_id="task_20260720_190002",
            )
        ):
            return cfd_tools._get_visualization_endpoint()

    assert endpoint(
        {
            "ENGINE_AGENT_VIZ_PORT": "9100",
            "ENGINE_AGENT_VIZ_PUBLIC_BASE_URL": "https://viz.example.test/viewer",
        }
    ) == (9100, "https://viz.example.test/viewer")
    with pytest.raises(ValueError):
        endpoint({"ENGINE_AGENT_VIZ_PORT": "70000"})


def test_visualization_history_callback_carries_bound_session(monkeypatch):
    from engine_agent.engineering.compressor.component import build_compressor_runtime
    from engine_agent.platform import RuntimePaths, Settings
    from engine_agent.tooling import ExecutionContext

    class PresentationSink:
        def __init__(self):
            self.payloads = []

        def record(self, payload):
            self.payloads.append(dict(payload))
            return {
                "artifact_id": "a_0123456789abcdef",
                "visualization_url": "http://127.0.0.1:9000/?artifact_id=a_0123456789abcdef",
            }

    settings = Settings.from_env({}, project_root=Path.cwd(), warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    presentation = PresentationSink()
    context = ExecutionContext(
        session_id="session-test",
        task_id="task_20260720_190003",
        metadata={"presentation_sink": presentation},
    )
    with runtime.bind(context):
        recorded = cfd_tools._record_visualization_result(
            "cfd",
            "C:/results",
            2,
            3,
            "task_20260711_120000",
        )

    assert recorded["artifact_id"] == "a_0123456789abcdef"

    assert presentation.payloads == [
        {
            "viz_type": "cfd",
            "folder_path": "C:/results",
            "scheme_index": 2,
            "version": 3,
            "task_id": "task_20260711_120000",
        }
    ]
