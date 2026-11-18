#!/usr/bin/env python3
"""Fluent HDF5 统计、可视化、HTML 报告和命令行入口。"""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Mapping, Sequence

import h5py
import matplotlib
import numpy as np

from engine_agent.core.display import display_number

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.tri as mtri  # noqa: E402

from .fluent_hdf5 import (
    PostprocessError,
    SurfaceData,
    SurfaceMesh,
    load_surfaces,
    read_case_metadata,
    read_face_zones,
    read_operating_pressure,
    read_residuals,
    read_surface_mesh,
)
from .tecplot_v112 import (
    TecplotFormatError,
    TecplotSurface,
    build_polygon_faces,
    read_surface_zone,
)


BATCH_ROOT = Path(__file__).resolve().parent
DEFAULT_SUMMARY_SURFACES = ("fuelinlet", "airinlet", "outlet")
GEOMETRY_SURFACES = (
    "f_zone_v7---1:1",
    "p1",
    "p1-shadow",
    "airinlet",
    "fuelinlet",
    "outlet",
)
GENERATED_FILES = (
    "summary.json",
    "performance.json",
    "performance_history.csv",
    "performance_history.png",
    "surface_summary.csv",
    "residual_history.csv",
    "residuals.png",
    "surface_fields.png",
    "mid_total_temperature.png",
    "geometry_overview.png",
    "report.html",
)
_BASE_PERFORMANCE_METRIC_KEYS = (
    "mass_flow_air_in_kg_s",
    "mass_flow_fuel_in_kg_s",
    "mass_flow_out_kg_s",
    "total_pressure_air_in_pa",
    "total_pressure_out_pa",
    "total_temperature_air_in_k",
    "total_temperature_out_k",
)
_HEAT_METRIC_KEYS = (
    "sensible_heat_air_in_w",
    "sensible_heat_fuel_in_w",
    "sensible_heat_out_w",
)
PERFORMANCE_METRIC_KEYS = (
    *_BASE_PERFORMANCE_METRIC_KEYS,
    *_HEAT_METRIC_KEYS,
)
PERFORMANCE_HISTORY_SOURCE_NAME = "performance_history.out"
PERFORMANCE_HISTORY_CSV_COLUMNS = (
    "iteration",
    "mass_flow_air_in_kg_s",
    "mass_flow_fuel_in_kg_s",
    "mass_flow_out_kg_s",
    "total_pressure_air_in_pa_abs",
    "total_pressure_out_pa_abs",
    "total_temperature_air_in_k",
    "total_temperature_out_k",
    "sensible_heat_air_in_w",
    "sensible_heat_fuel_in_w",
    "sensible_heat_out_w",
    "total_pressure_loss_pct",
    "temperature_rise_k",
    "combustion_efficiency_pct",
    "mass_imbalance_pct",
)
_PRESSURE_HISTORY_KEYS = (
    "total_pressure_air_in_pa",
    "total_pressure_out_pa",
)
PERFORMANCE_MARKER_BEGIN = "__PERFORMANCE_METRIC_BEGIN__:"
PERFORMANCE_MARKER_END = "__PERFORMANCE_METRIC_END__:"
_PERFORMANCE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"[-+]?(?:(?:\d+(?:\.\d*)?)|(?:\.\d+))(?:[eEdD][-+]?\d+)?"
    r"(?![A-Za-z0-9_.])"
)
_PERFORMANCE_NUMBER_FULL_RE = re.compile(
    r"[-+]?(?:(?:\d+(?:\.\d*)?)|(?:\.\d+))(?:[eEdD][-+]?\d+)?\Z"
)
_REPORT_TOKEN_RE = re.compile(r'"([^"]*)"|([^\s()]+)')
_ITERATE_COMMAND_RE = re.compile(r"/solve/iterate\s+(\d+)")
_RESIDUAL_ROW_RE = re.compile(
    r"^\s*(\d+)\s+[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?\s+"
    r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
)


def _read_optional_status(case_dir: Path) -> dict[str, object]:
    path = case_dir / "status.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PostprocessError(f"无法解析 {path}：{exc}") from exc
    return value if isinstance(value, dict) else {}


def _finite_float(value: object) -> float | None:
    """Return a finite float, or ``None`` for missing/illegal input."""

    if isinstance(value, bool):
        return None
    try:
        converted = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return converted if math.isfinite(converted) else None


def _append_unique(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)


def parse_performance_report(path: Path | str) -> dict[str, object]:
    """Parse the ten marker-delimited Fluent performance report values.

    Each marker block must contain exactly one finite numeric token.  Simple
    ``key=value`` lines are accepted as a compatibility fallback for hand-made
    fixtures and diagnostics.  Parse failures are returned as validation
    reasons so a historical case can still produce the rest of its report.
    """

    report_path = Path(path)
    values: dict[str, float | None] = {key: None for key in PERFORMANCE_METRIC_KEYS}
    errors: list[str] = []
    try:
        size = report_path.stat().st_size
        if not report_path.is_file() or size == 0:
            raise OSError("missing or empty")
        text = report_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {
            "path": str(report_path),
            "bytes": 0,
            "values": values,
            "errors": ["performance_report_missing_or_empty"],
        }

    numeric_pattern = _PERFORMANCE_NUMBER_RE.pattern
    for key in PERFORMANCE_METRIC_KEYS:
        begin_marker = f"{PERFORMANCE_MARKER_BEGIN}{key}"
        end_marker = f"{PERFORMANCE_MARKER_END}{key}"
        begin_count = text.count(begin_marker)
        end_count = text.count(end_marker)
        block: str | None = None
        if begin_count == 1 and end_count == 1:
            begin = text.find(begin_marker) + len(begin_marker)
            end = text.find(end_marker, begin)
            if end >= begin:
                block = text[begin:end]
        if block is not None:
            numeric_tokens = _PERFORMANCE_NUMBER_RE.findall(block)
        elif begin_count == 0 and end_count == 0:
            assignments = re.findall(
                rf"(?m)^\s*{re.escape(key)}\s*=\s*({numeric_pattern})\s*$",
                text,
            )
            numeric_tokens = assignments
        else:
            numeric_tokens = []

        converted = [
            _finite_float(token.replace("D", "E").replace("d", "e"))
            for token in numeric_tokens
        ]
        finite_values = [value for value in converted if value is not None]
        if len(numeric_tokens) == 1 and len(finite_values) == 1:
            values[key] = finite_values[0]
        elif key in _BASE_PERFORMANCE_METRIC_KEYS:
            _append_unique(errors, f"missing_or_invalid_report_value:{key}")

    if not all(values[key] is not None for key in _HEAT_METRIC_KEYS):
        _append_unique(errors, "missing_or_invalid_report_energy_values")

    return {
        "path": str(report_path),
        "bytes": size,
        "values": values,
        "errors": errors,
    }


def _report_tokens(line: str) -> list[str]:
    return [
        (match.group(1) if match.group(1) is not None else match.group(2))
        for match in _REPORT_TOKEN_RE.finditer(line.replace("|", " "))
    ]


def _history_float(token: str) -> float | None:
    if not _PERFORMANCE_NUMBER_FULL_RE.fullmatch(token):
        return None
    return _finite_float(token.replace("D", "E").replace("d", "e"))


