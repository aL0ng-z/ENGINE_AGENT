import inspect
import json
from pathlib import Path

import matplotlib
import numpy as np
import pytest

matplotlib.use("Agg", force=True)

from engine_agent.engineering.compressor.geometry import plot as plot_blade
from engine_agent.tooling import ExecutionContext

pytestmark = pytest.mark.unit


def test_embedded_hub_and_shroud_profiles_match_legacy_geometry():
    np.testing.assert_array_equal(
        plot_blade._HUB_X_PROFILE,
        np.array(
            [
                -340.0,
                -328.667,
                -317.333,
                -306.0,
                -294.667,
                -283.333,
                -272.0,
                -260.667,
                -249.333,
                -238.0,
                -226.667,
                -215.333,
                -204.0,
                -192.667,
                -181.333,
                -170.0,
                -158.667,
                -147.333,
                -136.0,
                -124.667,
                -113.333,
                -102.0,
                -90.667,
                -79.333,
                -68.0,
                -56.667,
                -45.333,
                -34.0,
                -22.667,
                -11.333,
                0.0,
            ]
        ),
    )
    np.testing.assert_array_equal(
        plot_blade._HUB_R_PROFILE,
        np.array(
            [
                0.0,
                19.315,
                38.629,
                57.944,
                77.258,
                96.573,
                115.888,
                135.202,
                154.517,
                153.667,
                153.192,
                153.105,
                153.296,
                153.929,
                155.076,
                156.711,
                158.457,
                160.189,
                161.906,
                163.611,
                165.143,
                166.468,
                167.589,
                168.514,
                169.393,
                169.721,
                169.833,
                170.449,
                171.073,
                171.695,
                172.317,
            ]
        ),
    )
    np.testing.assert_array_equal(
        plot_blade._SHROUD_X_PROFILE,
        np.array(
            [
                -260.667,
                -249.333,
                -238.0,
                -226.667,
                -215.333,
                -204.0,
                -192.667,
                -181.333,
                -170.0,
                -158.667,
                -147.333,
                -136.0,
                -124.667,
                -113.333,
                -102.0,
                -90.667,
                -79.333,
                -68.0,
                -56.667,
                -45.333,
                -34.0,
                -22.667,
                -11.333,
                0.0,
            ]
        ),
    )
    np.testing.assert_array_equal(
        plot_blade._SHROUD_R_PROFILE,
        np.array(
            [
                420.4,
                418.727,
                417.054,
                415.38,
                413.708,
                412.034,
                410.362,
                408.688,
                407.016,
                405.342,
                403.669,
                401.996,
                400.323,
                398.65,
                396.977,
                395.303,
                393.63,
                391.957,
                390.284,
                388.611,
                386.938,
                385.265,
                383.591,
                381.919,
            ]
        ),
    )


def test_build_cylinder_preserves_axial_grid_and_maps_radius_to_yz_plane():
    x_grid = np.array([[-2.0, -2.0, -2.0], [3.0, 3.0, 3.0]])
    radius_grid = np.array([[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]])
    theta_grid = np.array(
        [
            [0.0, np.pi / 2.0, np.pi],
            [0.0, np.pi / 2.0, np.pi],
        ]
    )

    x, y, z = plot_blade._build_cylinder(x_grid, radius_grid, theta_grid)

    assert x is x_grid
    np.testing.assert_allclose(y, [[1.0, 0.0, -1.0], [2.0, 0.0, -2.0]], atol=1e-15)
    np.testing.assert_allclose(z, [[0.0, 1.0, 0.0], [0.0, 2.0, 0.0]], atol=1e-15)


@pytest.mark.parametrize("axis", ["X", "Y", "Z"])
def test_hub_shroud_meshes_match_legacy_axis_orientation(axis):
    theta_points = 5
    actual = plot_blade._build_hub_shroud_meshes(axis, theta_points)

    theta = np.linspace(0.0, 2.0 * np.pi, theta_points)
    expected_meshes = []
    for x_profile, radius_profile in (
        (plot_blade._HUB_X_PROFILE, plot_blade._HUB_R_PROFILE),
        (plot_blade._SHROUD_X_PROFILE, plot_blade._SHROUD_R_PROFILE),
    ):
        theta_grid, x_grid = np.meshgrid(theta, x_profile)
        radius_grid = np.tile(radius_profile[:, np.newaxis], (1, theta_points))
        base_x = x_grid
        base_y = radius_grid * np.cos(theta_grid)
        base_z = radius_grid * np.sin(theta_grid)
        if axis == "Z":
            expected_meshes.extend((base_z, base_y, -base_x))
        elif axis == "Y":
            expected_meshes.extend((base_y, -base_x, base_z))
        else:
            expected_meshes.extend((base_x, base_y, base_z))

    assert actual[0].shape == (31, theta_points)
    assert actual[3].shape == (24, theta_points)
    for actual_grid, expected_grid in zip(actual, expected_meshes):
        np.testing.assert_allclose(actual_grid, expected_grid, atol=1e-12)


