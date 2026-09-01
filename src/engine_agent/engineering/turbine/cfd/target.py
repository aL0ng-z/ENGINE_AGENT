"""Pure design-target acceptance for turbine CFD results."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
from collections.abc import Mapping
from typing import Any


DEFAULT_MASS_FLOW_RELATIVE_TOLERANCE = 0.005
DEFAULT_EXPANSION_RATIO_RELATIVE_TOLERANCE = 0.005


@dataclass(frozen=True, slots=True)
class TurbineCfdTargetAssessment:
    passed: bool = False
    target_mass_flow: float | None = None
    target_expansion_ratio: float | None = None
    target_efficiency: float | None = None
    mass_flow_relative_error: float | None = None
    expansion_ratio_relative_error: float | None = None
    mass_flow_tolerance: float | None = None
    expansion_ratio_tolerance: float | None = None
    efficiency_target_met: bool | None = None
    failure_reason: str | None = None


def assess_turbine_cfd_target(
    performance: Mapping[str, object],
    *,
    target_mass_flow: float,
    target_expansion_ratio: float,
    target_efficiency: float,
    mass_flow_tolerance: float = DEFAULT_MASS_FLOW_RELATIVE_TOLERANCE,
    expansion_ratio_tolerance: float = (
        DEFAULT_EXPANSION_RATIO_RELATIVE_TOLERANCE
    ),
) -> TurbineCfdTargetAssessment:
    """Check design mass flow/expansion ratio and an efficiency lower bound."""

    try:
        target_flow = _positive(target_mass_flow, "target_mass_flow")
        target_ratio = _finite(target_expansion_ratio, "target_expansion_ratio")
        if target_ratio <= 1.0:
            raise ValueError("target_expansion_ratio must be greater than 1")
        target_eta = _finite(target_efficiency, "target_efficiency")
        if not 0.0 < target_eta <= 1.0:
            raise ValueError("target_efficiency must be in (0, 1]")
        flow_tolerance = _nonnegative(
            mass_flow_tolerance,
            "mass_flow_tolerance",
        )
        ratio_tolerance = _nonnegative(
            expansion_ratio_tolerance,
            "expansion_ratio_tolerance",
        )
    except ValueError as error:
        return TurbineCfdTargetAssessment(failure_reason=str(error))

    reasons: list[str] = []
    mass_error: float | None = None
    ratio_error: float | None = None
    efficiency_met: bool | None = None
    try:
        mass_flow = _positive(
            _performance_value(performance, ("massflow",)),
            "massflow",
        )
        mass_error = abs(mass_flow - target_flow) / target_flow
    except (KeyError, TypeError, ValueError):
        reasons.append("massflow evidence is missing or invalid")

    try:
        expansion_ratio = _finite(
            _performance_value(
                performance,
                ("expratio", "expansionratio", "er"),
            ),
            "ExpRatio",
        )
        if expansion_ratio <= 1.0:
            raise ValueError("ExpRatio must be greater than 1")
        ratio_error = abs(expansion_ratio - target_ratio) / target_ratio
    except (KeyError, TypeError, ValueError):
        reasons.append("ExpRatio evidence is missing or invalid")

    try:
        efficiency = _finite(
            _performance_value(
                performance,
                ("iseff", "effis", "isentropicefficiency"),
            ),
            "isEff",
        )
        if not 0.0 < efficiency <= 1.0:
            raise ValueError("isEff must be in (0, 1]")
        efficiency_met = efficiency >= target_eta
    except (KeyError, TypeError, ValueError):
        reasons.append("isEff evidence is missing or invalid")

    if mass_error is not None and mass_error > flow_tolerance:
        reasons.append(
            f"mass-flow relative error {mass_error:.6g} exceeds "
            f"{flow_tolerance:.6g}"
        )
    if ratio_error is not None and ratio_error > ratio_tolerance:
        reasons.append(
            f"expansion-ratio relative error {ratio_error:.6g} exceeds "
            f"{ratio_tolerance:.6g}"
        )
    if efficiency_met is False:
        reasons.append("efficiency is below target")

    return TurbineCfdTargetAssessment(
        passed=not reasons,
        target_mass_flow=target_flow,
        target_expansion_ratio=target_ratio,
        target_efficiency=target_eta,
        mass_flow_relative_error=mass_error,
        expansion_ratio_relative_error=ratio_error,
        mass_flow_tolerance=flow_tolerance,
        expansion_ratio_tolerance=ratio_tolerance,
        efficiency_target_met=efficiency_met,
        failure_reason="; ".join(reasons) if reasons else None,
    )


def target_assessment_as_dict(
    assessment: TurbineCfdTargetAssessment,
) -> dict[str, Any]:
    return asdict(assessment)


def _performance_value(
    performance: Mapping[str, object],
    aliases: tuple[str, ...],
) -> float:
    normalized = {
        re.sub(r"[^a-z0-9]+", "", str(key).casefold()): value
        for key, value in performance.items()
    }
    for alias in aliases:
        if alias in normalized:
            return float(normalized[alias])
    raise KeyError(aliases[0])


def _finite(value: object, name: str) -> float:
    try:
        resolved = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be finite") from error
    if not math.isfinite(resolved):
        raise ValueError(f"{name} must be finite")
    return resolved


def _positive(value: object, name: str) -> float:
    resolved = _finite(value, name)
    if resolved <= 0.0:
        raise ValueError(f"{name} must be positive")
    return resolved


def _nonnegative(value: object, name: str) -> float:
    resolved = _finite(value, name)
    if resolved < 0.0:
        raise ValueError(f"{name} must be non-negative")
    return resolved


__all__ = [
    "DEFAULT_EXPANSION_RATIO_RELATIVE_TOLERANCE",
    "DEFAULT_MASS_FLOW_RELATIVE_TOLERANCE",
    "TurbineCfdTargetAssessment",
    "assess_turbine_cfd_target",
    "target_assessment_as_dict",
]