def _normalized_history_record(
    raw_record: Mapping[str, float | int],
    operating_pressure_pa: float,
    fuel_lhv_j_kg: object,
) -> tuple[dict[str, float | int | None], dict[str, float]]:
    values = {key: float(raw_record[key]) for key in PERFORMANCE_METRIC_KEYS}
    for key in _PRESSURE_HISTORY_KEYS:
        values[key] += operating_pressure_pa
    performance = calculate_performance(values, fuel_lhv_j_kg)
    metrics = performance["metrics"]
    normalized: dict[str, float | int | None] = {
        "iteration": int(raw_record["iteration"]),
        "mass_flow_air_in_kg_s": values["mass_flow_air_in_kg_s"],
        "mass_flow_fuel_in_kg_s": values["mass_flow_fuel_in_kg_s"],
        "mass_flow_out_kg_s": values["mass_flow_out_kg_s"],
        "total_pressure_air_in_pa_abs": values["total_pressure_air_in_pa"],
        "total_pressure_out_pa_abs": values["total_pressure_out_pa"],
        "total_temperature_air_in_k": values["total_temperature_air_in_k"],
        "total_temperature_out_k": values["total_temperature_out_k"],
        "sensible_heat_air_in_w": values["sensible_heat_air_in_w"],
        "sensible_heat_fuel_in_w": values["sensible_heat_fuel_in_w"],
        "sensible_heat_out_w": values["sensible_heat_out_w"],
        "total_pressure_loss_pct": metrics["total_pressure_loss_pct"],
        "temperature_rise_k": metrics["temperature_rise_k"],
        "combustion_efficiency_pct": metrics["combustion_efficiency_pct"],
        "mass_imbalance_pct": metrics["mass_imbalance_pct"],
    }
    return normalized, values


def parse_performance_history(
    path: Path | str,
    *,
    operating_pressure_pa: object,
    expected_final_iteration: int | None = None,
    fuel_lhv_j_kg: object = None,
) -> dict[str, object]:
    """解析 Fluent 原生报告历史，只发布完整且满足十列合同的记录。"""

    source = Path(path)
    errors: list[str] = []
    try:
        raw = source.read_bytes()
    except OSError:
        raw = b""
    if not raw:
        return {
            "path": str(source),
            "bytes": 0,
            "columns": [],
            "raw_records": [],
            "records": [],
            "values": {key: None for key in PERFORMANCE_METRIC_KEYS},
            "final_iteration": None,
            "ignored_partial_line": False,
            "errors": ["performance_history_missing_or_empty"],
        }

    text = raw.decode("utf-8", errors="replace")
    ignored_partial_line = not raw.endswith((b"\n", b"\r"))
    lines = text.splitlines()
    if ignored_partial_line and lines:
        lines.pop()

    expected_columns = set(PERFORMANCE_METRIC_KEYS)
    active_columns: list[str] | None = None
    observed_columns: list[str] = []
    raw_records: list[dict[str, float | int]] = []
    seen_iterations: set[int] = set()

    for line_number, line in enumerate(lines, start=1):
        tokens = _report_tokens(line)
        if not tokens:
            continue
        if tokens[0].casefold() in {"iteration", "iter"}:
            columns = tokens[1:]
            if len(columns) == 1 and columns[0].casefold().endswith("etc.."):
                continue
            duplicates = sorted({name for name in columns if columns.count(name) > 1})
            for name in duplicates:
                _append_unique(errors, f"duplicate_report_column:{name}")
            missing = sorted(expected_columns - set(columns))
            unexpected = sorted(set(columns) - expected_columns)
            for name in missing:
                _append_unique(errors, f"missing_report_column:{name}")
            for name in unexpected:
                _append_unique(errors, f"unexpected_report_column:{name}")
            if (
                not duplicates
                and not missing
                and not unexpected
                and len(columns) == len(PERFORMANCE_METRIC_KEYS)
            ):
                active_columns = columns
                observed_columns = columns
            continue
        if active_columns is None or not re.fullmatch(r"\d+", tokens[0]):
            continue
        iteration = int(tokens[0])
        if len(tokens) != len(active_columns) + 1:
            _append_unique(errors, f"invalid_history_row:{line_number}")
            continue
        parsed_values = [_history_float(token) for token in tokens[1:]]
        if any(value is None for value in parsed_values):
            _append_unique(errors, f"non_finite_history_row:{iteration}")
            continue
        if iteration in seen_iterations:
            _append_unique(errors, f"duplicate_history_iteration:{iteration}")
            continue
        if raw_records and iteration <= int(raw_records[-1]["iteration"]):
            _append_unique(errors, f"non_monotonic_history_iteration:{iteration}")
            continue
        if raw_records and iteration != int(raw_records[-1]["iteration"]) + 1:
            _append_unique(
                errors,
                "missing_history_iteration:"
                f"{int(raw_records[-1]['iteration']) + 1}-{iteration - 1}",
            )
        record: dict[str, float | int] = {"iteration": iteration}
        record.update(zip(active_columns, parsed_values, strict=True))
        raw_records.append(record)
        seen_iterations.add(iteration)

    if active_columns is None:
        _append_unique(errors, "performance_history_header_missing_or_invalid")
    if not raw_records:
        _append_unique(errors, "performance_history_has_no_complete_rows")

    operating_pressure = _finite_float(operating_pressure_pa)
    if operating_pressure is None:
        _append_unique(errors, "invalid_operating_pressure")

    records: list[dict[str, float | int | None]] = []
    final_values: dict[str, float | None] = {
        key: None for key in PERFORMANCE_METRIC_KEYS
    }
    if operating_pressure is not None:
        for raw_record in raw_records:
            normalized, values = _normalized_history_record(
                raw_record, operating_pressure, fuel_lhv_j_kg
            )
            records.append(normalized)
            final_values = values

    final_iteration = int(raw_records[-1]["iteration"]) if raw_records else None
    if expected_final_iteration is not None and final_iteration != expected_final_iteration:
        _append_unique(
            errors,
            "performance_history_final_iteration_mismatch:"
            f"expected={expected_final_iteration},actual={final_iteration}",
        )
    return {
        "path": str(source),
        "bytes": len(raw),
        "columns": observed_columns,
        "raw_records": raw_records,
        "records": records,
        "values": final_values,
        "final_iteration": final_iteration,
        "ignored_partial_line": ignored_partial_line,
        "errors": errors,
    }


def render_performance_report(values: Mapping[str, object]) -> str:
    """由一条已验证的历史记录生成兼容的标记式性能报告。"""

    lines: list[str] = []
    for key in PERFORMANCE_METRIC_KEYS:
        value = _finite_float(values.get(key))
        if value is None:
            raise PostprocessError(f"无法生成 performance_report.out：{key} 非有限")
        lines.extend(
            (
                f"{PERFORMANCE_MARKER_BEGIN}{key}",
                format(value, ".17g"),
                f"{PERFORMANCE_MARKER_END}{key}",
            )
        )
    return "\n".join(lines) + "\n"


