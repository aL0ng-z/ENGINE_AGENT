"""Shared data contracts for turbine surrogate prediction and inverse design."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

PERFORMANCE_KEYS = ("mass_flow", "expansion_ratio", "efficiency")
PERFORMANCE_COLUMNS = (
    "result__massflow",
    "result__ExpRatio",
    "result__isEff",
)
TRACE_COLUMNS = (
    "condition__massflow",
    "condition__ExpRatio",
    "condition__isEff",
)


@dataclass(slots=True)
class TurbineDesignResult:
    """Typed outputs of the target-driven turbine Design stage."""

    status: Literal["pending", "success", "error"]
    message: str = ""
    target: dict[str, float] = field(default_factory=dict)
    target_json: Path | None = None
    generated_candidates_csv: Path | None = None
    ranked_top_k_csv: Path | None = None
    selected_candidate_json: Path | None = None
    selected_parameters_csv: Path | None = None
    selected_params_66d: list[float] = field(default_factory=list)
    predicted_performance: dict[str, float] | None = None
    generated_count: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.status == "success"


def validate_performance_target(
    mass_flow: float,
    expansion_ratio: float,
    efficiency: float,
) -> dict[str, float]:
    """Validate and normalize the three target-performance values."""

    target = {
        "mass_flow": float(mass_flow),
        "expansion_ratio": float(expansion_ratio),
        "efficiency": float(efficiency),
    }
    for name, value in target.items():
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"target {name} must be positive and finite")
    if target["expansion_ratio"] <= 1:
        raise ValueError("target expansion_ratio must be greater than 1")
    if target["efficiency"] > 1:
        raise ValueError("target efficiency must use a 0~1 fraction")
    return target


def format_performance_row(row: Sequence[float]) -> dict[str, float]:
    if len(row) != 3:
        raise ValueError(f"performance row must contain 3 values, got {len(row)}")
    values = {
        key: float(value) for key, value in zip(PERFORMANCE_KEYS, row, strict=True)
    }
    if any(not math.isfinite(value) for value in values.values()):
        raise ValueError("predicted performance contains NaN or Infinity")
    return values


def performance_vector(value: Mapping[str, float]) -> tuple[float, float, float]:
    try:
        row = tuple(float(value[key]) for key in PERFORMANCE_KEYS)
    except KeyError as exc:
        raise ValueError(f"performance mapping is missing {exc.args[0]!r}") from exc
    if any(not math.isfinite(item) for item in row):
        raise ValueError("performance mapping contains NaN or Infinity")
    return row


__all__ = [
    "PERFORMANCE_COLUMNS",
    "PERFORMANCE_KEYS",
    "TRACE_COLUMNS",
    "TurbineDesignResult",
    "format_performance_row",
    "performance_vector",
    "validate_performance_target",
]
