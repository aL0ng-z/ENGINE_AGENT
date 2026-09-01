"""Pure convergence acceptance for turbine CFD operating conditions."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any


DEFAULT_RMS_MAX = 0.01
DEFAULT_MASS_IMBALANCE_REL_MAX = 0.005
DEFAULT_TREND_WINDOW = 50
DEFAULT_MASS_FLOW_REL_TREND_MAX = 0.005
DEFAULT_EXPANSION_RATIO_REL_TREND_MAX = 0.002
DEFAULT_EFFICIENCY_ABS_TREND_MAX = 0.002


@dataclass(frozen=True, slots=True)
class TurbineCfdPerformanceStabilityAssessment:
    passed: bool
    sample_count: int
    window_size: int
    mass_flow_rel_trend: float | None = None
    expansion_ratio_rel_trend: float | None = None
    efficiency_abs_trend: float | None = None
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class TurbineCfdConvergenceAssessment:
    passed: bool
    final_max_rms: float | None
    mass_imbalance_rel: float | None
    solver_checks_passed: bool
    core_checks_passed: bool
    base_checks_passed: bool
    performance_stability: TurbineCfdPerformanceStabilityAssessment | None
    failure_reason: str | None = None


def mass_imbalance_relative(mass_in: float, mass_out: float) -> float:
    inlet = abs(float(mass_in))
    outlet = abs(float(mass_out))
    average = (inlet + outlet) / 2.0
    if not math.isfinite(average) or average <= 0.0:
        return math.inf
    return abs(inlet - outlet) / average


def assess_turbine_performance_stability(
    records: Sequence[Mapping[str, object]],
    *,
    window_size: int = DEFAULT_TREND_WINDOW,
    mass_flow_rel_trend_max: float = DEFAULT_MASS_FLOW_REL_TREND_MAX,
    expansion_ratio_rel_trend_max: float = (
        DEFAULT_EXPANSION_RATIO_REL_TREND_MAX
    ),
    efficiency_abs_trend_max: float = DEFAULT_EFFICIENCY_ABS_TREND_MAX,
) -> TurbineCfdPerformanceStabilityAssessment:
    """Assess the final complete ``mass_in/er/eff_is`` monitor window."""

    if type(window_size) is not int or window_size < 2:
        raise ValueError("window_size must be an integer >= 2")
    _require_nonnegative(mass_flow_rel_trend_max, "mass_flow_rel_trend_max")
    _require_nonnegative(
        expansion_ratio_rel_trend_max,
        "expansion_ratio_rel_trend_max",
    )
    _require_nonnegative(efficiency_abs_trend_max, "efficiency_abs_trend_max")

    complete: list[tuple[float, float, float]] = []
    for record in records:
        try:
            mass_flow = _record_value(record, "mass_in")
            expansion_ratio = _record_value(record, "expansion_ratio")
            efficiency = _record_value(record, "efficiency")
        except (KeyError, TypeError, ValueError):
            continue
        if all(math.isfinite(value) for value in (mass_flow, expansion_ratio, efficiency)):
            complete.append((mass_flow, expansion_ratio, efficiency))

    if len(complete) < window_size:
        return TurbineCfdPerformanceStabilityAssessment(
            passed=False,
            sample_count=len(complete),
            window_size=window_size,
            failure_reason=(
                f"performance history has {len(complete)} complete samples; "
                f"{window_size} required"
            ),
        )

    tail = complete[-window_size:]
    mass_values = [item[0] for item in tail]
    expansion_values = [item[1] for item in tail]
    efficiency_values = [item[2] for item in tail]
    if max(abs(value) for value in efficiency_values) > 1.5:
        efficiency_values = [value / 100.0 for value in efficiency_values]

    mass_trend = _relative_trend(mass_values)
    expansion_trend = _relative_trend(expansion_values)
    efficiency_trend = _linear_window_delta(efficiency_values)
    reasons: list[str] = []
    if not math.isfinite(mass_trend) or abs(mass_trend) > mass_flow_rel_trend_max:
        reasons.append(
            f"mass-flow tail trend {mass_trend:.6g} exceeds "
            f"±{mass_flow_rel_trend_max:.6g}"
        )
    if (
        not math.isfinite(expansion_trend)
        or abs(expansion_trend) > expansion_ratio_rel_trend_max
    ):
        reasons.append(
            f"expansion-ratio tail trend {expansion_trend:.6g} exceeds "
            f"±{expansion_ratio_rel_trend_max:.6g}"
        )
    if (
        not math.isfinite(efficiency_trend)
        or abs(efficiency_trend) > efficiency_abs_trend_max
    ):
        reasons.append(
            f"efficiency tail trend {efficiency_trend:.6g} exceeds "
            f"±{efficiency_abs_trend_max:.6g}"
        )
    return TurbineCfdPerformanceStabilityAssessment(
        passed=not reasons,
        sample_count=len(tail),
        window_size=window_size,
        mass_flow_rel_trend=mass_trend,
        expansion_ratio_rel_trend=expansion_trend,
        efficiency_abs_trend=efficiency_trend,
        failure_reason="; ".join(reasons) if reasons else None,
    )


def assess_turbine_cfd_convergence(
    performance: Mapping[str, object],
    *,
    solver_completed: bool,
    artifacts_complete: bool,
    final_max_rms: float | None,
    monitor_records: Sequence[Mapping[str, object]] | None,
    rms_max: float = DEFAULT_RMS_MAX,
    mass_imbalance_rel_max: float = DEFAULT_MASS_IMBALANCE_REL_MAX,
    trend_window: int = DEFAULT_TREND_WINDOW,
    mass_flow_rel_trend_max: float = DEFAULT_MASS_FLOW_REL_TREND_MAX,
    expansion_ratio_rel_trend_max: float = (
        DEFAULT_EXPANSION_RATIO_REL_TREND_MAX
    ),
    efficiency_abs_trend_max: float = DEFAULT_EFFICIENCY_ABS_TREND_MAX,
) -> TurbineCfdConvergenceAssessment:
    """Apply execution, artifact, physics, RMS, mass and trend checks."""

    _require_nonnegative(rms_max, "rms_max")
    _require_nonnegative(mass_imbalance_rel_max, "mass_imbalance_rel_max")
    reasons: list[str] = []
    solver_reasons: list[str] = []
    if not solver_completed:
        solver_reasons.append("solver command did not complete")
    if not artifacts_complete:
        solver_reasons.append("solver artifacts are incomplete")
    reasons.extend(solver_reasons)

    core_reasons: list[str] = []
    values: dict[str, float] = {}
    for role in ("mass_flow", "expansion_ratio", "efficiency"):
        try:
            value = _performance_value(performance, role)
        except (KeyError, TypeError, ValueError):
            core_reasons.append(f"{role} is missing or invalid")
            continue
        if not math.isfinite(value):
            core_reasons.append(f"{role} is not finite")
            continue
        values[role] = value
    if values.get("mass_flow", 0.0) <= 0.0:
        core_reasons.append("mass flow must be positive")
    if values.get("expansion_ratio", 0.0) <= 1.0:
        core_reasons.append("expansion ratio must be greater than 1")
    efficiency = values.get("efficiency")
    if efficiency is not None and not 0.0 < efficiency <= 1.0:
        core_reasons.append("efficiency must be in (0, 1]")

    rms_value: float | None
    try:
        rms_value = abs(float(final_max_rms))
    except (TypeError, ValueError):
        rms_value = None
    if rms_value is None or not math.isfinite(rms_value):
        rms_value = None
        core_reasons.append("final complete-iteration RMS evidence is missing")
    elif rms_value > rms_max:
        core_reasons.append(
            f"final maximum RMS {rms_value:.6g} exceeds {rms_max:.6g}"
        )
    reasons.extend(core_reasons)

    mass_reasons: list[str] = []
    imbalance: float | None = None
    records = tuple(monitor_records or ())
    final_mass = _last_complete_mass_record(records)
    if final_mass is None:
        mass_reasons.append("inlet/exhaust mass-flow evidence is missing or invalid")
    else:
        imbalance = mass_imbalance_relative(*final_mass)
        if not math.isfinite(imbalance):
            mass_reasons.append("inlet/exhaust mass flow cannot define an imbalance")
        elif imbalance > mass_imbalance_rel_max:
            mass_reasons.append(
                f"relative mass imbalance {imbalance:.6g} exceeds "
                f"{mass_imbalance_rel_max:.6g}"
            )
    reasons.extend(mass_reasons)

    stability = assess_turbine_performance_stability(
        records,
        window_size=trend_window,
        mass_flow_rel_trend_max=mass_flow_rel_trend_max,
        expansion_ratio_rel_trend_max=expansion_ratio_rel_trend_max,
        efficiency_abs_trend_max=efficiency_abs_trend_max,
    )
    if not stability.passed:
        reasons.append(
            "performance history is not stationary"
            + (f": {stability.failure_reason}" if stability.failure_reason else "")
        )

    solver_checks_passed = not solver_reasons
    core_checks_passed = solver_checks_passed and not core_reasons
    base_checks_passed = core_checks_passed and not mass_reasons
    return TurbineCfdConvergenceAssessment(
        passed=not reasons,
        final_max_rms=rms_value,
        mass_imbalance_rel=imbalance,
        solver_checks_passed=solver_checks_passed,
        core_checks_passed=core_checks_passed,
        base_checks_passed=base_checks_passed,
        performance_stability=stability,
        failure_reason="; ".join(reasons) if reasons else None,
    )


def convergence_assessment_as_dict(
    assessment: TurbineCfdConvergenceAssessment,
) -> dict[str, Any]:
    return asdict(assessment)


_PERFORMANCE_ALIASES = {
    "mass_flow": ("massflow",),
    "expansion_ratio": ("expratio", "expansionratio", "er"),
    "efficiency": ("iseff", "effis", "isentropicefficiency"),
}
_MONITOR_ALIASES = {
    "mass_in": ("massin", "massflowin"),
    "mass_out": ("massex", "massout", "massflowout"),
    "expansion_ratio": ("er", "expratio", "expansionratio"),
    "efficiency": ("effis", "iseff", "isentropicefficiency"),
}


def _performance_value(performance: Mapping[str, object], role: str) -> float:
    return _mapped_value(performance, _PERFORMANCE_ALIASES[role])


def _record_value(record: Mapping[str, object], role: str) -> float:
    return _mapped_value(record, _MONITOR_ALIASES[role])


def _mapped_value(values: Mapping[str, object], aliases: tuple[str, ...]) -> float:
    normalized = {_normalized_name(key): value for key, value in values.items()}
    for alias in aliases:
        for key, value in normalized.items():
            if key == alias or key == f"userpoint{alias}":
                return float(value)
    raise KeyError(aliases[0])


def _normalized_name(value: object) -> str:
    label = str(value).split("[", 1)[0]
    return re.sub(r"[^a-z0-9]+", "", label.casefold())


def _last_complete_mass_record(
    records: Sequence[Mapping[str, object]],
) -> tuple[float, float] | None:
    for record in reversed(records):
        try:
            mass_in = _record_value(record, "mass_in")
            mass_out = _record_value(record, "mass_out")
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(mass_in) and math.isfinite(mass_out):
            return mass_in, mass_out
    return None


def _linear_window_delta(values: Sequence[float]) -> float:
    count = len(values)
    if count < 2:
        return 0.0
    mean_x = (count - 1) / 2.0
    mean_y = sum(values) / count
    denominator = sum((index - mean_x) ** 2 for index in range(count))
    if denominator <= 0.0:
        return 0.0
    slope = sum(
        (index - mean_x) * (value - mean_y)
        for index, value in enumerate(values)
    ) / denominator
    return slope * (count - 1)


def _relative_trend(values: Sequence[float]) -> float:
    reference = abs(sum(values) / len(values))
    if not math.isfinite(reference) or reference <= 1.0e-12:
        return math.inf
    return _linear_window_delta(values) / reference


def _require_nonnegative(value: float, name: str) -> None:
    try:
        numeric = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be finite and non-negative") from error
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{name} must be finite and non-negative")


__all__ = [
    "DEFAULT_EFFICIENCY_ABS_TREND_MAX",
    "DEFAULT_EXPANSION_RATIO_REL_TREND_MAX",
    "DEFAULT_MASS_FLOW_REL_TREND_MAX",
    "DEFAULT_MASS_IMBALANCE_REL_MAX",
    "DEFAULT_RMS_MAX",
    "DEFAULT_TREND_WINDOW",
    "TurbineCfdConvergenceAssessment",
    "TurbineCfdPerformanceStabilityAssessment",
    "assess_turbine_cfd_convergence",
    "assess_turbine_performance_stability",
    "convergence_assessment_as_dict",
    "mass_imbalance_relative",
]
