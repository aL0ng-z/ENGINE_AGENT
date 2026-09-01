"""Load and strictly validate absolute 66-parameter CSV/XLSX design tables."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import re
from typing import Any

from openpyxl import load_workbook

from .contracts import (
    DesignParameterContract,
    DesignRecord,
    DesignTable,
    SectionParameterContract,
)

_SECTION_ORDER = (
    "cascade_0_section_0",
    "cascade_0_section_1",
    "cascade_0_section_2",
    "cascade_1_section_0",
    "cascade_1_section_1",
    "cascade_1_section_2",
)
_PARAMETER_ORDER = (
    "stagger",
    "throat_pitch_ratio",
    "theta_in",
    "theta_out",
    "radius_in",
    "radius_out",
    "wedge_in_suction",
    "wedge_in_pressure",
    "wedge_out_suction",
    "wedge_out_pressure",
    "unguided_turning",
)
_PARAMETER_UNITS = {
    "stagger": ("deg", "deg"),
    "throat_pitch_ratio": ("1", "dimensionless"),
    "theta_in": ("deg", "deg"),
    "theta_out": ("deg", "deg"),
    "radius_in": ("m", "m"),
    "radius_out": ("m", "m"),
    "wedge_in_suction": ("deg", "deg"),
    "wedge_in_pressure": ("deg", "deg"),
    "wedge_out_suction": ("deg", "deg"),
    "wedge_out_pressure": ("deg", "deg"),
    "unguided_turning": ("deg", "deg"),
}
_TRACE_COLUMNS = (
    "condition__massflow",
    "condition__ExpRatio",
    "condition__isEff",
)
_TABLE_POLICIES = {
    "column_matching": "by_exact_name",
    "row_count": "one_or_more",
    "duplicate_design_id_policy": "reject",
    "missing_value_policy": "reject",
    "out_of_range_policy": "reject_without_clipping",
    "unknown_column_policy": "reject_except_optional_trace_columns",
    "geometry_use_of_optional_trace_columns": "record_only",
}
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def load_design_parameter_contract(path: str | Path) -> DesignParameterContract:
    source = Path(path).expanduser().resolve()
    payload = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("design parameter contract root must be an object")
    if payload.get("schema_version") != "wp100_design_parameter_contract_v1":
        raise ValueError("unsupported design parameter contract")
    if payload.get("value_mode") != "absolute_engineering_values":
        raise ValueError(
            "design parameter contract must use absolute engineering values"
        )
    contract_id = payload.get("contract_id")
    if not isinstance(contract_id, str) or not contract_id:
        raise ValueError("design parameter contract_id must be nonempty text")

    table = _mapping(payload.get("design_table"), "design_table")
    if table.get("required_identifier_column") != "design_id":
        raise ValueError("design parameter contract identifier must be design_id")
    section_order = _string_tuple(table.get("section_order"), "section_order")
    if section_order != _SECTION_ORDER:
        raise ValueError("WP100 design parameter contract section order is invalid")
    parameter_order = _string_tuple(table.get("parameter_order"), "parameter_order")
    if parameter_order != _PARAMETER_ORDER:
        raise ValueError("WP100 design parameter names or order are invalid")
    optional_trace_columns = _string_tuple(
        table.get("optional_trace_columns"),
        "optional_trace_columns",
    )
    if optional_trace_columns != _TRACE_COLUMNS:
        raise ValueError(
            "WP100 optional trace columns differ from the pipeline contract"
        )
    for key, expected in _TABLE_POLICIES.items():
        if table.get(key) != expected:
            raise ValueError(f"unsupported design-table policy: {key}")

    definitions = _mapping(
        payload.get("parameter_definitions"), "parameter_definitions"
    )
    if set(definitions) != set(parameter_order):
        raise ValueError("parameter definitions differ from parameter_order")
    units: dict[str, str] = {}
    suffixes: dict[str, str] = {}
    for parameter in parameter_order:
        definition = _mapping(
            definitions[parameter], f"parameter_definitions.{parameter}"
        )
        unit = definition.get("unit")
        suffix = definition.get("column_suffix")
        if not isinstance(unit, str) or not unit:
            raise ValueError(f"parameter {parameter!r} has an invalid unit")
        if not isinstance(suffix, str) or not suffix:
            raise ValueError(f"parameter {parameter!r} has an invalid column suffix")
        if (unit, suffix) != _PARAMETER_UNITS[parameter]:
            raise ValueError(f"parameter {parameter!r} unit or suffix is invalid")
        units[parameter] = unit
        suffixes[parameter] = suffix

    sections: list[SectionParameterContract] = []
    cascades = payload.get("cascades")
    if not isinstance(cascades, list):
        raise ValueError("design parameter contract cascades must be a list")
    for cascade in cascades:
        cascade_payload = _mapping(cascade, "cascade")
        cascade_index = _integer(cascade_payload.get("cascade_index"), "cascade_index")
        section_payloads = cascade_payload.get("sections")
        if not isinstance(section_payloads, list):
            raise ValueError("cascade sections must be a list")
        for section in section_payloads:
            section_payload = _mapping(section, "section")
            section_index = _integer(
                section_payload.get("section_index"), "section_index"
            )
            mode = section_payload.get("shape_generation_mode")
            if mode not in {"parametric_rebuild", "preserve_edited_residuals"}:
                raise ValueError("unsupported section shape_generation_mode")
            raw_ranges = _mapping(
                section_payload.get("absolute_ranges"), "absolute_ranges"
            )
            if set(raw_ranges) != set(parameter_order):
                raise ValueError(
                    f"cascade {cascade_index} section {section_index} ranges differ "
                    "from parameter_order"
                )
            ranges = {
                parameter: _finite_range(
                    raw_ranges[parameter],
                    f"cascade_{cascade_index}_section_{section_index}.{parameter}",
                )
                for parameter in parameter_order
            }
            baseline_values = _mapping(
                section_payload.get("baseline_independent"),
                "baseline_independent",
            )
            if set(baseline_values) != set(parameter_order):
                raise ValueError("baseline values differ from parameter_order")
            for parameter in parameter_order:
                baseline_value = _contract_float(
                    baseline_values[parameter],
                    f"baseline.{cascade_index}.{section_index}.{parameter}",
                )
                lower, upper = ranges[parameter]
                if not lower <= baseline_value <= upper:
                    raise ValueError(
                        f"baseline.{cascade_index}.{section_index}.{parameter} "
                        "is outside its range"
                    )
            sections.append(
                SectionParameterContract(
                    cascade_index=cascade_index,
                    section_index=section_index,
                    shape_generation_mode=mode,
                    ranges=ranges,
                )
            )

    actual_section_order = tuple(section.prefix for section in sections)
    if actual_section_order != section_order or len(set(actual_section_order)) != 6:
        raise ValueError("contract sections do not match the declared section order")
    contract = DesignParameterContract(
        schema_version=str(payload["schema_version"]),
        contract_id=contract_id,
        value_mode="absolute_engineering_values",
        identifier_column="design_id",
        section_order=section_order,
        parameter_order=parameter_order,
        parameter_units=units,
        unit_suffixes=suffixes,
        optional_trace_columns=optional_trace_columns,
        sections=tuple(sections),
    )
    declared_count = _integer(table.get("parameter_count"), "parameter_count")
    expected_required = _integer(
        table.get("expected_required_column_count"),
        "expected_required_column_count",
    )
    if declared_count != 66 or len(contract.independent_columns) != 66:
        raise ValueError(
            "WP100 design parameter contract must expose exactly 66 parameters"
        )
    if expected_required != len(contract.required_columns):
        raise ValueError(
            "design parameter contract required column count is inconsistent"
        )
    if len(set(contract.independent_columns)) != 66:
        raise ValueError("design parameter contract creates duplicate column names")
    return contract


def load_design_table(
    path: str | Path,
    contract: DesignParameterContract,
    *,
    run_id: str = "INPUT",
) -> DesignTable:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"design table does not exist: {source}")
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError("run_id may contain only letters, digits, '_' and '-'")
    suffix = source.suffix.lower()
    if suffix == ".csv":
        header, rows = _read_csv(source)
        source_sheet = None
    elif suffix == ".xlsx":
        source_sheet, header, rows = _read_xlsx(source, contract)
    else:
        raise ValueError("design table must be a .csv or .xlsx file")
    return _validate_rows(
        source,
        source_sheet,
        header,
        rows,
        contract,
        run_id=run_id,
    )


def section_parameter_values(
    record: DesignRecord,
    contract: DesignParameterContract,
    cascade_index: int,
    section_index: int,
) -> dict[str, float]:
    prefix = f"cascade_{cascade_index}_section_{section_index}"
    return {
        parameter: record.parameter_values[
            f"{prefix}_{parameter}_{contract.unit_suffixes[parameter]}"
        ]
        for parameter in contract.parameter_order
    }


def _validate_rows(
    source: Path,
    source_sheet: str | None,
    raw_header: tuple[Any, ...],
    rows: tuple[tuple[Any, ...], ...],
    contract: DesignParameterContract,
    *,
    run_id: str,
) -> DesignTable:
    if any(not isinstance(name, str) or not name for name in raw_header):
        raise ValueError("design table columns must be nonempty text")
    header = tuple(raw_header)
    if len(set(header)) != len(header):
        raise ValueError("design table columns must be unique")
    expected = set(contract.required_columns)
    allowed = expected | set(contract.optional_trace_columns)
    missing = expected - set(header)
    unknown = set(header) - allowed
    if missing:
        raise ValueError(
            "design table is missing columns: " + ", ".join(sorted(missing))
        )
    if unknown:
        raise ValueError(
            "design table has unknown columns: " + ", ".join(sorted(unknown))
        )
    if not rows:
        raise ValueError("design table must contain at least one design")
    if any(len(row) != len(header) for row in rows):
        raise ValueError("design table contains a row with the wrong column count")

    section_by_prefix = {section.prefix: section for section in contract.sections}
    indices = {name: index for index, name in enumerate(header)}
    design_ids: set[str] = set()
    records: list[DesignRecord] = []
    for row_number, row in enumerate(rows, start=1):
        raw_id = row[indices[contract.identifier_column]]
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise ValueError(f"row {row_number}: design_id must be nonempty text")
        design_id = raw_id.strip()
        if design_id in design_ids:
            raise ValueError(f"row {row_number}: duplicate design_id {design_id!r}")
        design_ids.add(design_id)
        values: dict[str, float] = {}
        for column in contract.independent_columns:
            value = _finite_float(
                row[indices[column]],
                row_number=row_number,
                column=column,
            )
            prefix, parameter = _split_parameter_column(column, contract)
            lower, upper = section_by_prefix[prefix].ranges[parameter]
            if not lower <= value <= upper:
                raise ValueError(
                    f"row {row_number}: {column}={value} is outside [{lower}, {upper}]"
                )
            values[column] = value
        traces = {
            column: _finite_float(
                row[indices[column]],
                row_number=row_number,
                column=column,
            )
            for column in contract.optional_trace_columns
            if column in indices
        }
        records.append(
            DesignRecord(
                case_id=f"T100_{run_id}_S{row_number:06d}",
                design_id=design_id,
                input_row_number=row_number,
                parameter_values=values,
                trace_values=traces,
            )
        )
    return DesignTable(
        source_path=source,
        source_sheet=source_sheet,
        contract=contract,
        records=tuple(records),
    )


def _read_csv(path: Path) -> tuple[tuple[Any, ...], tuple[tuple[Any, ...], ...]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        try:
            header = tuple(next(reader))
        except StopIteration as exc:
            raise ValueError("design table CSV is empty") from exc
        rows = tuple(tuple(row) for row in reader if not _blank_row(tuple(row)))
    return header, rows


def _read_xlsx(
    path: Path,
    contract: DesignParameterContract,
) -> tuple[str, tuple[Any, ...], tuple[tuple[Any, ...], ...]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        nonempty: list[tuple[str, tuple[Any, ...], tuple[tuple[Any, ...], ...]]] = []
        required = set(contract.required_columns)
        candidates: list[tuple[str, tuple[Any, ...], tuple[tuple[Any, ...], ...]]] = []
        for worksheet in workbook.worksheets:
            raw_rows = [tuple(row) for row in worksheet.iter_rows(values_only=True)]
            rows = tuple(
                _trim_trailing_blanks(row) for row in raw_rows if not _blank_row(row)
            )
            if not rows:
                continue
            entry = (worksheet.title, rows[0], rows[1:])
            nonempty.append(entry)
            if required.issubset(
                {value for value in rows[0] if isinstance(value, str)}
            ):
                candidates.append(entry)
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            names = ", ".join(repr(item[0]) for item in candidates)
            raise ValueError(f"XLSX contains multiple design-table worksheets: {names}")
        if len(nonempty) == 1:
            return nonempty[0]
        raise ValueError(
            "XLSX does not contain a worksheet with the required design columns"
        )
    finally:
        workbook.close()


def _split_parameter_column(
    column: str,
    contract: DesignParameterContract,
) -> tuple[str, str]:
    for parameter in contract.parameter_order:
        suffix = f"_{parameter}_{contract.unit_suffixes[parameter]}"
        if column.endswith(suffix):
            return column[: -len(suffix)], parameter
    raise ValueError(f"cannot resolve design parameter column: {column}")


def _finite_float(raw: Any, *, row_number: int, column: str) -> float:
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"row {row_number}: {column} must be numeric")
    if isinstance(raw, str) and not raw.strip():
        raise ValueError(f"row {row_number}: {column} is missing")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"row {row_number}: {column} is not numeric") from exc
    if not math.isfinite(value):
        raise ValueError(f"row {row_number}: {column} must be finite")
    return value


def _finite_range(raw: object, label: str) -> tuple[float, float]:
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError(f"{label} must be a two-value range")
    if any(isinstance(value, bool) for value in raw):
        raise ValueError(f"{label} range values must be numeric")
    try:
        lower, upper = (float(raw[0]), float(raw[1]))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} range values must be numeric") from exc
    if not math.isfinite(lower) or not math.isfinite(upper) or lower > upper:
        raise ValueError(f"{label} must be a finite ordered range")
    return lower, upper


def _contract_float(raw: object, label: str) -> float:
    if isinstance(raw, bool):
        raise ValueError(f"{label} must be numeric")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be numeric") from exc
    if not math.isfinite(value):
        raise ValueError(f"{label} must be finite")
    return value


def _mapping(raw: object, label: str) -> dict[str, Any]:
    if not isinstance(raw, dict) or any(not isinstance(key, str) for key in raw):
        raise ValueError(f"{label} must be an object with text keys")
    return raw


def _string_tuple(raw: object, label: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or any(
        not isinstance(value, str) or not value for value in raw
    ):
        raise ValueError(f"{label} must be a list of nonempty text values")
    return tuple(raw)


def _integer(raw: object, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{label} must be an integer")
    return raw


def _blank_row(row: tuple[Any, ...]) -> bool:
    return not row or all(
        value is None or (isinstance(value, str) and not value.strip()) for value in row
    )


def _trim_trailing_blanks(row: tuple[Any, ...]) -> tuple[Any, ...]:
    end = len(row)
    while end and (
        row[end - 1] is None
        or (isinstance(row[end - 1], str) and not row[end - 1].strip())
    ):
        end -= 1
    return row[:end]
