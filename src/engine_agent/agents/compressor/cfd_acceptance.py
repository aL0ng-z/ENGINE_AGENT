"""Deterministic CFD design-target acceptance checks."""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

DEFAULT_PERFORMANCE_TOLERANCE = 0.02

_METRIC_ALIASES = {
    "flow_rate": ("flow_rate", "flow", "mass_flow", "MassFlow"),
    "pressure_ratio": ("pressure_ratio", "PressureRatio"),
    "efficiency": ("efficiency", "Efficiency"),
}


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().split("[", 1)[0].strip()
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _metric_value(source: Mapping[str, Any], metric: str) -> float | None:
    for alias in _METRIC_ALIASES[metric]:
        value = _finite_float(source.get(alias))
        if value is not None:
            return value
    return None


def _positive_tolerance(value: Any) -> float:
    parsed = _finite_float(value)
    if parsed is None or parsed <= 0:
        return DEFAULT_PERFORMANCE_TOLERANCE
    return parsed


def _within_tolerance(error: float | None, tolerance: float) -> bool:
    if error is None:
        return False
    floating_margin = max(1.0e-12, tolerance * 1.0e-9)
    return error <= tolerance + floating_margin


def assess_cfd_solver_convergence(
    result: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Normalize solver convergence evidence without evaluating design targets."""

    payload = result if isinstance(result, Mapping) else {}
    results = payload.get("results")
    solve = results.get("solve") if isinstance(results, Mapping) else None
    solve_status = (
        str(solve.get("status", "")).strip().lower() if isinstance(solve, Mapping) else ""
    )
    explicitly_converged = solve.get("converged") if isinstance(solve, Mapping) else None
    if explicitly_converged is None and isinstance(solve, Mapping):
        convergence_assessment = solve.get("convergence_assessment")
        if isinstance(convergence_assessment, Mapping):
            explicitly_converged = convergence_assessment.get("converged")
    solver_usable = solve_status in {"success", "completed"} or (
        solve_status == "partial"
        and str(payload.get("status", "")).strip().lower() == "partial"
        and payload.get("usable") is True
        and payload.get("result_file_valid") is True
        and payload.get("publish_partial") is True
    )
    if explicitly_converged is True and solver_usable:
        converged: bool | None = True
    elif explicitly_converged is False or not solver_usable:
        converged = False
    else:
        converged = None
    return {
        "status": (
            "converged"
            if converged is True
            else "not_converged" if converged is False else "unknown"
        ),
        "converged": converged,
        "solver_status": solve_status or "missing",
        "gate_blocked": payload.get("convergence_gate_blocked") is True,
    }


def assess_cfd_design_targets(
    result: Mapping[str, Any] | None,
    *,
    performance: Mapping[str, Any] | None,
    targets: Mapping[str, Any] | None,
    flow_tolerance: Any = DEFAULT_PERFORMANCE_TOLERANCE,
    pressure_ratio_tolerance: Any = DEFAULT_PERFORMANCE_TOLERANCE,
) -> dict[str, Any]:
    """Evaluate final CFD performance against design targets.

    Flow and pressure-ratio tolerances are relative fractions. Efficiency is a
    lower bound and therefore has no acceptance tolerance. Solver convergence
    is reported separately and never participates in ``passed``.
    """

    target_source = targets if isinstance(targets, Mapping) else {}
    metric_source = performance if isinstance(performance, Mapping) else {}

    canonical_targets = {
        metric: _metric_value(target_source, metric)
        for metric in ("flow_rate", "pressure_ratio", "efficiency")
    }
    applicable = any(value is not None for value in canonical_targets.values())

    metrics = {
        metric: _metric_value(metric_source, metric)
        for metric in ("flow_rate", "pressure_ratio", "efficiency")
    }
    resolved_flow_tolerance = _positive_tolerance(flow_tolerance)
    resolved_pressure_tolerance = _positive_tolerance(pressure_ratio_tolerance)

    checks: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []

    flow_target = canonical_targets["flow_rate"]
    if flow_target is not None:
        actual = metrics["flow_rate"]
        absolute_error = abs(actual - flow_target) if actual is not None else None
        relative_error = (
            absolute_error / abs(flow_target)
            if absolute_error is not None and flow_target > 0
            else None
        )
        passed = _within_tolerance(relative_error, resolved_flow_tolerance)
        checks["flow_rate"] = {
            "passed": passed,
            "actual": actual,
            "target": flow_target,
            "absolute_error": absolute_error,
            "relative_error": relative_error,
            "tolerance": resolved_flow_tolerance,
        }
        if not passed:
            if actual is None:
                reasons.append("CFD 流量结果缺失")
            elif flow_target <= 0:
                reasons.append("CFD 流量设计目标必须大于 0")
            else:
                reasons.append("流量相对误差超过容差")

    pressure_target = canonical_targets["pressure_ratio"]
    if pressure_target is not None:
        actual = metrics["pressure_ratio"]
        absolute_error = abs(actual - pressure_target) if actual is not None else None
        relative_error = (
            absolute_error / abs(pressure_target)
            if absolute_error is not None and pressure_target > 0
            else None
        )
        passed = _within_tolerance(relative_error, resolved_pressure_tolerance)
        checks["pressure_ratio"] = {
            "passed": passed,
            "actual": actual,
            "target": pressure_target,
            "absolute_error": absolute_error,
            "relative_error": relative_error,
            "tolerance": resolved_pressure_tolerance,
        }
        if not passed:
            if actual is None:
                reasons.append("CFD 压比结果缺失")
            elif pressure_target <= 0:
                reasons.append("CFD 压比设计目标必须大于 0")
            else:
                reasons.append("压比相对误差超过容差")

    efficiency_target = canonical_targets["efficiency"]
    if efficiency_target is not None:
        actual = metrics["efficiency"]
        passed = actual is not None and actual >= efficiency_target
        checks["efficiency"] = {
            "passed": passed,
            "actual": actual,
            "target": efficiency_target,
        }
        if not passed:
            reasons.append("CFD 效率结果缺失" if actual is None else "效率低于设计目标")

    return {
        "applicable": applicable,
        "passed": all(check["passed"] for check in checks.values()),
        "solver_convergence": assess_cfd_solver_convergence(result),
        "metrics": metrics,
        "targets": canonical_targets,
        "tolerances": {
            "flow_rate": resolved_flow_tolerance,
            "pressure_ratio": resolved_pressure_tolerance,
        },
        "checks": checks,
        "reasons": reasons,
    }


__all__ = [
    "DEFAULT_PERFORMANCE_TOLERANCE",
    "assess_cfd_design_targets",
    "assess_cfd_solver_convergence",
]
