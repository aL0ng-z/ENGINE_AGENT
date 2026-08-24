"""Stable imports for Viewer scene-rendering primitives."""

from .rendering.scene import (
    SceneHtmlExporter,
    add_scalar_meshes,
    export_scene_html,
    repeat_rotated_mesh,
    resolve_color_limits,
)

__all__ = [
    "SceneHtmlExporter",
    "add_scalar_meshes",
    "export_scene_html",
    "repeat_rotated_mesh",
    "resolve_color_limits",
]
