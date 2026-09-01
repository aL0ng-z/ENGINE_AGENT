"""Canonical centrifugal-compressor blade parameter contract."""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from importlib.resources import files
from typing import Iterable, Mapping, Sequence


@dataclass(frozen=True, slots=True)
class BladeParameterSpec:
    """One formal input shared by agents, tools and engineering models."""

    name: str
    unit: str
    minimum: float
    maximum: float
    default: float


def _load_specs() -> tuple[BladeParameterSpec, ...]:
    resource = files(__package__).joinpath("model_input_parameter_ranges.csv")
    with resource.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    try:
        rows.sort(key=lambda row: int(row["order"]))
        specs = tuple(
            BladeParameterSpec(
                name=str(row["column_name"]).strip(),
                unit="source-model-unit",
                minimum=float(row["lower_bound"]),
                maximum=float(row["upper_bound"]),
                default=float(row["baseline_value"]),
            )
            for row in rows
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid centrifugal 22D parameter contract") from exc
    if len(specs) != 22 or len({spec.name for spec in specs}) != 22:
        raise ValueError(
            f"centrifugal parameter contract requires 22 unique rows, got {len(specs)}"
        )
    for spec in specs:
        if not (
            math.isfinite(spec.minimum)
            and math.isfinite(spec.maximum)
            and math.isfinite(spec.default)
            and spec.minimum <= spec.default <= spec.maximum
        ):
            raise ValueError(f"invalid range/default for centrifugal parameter {spec.name}")
    return specs


BLADE_22D_PARAMETER_SPECS = _load_specs()
BLADE_22D_PARAM_NAMES = tuple(spec.name for spec in BLADE_22D_PARAMETER_SPECS)
BLADE_22D_PARAM_BOUNDS = tuple(
    (spec.minimum, spec.maximum) for spec in BLADE_22D_PARAMETER_SPECS
)
BLADE_22D_BASELINE = tuple(spec.default for spec in BLADE_22D_PARAMETER_SPECS)
BLADE_22D_PARAM_UNITS = {spec.name: spec.unit for spec in BLADE_22D_PARAMETER_SPECS}

# Generic names refer to the same centrifugal 22D objects. They are not a
# compatibility path for the removed axial contract.
BLADE_PARAMETER_SPECS = BLADE_22D_PARAMETER_SPECS
BLADE_PARAMETER_NAMES = BLADE_22D_PARAM_NAMES
BLADE_PARAMETER_BOUNDS = BLADE_22D_PARAM_BOUNDS
BLADE_PARAMETER_DEFAULTS = BLADE_22D_BASELINE


def validate_blade_parameters(
    values: Sequence[float] | Mapping[str, float] | Iterable[float],
    *,
    strict_bounds: bool = True,
) -> tuple[float, ...]:
    """Return a finite, ordered hub/tip 22D centrifugal vector."""

    if isinstance(values, Mapping):
        missing = [name for name in BLADE_22D_PARAM_NAMES if name not in values]
        extras = sorted(set(values) - set(BLADE_22D_PARAM_NAMES))
        if missing or extras:
            raise ValueError(
                f"invalid centrifugal parameter keys; missing={missing}, extras={extras}"
            )
        ordered = [values[name] for name in BLADE_22D_PARAM_NAMES]
    else:
        ordered = list(values)
    if len(ordered) != 22:
        raise ValueError(
            f"centrifugal parameter vector must contain 22 values, got {len(ordered)}"
        )

    validated: list[float] = []
    for index, (raw_value, spec) in enumerate(
        zip(ordered, BLADE_22D_PARAMETER_SPECS), start=1
    ):
        if isinstance(raw_value, bool):
            raise ValueError(f"parameter {index} {spec.name} must be numeric, got bool")
        try:
            value = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"parameter {index} {spec.name} must be numeric, got {raw_value!r}"
            ) from exc
        if not math.isfinite(value):
            raise ValueError(f"parameter {index} {spec.name} must be finite, got {value}")
        if strict_bounds and not spec.minimum <= value <= spec.maximum:
            raise ValueError(
                f"parameter {index} {spec.name}={value} is outside "
                f"[{spec.minimum}, {spec.maximum}] {spec.unit}"
            )
        validated.append(value)
    return tuple(validated)


def validate_params_22d(
    values: Sequence[float] | Mapping[str, float] | Iterable[float],
    *,
    strict: bool = True,
) -> list[float]:
    return list(validate_blade_parameters(values, strict_bounds=strict))


def params_to_csv_row(
    values: Sequence[float] | Mapping[str, float] | Iterable[float],
) -> dict[str, float]:
    ordered = validate_blade_parameters(values, strict_bounds=False)
    return dict(zip(BLADE_22D_PARAM_NAMES, ordered))


__all__ = [
    "BLADE_22D_BASELINE",
    "BLADE_22D_PARAM_BOUNDS",
    "BLADE_22D_PARAM_NAMES",
    "BLADE_22D_PARAM_UNITS",
    "BLADE_22D_PARAMETER_SPECS",
    "BLADE_PARAMETER_BOUNDS",
    "BLADE_PARAMETER_DEFAULTS",
    "BLADE_PARAMETER_NAMES",
    "BLADE_PARAMETER_SPECS",
    "BladeParameterSpec",
    "params_to_csv_row",
    "validate_blade_parameters",
    "validate_params_22d",
]
