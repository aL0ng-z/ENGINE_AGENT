"""Rendering primitives shared by flow and structural viewers."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

_TRAME_RACY_BOOTSTRAP = "setTimeout(() => OfflineLocalView.load(container, { base64Str }),0);"
_SCREENSHOT_BRIDGE = """<script>
window.addEventListener('message', async event => {
  if (event.source !== window.parent || event.data?.type !== 'engine-agent-screenshot') return;
  const requestId = event.data.requestId;
  if (typeof requestId !== 'string') return;
  try {
    // vtk.js 默认不保留 WebGL drawing buffer；captureImages 会安排下一次渲染后读取。
    const images = window.global?.renderWindow?.captureImages('image/png', {resetCamera: false});
    const data = images?.length ? await images[0] : null;
    const blob = typeof data === 'string' && data.startsWith('data:image/png;')
      ? await (await fetch(data)).blob() : null;
    window.parent.postMessage({type: 'engine-agent-screenshot-result', requestId, blob}, '*');
  } catch (_) {
    window.parent.postMessage({type: 'engine-agent-screenshot-result', requestId, blob: null}, '*');
  }
});
</script>"""
_TRAME_READY_BOOTSTRAP = """(() => {
  let remainingAttempts = 500;
  const loadSceneWhenReady = () => {
    const viewer = window.OfflineLocalView;
    if (viewer && typeof viewer.load === "function") {
      viewer.load(container, { base64Str });
      return;
    }
    remainingAttempts -= 1;
    if (remainingAttempts > 0) {
      window.setTimeout(loadSceneWhenReady, 10);
    } else {
      console.error("KiwiViewer initialization timed out: OfflineLocalView is unavailable");
    }
  };
  loadSceneWhenReady();
})();"""


def _stabilize_trame_scene_bootstrap(output_path: str) -> None:
    """Wait for trame's deferred module before loading the embedded VTK scene."""

    path = Path(output_path)
    html = path.read_text(encoding="utf-8")
    path.write_text(
        html.replace(_TRAME_RACY_BOOTSTRAP, _TRAME_READY_BOOTSTRAP, 1) + _SCREENSHOT_BRIDGE,
        encoding="utf-8",
    )


def resolve_color_limits(
    *,
    settings: Mapping[str, Any],
    meshes: Mapping[str, Any],
    locations: Iterable[str],
    variable: str,
    global_ranges: Mapping[str, Sequence[float]],
) -> tuple[float, float] | None:
    """Resolve custom, global, or selected-location scalar limits in that order."""

    custom = settings.get("custom_clim")
    if isinstance(custom, (list, tuple)) and len(custom) == 2:
        try:
            values = (float(custom[0]), float(custom[1]))
        except (TypeError, ValueError):
            values = None
        if values and all(math.isfinite(value) for value in values) and values[0] < values[1]:
            return values

    if settings.get("use_global_range", True):
        configured = global_ranges.get(variable)
        if configured is not None and len(configured) == 2:
            return float(configured[0]), float(configured[1])
        return None

    selected_values = []
    for location in locations:
        mesh = meshes.get(location)
        if mesh is not None and variable in mesh.point_data:
            selected_values.append(np.asarray(mesh[variable]))
    if not selected_values:
        return None

    finite = np.concatenate(selected_values)
    finite = finite[np.isfinite(finite)]
    if not finite.size:
        return None
    return float(finite.min()), float(finite.max())


def repeat_rotated_mesh(
    base_mesh: Any,
    blade_count: int,
    total_blades: int | None = None,
) -> Any:
    """Return one mesh or a merged circumferential set without mutating the source."""

    resolved_total = int(total_blades if total_blades is not None else blade_count)
    resolved_total = max(1, resolved_total)
    count = max(1, min(int(blade_count), resolved_total))
    if count == 1:
        return base_mesh
    copies = [base_mesh]
    angle_step = 360.0 / float(resolved_total)
    for index in range(1, count):
        rotated = base_mesh.copy()
        rotated.rotate_z(index * angle_step, inplace=True)
        copies.append(rotated)
    return copies[0].merge(copies[1:])


def add_scalar_meshes(
    *,
    plotter: Any,
    settings: Mapping[str, Any],
    meshes: Mapping[str, Any],
    scalar_variables: Sequence[str],
    global_ranges: Mapping[str, Sequence[float]],
    surface_transform: Callable[[Any], Any] | None = None,
) -> tuple[list[str], str, tuple[float, float] | None, int]:
    """Add selected scalar meshes with one shared range/rotation policy."""

    locations = list(settings.get("locations", []))
    variable = str(settings.get("variable", scalar_variables[0] if scalar_variables else ""))
    total_blades = max(
        1,
        int(settings.get("total_blades", settings.get("blade_count", 1))),
    )
    blade_count = max(1, min(int(settings.get("blade_count", 1)), total_blades))
    clim = resolve_color_limits(
        settings=settings,
        meshes=meshes,
        locations=locations,
        variable=variable,
        global_ranges=global_ranges,
    )

    scalar_bar_args = {
        "width": 0.08,
        "height": 0.8,
        "position_x": 0.9,
        "position_y": 0.1,
        "title_font_size": 12,
        "label_font_size": 10,
        "fmt": "%.2e",
    }
    for location in locations:
        base_mesh = meshes.get(location)
        if base_mesh is None:
            continue
        display_mesh = repeat_rotated_mesh(
            base_mesh,
            blade_count,
            total_blades=total_blades,
        )
        if surface_transform is not None:
            display_mesh = surface_transform(display_mesh)
        plotter.add_mesh(
            display_mesh,
            scalars=variable,
            cmap="jet",
            show_edges=bool(settings.get("show_edges", False)),
            clim=clim,
            label=location,
            scalar_bar_args=scalar_bar_args,
        )
    return locations, variable, clim, blade_count


def export_scene_html(
    *,
    output_path: str,
    settings: Mapping[str, Any],
    plotter_factory: Callable[..., Any],
    render: Callable[[Any, Mapping[str, Any]], None],
) -> None:
    """Export a viewer scene while guaranteeing that the plotter is closed."""

    plotter = plotter_factory(off_screen=True)
    plotter.set_background("white")
    render_settings = {"blade_count": 1, **settings}
    try:
        render(plotter, render_settings)
        plotter.export_html(output_path)
        _stabilize_trame_scene_bootstrap(output_path)
    finally:
        plotter.close()


class SceneHtmlExporter:
    """Mixin providing the shared HTML export lifecycle for viewer processors."""

    plotter_factory: Callable[..., Any]

    def export_html(self, output_path: str, settings: Mapping[str, Any]) -> None:
        export_scene_html(
            output_path=output_path,
            settings=settings,
            plotter_factory=self.plotter_factory,
            render=self._render_to_plotter,
        )
        print(f"[Info] HTML场景已导出到: {output_path}")
