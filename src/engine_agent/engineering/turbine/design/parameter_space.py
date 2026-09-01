"""Canonical 66-parameter order, bounds and conversion helpers."""

from __future__ import annotations

import csv
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from engine_agent.engineering.turbine.pipeline.input_table import (
    load_design_parameter_contract,
)
from engine_agent.engineering.turbine.pipeline.resources import load_resource_bundle

from .contracts import TRACE_COLUMNS


@dataclass(frozen=True, slots=True)
class ParameterSpace:
    names: tuple[str, ...]
    lower: tuple[float, ...]
    upper: tuple[float, ...]

    @property
    def dimension(self) -> int:
        return len(self.names)

    def lower_array(self) -> np.ndarray:
        return np.asarray(self.lower, dtype=np.float64)

    def upper_array(self) -> np.ndarray:
        return np.asarray(self.upper, dtype=np.float64)


def load_parameter_space(contract_path: str | Path | None = None) -> ParameterSpace:
    path = (
        Path(contract_path).expanduser().resolve()
        if contract_path is not None
        else load_resource_bundle().design_parameter_contract
    )
    return _load_parameter_space(path)


@lru_cache(maxsize=4)
def _load_parameter_space(path: Path) -> ParameterSpace:
    contract = load_design_parameter_contract(path)
    sections = {section.prefix: section for section in contract.sections}
    lower: list[float] = []
    upper: list[float] = []
    for prefix in contract.section_order:
        section = sections[prefix]
        for parameter in contract.parameter_order:
            low, high = section.ranges[parameter]
            lower.append(float(low))
            upper.append(float(high))
    space = ParameterSpace(
        names=contract.independent_columns,
        lower=tuple(lower),
        upper=tuple(upper),
    )
    if space.dimension != 66 or len(set(space.names)) != 66:
        raise ValueError("WP100 design contract must expose 66 unique parameters")
    return space


def validate_model_parameter_ranges(path: str | Path, space: ParameterSpace) -> None:
    """Require the model delivery range table to match the pipeline contract exactly."""

    source = Path(path)
    with source.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    required = {"column_name", "lower_bound", "upper_bound"}
    if not rows or not required.issubset(rows[0]):
        raise ValueError(f"model parameter range file has an invalid schema: {source}")
    names = tuple(row["column_name"] for row in rows)
    if names != space.names:
        raise ValueError(
            "model parameter order differs from the turbine pipeline contract"
        )
    model_lower = tuple(float(row["lower_bound"]) for row in rows)
    model_upper = tuple(float(row["upper_bound"]) for row in rows)
    for index, name in enumerate(space.names):
        if not math.isclose(
            model_lower[index], space.lower[index], rel_tol=0.0, abs_tol=1e-12
        ):
            raise ValueError(
                f"model lower bound differs from the pipeline contract: {name}"
            )
        if not math.isclose(
            model_upper[index], space.upper[index], rel_tol=0.0, abs_tol=1e-12
        ):
            raise ValueError(
                f"model upper bound differs from the pipeline contract: {name}"
            )


def coerce_parameter_matrix(
    params: Any,
    *,
    space: ParameterSpace | None = None,
) -> tuple[np.ndarray, bool]:
    """Convert one or more named/ordered designs into a validated ``(N, 66)`` matrix."""

    active = space or load_parameter_space()
    single = False
    if isinstance(params, Mapping):
        matrix = np.asarray([_mapping_row(params, active)], dtype=np.float64)
        single = True
    else:
        if isinstance(params, (str, bytes)):
            raise ValueError("design parameters must be numeric values, not text")
        raw = params if isinstance(params, np.ndarray) else list(params)
        if isinstance(raw, Sequence) and raw and isinstance(raw[0], Mapping):
            matrix = np.asarray(
                [_mapping_row(row, active) for row in raw], dtype=np.float64
            )
        else:
            matrix = np.asarray(raw, dtype=np.float64)
            if matrix.ndim == 1:
                matrix = matrix.reshape(1, -1)
                single = True
    if matrix.ndim != 2 or matrix.shape[1] != active.dimension:
        raise ValueError(
            f"expected turbine parameters as shape (66,) or (N, 66), got {matrix.shape}"
        )
    if not np.isfinite(matrix).all():
        raise ValueError("turbine design parameters contain NaN or Infinity")
    lower = active.lower_array()
    upper = active.upper_array()
    violations = np.argwhere((matrix < lower) | (matrix > upper))
    if len(violations):
        row_index, column_index = (int(value) for value in violations[0])
        value = float(matrix[row_index, column_index])
        raise ValueError(
            f"parameter {active.names[column_index]}={value:g} at row {row_index + 1} "
            f"is outside [{lower[column_index]:g}, {upper[column_index]:g}]"
        )
    return matrix, single


def _mapping_row(value: Mapping[str, Any], space: ParameterSpace) -> list[float]:
    missing = [name for name in space.names if name not in value]
    extra = [name for name in value if name not in space.names]
    if missing or extra:
        raise ValueError(
            f"parameter mapping columns differ: missing={missing}, extra={extra}"
        )
    try:
        return [float(value[name]) for name in space.names]
    except (TypeError, ValueError) as exc:
        raise ValueError("parameter mapping contains a non-numeric value") from exc


def params_by_name(
    values: Sequence[float], space: ParameterSpace | None = None
) -> dict[str, float]:
    active = space or load_parameter_space()
    if len(values) != active.dimension:
        raise ValueError(
            f"expected {active.dimension} parameter values, got {len(values)}"
        )
    return {
        name: float(value) for name, value in zip(active.names, values, strict=True)
    }


def design_table_row(
    design_id: str,
    values: Sequence[float],
    *,
    target: Mapping[str, float] | None = None,
    space: ParameterSpace | None = None,
) -> dict[str, float | str]:
    row: dict[str, float | str] = {
        "design_id": str(design_id),
        **params_by_name(values, space),
    }
    if target is not None:
        row.update(
            {
                TRACE_COLUMNS[0]: float(target["mass_flow"]),
                TRACE_COLUMNS[1]: float(target["expansion_ratio"]),
                TRACE_COLUMNS[2]: float(target["efficiency"]),
            }
        )
    return row


__all__ = [
    "ParameterSpace",
    "coerce_parameter_matrix",
    "design_table_row",
    "load_parameter_space",
    "params_by_name",
    "validate_model_parameter_ranges",
]