def calculate_performance(
    report_values: Mapping[str, object],
    fuel_lhv_j_kg: object,
    *,
    geometry_id: str | None = None,
    parse_errors: Sequence[str] = (),
    source_report: str | None = None,
    source_report_bytes: int = 0,
) -> dict[str, object]:
    """Calculate combustor performance while retaining Fluent's raw signs."""

    raw: dict[str, float | None] = {
        key: _finite_float(report_values.get(key)) for key in PERFORMANCE_METRIC_KEYS
    }
    reasons = list(dict.fromkeys(parse_errors))
    for key in _BASE_PERFORMANCE_METRIC_KEYS:
        value = raw[key]
        if value is None:
            _append_unique(reasons, f"missing_or_invalid_report_value:{key}")

    lhv = _finite_float(fuel_lhv_j_kg)
    if lhv is None or lhv <= 0:
        lhv = None
        _append_unique(reasons, "invalid_fuel_lhv")

    fuel_flow = raw["mass_flow_fuel_in_kg_s"]
    if fuel_flow is None or abs(fuel_flow) == 0:
        _append_unique(reasons, "invalid_fuel_mass_flow")

    air_flow = raw["mass_flow_air_in_kg_s"]
    outlet_flow = raw["mass_flow_out_kg_s"]
    mass_flow_net: float | None = None
    mass_flow_reference: float | None = None
    mass_imbalance: float | None = None
    if air_flow is not None and fuel_flow is not None and outlet_flow is not None:
        mass_flow_net = air_flow + fuel_flow + outlet_flow
        mass_flow_reference = abs(air_flow) + abs(fuel_flow)
        if mass_flow_reference > 0:
            mass_imbalance = abs(mass_flow_net) / mass_flow_reference
    if mass_imbalance is None or not math.isfinite(mass_imbalance):
        _append_unique(reasons, "invalid_mass_balance_reference")
    elif mass_imbalance > 0.01:
        _append_unique(reasons, "mass_imbalance_exceeds_1pct")

    pressure_loss: float | None = None
    pressure_air = raw["total_pressure_air_in_pa"]
    pressure_out = raw["total_pressure_out_pa"]
    if pressure_air is not None and pressure_out is not None and pressure_air != 0:
        pressure_loss = (pressure_air - pressure_out) / pressure_air
    if pressure_loss is None or not math.isfinite(pressure_loss):
        pressure_loss = None
        _append_unique(reasons, "non_finite_total_pressure_loss")

    temperature_rise: float | None = None
    temperature_air = raw["total_temperature_air_in_k"]
    temperature_out = raw["total_temperature_out_k"]
    if temperature_air is not None and temperature_out is not None:
        temperature_rise = temperature_out - temperature_air
    if temperature_rise is None or not math.isfinite(temperature_rise):
        temperature_rise = None
        _append_unique(reasons, "non_finite_temperature_rise")

    efficiency: float | None = None
    heat_air = raw["sensible_heat_air_in_w"]
    heat_fuel = raw["sensible_heat_fuel_in_w"]
    heat_out = raw["sensible_heat_out_w"]
    heat_values_available = all(
        value is not None for value in (heat_air, heat_fuel, heat_out)
    )
    heat_flux_resolved = bool(
        heat_values_available
        and any(
            abs(float(value)) > 1.0e-12
            for value in (heat_air, heat_fuel, heat_out)
            if value is not None
        )
    )
    energy_balance_source: str | None = None
    if (
        heat_flux_resolved
        and heat_air is not None
        and heat_fuel is not None
        and heat_out is not None
        and fuel_flow is not None
        and abs(fuel_flow) > 0
        and lhv is not None
    ):
        efficiency = (
            abs(heat_out) - abs(heat_air) - abs(heat_fuel)
        ) / (abs(fuel_flow) * lhv)
        energy_balance_source = "sensible_heat_rate"
    if not heat_flux_resolved:
        _append_unique(reasons, "sensible_heat_flux_unavailable")
    elif efficiency is None or not math.isfinite(efficiency) or not 0 <= efficiency <= 1.0:
        efficiency = None
        _append_unique(reasons, "combustion_efficiency_out_of_range")

    metrics = {
        "total_pressure_loss_fraction": pressure_loss,
        "total_pressure_loss_pct": pressure_loss * 100 if pressure_loss is not None else None,
        "temperature_rise_k": temperature_rise,
        "combustion_efficiency_fraction": efficiency,
        "combustion_efficiency_pct": efficiency * 100 if efficiency is not None else None,
        # Retain the concise legacy-facing name as a fraction.
        "combustion_efficiency": efficiency,
        "combustion_efficiency_energy_source": energy_balance_source,
        "mass_flow_net_signed_kg_s": mass_flow_net,
        "mass_flow_reference_kg_s": mass_flow_reference,
        "mass_imbalance_fraction": mass_imbalance,
        "mass_imbalance_pct": mass_imbalance * 100 if mass_imbalance is not None else None,
    }
    performance_status = (
        "valid"
        if not reasons
        else (
            "partial"
            if set(reasons) <= {"sensible_heat_flux_unavailable"}
            else "invalid"
        )
    )
    return {
        "geometry_id": geometry_id,
        "performance_status": performance_status,
        "convergence_status": "not_evaluated",
        "invalid_reasons": reasons,
        "fuel_lhv_j_kg": lhv,
        "raw_report_values": raw,
        "metrics": metrics,
        "source_report": source_report,
        "source_report_bytes": source_report_bytes,
    }


def _last_requested_iterations(path: Path) -> int | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = _ITERATE_COMMAND_RE.findall(text)
    return int(matches[-1]) if matches else None


def read_iteration_window(
    case_dir: Path, status_iterations: int | None
) -> dict[str, object]:
    """从状态、Journal 和日志核对增量 ITS 与 Fluent 累计迭代号。"""

    journal_iterations = _last_requested_iterations(case_dir / "generated.jou")
    log_path = case_dir / "fluent.log"
    log_iterations = _last_requested_iterations(log_path)
    iteration_rows: list[int] = []
    if log_path.is_file():
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        command_indexes = [
            index for index, line in enumerate(lines) if _ITERATE_COMMAND_RE.search(line)
        ]
        if command_indexes:
            for line in lines[command_indexes[-1] + 1 :]:
                if iteration_rows and line.lstrip().startswith(">"):
                    break
                match = _RESIDUAL_ROW_RE.match(line)
                if match:
                    value = int(match.group(1))
                    if not iteration_rows or value != iteration_rows[-1]:
                        iteration_rows.append(value)

    baseline = iteration_rows[0] if iteration_rows else None
    final = iteration_rows[-1] if iteration_rows else None
    executed = final - baseline if baseline is not None and final is not None else None
    requested_values = [
        value
        for value in (status_iterations, journal_iterations, log_iterations)
        if value is not None
    ]
    requests_consistent = bool(requested_values) and len(set(requested_values)) == 1
    matches_request = (
        requests_consistent
        and executed is not None
        and executed == requested_values[0]
        and len(iteration_rows) == executed + 1
    )
    return {
        "its_meaning": "incremental_iterations",
        "requested_iterations_status": status_iterations,
        "requested_iterations_journal": journal_iterations,
        "requested_iterations_log": log_iterations,
        "baseline_iteration": baseline,
        "first_executed_iteration": baseline + 1 if baseline is not None else None,
        "final_iteration": final,
        "executed_iterations_observed": executed,
        "residual_rows_in_log_window": len(iteration_rows),
        "requests_consistent": requests_consistent,
        "matches_request": matches_request,
    }


def _weighted_mean(values: np.ndarray | None, weights: np.ndarray) -> float | None:
    if values is None:
        return None
    values = np.asarray(values, dtype=float)
    valid = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if not valid.any():
        return None
    return float(np.average(values[valid], weights=weights[valid]))


def summarize_surface(
    surface: SurfaceData, operating_pressure: float | None
) -> dict[str, object]:
    fields = surface.fields
    velocity = None
    if all(name in fields for name in ("SV_U", "SV_V", "SV_W")):
        velocity = np.sqrt(fields["SV_U"] ** 2 + fields["SV_V"] ** 2 + fields["SV_W"] ** 2)
    pressure = _weighted_mean(fields.get("SV_P"), surface.areas)
    flux = fields.get("SV_FLUX")
    signed_flow = float(np.nansum(flux)) if flux is not None else None
    return {
        "zone": surface.zone.name,
        "face_count": surface.zone.face_count,
        "area_m2": float(surface.areas.sum()),
        "mass_flow_signed_kg_s": signed_flow,
        "mass_flow_magnitude_kg_s": abs(signed_flow) if signed_flow is not None else None,
        "adjacent_cell_static_pressure_area_mean_pa_gauge": pressure,
        "adjacent_cell_static_pressure_area_mean_pa_abs": (
            pressure + operating_pressure
            if pressure is not None and operating_pressure is not None
            else None
        ),
        "adjacent_cell_static_temperature_area_mean_k": _weighted_mean(
            fields.get("SV_T"), surface.areas
        ),
        "adjacent_cell_velocity_area_mean_m_s": _weighted_mean(velocity, surface.areas),
        "adjacent_cell_mixture_fraction_area_mean": _weighted_mean(
            fields.get("SV_FMEAN"), surface.areas
        ),
    }


