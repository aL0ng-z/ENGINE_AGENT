"""Deterministic stall and choke search state machines.

Platform adapters provide point solves, initial-field selection, result-file
registration, cancellation, and localized logging.  No executable or process
policy belongs in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .atomic import parse_numeric_value

PointResult = dict[str, Any]
PointSolver = Callable[[int], PointResult]
SuccessRecorder = Callable[[int, PointResult], None]
StopPredicate = Callable[[], bool]
SearchReporter = Callable[[str, Mapping[str, Any]], None]


@dataclass(frozen=True)
class SearchOutcome:
    """Points accepted by a search and the reason its state machine stopped."""

    points: tuple[PointResult, ...]
    reason: str
    boundary_pressure: int | None = None


@dataclass(frozen=True)
class SeedOutcome:
    """First converged seed and the failed attempts made while recovering it."""

    result: PointResult | None
    pressure: int | None
    attempted_pressures: tuple[int, ...]
    failed_points: tuple[Mapping[str, Any], ...]
    reason: str


def _never_stop() -> bool:
    return False


def _ignore_event(_event: str, _details: Mapping[str, Any]) -> None:
    return None


def _parse_if_possible(
    parse_value: Callable[[Any], float], value: Any
) -> tuple[bool, float | None]:
    try:
        return True, parse_value(value)
    except (TypeError, ValueError):
        return False, None


def find_converged_seed(
    *,
    initial_pressure: int,
    pressure_step: int,
    max_iterations: int,
    min_pressure: int,
    solve_point: PointSolver,
    record_success: SuccessRecorder,
    should_stop: StopPredicate = _never_stop,
    report: SearchReporter = _ignore_event,
) -> SeedOutcome:
    """Try the nominal point, then recover toward lower back pressure."""

    attempted: list[int] = []
    failures: list[Mapping[str, Any]] = []
    pressure = initial_pressure
    reason = "max_iterations"

    report(
        "seed_started",
        {
            "initial_pressure": initial_pressure,
            "pressure_step": pressure_step,
            "min_pressure": min_pressure,
            "max_iterations": max_iterations,
        },
    )
    for iteration in range(max_iterations):
        if should_stop():
            reason = "stopped"
            report("seed_stopped", {"attempted_pressures": tuple(attempted)})
            break
        if pressure < min_pressure:
            reason = "min_pressure"
            report("seed_pressure_limit", {"min_pressure": min_pressure})
            break

        attempted.append(pressure)
        report(
            "seed_point_started",
            {
                "iteration": iteration + 1,
                "max_iterations": max_iterations,
                "pressure": pressure,
            },
        )
        result = solve_point(pressure)
        if "error" not in result:
            record_success(pressure, result)
            report("seed_point_succeeded", {"pressure": pressure, "result": result})
            return SeedOutcome(
                result=result,
                pressure=pressure,
                attempted_pressures=tuple(attempted),
                failed_points=tuple(failures),
                reason="converged",
            )

        failure = {
            "back_pressure": pressure,
            "error": str(result.get("error") or "unknown solve failure"),
        }
        failures.append(failure)
        report("seed_point_failed", {"pressure": pressure, "result": result})
        pressure -= pressure_step
    else:
        reason = "max_iterations"

    return SeedOutcome(
        result=None,
        pressure=None,
        attempted_pressures=tuple(attempted),
        failed_points=tuple(failures),
        reason=reason,
    )


def search_stall_curve(
    *,
    initial_pressure: int,
    initial_result: Mapping[str, Any] | None = None,
    pressure_step: int,
    max_iterations: int,
    binary_search_tolerance: int,
    max_pressure: int,
    pressure_ratio_drop_threshold: float,
    solve_point: PointSolver,
    record_success: SuccessRecorder,
    should_stop: StopPredicate = _never_stop,
    report: SearchReporter = _ignore_event,
    parse_value: Callable[[Any], float] = parse_numeric_value,
) -> SearchOutcome:
    """Search toward stall using coarse stepping followed by bisection."""

    points: list[PointResult] = []
    current_pressure = initial_pressure + pressure_step
    last_success_pressure = initial_pressure
    first_fail_pressure: int | None = None
    last_pressure_ratio: float | None = None
    if initial_result is not None:
        parsed, candidate = _parse_if_possible(
            parse_value,
            initial_result.get("PressureRatio", 0),
        )
        if parsed:
            last_pressure_ratio = candidate
    reason = "max_iterations"
    point_attempts = 0

    report(
        "stall_started",
        {
            "pressure_step": pressure_step,
            "max_pressure": max_pressure,
            "pressure_ratio_drop_threshold": pressure_ratio_drop_threshold,
        },
    )

    for iteration in range(max_iterations):
        if should_stop():
            reason = "stopped"
            report("stall_stopped", {"phase": "coarse"})
            break
        if current_pressure > max_pressure:
            reason = "max_pressure"
            report("stall_pressure_limit", {"max_pressure": max_pressure})
            break

        report(
            "stall_point_started",
            {
                "iteration": iteration + 1,
                "max_iterations": max_iterations,
                "pressure": current_pressure,
            },
        )
        point_attempts += 1
        result = solve_point(current_pressure)
        if "error" in result:
            if result.get("stopped"):
                reason = "stopped"
                report("stall_stopped", {"phase": "coarse"})
                break
            first_fail_pressure = current_pressure
            reason = "solve_failure"
            report("stall_point_failed", {"pressure": current_pressure, "result": result})
            break

        report("stall_point_succeeded", {"pressure": current_pressure, "result": result})
        parsed, current_pressure_ratio = _parse_if_possible(
            parse_value, result.get("PressureRatio", 0)
        )
        if parsed and last_pressure_ratio is not None:
            assert current_pressure_ratio is not None
            pressure_ratio_drop = last_pressure_ratio - current_pressure_ratio
            if pressure_ratio_drop > pressure_ratio_drop_threshold:
                first_fail_pressure = current_pressure
                reason = "pressure_ratio_drop"
                report(
                    "stall_pressure_ratio_drop",
                    {
                        "pressure": current_pressure,
                        "drop": pressure_ratio_drop,
                        "previous": last_pressure_ratio,
                        "current": current_pressure_ratio,
                        "threshold": pressure_ratio_drop_threshold,
                    },
                )
                break

        if parsed:
            last_pressure_ratio = current_pressure_ratio
        points.append(result)
        last_success_pressure = current_pressure
        record_success(current_pressure, result)
        current_pressure += pressure_step

    if first_fail_pressure is None:
        report(
            "stall_not_reached",
            {"max_iterations": max_iterations, "reason": reason},
        )
        return SearchOutcome(tuple(points), reason)

    lower_bound = last_success_pressure
    upper_bound = first_fail_pressure
    # `last_pressure_ratio` is always the most recent stable coarse point. When
    # the first coarse point already drops, it still carries the seed ratio.
    reference_pressure_ratio = last_pressure_ratio
    report(
        "stall_bisection_started",
        {
            "lower_bound": lower_bound,
            "upper_bound": upper_bound,
            "tolerance": binary_search_tolerance,
            "reference_pressure_ratio": reference_pressure_ratio,
        },
    )

    bisection_attempts = 0
    remaining_attempts = max(0, max_iterations - point_attempts)
    while (upper_bound - lower_bound) > binary_search_tolerance:
        if should_stop():
            reason = "stopped"
            report("stall_stopped", {"phase": "bisection"})
            break
        if bisection_attempts >= remaining_attempts:
            reason = "max_iterations"
            report(
                "stall_not_reached",
                {"max_iterations": max_iterations, "reason": reason},
            )
            break
        middle_pressure = (lower_bound + upper_bound) // 2
        if middle_pressure in {lower_bound, upper_bound}:
            break
        report(
            "stall_bisection_point_started",
            {
                "pressure": middle_pressure,
                "lower_bound": lower_bound,
                "upper_bound": upper_bound,
            },
        )
        bisection_attempts += 1
        result = solve_point(middle_pressure)
        if "error" in result:
            if result.get("stopped"):
                reason = "stopped"
                report("stall_stopped", {"phase": "bisection"})
                break
            upper_bound = middle_pressure
            report(
                "stall_bisection_point_failed",
                {"pressure": middle_pressure, "result": result},
            )
            continue

        stalled = False
        pressure_ratio_drop: float | None = None
        current_pressure_ratio: float | None = None
        if reference_pressure_ratio is not None:
            parsed, current_pressure_ratio = _parse_if_possible(
                parse_value, result.get("PressureRatio", 0)
            )
            if parsed:
                assert current_pressure_ratio is not None
                pressure_ratio_drop = reference_pressure_ratio - current_pressure_ratio
                stalled = pressure_ratio_drop > pressure_ratio_drop_threshold
        report(
            "stall_bisection_point_succeeded",
            {
                "pressure": middle_pressure,
                "result": result,
                "stalled": stalled,
                "drop": pressure_ratio_drop,
                "reference": reference_pressure_ratio,
                "current": current_pressure_ratio,
                "threshold": pressure_ratio_drop_threshold,
            },
        )
        if stalled:
            upper_bound = middle_pressure
        else:
            points.append(result)
            lower_bound = middle_pressure
            record_success(middle_pressure, result)

    if (
        reason not in {"stopped", "max_iterations"}
        and (upper_bound - lower_bound) <= binary_search_tolerance
    ):
        reason = "boundary_converged"
    report("stall_completed", {"pressure": lower_bound, "reason": reason})
    return SearchOutcome(tuple(points), reason, lower_bound)


def search_choke_curve(
    *,
    initial_pressure: int,
    initial_result: Mapping[str, Any],
    pressure_step: int,
    max_iterations: int,
    flow_threshold: float,
    check_points: int,
    min_pressure: int,
    solve_point: PointSolver,
    record_success: SuccessRecorder,
    should_stop: StopPredicate = _never_stop,
    report: SearchReporter = _ignore_event,
    parse_value: Callable[[Any], float] = parse_numeric_value,
) -> SearchOutcome:
    """Search toward choke using the shared plateau/anomaly policy."""

    points: list[PointResult] = []
    current_pressure = initial_pressure - pressure_step
    flow_history = [initial_result.get("MassFlow", 0)]
    pressure_ratio_history = [initial_result.get("PressureRatio", 0)]
    efficiency_history = [initial_result.get("Efficiency", 0)]
    reason = "max_iterations"

    report(
        "choke_started",
        {"pressure_step": pressure_step, "min_pressure": min_pressure},
    )

    for iteration in range(max_iterations):
        if should_stop():
            reason = "stopped"
            report("choke_stopped", {})
            break
        if current_pressure < min_pressure:
            reason = "min_pressure"
            report("choke_pressure_limit", {"min_pressure": min_pressure})
            break

        report(
            "choke_point_started",
            {
                "iteration": iteration + 1,
                "max_iterations": max_iterations,
                "pressure": current_pressure,
            },
        )
        result = solve_point(current_pressure)
        if "error" in result:
            if result.get("stopped"):
                reason = "stopped"
                report("choke_stopped", {})
            else:
                reason = "solve_failure"
                report("choke_point_failed", {"pressure": current_pressure, "result": result})
            break

        current_flow = result.get("MassFlow", 0)
        current_pressure_ratio = result.get("PressureRatio", 0)
        current_efficiency = result.get("Efficiency", 0)
        report("choke_point_succeeded", {"pressure": current_pressure, "result": result})

        if len(flow_history) >= check_points:
            recent_flows = flow_history[-(check_points - 1) :]
            parsed, flow = _parse_if_possible(parse_value, current_flow)
            previous_values = [
                _parse_if_possible(parse_value, previous) for previous in recent_flows
            ]
            if parsed and all(item[0] for item in previous_values):
                assert flow is not None
                changes = [
                    abs(flow - previous_value)
                    for _, previous_value in previous_values
                    if previous_value is not None
                ]
            else:
                changes = []
            if (
                parsed
                and len(changes) == len(recent_flows)
                and all(change < flow_threshold for change in changes)
            ):
                points.append(result)
                record_success(current_pressure, result)
                reason = "flow_plateau"
                report(
                    "choke_flow_plateau",
                    {
                        "pressure": current_pressure,
                        "changes": tuple(changes),
                        "check_points": check_points,
                        "threshold": flow_threshold,
                    },
                )
                break

        if len(pressure_ratio_history) >= 2:
            parsed_current, pressure_ratio = _parse_if_possible(parse_value, current_pressure_ratio)
            parsed_previous, previous_pressure_ratio = _parse_if_possible(
                parse_value, pressure_ratio_history[-1]
            )
            parsed_earlier, earlier_pressure_ratio = _parse_if_possible(
                parse_value, pressure_ratio_history[-2]
            )
            if (
                parsed_current
                and parsed_previous
                and parsed_earlier
                and pressure_ratio is not None
                and previous_pressure_ratio is not None
                and earlier_pressure_ratio is not None
                and pressure_ratio > previous_pressure_ratio
                and pressure_ratio > earlier_pressure_ratio
            ):
                reason = "pressure_ratio_increase"
                report("choke_pressure_ratio_increase", {"pressure": current_pressure})
                break

        if len(efficiency_history) >= 2:
            parsed_current, efficiency = _parse_if_possible(parse_value, current_efficiency)
            parsed_previous, previous_efficiency = _parse_if_possible(
                parse_value, efficiency_history[-1]
            )
            parsed_earlier, earlier_efficiency = _parse_if_possible(
                parse_value, efficiency_history[-2]
            )
            if (
                parsed_current
                and parsed_previous
                and parsed_earlier
                and efficiency is not None
                and previous_efficiency is not None
                and earlier_efficiency is not None
                and efficiency > previous_efficiency
                and efficiency > earlier_efficiency
            ):
                reason = "efficiency_increase"
                report("choke_efficiency_increase", {"pressure": current_pressure})
                break

        points.append(result)
        flow_history.append(current_flow)
        pressure_ratio_history.append(current_pressure_ratio)
        efficiency_history.append(current_efficiency)
        record_success(current_pressure, result)
        current_pressure -= pressure_step

    if reason == "max_iterations":
        report("choke_not_reached", {"max_iterations": max_iterations})
    return SearchOutcome(tuple(points), reason)


__all__ = [
    "PointSolver",
    "SearchOutcome",
    "SearchReporter",
    "SeedOutcome",
    "StopPredicate",
    "SuccessRecorder",
    "find_converged_seed",
    "search_choke_curve",
    "search_stall_curve",
]
