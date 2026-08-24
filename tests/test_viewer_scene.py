from __future__ import annotations

from pathlib import Path

import numpy as np

from engine_agent.viewer.scene import (
    add_scalar_meshes,
    export_scene_html,
    repeat_rotated_mesh,
    resolve_color_limits,
)


class FakeMesh:
    def __init__(self, values):
        self.point_data = {"Pressure": np.asarray(values, dtype=float)}
        self.rotations = []
        self.merged = []

    def __getitem__(self, key):
        return self.point_data[key]

    def copy(self):
        clone = FakeMesh(self.point_data["Pressure"].copy())
        clone.rotations = list(self.rotations)
        return clone

    def rotate_z(self, angle, inplace=True):
        assert inplace is True
        self.rotations.append(angle)

    def merge(self, meshes):
        merged = self.copy()
        merged.merged = list(meshes)
        return merged

    def extract_surface(self):
        return self


class FakePlotter:
    def __init__(self):
        self.calls = []

    def add_mesh(self, mesh, **kwargs):
        self.calls.append((mesh, kwargs))


class FakeExportPlotter:
    def __init__(self, *, off_screen):
        self.off_screen = off_screen
        self.background = None
        self.exported_path = None
        self.closed = False

    def set_background(self, color):
        self.background = color

    def export_html(self, output_path):
        self.exported_path = output_path
        Path(output_path).write_text(
            """<html><body>
<script type="module">window.OfflineLocalView = {load() {}};</script>
<script>
var container = document.querySelector('#vtk-root');
var base64Str = "scene";
setTimeout(() => OfflineLocalView.load(container, { base64Str }),0);
</script>
</body></html>""",
            encoding="utf-8",
        )

    def close(self):
        self.closed = True


def test_resolve_color_limits_obeys_custom_global_local_precedence():
    meshes = {"hub": FakeMesh([1.0, 2.0]), "tip": FakeMesh([3.0, np.nan])}
    assert resolve_color_limits(
        settings={"custom_clim": [10, 20]},
        meshes=meshes,
        locations=["hub"],
        variable="Pressure",
        global_ranges={"Pressure": (0, 5)},
    ) == (10.0, 20.0)
    assert resolve_color_limits(
        settings={"use_global_range": True},
        meshes=meshes,
        locations=["hub"],
        variable="Pressure",
        global_ranges={"Pressure": (0, 5)},
    ) == (0.0, 5.0)
    assert resolve_color_limits(
        settings={"use_global_range": False},
        meshes=meshes,
        locations=["hub", "tip"],
        variable="Pressure",
        global_ranges={},
    ) == (1.0, 3.0)


def test_repeat_rotated_mesh_does_not_mutate_source():
    source = FakeMesh([1.0])
    merged = repeat_rotated_mesh(source, 3, total_blades=6)
    assert source.rotations == []
    assert len(merged.merged) == 2
    assert [item.rotations for item in merged.merged] == [[60.0], [120.0]]


def test_add_scalar_meshes_applies_shared_scene_policy():
    plotter = FakePlotter()
    locations, variable, clim, blade_count = add_scalar_meshes(
        plotter=plotter,
        settings={
            "locations": ["hub"],
            "variable": "Pressure",
            "blade_count": 2,
            "use_global_range": True,
            "show_edges": True,
        },
        meshes={"hub": FakeMesh([1.0, 2.0])},
        scalar_variables=["Pressure"],
        global_ranges={"Pressure": (1.0, 2.0)},
        surface_transform=lambda mesh: mesh.extract_surface(),
    )
    assert (locations, variable, clim, blade_count) == (
        ["hub"],
        "Pressure",
        (1.0, 2.0),
        2,
    )
    assert len(plotter.calls) == 1
    assert plotter.calls[0][1]["show_edges"] is True


def test_export_scene_html_uses_shared_lifecycle_and_settings(tmp_path):
    instances = []
    rendered = []
    output_path = tmp_path / "scene.html"

    def factory(**kwargs):
        instance = FakeExportPlotter(**kwargs)
        instances.append(instance)
        return instance

    export_scene_html(
        output_path=str(output_path),
        settings={"show_edges": True},
        plotter_factory=factory,
        render=lambda plotter, settings: rendered.append((plotter, settings)),
    )

    assert len(instances) == 1
    plotter = instances[0]
    assert plotter.off_screen is True
    assert plotter.background == "white"
    assert plotter.exported_path == str(output_path)
    assert plotter.closed is True
    assert rendered == [(plotter, {"blade_count": 1, "show_edges": True})]
    exported_html = output_path.read_text(encoding="utf-8")
    assert "setTimeout(() => OfflineLocalView.load" not in exported_html
    assert "const viewer = window.OfflineLocalView;" in exported_html
    assert "window.setTimeout(loadSceneWhenReady, 10);" in exported_html