def summarize_residuals(
    residuals: Mapping[str, tuple[np.ndarray, np.ndarray]], segment_start: float | None
) -> dict[str, dict[str, float]]:
    summary: dict[str, dict[str, float]] = {}
    for name, (iterations, values) in residuals.items():
        if segment_start is not None:
            segment = values[iterations > segment_start]
        else:
            segment = values
        if not len(segment):
            segment = values
        initial = float(segment[0])
        final = float(segment[-1])
        summary[name] = {
            "final": final,
            "minimum": float(values.min()),
            "current_run_initial": initial,
            "current_run_final_to_initial_ratio": final / initial if initial > 0 else math.nan,
        }
    return summary


def _write_text_atomic(path: Path, text: str) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as stream:
            temporary_name = stream.name
            stream.write(text)
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def _write_csv_atomic(path: Path, rows: Sequence[Mapping[str, object]], headers: Sequence[str]) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as stream:
            temporary_name = stream.name
            writer = csv.DictWriter(stream, fieldnames=headers, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def _save_figure_atomic(figure: plt.Figure, path: Path, dpi: int) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{path.stem}.", suffix=".png", dir=path.parent, delete=False
        ) as stream:
            temporary_name = stream.name
        figure.savefig(temporary_name, dpi=dpi, bbox_inches="tight")
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        plt.close(figure)
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def plot_performance_history(
    records: Sequence[Mapping[str, object]],
    path: Path,
    *,
    dpi: int,
) -> None:
    """绘制质量流量、压温、燃烧效率和质量守恒历史。"""

    if not records:
        raise PostprocessError("无法绘制空的性能历史")
    iterations = np.asarray([record["iteration"] for record in records], dtype=float)
    groups = (
        (
            "Mass flow magnitude [kg/s]",
            (
                ("Air inlet", "mass_flow_air_in_kg_s", True),
                ("Fuel inlet", "mass_flow_fuel_in_kg_s", True),
                ("Outlet", "mass_flow_out_kg_s", True),
            ),
        ),
        (
            "Total pressure [Pa abs]",
            (
                ("Air inlet", "total_pressure_air_in_pa_abs", False),
                ("Outlet", "total_pressure_out_pa_abs", False),
            ),
        ),
        (
            "Total temperature [K]",
            (
                ("Air inlet", "total_temperature_air_in_k", False),
                ("Outlet", "total_temperature_out_k", False),
            ),
        ),
        ("Total pressure loss [%]", (("Actual", "total_pressure_loss_pct", False),)),
        ("Temperature rise [K]", (("Actual", "temperature_rise_k", False),)),
        ("Combustion efficiency [%]", (("Actual", "combustion_efficiency_pct", False),)),
        ("Mass imbalance [%]", (("Actual", "mass_imbalance_pct", False),)),
    )
    figure, axes = plt.subplots(4, 2, figsize=(13, 14), sharex=True)
    flattened = axes.ravel()
    for axis, (title, series) in zip(flattened, groups, strict=False):
        for label, key, magnitude in series:
            values = np.asarray(
                [
                    float(record[key])
                    if _finite_float(record.get(key)) is not None
                    else np.nan
                    for record in records
                ],
                dtype=float,
            )
            if magnitude:
                values = np.abs(values)
            axis.plot(
                iterations,
                values,
                linewidth=1.5,
                marker="o",
                markersize=3.0,
                label=label,
            )
        axis.set_title(title)
        axis.grid(True, linestyle=":", alpha=0.6)
        if len(series) > 1:
            axis.legend(loc="best", frameon=False, fontsize=8)
    for axis in flattened[: len(groups)]:
        axis.set_xlabel("Fluent cumulative iteration")
    flattened[-1].set_visible(False)
    figure.suptitle("Combustor performance history")
    figure.tight_layout(rect=(0, 0, 1, 0.975))
    _save_figure_atomic(figure, path, dpi)


def plot_residuals(
    residuals: Mapping[str, tuple[np.ndarray, np.ndarray]],
    path: Path,
    segment_start: float | None,
    dpi: int,
) -> None:
    final_iteration = max(float(series[0][-1]) for series in residuals.values())
    groups = (
        ("Flow residuals", ("continuity", "x-velocity", "y-velocity", "z-velocity")),
        ("Turbulence and combustion residuals", ("k", "omega", "fmean", "fvar")),
    )
    figure, axes = plt.subplots(2, 1, figsize=(10, 8), sharex=True)
    for axis, (title, names) in zip(axes, groups, strict=True):
        plotted = False
        for name in names:
            if name not in residuals:
                continue
            iterations, values = residuals[name]
            axis.semilogy(iterations, values, label=name, linewidth=1.4)
            plotted = True
        if segment_start is not None:
            axis.axvspan(segment_start, final_iteration, color="0.85", alpha=0.5)
        axis.set_title(title)
        axis.set_ylabel("Scaled residual")
        axis.grid(True, which="both", alpha=0.25)
        if plotted:
            axis.legend(ncol=4, fontsize=8)
    axes[-1].set_xlabel("Iteration")
    figure.suptitle("Fluent residual history")
    figure.tight_layout()
    _save_figure_atomic(figure, path, dpi)


def _draw_scalar_map(
    axis: plt.Axes,
    y_mm: np.ndarray,
    z_mm: np.ndarray,
    values: np.ndarray | None,
    title: str,
    unit: str,
) -> None:
    axis.set_title(title)
    axis.set_xlabel("Y [mm]")
    axis.set_ylabel("Z [mm]")
    axis.set_aspect("equal", adjustable="box")
    if values is None:
        axis.text(0.5, 0.5, "Field unavailable", ha="center", va="center", transform=axis.transAxes)
        return
    values = np.asarray(values, dtype=float)
    valid = np.isfinite(y_mm) & np.isfinite(z_mm) & np.isfinite(values)
    if valid.sum() < 3:
        axis.text(0.5, 0.5, "Insufficient data", ha="center", va="center", transform=axis.transAxes)
        return
    x = y_mm[valid]
    y = z_mm[valid]
    scalar = values[valid]
    artist = None
    try:
        triangulation = mtri.Triangulation(x, y)
        triangles = triangulation.triangles
        points = np.column_stack((x, y))
        edges = np.stack(
            (
                points[triangles[:, 1]] - points[triangles[:, 0]],
                points[triangles[:, 2]] - points[triangles[:, 1]],
                points[triangles[:, 0]] - points[triangles[:, 2]],
            ),
            axis=1,
        )
        lengths = np.linalg.norm(edges, axis=2)
        typical = float(np.median(lengths[lengths > 0]))
        if typical > 0:
            triangulation.set_mask(lengths.max(axis=1) > 5 * typical)
        artist = axis.tripcolor(triangulation, scalar, shading="gouraud", cmap="turbo")
    except (ValueError, RuntimeError):
        artist = axis.scatter(x, y, c=scalar, s=8, cmap="turbo")
    colorbar = axis.figure.colorbar(artist, ax=axis, shrink=0.86)
    colorbar.set_label(unit)


