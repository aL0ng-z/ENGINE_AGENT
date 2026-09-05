"""geomTurbo reader for the WP100 reverse-parameterization workflow."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np
from scipy.interpolate import interp1d

from engine_agent.engineering.turbine.data.schemas import (
    BladeCascade,
    BladeSection,
    ChannelCurve,
    GeomTurboProject,
    TipGapValues,
)


def read_geomturbo_project(
    path: str | Path,
    *,
    calculate_source_sha256: bool = True,
) -> GeomTurboProject:
    """Read a geomTurbo file into the EngineAgent turbine Day 1 schema."""

    source_path = Path(path)
    if not source_path.exists():
        raise FileNotFoundError(f"geomTurbo file does not exist: {source_path}")

    lines = source_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    source_units, units_factor = _parse_unit_metadata(lines)
    scale = _source_to_meter_scale(source_units, units_factor)
    source_sha256 = _sha256(source_path) if calculate_source_sha256 else ""

    channel_curves = _parse_channel_curves(lines, scale)
    radial_column, tangential_column = _detect_blade_source_columns(
        lines, channel_curves, scale
    )
    cascades = _parse_cascades(lines, scale, radial_column, tangential_column)
    if not cascades:
        raise ValueError(f"geomTurbo file has no NIROW blocks: {source_path}")

    return GeomTurboProject(
        source_path=str(source_path.resolve()),
        source_sha256=source_sha256,
        source_line_count=len(lines),
        source_units=source_units,
        units_factor=units_factor,
        source_to_internal_scale=scale,
        blade_source_coordinate_columns=[
            "radial_source" if radial_column == 0 else "tangential_source",
            "radial_source" if radial_column == 1 else "tangential_source",
            "axial_source",
        ],
        channel_curves=channel_curves,
        cascades=cascades,
    )


def normalize_length_unit(unit: str | None) -> str | None:
    """Normalize length-unit names using the reference reader contract."""

    value = str(unit or "").strip().lower()
    if value in {"m", "meter", "meters", "metre", "metres"}:
        return "m"
    if value in {"mm", "millimeter", "millimeters", "millimetre", "millimetres"}:
        return "mm"
    return None


def length_unit_to_mm_scale(unit: str | None) -> float:
    normalized = normalize_length_unit(unit)
    if normalized == "m":
        return 1000.0
    return 1.0


def detect_geomturbo_length_unit(filepath: str | Path, row_index: int | None = None) -> dict:
    """Return reference-style source-unit metadata for a geomTurbo file."""

    del row_index
    lines = Path(filepath).read_text(encoding="utf-8", errors="ignore").splitlines()
    unit, units_factor = _parse_unit_metadata(lines)
    selected = unit or "m"
    return {
        "unit": selected,
        "metadata_unit": unit,
        "heuristic_unit": None,
        "units_factor": units_factor,
        "max_abs_coordinate": None,
        "reason": "metadata" if unit else "default",
        "internal_unit": "mm",
        "scale_to_mm": length_unit_to_mm_scale(selected),
    }


def read_channel_curves(filepath: str | Path) -> dict[str, np.ndarray]:
    """Read channel curves as source-unit arrays with columns [axial, radius]."""

    source_path = Path(filepath)
    if not source_path.exists():
        raise FileNotFoundError(f"file '{source_path}' does not exist")
    lines = source_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    curves = _parse_channel_curves(lines, scale=1.0)
    return {name: np.asarray(curve.points, dtype=float) for name, curve in curves.items()}


def list_geomturbo_rows(filepath: str | Path) -> list[dict]:
    """Return reference-style one-based row metadata."""

    project = read_geomturbo_project(filepath)
    lines = Path(filepath).read_text(encoding="utf-8", errors="ignore").splitlines()
    spans = _extract_block_spans(lines, "nirow")
    return [
        {
            "row_index": cascade.cascade_idx + 1,
            "name": cascade.name,
            "periodicity": cascade.periodicity,
            "blade_count": cascade.blade_count,
            "rotation_speed": cascade.rpm,
            "section_count": len(cascade.sections),
            "ss_section_count": sum(bool(section.suction_points) for section in cascade.sections),
            "ps_section_count": sum(bool(section.pressure_points) for section in cascade.sections),
            "start_line": spans[cascade.cascade_idx][0],
            "end_line": spans[cascade.cascade_idx][1],
        }
        for cascade in project.cascades
    ]


def get_geomturbo_row_info(filepath: str | Path, row_index: int | None = None) -> dict | None:
    rows = list_geomturbo_rows(filepath)
    selected = 1 if row_index is None else int(row_index)
    return next((row for row in rows if row["row_index"] == selected), None)


def read_geomturbo_sections(
    filepath: str | Path, row_index: int | None = None
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Return sections in reference order [Radius, Tangential, Axial]."""

    project = read_geomturbo_project(filepath)
    selected = 1 if row_index is None else int(row_index)
    if selected < 1 or selected > len(project.cascades):
        raise ValueError(f"row {selected} is out of range (total {len(project.cascades)})")
    cascade = project.cascades[selected - 1]
    scale = project.source_to_internal_scale

    def to_reference(points: list[list[float]]) -> np.ndarray:
        internal = np.asarray(points, dtype=float)
        if internal.size == 0:
            return np.empty((0, 3), dtype=float)
        source = internal / scale
        return source[:, [2, 1, 0]]

    return (
        [to_reference(section.suction_points) for section in cascade.sections],
        [to_reference(section.pressure_points) for section in cascade.sections],
    )