def test_render_entry_point_signatures_remain_compatible():
    interactive = inspect.signature(plot_blade.plot_blade_profile_dynamic)
    saved = inspect.signature(plot_blade.visualize_blade_from_dat)

    assert tuple(interactive.parameters) == (
        "file_path",
        "rotate_copy",
        "axis",
        "num_blades",
        "show_hub",
        "show_shroud",
        "smooth_sections",
        "smooth_points",
        "hub_theta_points",
        "blade_alpha",
        "hub_alpha",
        "shroud_alpha",
    )
    assert [parameter.default for parameter in interactive.parameters.values()] == [
        inspect.Parameter.empty,
        False,
        "Z",
        1,
        True,
        True,
        10,
        100,
        60,
        1.0,
        0.9,
        0.15,
    ]
    assert tuple(saved.parameters) == (
        "file_path",
        "rotate_copy",
        "axis",
        "num_blades",
        "show_hub",
        "show_shroud",
        "smooth_sections",
        "smooth_points",
        "blade_alpha",
        "hub_alpha",
        "shroud_alpha",
        "send_sse",
    )
    assert [parameter.default for parameter in saved.parameters.values()] == [
        None,
        True,
        "X",
        16,
        True,
        True,
        10,
        30,
        0.8,
        1.0,
        0.15,
        True,
    ]


def test_interactive_render_uses_requested_mesh_resolution_and_returns_none(monkeypatch):
    chord = np.linspace(-1.0, 1.0, 5)
    span = np.linspace(0.0, 1.0, 4)
    x, y = np.meshgrid(chord, span)
    z = 0.2 * x**2 + y

    monkeypatch.setattr(plot_blade, "load_blade", lambda _path: (x, y, z))
    monkeypatch.setattr(
        plot_blade,
        "smooth_blade",
        lambda x_raw, y_raw, z_raw, **_kwargs: (x_raw, y_raw, z_raw),
    )
    real_mesh_builder = plot_blade._build_hub_shroud_meshes
    mesh_calls = []

    def recording_mesh_builder(axis, theta_points):
        mesh_calls.append((axis, theta_points))
        return real_mesh_builder(axis, theta_points)

    monkeypatch.setattr(plot_blade, "_build_hub_shroud_meshes", recording_mesh_builder)
    monkeypatch.setattr(plot_blade.plt, "show", lambda: None)

    result = plot_blade.plot_blade_profile_dynamic(
        "input.dat",
        axis="Y",
        hub_theta_points=5,
        smooth_sections=4,
        smooth_points=5,
    )

    assert result is None
    assert mesh_calls == [("Y", 5)]
    plot_blade.plt.close("all")


def test_saved_render_keeps_result_json_and_sse_contract(monkeypatch, tmp_path):
    chord = np.linspace(-1.0, 1.0, 5)
    span = np.linspace(0.0, 1.0, 4)
    x, y = np.meshgrid(chord, span)
    z = 0.2 * x**2 + y

    from engine_agent.agents.session import ConversationMemory
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings

    settings = Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": str(tmp_path / "runtime")},
        project_root=tmp_path,
        warn_legacy=False,
    )
    container = create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime_paths = container.runtime_paths
    runtime = container.component_runtime("compressor")
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory("plot-test", ConversationMemory(), expected_revision=0)
        uow.begin_turn("plot-test", "task_20260720_170000", status="running")
    monkeypatch.setattr(plot_blade, "load_blade", lambda _path: (x, y, z))
    monkeypatch.setattr(
        plot_blade,
        "smooth_blade",
        lambda x_raw, y_raw, z_raw, **_kwargs: (x_raw, y_raw, z_raw),
    )

    class RecordingSink:
        def __init__(self):
            self.events = []

        def emit(self, event):
            self.events.append(dict(event))

    class RecordingArtifacts:
        def __init__(self):
            self.calls = []

        def publish(self, source, **kwargs):
            self.calls.append((source, kwargs))
            return f"/api/artifacts/a_{len(self.calls):016x}"

    sink = RecordingSink()
    artifact_store = RecordingArtifacts()
    context = ExecutionContext(
        session_id="plot-test",
        task_id="task_20260720_170000",
        progress_sink=sink,
        artifact_store=artifact_store,
    )
    with runtime.bind(context):
        result = plot_blade.visualize_blade_from_dat(
            file_path=str(tmp_path / "input.dat"),
            rotate_copy=True,
            axis="X",
            num_blades=3,
            send_sse=True,
        )

    assert result == {
        "image_path": result["image_path"],
        "json_path": result["json_path"],
        "description": "压气机叶片高级3D可视化（3片叶片，含轮毂和机匣）",
        "status": "success",
    }
    assert result["image_path"].startswith("/api/artifacts/a_")
    assert result["json_path"].startswith("/api/artifacts/a_")

    output_dir = runtime_paths.cache_dir / "engineering" / "visualization"
    image_file, json_file = [Path(call[0]) for call in artifact_store.calls]
    assert image_file.parent == output_dir
    assert json_file.parent == output_dir
    assert image_file.is_file()
    assert json_file.is_file()
    assert [call[0] for call in artifact_store.calls] == [image_file, json_file]
    assert [call[1]["category"] for call in artifact_store.calls] == ["images", "images"]
    assert not runtime_paths.outputs_dir.exists()

    payload = json.loads(json_file.read_text())
    assert payload["format"] == "advanced"
    assert len(payload["blades"]) == 3
    assert payload["metadata"] == {
        "num_blades": 3,
        "axis": "X",
        "show_hub": True,
        "show_shroud": True,
    }
    assert payload["hub"] is not None
    assert payload["shroud"] is not None

    assert sink.events == [
        {
            "stage": "visualization_start",
            "progress": 0,
            "message": "开始高级可视化",
        },
        {
            "stage": "visualization_image",
            "progress": 100,
            "message": "高级可视化完成",
            "image_path": result["image_path"],
            "json_path": result["json_path"],
            "label": "高级可视化结果",
        },
    ]
