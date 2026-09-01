"""Read and write reference-compatible 3D section files."""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile

from .contracts import Blade3DSection, Blade3DSectionsData


_FLOAT_PATTERN = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_SECTION_HEADER = re.compile(
    rf"^# Section (?P<section>\d+): "
    rf"Radial Position = (?P<radial>{_FLOAT_PATTERN}), "
    rf"Twist Angle = (?P<twist>{_FLOAT_PATTERN})°?, "
    rf"Scale factor = (?P<scale>{_FLOAT_PATTERN})°?, "
    rf"Stacking Point = \[(?P<stacking>[^]]+)]$"
)


def load_sections_json(path: str | Path) -> Blade3DSectionsData:
    """Load ``Blade3DSectionsData.json`` without changing its JSON shape."""

    source = Path(path)
    return Blade3DSectionsData.model_validate_json(source.read_text(encoding="utf-8"))


def write_sections_json(
    data: Blade3DSectionsData,
    path: str | Path,
) -> Path:
    """Atomically write the reference 3D sections JSON contract."""

    target = Path(path)
    _atomic_write_text(target, data.model_dump_json(indent=2) + "\n")
    return target


def read_blade_sections_dat(path: str | Path) -> Blade3DSectionsData:
    """Parse the reference ``blade_sections.dat`` format."""

    source = Path(path)
    sections: list[Blade3DSection] = []
    current: dict | None = None
    current_side: str | None = None

    def finish_section() -> None:
        nonlocal current
        if current is None:
            return
        suction = current.get("suction_side") or []
        pressure = current.get("pressure_side") or []
        if not suction:
            raise ValueError(f"section {current['section_number']} has no suction side")
        if not pressure:
            raise ValueError(f"section {current['section_number']} has no pressure side")
        sections.append(
            Blade3DSection(
                radial_position=current["radial_position"],
                twist_angle=current["twist_angle"],
                stacking_point=current["stacking_point"],
                scale_factor=current["scale_factor"],
                suction_side=suction,
                pressure_side=pressure,
            )
        )
        current = None

    for line_number, raw_line in enumerate(
        source.read_text(encoding="utf-8-sig").splitlines(),
        start=1,
    ):
        line = raw_line.strip()
        if not line:
            continue
        header = _SECTION_HEADER.fullmatch(line)
        if header:
            finish_section()
            section_number = int(header.group("section"))
            expected_number = len(sections) + 1
            if section_number != expected_number:
                raise ValueError(
                    f"section number {section_number} does not follow {expected_number}"
                )
            stacking_point = [
                float(value) for value in header.group("stacking").split()
            ]
            current = {
                "section_number": section_number,
                "radial_position": float(header.group("radial")),
                "twist_angle": float(header.group("twist")),
                "scale_factor": float(header.group("scale")),
                "stacking_point": stacking_point,
                "suction_side": [],
                "pressure_side": [],
            }
            current_side = None
            continue
        if line == "# Suction Side":
            if current is None:
                raise ValueError(f"suction side before section header at line {line_number}")
            current_side = "suction_side"
            continue
        if line == "# Pressure Side":
            if current is None:
                raise ValueError(f"pressure side before section header at line {line_number}")
            current_side = "pressure_side"
            continue
        if line.startswith("#"):
            continue
        if current is None or current_side is None:
            raise ValueError(f"point before side header at line {line_number}")
        values = line.split()
        if len(values) != 3:
            raise ValueError(f"expected three coordinates at line {line_number}")
        try:
            point = [float(value) for value in values]
        except ValueError as exc:
            raise ValueError(f"invalid coordinate at line {line_number}") from exc
        current[current_side].append(point)

    finish_section()
    if not sections:
        raise ValueError(f"no sections found in {source}")
    return Blade3DSectionsData(Blade3DSections=sections)


def write_blade_sections_dat(
    data: Blade3DSectionsData,
    path: str | Path,
) -> Path:
    """Atomically write the reference ``blade_sections.dat`` format."""

    lines: list[str] = []
    for index, section in enumerate(data.Blade3DSections, start=1):
        stacking = " ".join(f"{value:.6f}" for value in section.stacking_point)
        lines.append(
            f"# Section {index}: Radial Position = {section.radial_position:.3f}, "
            f"Twist Angle = {section.twist_angle:.2f}°, "
            f"Scale factor = {section.scale_factor:.2f}°, "
            f"Stacking Point = [{stacking}]"
        )
        lines.append("# Suction Side")
        lines.extend(_format_points(section.suction_side))
        lines.append("# Pressure Side")
        lines.extend(_format_points(section.pressure_side))

    target = Path(path)
    _atomic_write_text(target, "\n".join(lines) + "\n")
    return target


def _format_points(points) -> list[str]:
    return [" ".join(f"{float(value):.6f}" for value in point) for point in points]


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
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
