"""Atomic file and executable operations for structural-strength analysis."""

from __future__ import annotations

import glob
import math
import os
from pathlib import Path
import shutil
import subprocess
from typing import Dict, Optional

from engine_agent.engineering.compressor.context import current_compressor_runtime
from engine_agent.engineering.compressor.paths import (
    current_versioned_paths as VersionedPaths,
)
from engine_agent.platform.process import CommandSpec

_SOLVER_OUTPUT_ENCODING = "gbk"


def _structural_subprocess_env() -> Optional[Dict[str, str]]:
    """Append the configured structural DLL directory to the child PATH."""

    extra = (
        current_compressor_runtime().settings.environment_value(
            "ENGINE_AGENT_STRUCTURAL_EXTRA_PATH", ""
        )
        or ""
    ).strip()
    if not extra:
        return None
    env = os.environ.copy()
    existing = env.get("PATH", "")
    env["PATH"] = f"{existing}{os.pathsep}{extra}" if existing else extra
    return env


def _run_structural_executable(
    executable: str,
    *,
    cwd: str,
    env: Optional[Dict[str, str]],
    log_dir: str | os.PathLike[str] | None = None,
    log_stem: str | None = None,
):
    """Run one legacy structural executable through the container-owned runner."""

    command = current_compressor_runtime().command_runner.run(
        CommandSpec(
            [executable],
            cwd=cwd,
            env=env,
            capture_output=True,
            encoding=_SOLVER_OUTPUT_ENCODING,
        )
    )
    if log_dir is not None:
        target = Path(log_dir)
        target.mkdir(parents=True, exist_ok=True)
        stem = log_stem or Path(executable).stem
        (target / f"{stem}.stdout.log").write_text(
            command.stdout or "",
            encoding="utf-8",
            newline="\n",
        )
        (target / f"{stem}.stderr.log").write_text(
            command.stderr or command.launch_error or "",
            encoding="utf-8",
            newline="\n",
        )
    if command.failed:
        error = subprocess.CalledProcessError(
            command.returncode if command.returncode is not None else -1,
            command.argv,
            output=command.stdout,
            stderr=command.stderr or command.launch_error,
        )
        error.command_result = command
        raise error
    return command


class _StructuralPaths:
    """Request-scoped structural path facade and material defaults."""

    DEFAULT_ROTATION_SPEED_RPM = 22080
    DEFAULT_ROTATION_SPEED = DEFAULT_ROTATION_SPEED_RPM * 2 * math.pi / 60
    DEFAULT_DENSITY = 7850.0
    DEFAULT_YOUNGS_MODULUS = 2.1e11
    DEFAULT_POISSON_RATIO = 0.3

    def __getattr__(self, name: str) -> str:
        paths = current_compressor_runtime().paths
        values = {
            "PROJECT_ROOT": str(paths.project_root),
            "GEOMETRY_DIR": str(paths.geometry_dir),
            "GEOMTURBO_DIR": os.path.join(str(paths.geometry_dir), "geomturbo_files"),
            "STRUCTURAL_RESULTS_DIR": os.path.join(str(paths.geometry_dir), "structural_results"),
            "DEPEND_DIR": str(paths.structural_asset_dir),
        }
        try:
            return values[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def get_task_dir(self, task_timestamp: str) -> str:
        return os.path.join(self.STRUCTURAL_RESULTS_DIR, f"task_{task_timestamp}")

    def get_scheme_dir(self, task_timestamp: str, scheme_index: int) -> str:
        return os.path.join(self.get_task_dir(task_timestamp), f"scheme{scheme_index}")

    def ensure_dirs(self, task_timestamp: str, scheme_index: int) -> str:
        output_dir = self.get_scheme_dir(task_timestamp, scheme_index)
        os.makedirs(output_dir, exist_ok=True)
        return output_dir

    def find_geomturbo_file(
        self,
        scheme_index: int,
        task_timestamp: str | None = None,
    ) -> Optional[str]:
        pattern = f"*scheme{scheme_index}_scaled.geomTurbo"
        if task_timestamp:
            pattern = f"{task_timestamp}_scheme{scheme_index}_scaled.geomTurbo"
        matches: list[str] = []
        for geomturbo_dir in VersionedPaths.get_geomturbo_read_dirs():
            matches.extend(glob.glob(os.path.join(geomturbo_dir, pattern)))
        if not matches:
            return None
        matches.sort(key=os.path.getmtime, reverse=True)
        return matches[0]


StructuralPaths = _StructuralPaths()


def copy_dependency_files(depend_dir: str, output_dir: str) -> None:
    """Copy the regular files from one solver asset directory."""

    for filename in os.listdir(depend_dir):
        source = os.path.join(depend_dir, filename)
        if os.path.isfile(source):
            shutil.copy2(source, os.path.join(output_dir, filename))


def copy_geometry_file(geomturbo_path: str, output_dir: str, filename: str) -> str:
    """Copy one geometry file into a structural case directory."""

    destination = os.path.join(output_dir, filename)
    shutil.copy2(geomturbo_path, destination)
    return destination


def update_rotation_boundary(output_dir: str, rotation_speed: float) -> bool:
    """Update one ``strBC.dat`` boundary-condition file when present."""

    path = os.path.join(output_dir, "strBC.dat")
    if not os.path.exists(path):
        return False
    with open(path, "r") as stream:
        content = stream.read()
    with open(path, "w") as stream:
        stream.write(content.replace("1000", str(int(rotation_speed))))
    return True


def update_material_properties(
    output_dir: str,
    *,
    density: float,
    youngs_modulus: float,
    poisson_ratio: float,
) -> bool:
    """Update one ``strmat.dat`` material file when present."""

    path = os.path.join(output_dir, "strmat.dat")
    if not os.path.exists(path):
        return False
    with open(path, "r") as stream:
        lines = stream.readlines()
    for index, line in enumerate(lines):
        if "2e11" in line and "0.3" in line:
            parts = line.strip().split()
            if len(parts) >= 5:
                parts[3] = str(youngs_modulus)
                parts[4] = str(poisson_ratio)
                lines[index] = "   ".join(parts) + "\n"
            break
    for index, line in enumerate(lines):
        if "7800" in line:
            parts = line.strip().split()
            if len(parts) >= 3:
                parts[2] = str(int(density))
                lines[index] = "   ".join(parts) + "\n"
            break
    with open(path, "w") as stream:
        stream.writelines(lines)
    return True


def write_blade_name(output_dir: str, geometry_filename: str) -> None:
    """Write one ``Bladename.dat`` solver input."""

    with open(os.path.join(output_dir, "Bladename.dat"), "w") as stream:
        stream.write(geometry_filename)


def collect_structural_results(output_dir: str) -> tuple[list[str], str]:
    """Collect output paths from one completed structural case."""

    plot_files = glob.glob(os.path.join(output_dir, "*.plt"))
    stress_result = os.path.join(output_dir, "应力计算结果.dat")
    return plot_files, stress_result if os.path.exists(stress_result) else ""


__all__ = [
    "StructuralPaths",
    "collect_structural_results",
    "copy_dependency_files",
    "copy_geometry_file",
    "update_material_properties",
    "update_rotation_boundary",
    "write_blade_name",
]