def plot_surface_fields(surface: SurfaceData, path: Path, case_id: str, dpi: int) -> None:
    fields = surface.fields
    speed = None
    if all(name in fields for name in ("SV_U", "SV_V", "SV_W")):
        speed = np.sqrt(fields["SV_U"] ** 2 + fields["SV_V"] ** 2 + fields["SV_W"] ** 2)
    y_mm = surface.centroids[:, 1] * 1000.0
    z_mm = surface.centroids[:, 2] * 1000.0
    panels = (
        (fields.get("SV_T"), "Adjacent-cell static temperature", "K"),
        (fields.get("SV_P"), "Adjacent-cell gauge static pressure", "Pa"),
        (speed, "Adjacent-cell velocity magnitude", "m/s"),
        (fields.get("SV_FMEAN"), "Adjacent-cell mixture fraction", "-"),
    )
    figure, axes = plt.subplots(2, 2, figsize=(11, 9))
    for axis, (values, title, unit) in zip(axes.flat, panels, strict=True):
        _draw_scalar_map(axis, y_mm, z_mm, values, title, unit)
    figure.suptitle(f"{case_id}: {surface.zone.name} surface fields")
    figure.tight_layout()
    _save_figure_atomic(figure, path, dpi)


def _vtk_faces(face_sizes: np.ndarray, connectivity: np.ndarray) -> np.ndarray:
    offsets = np.empty(len(face_sizes) + 1, dtype=np.int64)
    offsets[0] = 0
    offsets[1:] = np.cumsum(face_sizes + 1)
    faces = np.empty(int(offsets[-1]), dtype=np.int64)
    starts = offsets[:-1]
    faces[starts] = face_sizes
    data_positions = np.ones(len(faces), dtype=bool)
    data_positions[starts] = False
    faces[data_positions] = connectivity
    return faces


def _to_pyvista_polydata(surface: SurfaceMesh):
    import pyvista as pv

    return pv.PolyData(
        surface.points,
        _vtk_faces(surface.face_sizes, surface.connectivity),
    )


def _save_pyvista_screenshot(plotter, path: Path) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{path.stem}.", suffix=".png", dir=path.parent, delete=False
        ) as stream:
            temporary_name = stream.name
        plotter.screenshot(temporary_name)
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        plotter.close()
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def _select_mid_elements(
    surface: TecplotSurface,
    face_sizes: np.ndarray,
    connectivity: np.ndarray,
    temperature: np.ndarray,
    show_all_components: bool,
) -> tuple[np.ndarray, np.ndarray, dict[str, object]]:
    """只保留平均总温明显高于入口冷态的燃烧区切面分量。"""

    if show_all_components:
        return face_sizes, connectivity, {
            "mode": "all_components",
            "component_count": None,
            "retained_component_count": None,
            "mean_temperature_threshold_k": None,
            "uniform_cold_element_threshold_k": None,
        }

    parent = np.arange(surface.element_count, dtype=np.int64)

    def find(element: int) -> int:
        while parent[element] != element:
            parent[element] = parent[parent[element]]
            element = int(parent[element])
        return element

    def union(first: int, second: int) -> None:
        first_root = find(first)
        second_root = find(second)
        if first_root != second_root:
            parent[second_root] = first_root

    for left, right in zip(
        surface.left_elements, surface.right_elements, strict=True
    ):
        if left >= 0 and right >= 0:
            union(int(left), int(right))

    offsets = np.empty(len(face_sizes) + 1, dtype=np.int64)
    offsets[0] = 0
    offsets[1:] = np.cumsum(face_sizes)
    component_nodes: dict[int, set[int]] = {}
    element_roots = np.empty(surface.element_count, dtype=np.int64)
    for element in range(surface.element_count):
        root = find(element)
        element_roots[element] = root
        nodes = connectivity[offsets[element] : offsets[element + 1]]
        component_nodes.setdefault(root, set()).update(int(node) for node in nodes)

    threshold = float(temperature.min()) + 300.0
    retained_roots = {
        root
        for root, nodes in component_nodes.items()
        if float(temperature[np.fromiter(nodes, dtype=np.int64)].mean()) > threshold
    }
    if not retained_roots:
        retained_roots = set(component_nodes)
    keep = np.isin(element_roots, np.fromiter(retained_roots, dtype=np.int64))
    uniform_cold_threshold = float(temperature.min()) + 5.0
    for element in np.flatnonzero(keep):
        nodes = connectivity[offsets[element] : offsets[element + 1]]
        if float(temperature[nodes].max()) <= uniform_cold_threshold:
            keep[element] = False
    selected_sizes = face_sizes[keep]
    selected_connectivity = np.concatenate(
        [
            connectivity[offsets[element] : offsets[element + 1]]
            for element in np.flatnonzero(keep)
        ]
    )
    return selected_sizes, selected_connectivity, {
        "mode": "combustion_components",
        "component_count": len(component_nodes),
        "retained_component_count": len(retained_roots),
        "mean_temperature_threshold_k": threshold,
        "uniform_cold_element_threshold_k": uniform_cold_threshold,
    }


def _triangulate_polygon_faces(
    face_sizes: np.ndarray, connectivity: np.ndarray
) -> np.ndarray:
    """Triangulate exported polygon faces without connecting separate boundaries."""

    triangles: list[tuple[int, int, int]] = []
    cursor = 0
    for raw_size in face_sizes:
        size = int(raw_size)
        face = connectivity[cursor : cursor + size]
        cursor += size
        if size < 3:
            continue
        root = int(face[0])
        triangles.extend(
            (root, int(face[index]), int(face[index + 1]))
            for index in range(1, size - 1)
        )
    if not triangles:
        raise PostprocessError("mid zone 没有可绘制的面单元")
    return np.asarray(triangles, dtype=np.int64)


def plot_mid_total_temperature(
    surface: TecplotSurface,
    path: Path,
    case_id: str,
    temperature_limits: tuple[float, float] | None = None,
    show_all_components: bool = False,
) -> tuple[tuple[float, float], dict[str, object]]:
    """绘制纵向 ``mid`` 切面的总温云图和精确流体边界。"""

    required = ("CoordinateX", "CoordinateY", "CoordinateZ", "Total Temperature")
    missing = [name for name in required if name not in surface.variables]
    if missing:
        raise PostprocessError(f"mid zone 缺少变量：{', '.join(missing)}")
    x = np.asarray(surface.variables["CoordinateX"], dtype=float)
    y = np.asarray(surface.variables["CoordinateY"], dtype=float)
    z = np.asarray(surface.variables["CoordinateZ"], dtype=float)
    temperature = np.asarray(surface.variables["Total Temperature"], dtype=float)
    if not all(np.isfinite(values).all() for values in (x, y, z, temperature)):
        raise PostprocessError("mid zone 坐标或总温含非有限数")

    if temperature_limits is None:
        temperature_limits = (
            float(temperature.min()),
            float(temperature.max()),
        )
    lower, upper = map(float, temperature_limits)
    if not math.isfinite(lower) or not math.isfinite(upper) or lower >= upper:
        raise PostprocessError("总温色标范围必须是递增的有限数")

    face_sizes, connectivity = build_polygon_faces(surface)
    face_sizes, connectivity, component_filter = _select_mid_elements(
        surface,
        face_sizes,
        connectivity,
        temperature,
        show_all_components,
    )
    used_nodes, remapped_connectivity = np.unique(
        connectivity, return_inverse=True
    )
    radial = np.sqrt(y**2 + z**2)
    axial_mm = x[used_nodes] * 1000.0
    radial_mm = radial[used_nodes] * 1000.0
    triangulation = mtri.Triangulation(
        axial_mm,
        radial_mm,
        _triangulate_polygon_faces(face_sizes, remapped_connectivity),
    )
    figure, axis = plt.subplots(figsize=(12.8, 6.4), constrained_layout=True)
    artist = axis.tripcolor(
        triangulation,
        temperature[used_nodes],
        shading="gouraud",
        cmap="turbo",
        vmin=lower,
        vmax=upper,
        rasterized=True,
    )
    axis.set_title("Combustor mid-plane total temperature")
    axis.set_xlabel("Axial X [mm]")
    axis.set_ylabel("Radius [mm]")
    axis.set_aspect("equal", adjustable="box")
    x_padding = max(float(np.ptp(axial_mm)) * 0.01, 1.0)
    y_padding = max(float(np.ptp(radial_mm)) * 0.03, 1.0)
    axis.set_xlim(
        float(axial_mm.min()) - x_padding,
        float(axial_mm.max()) + x_padding,
    )
    axis.set_ylim(
        float(radial_mm.min()) - y_padding,
        float(radial_mm.max()) + y_padding,
    )
    axis.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(nbins=6))
    axis.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(nbins=6))
    colorbar = figure.colorbar(artist, ax=axis, shrink=0.86, pad=0.035)
    colorbar.set_label("Total temperature [K]")
    colorbar.set_ticks(np.linspace(lower, upper, 7))
    _save_figure_atomic(figure, path, dpi=150)
    return (lower, upper), component_filter