def get_section_count(filepath: str | Path, row_index: int | None = None) -> int:
    suction, pressure = read_geomturbo_sections(filepath, row_index=row_index)
    return max(len(suction), len(pressure))


def get_blade_count(filepath: str | Path, row_index: int | None = None) -> int | None:
    row = get_geomturbo_row_info(filepath, row_index=row_index)
    return None if row is None else row.get("blade_count")


def resample_curve(points: np.ndarray, num_samples: int = 200) -> np.ndarray:
    points = np.asarray(points, dtype=float)
    if len(points) < 2:
        return points
    distances = np.linalg.norm(np.diff(points[:, 1:], axis=0), axis=1)
    cumulative = np.concatenate(([0.0], np.cumsum(distances)))
    if cumulative[-1] == 0.0:
        return np.resize(points[0], (num_samples, 3))
    relative = cumulative / cumulative[-1]
    target = np.linspace(0.0, 1.0, num_samples)
    return np.column_stack(
        [np.interp(target, relative, points[:, column]) for column in range(3)]
    )


def interpolate_at_radius(
    sections: list[np.ndarray], target_radius: float, num_samples: int = 200
) -> np.ndarray | None:
    if not sections:
        return None
    resampled = np.asarray([resample_curve(section, num_samples) for section in sections])
    if len(resampled) == 1:
        result = resampled[0].copy()
        result[:, 0] = target_radius
        return result

    result = np.zeros((num_samples, 3), dtype=float)
    result[:, 0] = target_radius
    for point_index in range(num_samples):
        values = resampled[:, point_index, :]
        result[point_index, 1] = interp1d(
            values[:, 0], values[:, 1], kind="linear", fill_value="extrapolate"
        )(target_radius)
        result[point_index, 2] = interp1d(
            values[:, 0], values[:, 2], kind="linear", fill_value="extrapolate"
        )(target_radius)
    return result


