"""NUMECA AutoGrid script rendering for complete centrifugal meshes."""

from __future__ import annotations

import os
from pathlib import Path

from .centrifugal import render_autogrid_script as _render_complete_script


def render_autogrid_script(
    project_file: str | os.PathLike[str],
    geometry_file: str | os.PathLike[str],
    mesh_output_path: str | os.PathLike[str],
) -> str:
    """Render a deterministic AutoGrid script with CFX-compatible CGNS output."""

    project_path = Path(project_file).expanduser().resolve()
    geometry_path = Path(geometry_file).expanduser().resolve()
    if project_path.parent != geometry_path.parent or project_path.stem != geometry_path.stem:
        raise ValueError("TRB and geomTurbo must be a same-name pair in one private case directory")
    return _render_complete_script(project_path, mesh_output_path)
