"""Reference-compatible annular passage boundaries for blade sections."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import tempfile

import numpy as np

from .contracts import Blade3DSectionsData


_NAMES = (
    "UPPER_BOUNDARY",
    "LOWER_BOUNDARY",
    "INLET_BOUNDARY",
    "OUTLET_BOUNDARY",
)


@dataclass(frozen=True)
class AnnularBoundarySection:
    section_id: int
    upper_boundary: np.ndarray
    lower_boundary: np.ndarray
    inlet_boundary: np.ndarray
    outlet_boundary: np.ndarray


def generate_annular_boundaries(
    data: Blade3DSectionsData,
    *,
    blade_num: int,
    inlet_extension_factor: float,
    outlet_extension_factor: float,
) -> list[AnnularBoundarySection]:
    """Generate one periodic annular passage boundary at every blade section."""

    count = int(blade_num)
    if count <= 0 or count != float(blade_num):
        raise ValueError("blade_num must be a positive integer")
    inlet = float(inlet_extension_factor)
    outlet = float(outlet_extension_factor)
    if not np.isfinite([inlet, outlet]).all() or inlet < 0.0 or outlet < 0.0:
        raise ValueError("extension factors must be finite and non-negative")
    return [
        _generate_section(index, section.suction_side, section.pressure_side, count, inlet, outlet)
        for index, section in enumerate(data.Blade3DSections, start=1)
    ]


def _generate_section(section_id, suction, pressure, blade_num, inlet_factor, outlet_factor):
    suction_array = np.asarray(suction, dtype=float)
    pressure_array = np.asarray(pressure, dtype=float)
    if suction_array.ndim != 2 or pressure_array.ndim != 2:
        raise ValueError(f"section {section_id} sides must be point arrays")
    if suction_array.shape[1] != 3 or pressure_array.shape[1] != 3:
        raise ValueError(f"section {section_id} sides must be Nx3")
    if min(len(suction_array), len(pressure_array)) < 8:
        raise ValueError(f"section {section_id} needs at least eight points per side")
    if not np.isfinite(suction_array).all() or not np.isfinite(pressure_array).all():
        raise ValueError(f"section {section_id} contains non-finite points")
    suction_xy = _trim_quarters(suction_array[:, :2])
    pressure_xy = _trim_quarters(pressure_array[:, :2])
    parameter = np.linspace(0.0, 1.0, 100)
    suction_parameter = np.linspace(0.0, 1.0, len(suction_xy))
    pressure_parameter = np.linspace(0.0, 1.0, len(pressure_xy))
    camber_x = 0.5 * (
        np.interp(parameter, suction_parameter, suction_xy[:, 0])
        + np.interp(parameter, pressure_parameter, pressure_xy[:, 0])
    )
    camber_y = 0.5 * (
        np.interp(parameter, suction_parameter, suction_xy[:, 1])
        + np.interp(parameter, pressure_parameter, pressure_xy[:, 1])
    )
    radius = float(suction_array[0, 2])
    if radius <= 0.0:
        raise ValueError(f"section {section_id} radius must be positive")
    half_pitch = np.pi * radius / blade_num
    upper_y = camber_y + half_pitch
    lower_y = camber_y - half_pitch
    axial_min = min(float(suction_xy[:, 0].min()), float(pressure_xy[:, 0].min()))
    axial_max = max(float(suction_xy[:, 0].max()), float(pressure_xy[:, 0].max()))
    axial_chord = axial_max - axial_min
    if axial_chord <= 0.0:
        raise ValueError(f"section {section_id} axial chord must be positive")
    inlet_x = np.linspace(
        camber_x[0] - axial_chord * inlet_factor,
        camber_x[0],
        19,
        endpoint=False,
    )
    outlet_x = np.linspace(
        camber_x[-1], camber_x[-1] + axial_chord * outlet_factor, 19
    )
    x_full = np.concatenate((inlet_x, camber_x, outlet_x))
    upper_unwrapped = np.concatenate(
        (np.full_like(inlet_x, upper_y[0]), upper_y, np.full_like(outlet_x, upper_y[-1]))
    )
    lower_unwrapped = np.concatenate(
        (np.full_like(inlet_x, lower_y[0]), lower_y, np.full_like(outlet_x, lower_y[-1]))
    )
    upper = _wrap_cylindrical(x_full, upper_unwrapped, radius)
    lower = _wrap_cylindrical(x_full, lower_unwrapped, radius)
    inlet_arc = _end_arc(lower[0], upper[0], radius)
    outlet_arc = _end_arc(lower[-1], upper[-1], radius)
    return AnnularBoundarySection(section_id, upper, lower, inlet_arc, outlet_arc)


def _trim_quarters(points: np.ndarray) -> np.ndarray:
    trim = int(len(points) * 0.25)
    trimmed = points[trim:-trim]
    if len(trimmed) < 2:
        raise ValueError("trimmed side needs at least two points")
    return trimmed


def _wrap_cylindrical(axial, tangential, radius):
    angle = tangential / radius
    return np.column_stack((axial, radius * np.sin(angle), radius * np.cos(angle)))


def _end_arc(lower: np.ndarray, upper: np.ndarray, radius: float) -> np.ndarray:
    start = np.arctan2(lower[1], lower[2])
    end = np.arctan2(upper[1], upper[2])
    angle = np.linspace(start, end, 20)
    return np.column_stack(
        (
            np.full(20, upper[0]),
            radius * np.sin(angle),
            radius * np.cos(angle),
        )
    )


def write_annular_boundaries_dat(
    sections: list[AnnularBoundarySection], path: str | Path
) -> Path:
    if not sections:
        raise ValueError("at least one annular boundary section is required")
    lines = []
    for section in sections:
        lines.append(f"# Section {section.section_id}:")
        for name, points in zip(
            _NAMES,
            (
                section.upper_boundary,
                section.lower_boundary,
                section.inlet_boundary,
                section.outlet_boundary,
            ),
            strict=True,
        ):
            lines.append(f"# {name}")
            lines.extend(" ".join(f"{float(value):.8f}" for value in point) for point in points)
    target = Path(path)
    _atomic_write_text(target, "\n".join(lines) + "\n")
    return target


def read_annular_boundaries_dat(path: str | Path) -> list[AnnularBoundarySection]:
    sections = []
    section_id = None
    current_name = None
    values: dict[str, list[list[float]]] = {}

    def finish():
        nonlocal section_id, values
        if section_id is None:
            return
        missing = [name for name in _NAMES if not values.get(name)]
        if missing:
            raise ValueError(f"section {section_id} missing boundaries: {missing}")
        arrays = {name: np.asarray(values[name], dtype=float) for name in _NAMES}
        sections.append(
            AnnularBoundarySection(
                section_id,
                arrays["UPPER_BOUNDARY"],
                arrays["LOWER_BOUNDARY"],
                arrays["INLET_BOUNDARY"],
                arrays["OUTLET_BOUNDARY"],
            )
        )
        section_id = None
        values = {}

    for line_number, raw in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        match = re.fullmatch(r"# Section (\d+):", line)
        if match:
            finish()
            section_id = int(match.group(1))
            current_name = None
            continue
        if line.startswith("# "):
            name = line[2:]
            if name not in _NAMES or section_id is None:
                raise ValueError(f"invalid boundary header at line {line_number}")
            current_name = name
            values.setdefault(name, [])
            continue
        if section_id is None or current_name is None:
            raise ValueError(f"boundary point before header at line {line_number}")
        point = [float(value) for value in line.split()]
        if len(point) != 3 or not np.isfinite(point).all():
            raise ValueError(f"invalid boundary point at line {line_number}")
        values[current_name].append(point)
    finish()
    if not sections:
        raise ValueError(f"no annular boundaries found in {path}")
    return sections


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(content)
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
