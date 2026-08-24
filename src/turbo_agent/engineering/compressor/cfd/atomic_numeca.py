"""NUMECA AutoGrid script rendering for compressor meshes."""

from __future__ import annotations

import os
from pathlib import Path


def render_autogrid_script(
    project_file: str | os.PathLike[str],
    geometry_file: str | os.PathLike[str],
    mesh_output_path: str | os.PathLike[str],
) -> str:
    """Render a deterministic AutoGrid script with CFX-compatible CGNS output."""

    project_path = Path(project_file).expanduser().resolve().as_posix()
    geometry_path = Path(geometry_file).expanduser().resolve().as_posix()
    mesh_path = Path(mesh_output_path).expanduser().resolve().as_posix()
    return f"""\
import os
script_version(2.2)
a5_open_project({project_path!r})
row(1).load_geometry({geometry_path!r})
select_all_rows()
a5_generate_b2b()
a5_start_3d_generation()
# The original working chain relied on these user-level AutoGrid preferences.
# Pin them per job so a clean workstation exports the same CFX region contract.
set_preference("CGNS_format", 1)
set_preference("CGNS_patch_info_saving", 1)
set_preference("CGNS_patch_info_saving_ansys", 1)
set_preference("Export_short_family_names", 0)
set_preference("Blade_pressure_suction_sides_family_name", 0)
a5_save_mesh({mesh_path!r})
"""
