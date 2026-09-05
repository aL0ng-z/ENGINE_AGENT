"""Atomic file and executable operations for structural-strength analysis."""

from __future__ import annotations

import glob
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Dict, Optional

import numpy as np

from engine_agent.engineering.compressor.context import current_compressor_runtime
from engine_agent.engineering.compressor.paths import (
    current_versioned_paths as VersionedPaths,
)
from engine_agent.platform.process import CommandSpec

_SOLVER_OUTPUT_ENCODING = "gbk"


_BLADE_SURFACE_PATTERN = re.compile(
    r"(?ms)"
    r"(?P<header>^[ \t]*(?:suction|pressure)[ \t]*\r?\n"
    r"^[ \t]*SECTIONAL[ \t]*\r?\n)"
    r"[ \t]*(?P<count>\d+)[ \t]*\r?\n"
    r"(?P<body>.*?)"
    r"(?=^[ \t]*(?:suction|pressure)[ \t]*$|"
    r"^[ \t]*NI_END[ \t]+nibladegeometry[ \t]*$)"
)


def _structural_subprocess_env(
    work_dir: str | os.PathLike[str] | None = None,
) -> Optional[Dict[str, str]]:
    """Prepend the case DLL directory and any configured extra search path."""

    extra = (
        current_compressor_runtime().settings.environment_value(
            "ENGINE_AGENT_STRUCTURAL_EXTRA_PATH", ""
        )
        or ""
    ).strip()
    prefixes = ([os.fspath(Path(work_dir).resolve())] if work_dir is not None else [])
    if extra:
        prefixes.append(extra)
    if not prefixes:
        return None
    env = os.environ.copy()
    existing = env.get("PATH", "")
    env["PATH"] = os.pathsep.join([*prefixes, *([existing] if existing else [])])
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

    DEFAULT_ROTATION_SPEED_RPM = 61000
    DEFAULT_ROTATION_SPEED = DEFAULT_ROTATION_SPEED_RPM * 2 * math.pi / 60
    DEFAULT_DENSITY = 4500.0
    DEFAULT_YOUNGS_MODULUS = 1.11e11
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
    """Publish a structure-ready copy of the current centrifugal geometry."""

    source = Path(geomturbo_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"structural geomTurbo is missing: {source}")
    destination = Path(output_dir) / filename
    _publish_structure_ready_geomturbo(source, destination)
    return str(destination)


def _parse_section_curves(body: str) -> list[np.ndarray]:
    lines = body.splitlines()
    sections: list[np.ndarray] = []
    index = 0
    while index < len(lines):
        if not lines[index].strip().startswith("#"):
            index += 1
            continue
        if index + 2 >= len(lines) or lines[index + 1].strip().upper() != "XYZ":
            raise ValueError("unsupported impeller blade section header")
        try:
            point_count = int(lines[index + 2].strip())
        except ValueError as exc:
            raise ValueError("invalid impeller blade section point count") from exc
        first = index + 3
        last = first + point_count
        if last > len(lines):
            raise ValueError("truncated impeller blade section")
        points = []
        for line in lines[first:last]:
            values = line.split()
            if len(values) < 3:
                raise ValueError("impeller blade point must contain X/Y/Z")
            points.append([float(values[0]), float(values[1]), float(values[2])])
        sections.append(np.asarray(points, dtype=np.float64))
        index = last
    if not sections:
        raise ValueError("impeller blade surface contains no sections")
    return sections


def _resample_curve(points: np.ndarray, point_count: int) -> np.ndarray:
    if len(points) == point_count:
        return points.copy()
    parameter = np.concatenate(
        ([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1)))
    )
    if not math.isfinite(float(parameter[-1])) or parameter[-1] <= 0:
        raise ValueError("impeller blade section has zero or invalid arc length")
    parameter /= parameter[-1]
    target = np.linspace(0.0, 1.0, point_count, dtype=np.float64)
    return np.column_stack(
        [np.interp(target, parameter, points[:, axis]) for axis in range(3)]
    )


def _densify_surface_sections(
    sections: list[np.ndarray], *, section_count: int, point_count: int
) -> list[np.ndarray]:
    resampled = np.stack(
        [_resample_curve(points, point_count) for points in sections], axis=0
    )
    if len(sections) == section_count:
        return [resampled[index] for index in range(section_count)]
    source_span = np.linspace(0.0, 1.0, len(sections), dtype=np.float64)
    target_span = np.linspace(0.0, 1.0, section_count, dtype=np.float64)
    dense: list[np.ndarray] = []
    for span in target_span:
        section = np.empty((point_count, 3), dtype=np.float64)
        for point_index in range(point_count):
            for axis in range(3):
                section[point_index, axis] = np.interp(
                    span, source_span, resampled[:, point_index, axis]
                )
        dense.append(section)
    return dense


