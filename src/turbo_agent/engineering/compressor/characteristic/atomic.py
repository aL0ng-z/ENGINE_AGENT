"""Platform-neutral characteristic-line data handling.

No CFX executable, process-management, or platform policy belongs here.  Keeping
these helpers deterministic gives platform execution and artifact handling one
interpretation of filenames and performance data without coupling solver commands.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import math
from os import PathLike
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence, TypeVar

_InitialField = TypeVar("_InitialField")
_REQUIRED_PERFORMANCE_FIELDS = ("MassFlow", "Efficiency", "PressureRatio")


def format_pressure(pressure: int) -> str:
    """Return the legacy filename token for a backpressure value.

    Existing engineering cases encode a negative pressure by replacing the minus
    sign with a leading zero (for example, ``-1000`` becomes ``"01000"``).
    """

    return f"0{abs(pressure)}" if pressure < 0 else str(pressure)


def nearest_initial_field(
    target_pressure: int,
    available_fields: Mapping[int, _InitialField],
) -> _InitialField:
    """Return the initial field at the closest successfully solved pressure."""

    if not available_fields:
        raise ValueError("No available initial-field files")
    nearest_pressure = min(
        available_fields,
        key=lambda pressure: abs(pressure - target_pressure),
    )
    return available_fields[nearest_pressure]


def parse_numeric_value(value: Any) -> float:
    """Convert a scalar or a CFX value with bracketed units to ``float``.

    Invalid and unsupported values intentionally map to ``0.0`` to retain the
    behavior of both legacy characteristic-line scripts.
    """

    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        value_text = value.strip()
        if "[" in value_text:
            value_text = value_text.split("[", 1)[0].strip()
        try:
            return float(value_text)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _finite_numeric_value(value: Any, *, field: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} 不能为布尔值")
    candidate = value
    if isinstance(value, str):
        candidate = value.strip()
        if "[" in candidate:
            candidate = candidate.split("[", 1)[0].strip()
        if not candidate:
            raise ValueError(f"{field} 不能为空")
    try:
        parsed = float(candidate)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 不是可解析数值: {value!r}") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{field} 必须为有限数: {value!r}")
    return parsed


def validate_performance_point(
    point: Mapping[str, Any],
    *,
    expected_pressure: Any | None = None,
) -> dict[str, Any]:
    """Validate one complete finite characteristic operating point."""

    if not isinstance(point, Mapping):
        raise ValueError("性能点必须为映射")
    missing = [field for field in _REQUIRED_PERFORMANCE_FIELDS if field not in point]
    if "BackPressure" not in point:
        missing.insert(0, "BackPressure")
    if missing:
        raise ValueError(f"性能点缺少字段: {', '.join(missing)}")

    pressure = _finite_numeric_value(point["BackPressure"], field="BackPressure")
    for field in _REQUIRED_PERFORMANCE_FIELDS:
        _finite_numeric_value(point[field], field=field)
    if expected_pressure is not None:
        expected = _finite_numeric_value(expected_pressure, field="expected BackPressure")
        if pressure != expected:
            raise ValueError(
                f"BackPressure 与请求不一致: 实际 {point['BackPressure']!r}, "
                f"期望 {expected_pressure!r}"
            )
    return dict(point)


def parse_performance_lines(lines: Sequence[str], pressure: int) -> dict[str, Any]:
    """Parse the first header/value pair of a tab-separated CFX performance table."""

    if len(lines) < 2:
        return {"error": "性能数据不完整：至少需要表头和一行数据"}

    headers = lines[0].strip().split("\t")
    values = lines[1].strip().split("\t")
    if len(headers) != len(values):
        return {
            "error": (
                "性能数据不完整：表头与数据列数量不一致 " f"({len(headers)} != {len(values)})"
            )
        }
    performance_data: dict[str, Any] = {"BackPressure": pressure}
    for header, value in zip(headers, values):
        performance_data[header] = value.strip()
    try:
        return validate_performance_point(
            performance_data,
            expected_pressure=pressure,
        )
    except ValueError as exc:
        return {"error": f"性能数据无效: {exc}"}


def read_performance_tsv(
    performance_file: str | PathLike[str],
    pressure: int,
) -> dict[str, Any]:
    """Read and parse a UTF-8 CFX performance table.

    I/O errors deliberately propagate so each platform adapter can retain its
    established localized error message.
    """

    with Path(performance_file).open("r", encoding="utf-8") as stream:
        return parse_performance_lines(stream.readlines(), pressure)


def write_characteristic_csv(
    output_file: str | PathLike[str],
    characteristic_data: Iterable[Mapping[str, Any]],
) -> None:
    """Write the stable single-speed CSV wire format used by both workflows."""

    with Path(output_file).open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["BackPressure(Pa)", "MassFlow(kg/s)", "PressureRatio", "Efficiency"])
        for record in characteristic_data:
            writer.writerow(
                [
                    record.get("BackPressure", 0),
                    parse_numeric_value(record.get("MassFlow", 0)),
                    parse_numeric_value(record.get("PressureRatio", 0)),
                    parse_numeric_value(record.get("Efficiency", 0)),
                ]
            )


def write_multi_speed_csv(
    output_file: str | PathLike[str],
    all_speed_data: Mapping[float, Iterable[Mapping[str, Any]]],
    design_rpm: float,
) -> None:
    """Write the stable merged multi-speed CSV wire format."""

    with Path(output_file).open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "Speed(%)",
                "RPM",
                "BackPressure(Pa)",
                "MassFlow(kg/s)",
                "PressureRatio",
                "Efficiency",
            ]
        )
        for speed_fraction in sorted(all_speed_data, reverse=True):
            rpm = design_rpm * speed_fraction
            for record in all_speed_data[speed_fraction]:
                writer.writerow(
                    [
                        format_speed_percentage(speed_fraction),
                        f"{rpm:.12g}",
                        record.get("BackPressure", 0),
                        parse_numeric_value(record.get("MassFlow", 0)),
                        parse_numeric_value(record.get("PressureRatio", 0)),
                        parse_numeric_value(record.get("Efficiency", 0)),
                    ]
                )


def format_speed_percentage(speed_fraction: float) -> str:
    """Format an exact user speed identity without display-only rounding."""

    return f"{float(speed_fraction) * 100:.12g}"


@dataclass(frozen=True)
class CharacteristicStatistics:
    """Normalized values and key point indexes used by text reports."""

    mass_flows: tuple[float, ...]
    pressure_ratios: tuple[float, ...]
    efficiencies: tuple[float, ...]
    choke_index: int
    peak_efficiency_index: int
    near_stall_index: int


def build_characteristic_statistics(
    characteristic_data: Sequence[Mapping[str, Any]],
) -> CharacteristicStatistics:
    """Calculate the common report statistics without applying presentation policy."""

    if not characteristic_data:
        raise ValueError("Characteristic-line data is empty")

    mass_flows = tuple(
        parse_numeric_value(record.get("MassFlow", 0)) for record in characteristic_data
    )
    pressure_ratios = tuple(
        parse_numeric_value(record.get("PressureRatio", 0)) for record in characteristic_data
    )
    efficiencies = tuple(
        parse_numeric_value(record.get("Efficiency", 0)) for record in characteristic_data
    )
    return CharacteristicStatistics(
        mass_flows=mass_flows,
        pressure_ratios=pressure_ratios,
        efficiencies=efficiencies,
        choke_index=mass_flows.index(max(mass_flows)),
        peak_efficiency_index=efficiencies.index(max(efficiencies)),
        near_stall_index=len(characteristic_data) - 1,
    )