def plot_geometry_overview(
    meshes: Mapping[str, SurfaceMesh], path: Path, case_id: str
) -> None:
    """绘制周期燃烧室计算域的三维和轴向侧视总览。"""

    try:
        import pyvista as pv
    except ImportError as exc:
        raise PostprocessError("三维计算域总览需要 pyvista/vtk") from exc

    polydata = {name: _to_pyvista_polydata(mesh) for name, mesh in meshes.items()}
    styles = (
        ("f_zone_v7---1:1", "#858585", 0.55, "wall"),
        ("p1", "#c5a35f", 0.15, "periodic sides"),
        ("p1-shadow", "#c5a35f", 0.15, None),
        ("airinlet", "#3478b8", 1.0, "air inlet"),
        ("fuelinlet", "#3b9858", 1.0, "fuel inlet"),
        ("outlet", "#cf4d48", 1.0, "outlet"),
    )
    plotter = pv.Plotter(
        shape=(1, 2), off_screen=True, window_size=(1800, 800), border=False
    )
    temporary_name: str | None = None
    try:
        for subplot in range(2):
            plotter.subplot(0, subplot)
            plotter.set_background("white")
            for name, color, opacity, label in styles:
                if name not in polydata:
                    continue
                plotter.add_mesh(
                    polydata[name],
                    color=color,
                    opacity=opacity,
                    smooth_shading=False,
                    label=label,
                )
            plotter.add_axes(line_width=2)
            plotter.enable_parallel_projection()

        plotter.subplot(0, 0)
        plotter.add_title(
            f"{case_id}: 3D combustor sector",
            font_size=14,
            color="black",
        )
        plotter.view_isometric()
        plotter.camera.zoom(1.18)
        plotter.add_legend(
            bcolor="white",
            face="rectangle",
            size=(0.19, 0.17),
            loc="lower right",
            background_opacity=0.88,
        )

        plotter.subplot(0, 1)
        plotter.add_title("Periodic sector side view (X-Z)", font_size=14, color="black")
        plotter.view_xz()
        plotter.camera.zoom(1.22)

        with tempfile.NamedTemporaryFile(
            prefix=f".{path.stem}.", suffix=".png", dir=path.parent, delete=False
        ) as stream:
            temporary_name = stream.name
        plotter.screenshot(temporary_name)
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        plotter.close()
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def _format_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return display_number(value) if math.isfinite(value) else ""
    return str(value)


