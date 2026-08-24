"""Canonical 21-dimensional compressor-blade parameter contract."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Mapping, Sequence


@dataclass(frozen=True, slots=True)
class BladeParameterSpec:
    name: str
    unit: str
    minimum: float
    maximum: float
    default: float


_ROWS = (
    ("root_Angle_in", "°", 43, 63, 53),
    ("root_Angle_out", "°", -36, -16, -26),
    ("root_Chord", "m", 0.13, 0.21, 0.17),
    ("root_THmax_CH", "%", 12, 18, 15),
    ("root_THmaxP", "-", 0.35, 0.65, 0.5),
    ("root_SWA", "m", -0.015, 0.015, 0.001),
    ("root_BOWA", "m", -0.015, 0.015, 0.001),
    ("mid_Angle_in", "°", 45, 65, 55),
    ("mid_Angle_out", "°", 23, 43, 33),
    ("mid_Chord", "m", 0.13, 0.21, 0.1675),
    ("mid_THmax_CH", "%", 8, 12, 10),
    ("mid_THmaxP", "-", 0.42, 0.62, 0.52),
    ("mid_SWA", "m", -0.015, 0.015, 0.002),
    ("mid_BOWA", "m", -0.015, 0.015, 0.003),
    ("tip_Angle_in", "°", 60, 80, 70),
    ("tip_Angle_out", "°", 50, 70, 60),
    ("tip_Chord", "m", 0.13, 0.21, 0.167),
    ("tip_THmax_CH", "%", 3, 7, 5),
    ("tip_THmaxP", "-", 0.4, 0.6, 0.5),
    ("tip_SWA", "m", -0.015, 0.015, 0.002),
    ("tip_BOWA", "m", -0.015, 0.015, 0.002),
)

BLADE_PARAMETER_SPECS = tuple(BladeParameterSpec(*row) for row in _ROWS)
BLADE_PARAMETER_NAMES = tuple(spec.name for spec in BLADE_PARAMETER_SPECS)
BLADE_PARAMETER_BOUNDS = tuple((spec.minimum, spec.maximum) for spec in BLADE_PARAMETER_SPECS)
BLADE_PARAMETER_DEFAULTS = tuple(spec.default for spec in BLADE_PARAMETER_SPECS)


def validate_blade_parameters(
    values: Sequence[float] | Mapping[str, float] | Iterable[float],
    *,
    strict_bounds: bool = True,
) -> tuple[float, ...]:
    """Return the ordered finite parameter vector or raise a precise error."""

    if isinstance(values, Mapping):
        missing = [name for name in BLADE_PARAMETER_NAMES if name not in values]
        extras = sorted(set(values) - set(BLADE_PARAMETER_NAMES))
        if missing or extras:
            raise ValueError(f"invalid blade parameter keys; missing={missing}, extras={extras}")
        ordered = [values[name] for name in BLADE_PARAMETER_NAMES]
    else:
        ordered = list(values)
    if len(ordered) != 21:
        raise ValueError(f"blade parameter vector must contain 21 values, got {len(ordered)}")

    validated = []
    for index, (raw_value, spec) in enumerate(zip(ordered, BLADE_PARAMETER_SPECS), start=1):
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


__all__ = [
    "BLADE_PARAMETER_BOUNDS",
    "BLADE_PARAMETER_DEFAULTS",
    "BLADE_PARAMETER_NAMES",
    "BLADE_PARAMETER_SPECS",
    "BladeParameterSpec",
    "validate_blade_parameters",
]