def load_blade_profile(
    filepath: str | Path,
    target_section_idx: int = 1,
    target_row_index: int | None = None,
    swap_sides: bool = False,
    length_unit: str = "auto",
):
    """Load one section using the reference one-based API and mm output contract."""

    unit_info = detect_geomturbo_length_unit(filepath, row_index=target_row_index)
    selected_unit = normalize_length_unit(length_unit) or unit_info["unit"]
    scale_to_mm = length_unit_to_mm_scale(selected_unit)
    suction_sections, pressure_sections = read_geomturbo_sections(
        filepath, row_index=target_row_index
    )
    if not suction_sections or not pressure_sections:
        return None, None, None, None, None
    index = int(target_section_idx) - 1
    if index < 0 or index >= len(suction_sections):
        raise ValueError(
            f"section {target_section_idx} is out of range (total {len(suction_sections)})"
        )

    radii = np.concatenate((suction_sections[index][:, 0], pressure_sections[index][:, 0]))
    target_radius = float(np.mean(radii))
    suction = interpolate_at_radius(suction_sections, target_radius)
    pressure = interpolate_at_radius(pressure_sections, target_radius)
    if suction is None or pressure is None:
        return None, None, None, None, None

    all_points = np.concatenate((suction, pressure), axis=0)
    leading_edge = all_points[int(np.argmin(all_points[:, 2]))]
    suction_2d = np.column_stack((suction[:, 2] - leading_edge[2], suction[:, 1] - leading_edge[1]))
    pressure_2d = np.column_stack(
        (pressure[:, 2] - leading_edge[2], pressure[:, 1] - leading_edge[1])
    )
    if swap_sides:
        suction_2d, pressure_2d = pressure_2d, suction_2d
    return (
        suction_2d * scale_to_mm,
        pressure_2d * scale_to_mm,
        target_radius * scale_to_mm,
        leading_edge[1] * scale_to_mm,
        leading_edge[2] * scale_to_mm,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tokens(line: str) -> list[str]:
    return line.strip().split()


def _lower_tokens(line: str) -> list[str]:
    return [token.lower() for token in _tokens(line)]


def _is_ni_begin(line: str, block_name: str | None = None) -> bool:
    tokens = _lower_tokens(line)
    if len(tokens) < 2 or tokens[0] != "ni_begin":
        return False
    return block_name is None or tokens[1] == block_name.lower()


def _is_ni_end(line: str, block_name: str | None = None) -> bool:
    tokens = _lower_tokens(line)
    if len(tokens) < 2 or tokens[0] != "ni_end":
        return False
    return block_name is None or tokens[1] == block_name.lower()


def _extract_blocks(lines: list[str], block_name: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    i = 0
    while i < len(lines):
        if not _is_ni_begin(lines[i], block_name):
            i += 1
            continue

        start = i
        depth = 1
        i += 1
        while i < len(lines) and depth > 0:
            if _is_ni_begin(lines[i]):
                depth += 1
            elif _is_ni_end(lines[i]):
                depth -= 1
            i += 1

        if depth != 0:
            raise ValueError(f"unterminated NI_BEGIN {block_name} block")
        blocks.append(lines[start:i])

    return blocks


def _extract_block_spans(lines: list[str], block_name: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(lines):
        if not _is_ni_begin(lines[index], block_name):
            index += 1
            continue
        start = index
        depth = 1
        index += 1
        while index < len(lines) and depth > 0:
            if _is_ni_begin(lines[index]):
                depth += 1
            elif _is_ni_end(lines[index]):
                depth -= 1
            index += 1
        if depth != 0:
            raise ValueError(f"unterminated NI_BEGIN {block_name} block")
        spans.append((start + 1, index))
    return spans


def _parse_unit_metadata(lines: list[str]) -> tuple[str, float | None]:
    source_units: str | None = None
    units_factor: float | None = None

    for line in lines[:100]:
        tokens = _tokens(line)
        if not tokens:
            continue
        key = tokens[0].lower()
        if key == "units" and len(tokens) >= 2:
            source_units = normalize_length_unit(tokens[1])
        elif key == "units-factor" and len(tokens) >= 2:
            units_factor = float(tokens[1])

    if source_units is None:
        if units_factor is not None and abs(units_factor - 0.001) < 1e-12:
            source_units = "mm"
        elif units_factor is not None and abs(units_factor - 1.0) < 1e-12:
            source_units = "m"
        else:
            raise ValueError("geomTurbo file does not declare a supported UNITS value")

    return source_units, units_factor


def _source_to_meter_scale(source_units: str, units_factor: float | None) -> float:
    if source_units == "m":
        return 1.0
    if source_units == "mm":
        return 0.001
    if units_factor is not None:
        return units_factor
    raise ValueError("cannot determine source length scale")


def _parse_direct_value(block_lines: list[str], key: str) -> str | None:
    depth = 0
    wanted = key.lower()
    for line in block_lines[1:]:
        if _is_ni_begin(line):
            depth += 1
            continue
        if _is_ni_end(line):
            if depth == 0:
                break
            depth -= 1
            continue
        if depth != 0:
            continue

        tokens = _tokens(line)
        if len(tokens) >= 2 and tokens[0].lower() == wanted:
            return " ".join(tokens[1:])

    return None


def _parse_channel_curves(lines: list[str], scale: float) -> dict[str, ChannelCurve]:
    curves: dict[str, ChannelCurve] = {}

    for block in _extract_blocks(lines, "basic_curve"):
        name = (_parse_direct_value(block, "name") or "").strip().lower()
        if name not in {"hub", "shroud"}:
            continue

        points = _parse_zr_points(block, scale)
        curves[name] = ChannelCurve(name=name, points=points)

    missing = {"hub", "shroud"} - set(curves)
    if missing:
        raise ValueError(f"geomTurbo channel is missing curve(s): {', '.join(sorted(missing))}")
    return curves


def _parse_zr_points(block_lines: list[str], scale: float) -> list[list[float]]:
    for i, line in enumerate(block_lines):
        tokens = _lower_tokens(line)
        if not tokens or tokens[0] != "zr":
            continue
        if i + 1 >= len(block_lines):
            raise ValueError("ZR curve is missing point count")

        point_count = int(_tokens(block_lines[i + 1])[0])
        points: list[list[float]] = []
        for raw_line in block_lines[i + 2 : i + 2 + point_count]:
            values = _parse_float_values(raw_line, expected=2)
            points.append([values[0] * scale, values[1] * scale])

        if len(points) != point_count:
            raise ValueError(f"ZR curve expected {point_count} points, found {len(points)}")
        return points

    raise ValueError("basic_curve block has no ZR data")


def _detect_blade_source_columns(
    lines: list[str], channel_curves: dict[str, ChannelCurve], scale: float
) -> tuple[int, int]:
    raw_points: list[list[float]] = []
    for index, line in enumerate(lines):
        if line.strip().lower() != "xyz" or index + 1 >= len(lines):
            continue
        count = int(_tokens(lines[index + 1])[0])
        for raw_line in lines[index + 2 : index + 2 + min(count, 200)]:
            raw_points.append(_parse_float_values(raw_line, expected=3))
        if len(raw_points) >= 1000:
            break

    if not raw_points:
        raise ValueError("geomTurbo file has no XYZ blade points")
    if "hub" not in channel_curves or "shroud" not in channel_curves:
        raise ValueError("cannot identify geomTurbo radial column without hub and shroud curves")

    hub = np.asarray(channel_curves["hub"].points, dtype=float)
    shroud = np.asarray(channel_curves["shroud"].points, dtype=float)
    points = np.asarray(raw_points, dtype=float) * scale
    axial = points[:, 2]

    def radial_score(column: int) -> float:
        values = points[:, column]
        hub_radius = np.interp(axial, hub[:, 0], hub[:, 1])
        shroud_radius = np.interp(axial, shroud[:, 0], shroud[:, 1])
        lower = np.minimum(hub_radius, shroud_radius)
        upper = np.maximum(hub_radius, shroud_radius)
        outside = np.maximum(lower - values, 0.0) + np.maximum(values - upper, 0.0)
        midpoint = 0.5 * (lower + upper)
        span = np.maximum(upper - lower, 1e-12)
        return float(np.mean(outside / span) + 1e-6 * np.mean(np.abs(values - midpoint) / span))

    scores = [radial_score(0), radial_score(1)]
    if math.isclose(scores[0], scores[1], rel_tol=1e-6, abs_tol=1e-12):
        raise ValueError("cannot reliably identify radial and tangential XYZ columns")
    radial_column = int(np.argmin(scores))
    return radial_column, 1 - radial_column


def _parse_cascades(
    lines: list[str], scale: float, radial_column: int, tangential_column: int
) -> list[BladeCascade]:
    cascades: list[BladeCascade] = []

    for cascade_idx, row_block in enumerate(_extract_blocks(lines, "nirow")):
        row_name = _parse_direct_value(row_block, "name") or f"row{cascade_idx + 1}"
        periodicity = _parse_optional_int(_parse_direct_value(row_block, "periodicity"))
        rpm = _parse_optional_float(_parse_direct_value(row_block, "rotation_speed"))
        blade_name = _parse_blade_name(row_block)
        tip_gap = _parse_tip_gap(row_block, scale)
        sections = _parse_cascade_sections(
            row_block, scale, radial_column, tangential_column
        )

        cascades.append(
            BladeCascade(
                cascade_idx=cascade_idx,
                cascade_id=f"cascade_{cascade_idx}",
                name=row_name,
                blade_name=blade_name,
                periodicity=periodicity,
                blade_count=periodicity,
                rpm=rpm,
                tip_gap=tip_gap,
                sections=sections,
            )
        )

    return cascades


def _parse_tip_gap(row_block: list[str], scale: float) -> TipGapValues | None:
    blade_blocks = _extract_blocks(row_block, "niblade")
    if not blade_blocks:
        return None
    gap_blocks = _extract_blocks(blade_blocks[0], "nitipgap")
    if not gap_blocks:
        return None
    if len(gap_blocks) != 1:
        raise ValueError("NIBlade must not contain multiple NITipGap blocks")
    leading = _parse_optional_float(
        _parse_direct_value(gap_blocks[0], "width_at_leading_edge")
    )
    trailing = _parse_optional_float(
        _parse_direct_value(gap_blocks[0], "width_at_trailing_edge")
    )
    if leading is None or trailing is None:
        raise ValueError("NITipGap requires leading- and trailing-edge widths")
    return TipGapValues(
        leading_edge_m=leading * scale,
        trailing_edge_m=trailing * scale,
    )

def _parse_blade_name(row_block: list[str]) -> str | None:
    blade_blocks = _extract_blocks(row_block, "niblade")
    if not blade_blocks:
        return None
    return _parse_direct_value(blade_blocks[0], "name")


def _parse_cascade_sections(
    row_block: list[str], scale: float, radial_column: int, tangential_column: int
) -> list[BladeSection]:
    geometry_blocks = _extract_blocks(row_block, "nibladegeometry")
    suction_sections: list[list[list[float]]] = []
    pressure_sections: list[list[list[float]]] = []

    for geometry_block in geometry_blocks:
        parsed = _parse_geometry_sections(
            geometry_block, scale, radial_column, tangential_column
        )
        suction_sections.extend(parsed["suction"])
        pressure_sections.extend(parsed["pressure"])

    section_count = max(len(suction_sections), len(pressure_sections))
    sections: list[BladeSection] = []
    for section_idx in range(section_count):
        sections.append(
            BladeSection(
                section_idx=section_idx,
                section_id=f"section_{section_idx}",
                suction_points=_list_get(suction_sections, section_idx),
                pressure_points=_list_get(pressure_sections, section_idx),
            )
        )
    return sections


def _parse_geometry_sections(
    geometry_block: list[str],
    scale: float,
    radial_column: int,
    tangential_column: int,
) -> dict[str, list[list[list[float]]]]:
    sections: dict[str, list[list[list[float]]]] = {"suction": [], "pressure": []}
    current_side: str | None = None
    i = 0

    while i < len(geometry_block):
        stripped = geometry_block[i].strip()
        lowered = stripped.lower()
        if lowered in {"suction", "pressure"}:
            current_side = lowered
            i += 1
            continue

        if lowered == "xyz" and current_side is not None:
            if i + 1 >= len(geometry_block):
                raise ValueError("XYZ block is missing point count")

            point_count = int(_tokens(geometry_block[i + 1])[0])
            points: list[list[float]] = []
            for raw_line in geometry_block[i + 2 : i + 2 + point_count]:
                values = _parse_float_values(raw_line, expected=3)
                radial = values[radial_column]
                tangent = values[tangential_column]
                axial = values[2]
                points.append([axial * scale, tangent * scale, radial * scale])

            if len(points) != point_count:
                raise ValueError(f"XYZ block expected {point_count} points, found {len(points)}")

            sections[current_side].append(points)
            i += 2 + point_count
            continue

        i += 1

    return sections


def _parse_float_values(line: str, expected: int) -> list[float]:
    tokens = _tokens(line)
    if len(tokens) < expected:
        raise ValueError(f"expected {expected} numeric values, got: {line!r}")
    return [float(token) for token in tokens[:expected]]


def _parse_optional_int(value: str | None) -> int | None:
    if value is None:
        return None
    stripped = value.strip().lstrip("+")
    try:
        return int(stripped)
    except ValueError:
        numeric = float(stripped)
        if not math.isfinite(numeric) or not numeric.is_integer():
            raise ValueError(f"expected integer value, got: {value!r}")
        return int(numeric)


def _parse_optional_float(value: str | None) -> float | None:
    if value is None:
        return None
    return float(value.strip())


def _list_get(values: list[list[list[float]]], index: int) -> list[list[float]]:
    if index >= len(values):
        return []
    return values[index]