def _build_report_html(summary: Mapping[str, object]) -> str:
    case_id = html.escape(str(summary["case_id"]))
    geometry_id = html.escape(str(summary.get("geometry_id") or "未记录"))
    source = summary["source"]
    surfaces = summary["surfaces"]
    residuals = summary["residuals"]
    iteration = summary["iteration_window"]
    geometry = summary["geometry"]
    mid_plane = summary["mid_plane"]
    performance = summary["performance"]
    performance_metrics = performance["metrics"]
    surface_rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(row['zone']))}</td>"
        f"<td>{row['face_count']}</td>"
        f"<td>{_format_value(row['area_m2'])}</td>"
        f"<td>{_format_value(row['mass_flow_signed_kg_s'])}</td>"
        f"<td>{_format_value(row['adjacent_cell_static_pressure_area_mean_pa_abs'])}</td>"
        f"<td>{_format_value(row['adjacent_cell_static_temperature_area_mean_k'])}</td>"
        f"<td>{_format_value(row['adjacent_cell_velocity_area_mean_m_s'])}</td>"
        "</tr>"
        for row in surfaces
    )
    residual_rows = "".join(
        "<tr>"
        f"<td>{html.escape(name)}</td>"
        f"<td>{_format_value(values['current_run_initial'])}</td>"
        f"<td>{_format_value(values['final'])}</td>"
        f"<td>{_format_value(values['current_run_final_to_initial_ratio'])}</td>"
        "</tr>"
        for name, values in residuals.items()
    )
    execution_status = html.escape(str(summary.get("execution_status") or "unknown"))
    performance_status = html.escape(str(performance["performance_status"]))
    performance_reason_text = "；".join(
        html.escape(str(reason)) for reason in performance["invalid_reasons"]
    ) or "无"
    iteration_match = "一致" if iteration["matches_request"] else "未能完整核验"
    geometry_description = (
        "该模型是环形燃烧室的一个周期计算扇区，不是完整 360° 环腔。灰色为壁面，半透明棕色为周期侧面，蓝、绿、红分别为空气入口、燃料入口和出口。"
        if geometry["model_scope"] == "periodic_combustor_sector"
        else "图中显示当前 HDF5 可用的边界面；蓝、绿、红分别为空气入口、燃料入口和出口。"
    )
    mid_filter_note = (
        "默认只显示平均总温明显高于入口冷态的燃烧区分量，并隐藏仍完全处于入口冷态的单元。"
        if mid_plane["component_filter"]["mode"]
        == "combustion_components"
        else "当前显示 mid 中的全部切面分量。"
    )
    history = performance.get("history")
    history_section = (
        "<h2>性能历史</h2>"
        f"<p>Fluent 性能探针共导出 {int(history.get('record_count') or 0)} 条完整记录；"
        "总压已按运行工况由表压转换为绝对压力。</p>"
        '<img src="performance_history.png" alt="Combustor performance history">'
        if isinstance(history, Mapping) and history.get("record_count")
        else ""
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{case_id} CFD 后处理报告</title>
<style>
body {{ max-width: 1180px; margin: 2rem auto; padding: 0 1rem; font-family: system-ui, sans-serif; color: #202124; }}
h1, h2 {{ font-weight: 600; }}
.meta {{ color: #5f6368; }}
.notice {{ padding: .8rem 1rem; background: #f1f3f4; border-left: 4px solid #5f6368; }}
table {{ width: 100%; border-collapse: collapse; margin: 1rem 0 2rem; }}
th, td {{ padding: .55rem; border-bottom: 1px solid #dadce0; text-align: right; }}
th:first-child, td:first-child {{ text-align: left; }}
img {{ width: 100%; height: auto; margin: .5rem 0 2rem; }}
code {{ background: #f1f3f4; padding: .1rem .25rem; }}
</style>
</head>
<body>
<h1>{case_id} CFD 后处理报告</h1>
<p class="meta">几何方案：{geometry_id}；Fluent {html.escape(str(source['fluent_version']))}；仿真状态：{execution_status}；生成时间：{html.escape(str(summary['generated_at']))}</p>
<p class="notice">本报告读取原生 <code>.cas.h5/.dat.h5</code> 和 Fluent 导出的 Tecplot v112；边界统计中的压温、速度和混合分数来自 c0 邻接单元，质量流量来自 face flux。报告不执行物理收敛判定。</p>
<h2>性能指标</h2>
<p>性能状态：<strong>{performance_status}</strong>；物理收敛状态：<code>{html.escape(str(performance['convergence_status']))}</code>；无效原因：{performance_reason_text}。</p>
<table><thead><tr><th>指标</th><th>数值</th></tr></thead><tbody>
<tr><td>燃烧效率</td><td>{_format_value(performance_metrics['combustion_efficiency'])}</td></tr>
<tr><td>总压损失率 [%]</td><td>{_format_value(performance_metrics['total_pressure_loss_pct'])}</td></tr>
<tr><td>总温升 [K]</td><td>{_format_value(performance_metrics['temperature_rise_k'])}</td></tr>
<tr><td>质量不平衡率 [%]</td><td>{_format_value(performance_metrics['mass_imbalance_pct'])}</td></tr>
</tbody></table>
{history_section}
<h2>纵向中心切面总温</h2>
<p>云图直接读取 Fluent 导出的 Tecplot <code>mid</code> FEPolygon zone，总温范围 {_format_value(mid_plane['minimum_k'])}–{_format_value(mid_plane['maximum_k'])} K；横轴为轴向 X，纵轴为到全局 X 轴的半径。{mid_filter_note}</p>
<img src="mid_total_temperature.png" alt="Mid-plane total-temperature contour">
<h2>燃烧室计算域</h2>
<p>{geometry_description}</p>
<img src="geometry_overview.png" alt="Combustor periodic computational sector geometry">
<h2>边界面汇总</h2>
<table><thead><tr><th>Zone</th><th>Faces</th><th>Area [m²]</th><th>Signed flow [kg/s]</th><th>Adjacent-cell abs. P [Pa]</th><th>Adjacent-cell T [K]</th><th>Adjacent-cell speed [m/s]</th></tr></thead><tbody>{surface_rows}</tbody></table>
<h2>ITS 与累计迭代号</h2>
<p><code>ITS</code> 是本次继续求解的增量步数，不是最终 iteration 编号。本次状态、Journal 和日志请求分别为 {_format_value(iteration['requested_iterations_status'])}、{_format_value(iteration['requested_iterations_journal'])}、{_format_value(iteration['requested_iterations_log'])} 步；初始累计编号为 {_format_value(iteration['baseline_iteration'])}，实际新增编号为 {_format_value(iteration['first_executed_iteration'])}–{_format_value(iteration['final_iteration'])}，观测执行 {_format_value(iteration['executed_iterations_observed'])} 步，核验结果：{iteration_match}。</p>
<h2>当前运行段残差变化</h2>
<table><thead><tr><th>Residual</th><th>Initial</th><th>Final</th><th>Final / initial</th></tr></thead><tbody>{residual_rows}</tbody></table>
<img src="residuals.png" alt="Fluent residual history">
<h2>{html.escape(str(summary['visualized_surface']))} 表面场</h2>
<img src="surface_fields.png" alt="Boundary surface field contours">
</body>
</html>
"""


def _prepare_output_directory(output_dir: Path, overwrite: bool) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    existing = [output_dir / name for name in GENERATED_FILES if (output_dir / name).exists()]
    if existing and not overwrite:
        names = ", ".join(path.name for path in existing)
        raise PostprocessError(f"输出已存在：{names}；如需重生成请使用 --overwrite")


def postprocess_case(
    case_dir: Path | str,
    output_dir: Path | str | None = None,
    *,
    visualized_surface: str = "outlet",
    total_temperature_limits: tuple[float, float] | None = None,
    show_all_mid_components: bool = False,
    overwrite: bool = False,
    dpi: int = 160,
) -> dict[str, object]:
    """后处理一个工况并返回与 summary.json 相同的摘要。"""

    case_path = Path(case_dir).resolve()
    if not case_path.is_dir():
        raise PostprocessError(f"工况目录不存在：{case_path}")
    output_name = case_path.name
    case_h5 = case_path / f"{output_name}.cas.h5"
    data_h5 = case_path / f"{output_name}.dat.h5"
    tecplot_path = case_path / f"{output_name}.plt"
    performance_report_path = case_path / "performance_report.out"
    performance_history_path = case_path / PERFORMANCE_HISTORY_SOURCE_NAME
    for source in (case_h5, data_h5, tecplot_path):
        if not source.is_file() or source.stat().st_size == 0:
            raise PostprocessError(f"源文件缺失或为空：{source}")
    destination = (
        Path(output_dir).resolve()
        if output_dir is not None
        else case_path / "postprocess"
    )
    _prepare_output_directory(destination, overwrite)

    status = _read_optional_status(case_path)
    case_id = str(status.get("case_id") or output_name)
    parameters = status.get("parameters", {})
    if not isinstance(parameters, dict):
        parameters = {}
    geometry_value = status.get("geometry_id") or parameters.get("GEOMETRY_ID")
    geometry_id = (
        str(geometry_value).strip()
        if isinstance(geometry_value, str) and str(geometry_value).strip()
        else None
    )
    explicit_iteration_request = status.get("iteration_request", {})
    iterations_run = (
        explicit_iteration_request.get("count")
        if isinstance(explicit_iteration_request, dict)
        else None
    )
    if not isinstance(iterations_run, int):
        iterations_run = parameters.get("ITS")
    iterations_run = iterations_run if isinstance(iterations_run, int) else None
    iteration_window = read_iteration_window(case_path, iterations_run)
    performance_history_records: list[dict[str, object]] = []
    if performance_history_path.is_file() and performance_history_path.stat().st_size > 0:
        parsed_history = parse_performance_history(
            performance_history_path,
            operating_pressure_pa=parameters.get("P0"),
            expected_final_iteration=iteration_window.get("final_iteration"),
            fuel_lhv_j_kg=parameters.get("FUEL_LHV"),
        )
        history_errors = list(parsed_history["errors"])
        if parsed_history["ignored_partial_line"]:
            _append_unique(history_errors, "incomplete_performance_history_tail")
        if history_errors:
            raise PostprocessError(
                "Fluent 性能历史合同失败："
                + "; ".join(str(item) for item in history_errors)
            )
        _write_text_atomic(
            performance_report_path,
            render_performance_report(parsed_history["values"]),
        )
        performance = calculate_performance(
            parsed_history["values"],
            parameters.get("FUEL_LHV"),
            geometry_id=geometry_id,
            source_report=str(performance_report_path),
            source_report_bytes=performance_report_path.stat().st_size,
        )
        performance_history_records = [
            dict(record) for record in parsed_history["records"]
        ]
        performance["history"] = {
            "source": str(performance_history_path),
            "source_bytes": int(parsed_history["bytes"]),
            "native_columns": list(parsed_history["columns"]),
            "normalized_columns": list(PERFORMANCE_HISTORY_CSV_COLUMNS),
            "pressure_conversion": "absolute = Fluent gauge + operating pressure",
            "operating_pressure_pa": _finite_float(parameters.get("P0")),
            "record_count": len(performance_history_records),
            "records": performance_history_records,
        }
        _write_csv_atomic(
            destination / "performance_history.csv",
            performance_history_records,
            PERFORMANCE_HISTORY_CSV_COLUMNS,
        )
        plot_performance_history(
            performance_history_records,
            destination / "performance_history.png",
            dpi=dpi,
        )
    else:
        parsed_performance = parse_performance_report(performance_report_path)
        performance = calculate_performance(
            parsed_performance["values"],
            parameters.get("FUEL_LHV"),
            geometry_id=geometry_id,
            parse_errors=parsed_performance["errors"],
            source_report=str(performance_report_path),
            source_report_bytes=int(parsed_performance["bytes"]),
        )
    requested_surfaces = list(DEFAULT_SUMMARY_SURFACES)
    if visualized_surface not in requested_surfaces:
        requested_surfaces.append(visualized_surface)
    mid_surface = read_surface_zone(tecplot_path, "mid")

    with h5py.File(case_h5, "r") as case_file, h5py.File(data_h5, "r") as data_file:
        surfaces = load_surfaces(case_file, data_file, requested_surfaces)
        residuals = read_residuals(data_file)
        operating_pressure = read_operating_pressure(data_file)
        zones = read_face_zones(case_file)
        geometry_meshes = {
            name: read_surface_mesh(case_file, zones[name])
            for name in GEOMETRY_SURFACES
            if name in zones
        }
        case_metadata = read_case_metadata(case_file)
        source_summary = {
            "case_h5": str(case_h5),
            "data_h5": str(data_h5),
            "tecplot": str(tecplot_path),
            "case_h5_bytes": case_h5.stat().st_size,
            "data_h5_bytes": data_h5.stat().st_size,
            "tecplot_bytes": tecplot_path.stat().st_size,
            "performance_history": (
                str(performance_history_path)
                if performance_history_records
                else None
            ),
            "performance_history_bytes": (
                performance_history_path.stat().st_size
                if performance_history_records
                else 0
            ),
            **case_metadata,
            "operating_pressure_pa": operating_pressure,
        }

    hdf_final_iteration = max(float(values[0][-1]) for values in residuals.values())
    iteration_window["hdf_final_iteration"] = hdf_final_iteration
    iteration_window["hdf_matches_log_final"] = (
        iteration_window["final_iteration"] is not None
        and math.isclose(
            hdf_final_iteration,
            float(iteration_window["final_iteration"]),
            rel_tol=0,
            abs_tol=0,
        )
    )
    segment_start = iteration_window["baseline_iteration"]
    if segment_start is None and iterations_run is not None:
        segment_start = hdf_final_iteration - iterations_run
    iteration_window["plot_segment_start_iteration"] = segment_start

    surface_summary = [
        summarize_surface(surfaces[name], operating_pressure)
        for name in DEFAULT_SUMMARY_SURFACES
    ]
    residual_summary = summarize_residuals(residuals, segment_start)
    wall_points = (
        geometry_meshes["f_zone_v7---1:1"].points
        if "f_zone_v7---1:1" in geometry_meshes
        else np.concatenate([mesh.points for mesh in geometry_meshes.values()])
    )
    geometry_summary = {
        "model_scope": (
            "periodic_combustor_sector"
            if {"p1", "p1-shadow"}.issubset(geometry_meshes)
            else "available_boundary_surfaces"
        ),
        "surface_zones": list(geometry_meshes),
        "bounds_m": {
            "minimum": wall_points.min(axis=0).tolist(),
            "maximum": wall_points.max(axis=0).tolist(),
        },
        "axial_extent_m": float(wall_points[:, 0].max() - wall_points[:, 0].min()),
    }
    applied_temperature_limits, component_filter = plot_mid_total_temperature(
        mid_surface,
        destination / "mid_total_temperature.png",
        case_id,
        total_temperature_limits,
        show_all_mid_components,
    )
    total_temperature = np.asarray(
        mid_surface.variables["Total Temperature"], dtype=float
    )
    coordinate_z = np.asarray(mid_surface.variables["CoordinateZ"], dtype=float)
    mid_plane_summary = {
        "source": "tecplot_v112",
        "zone_name": mid_surface.zone_name,
        "point_count": mid_surface.point_count,
        "element_count": mid_surface.element_count,
        "variable": "Total Temperature",
        "minimum_k": float(total_temperature.min()),
        "maximum_k": float(total_temperature.max()),
        "color_limits_k": list(applied_temperature_limits),
        "projection": "axial_x_vs_radius_sqrt_y2_plus_z2",
        "coordinate_z_range_m": [float(coordinate_z.min()), float(coordinate_z.max())],
        "component_filter": component_filter,
    }
    summary: dict[str, object] = {
        "case_id": case_id,
        "geometry_id": geometry_id,
        "output_name": output_name,
        "execution_status": status.get("execution_status"),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source_summary,
        "visualized_surface": visualized_surface,
        "current_run_segment_start_iteration": segment_start,
        "iteration_window": iteration_window,
        "geometry": geometry_summary,
        "mid_plane": mid_plane_summary,
        "surfaces": surface_summary,
        "residuals": residual_summary,
        "performance": performance,
        "convergence_status": "not_evaluated",
        "convergence_assessment": "not_evaluated",
    }

    residual_rows = [
        {"variable": name, "iteration": int(iteration), "scaled_residual": value}
        for name, (iterations, values) in residuals.items()
        for iteration, value in zip(iterations, values, strict=True)
    ]
    surface_headers = list(surface_summary[0])
    _write_csv_atomic(destination / "surface_summary.csv", surface_summary, surface_headers)
    _write_csv_atomic(
        destination / "residual_history.csv",
        residual_rows,
        ("variable", "iteration", "scaled_residual"),
    )
    plot_residuals(residuals, destination / "residuals.png", segment_start, dpi)
    plot_surface_fields(
        surfaces[visualized_surface],
        destination / "surface_fields.png",
        case_id,
        dpi,
    )
    plot_geometry_overview(
        geometry_meshes,
        destination / "geometry_overview.png",
        case_id,
    )
    _write_text_atomic(
        destination / "performance.json",
        json.dumps(performance, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
    )
    _write_text_atomic(
        destination / "summary.json",
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
    )
    _write_text_atomic(destination / "report.html", _build_report_html(summary))
    return summary

def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从 Fluent .cas.h5/.dat.h5 生成独立后处理报告"
    )
    parser.add_argument("--case", required=True, help="工况输出目录名，例如 case_1")
    parser.add_argument(
        "--root",
        type=Path,
        default=BATCH_ROOT,
        help="批处理根目录（默认脚本所在目录）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="报告目录（默认 <case>/postprocess）",
    )
    parser.add_argument(
        "--surface",
        default="outlet",
        help="生成场图的 face zone（默认 outlet）",
    )
    parser.add_argument(
        "--total-temperature-range",
        nargs=2,
        type=float,
        metavar=("MIN_K", "MAX_K"),
        help="固定 mid 总温云图色标；默认使用当前数据最小/最大值",
    )
    parser.add_argument(
        "--show-all-mid-components",
        action="store_true",
        help="显示 mid 中包括外环冷流在内的全部切面分量",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="覆盖本脚本已知的同名报告文件，不删除其他文件",
    )
    parser.add_argument("--dpi", type=int, default=160, help="PNG 分辨率（默认 160）")
    return parser


def configure_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main(
    argv: Sequence[str] | None = None,
    *,
    console: IO[str] | None = None,
    error_console: IO[str] | None = None,
) -> int:
    args = build_argument_parser().parse_args(argv)
    stdout = console if console is not None else sys.stdout
    stderr = error_console if error_console is not None else sys.stderr
    if args.dpi <= 0:
        stderr.write("错误：--dpi 必须是正整数\n")
        return 2
    root = args.root.resolve()
    case_dir = (root / args.case).resolve()
    if not case_dir.is_relative_to(root):
        stderr.write("错误：--case 必须位于批处理根目录内\n")
        return 2
    try:
        summary = postprocess_case(
            case_dir,
            args.output,
            visualized_surface=args.surface,
            total_temperature_limits=(
                tuple(args.total_temperature_range)
                if args.total_temperature_range is not None
                else None
            ),
            show_all_mid_components=args.show_all_mid_components,
            overwrite=args.overwrite,
            dpi=args.dpi,
        )
    except (OSError, ValueError, PostprocessError, TecplotFormatError) as exc:
        stderr.write(f"错误：{exc}\n")
        stderr.flush()
        return 2
    destination = args.output.resolve() if args.output else case_dir / "postprocess"
    stdout.write(
        f"后处理完成：{summary['case_id']}，报告 {destination / 'report.html'}\n"
    )
    stdout.flush()
    return 0


if __name__ == "__main__":
    configure_standard_streams()
    raise SystemExit(main())