def _format_surface_body(sections: list[np.ndarray]) -> str:
    lines: list[str] = []
    for section_index, points in enumerate(sections, start=1):
        lines.extend((f"# section {section_index}", "XYZ", str(len(points))))
        lines.extend(
            f"{x:.15e}\t{y:.15e}\t{z:.15e}" for x, y, z in points
        )
    return "\n".join(lines) + "\n"


def _publish_structure_ready_geomturbo(
    source: Path,
    target: Path,
    *,
    section_count: int = 3,
    point_count: int = 302,
) -> Path:
    """Densify both impeller blades without altering the aerodynamic source."""

    text = source.read_text(encoding="utf-8-sig")
    rows = list(re.finditer(r"(?im)^[ \t]*NI_BEGIN[ \t]+nirow[ \t]*$", text))
    impeller_bounds: tuple[int, int] | None = None
    for row_index, match in enumerate(rows):
        start = match.start()
        end = rows[row_index + 1].start() if row_index + 1 < len(rows) else len(text)
        if re.search(r"(?im)^[ \t]*NAME[ \t]+impeller[ \t]*$", text[start:end]):
            impeller_bounds = (start, end)
            break
    if impeller_bounds is None:
        raise ValueError("geomTurbo contains no impeller row")
    start, end = impeller_bounds
    converted = 0

    def replace_surface(match: re.Match[str]) -> str:
        nonlocal converted
        dense = _densify_surface_sections(
            _parse_section_curves(match.group("body")),
            section_count=section_count,
            point_count=point_count,
        )
        converted += 1
        return match.group("header") + f"{section_count}\n" + _format_surface_body(dense)

    updated = _BLADE_SURFACE_PATTERN.sub(replace_surface, text[start:end])
    if converted != 4:
        raise ValueError(
            f"expected four impeller suction/pressure surfaces, converted {converted}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text[:start] + updated + text[end:], encoding="utf-8")
    return target


def update_rotation_boundary(output_dir: str, rotation_speed: float) -> bool:
    """Update exactly record 33 in ``strBC.dat`` with rad/s."""

    path = os.path.join(output_dir, "strBC.dat")
    if not os.path.exists(path):
        return False
    with open(path, "r", encoding="utf-8") as stream:
        lines = stream.read().splitlines()
    matches = [index for index, line in enumerate(lines) if line.split()[:1] == ["33"]]
    if len(matches) != 1:
        raise ValueError(f"strBC.dat must contain exactly one record 33, got {len(matches)}")
    parts = lines[matches[0]].split()
    if len(parts) < 2:
        raise ValueError("strBC.dat record 33 has no angular velocity value")
    parts[1] = f"{float(rotation_speed):.9f}"
    lines[matches[0]] = " ".join(parts)
    with open(path, "w", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines) + "\n")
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
    with open(path, "r", encoding="utf-8") as stream:
        lines = stream.readlines()
    elastic_rows = 0
    density_rows = 0
    for index, line in enumerate(lines):
        parts = line.strip().split()
        if len(parts) >= 5 and parts[:2] == ["1", "2"]:
            elastic_rows += 1
            parts[3] = str(float(youngs_modulus))
            parts[4] = str(float(poisson_ratio))
            lines[index] = "   ".join(parts) + "\n"
    for index, line in enumerate(lines):
        parts = line.strip().split()
        if len(parts) >= 3 and parts[:2] == ["1", "4"]:
            density_rows += 1
            parts[-1] = str(float(density))
            lines[index] = "   ".join(parts) + "\n"
    if elastic_rows < 2 or density_rows != 1:
        raise ValueError("strmat.dat does not match the centrifugal material template")
    with open(path, "w", encoding="utf-8", newline="\n") as stream:
        stream.writelines(lines)
    return True


def write_blade_name(output_dir: str, geometry_filename: str) -> None:
    """Write one ``Bladename.dat`` solver input."""

    with open(os.path.join(output_dir, "Bladename.dat"), "w", encoding="utf-8") as stream:
        stream.write(Path(geometry_filename).name + "\n")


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
