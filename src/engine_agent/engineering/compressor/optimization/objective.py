"""Parameter normalization, surrogate evaluation, and optimization rewards."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from engine_agent.tooling.contracts import ExecutionCancelled

from ..contracts import BLADE_PARAMETER_BOUNDS

METRIC_RANGE = {
    "IsEff2": (0.0, 1.0),
    "MassOut": (0.0, 2.0),
    "PressRatio": (0.0, 8.0),
}
PARAM_BOUNDS = list(BLADE_PARAMETER_BOUNDS)
NUM_PARAMS = 22

Performance = dict[str, float]
PerformanceEvaluator = Callable[[list[list[float]]], dict[str, Any]]

CONSTRAINT_MODES = frozenset({"soft", "hard"})
DEFAULT_TOLERANCE = 0.02
DEFAULT_PENALTY_WEIGHT = 0.01
FAILED_OBJECTIVE = 1.0e12


def normalize_metric(value: float, metric: str) -> float:
    if metric not in METRIC_RANGE:
        return value
    lower, upper = METRIC_RANGE[metric]
    return (value - lower) / (upper - lower) if upper > lower else 0.5


def params_to_unit(actual: Sequence[float]) -> np.ndarray:
    return np.array(
        [
            (value - lower) / (upper - lower) if upper > lower else 0.5
            for value, (lower, upper) in zip(actual, PARAM_BOUNDS)
        ]
    ).clip(0, 1)


def params_to_actual(unit: np.ndarray) -> list[float]:
    return [lower + value * (upper - lower) for value, (lower, upper) in zip(unit, PARAM_BOUNDS)]


def _performance_from_result(result: dict[str, Any], index: int = 1) -> Performance:
    predictions = result.get("predictions", [])
    if index < 1 or index > len(predictions):
        return {"error": f"missing prediction row {index}"}
    data = predictions[index - 1].get("performance", {})
    return {name: float(data.get(name, 0.0)) for name in ("IsEff2", "MassOut", "PressRatio")}


def evaluate(unit_params: np.ndarray, performance_evaluator: PerformanceEvaluator) -> Performance:
    actual = params_to_actual(unit_params)
    try:
        return _performance_from_result(performance_evaluator([actual]))
    except ExecutionCancelled:
        raise
    except Exception as exc:
        return {
            "IsEff2": 0,
            "MassOut": 0,
            "PressRatio": 0,
            "error": str(exc),
        }


def evaluate_batch(
    unit_params_list: Sequence[np.ndarray],
    performance_evaluator: PerformanceEvaluator,
) -> list[Performance]:
    if not unit_params_list:
        return []
    actual_params = [params_to_actual(parameters) for parameters in unit_params_list]
    try:
        result = performance_evaluator(actual_params)
        return [
            _performance_from_result(result, index) for index in range(1, len(actual_params) + 1)
        ]
    except ExecutionCancelled:
        raise
    except Exception as exc:
        return [
            {
                "IsEff2": 0,
                "MassOut": 0,
                "PressRatio": 0,
                "error": str(exc),
            }
            for _ in unit_params_list
        ]


def calculate_reward(
    performance: Performance,
    objectives: Sequence[dict[str, Any]],
    constraints: Sequence[dict[str, Any]],
) -> float:
    """Return the historical normalized objective score minus constraint penalties."""

    if "error" in performance:
        return -1000.0

    weighted_score = 0.0
    total_weight = 0.0
    for objective in objectives:
        metric = objective["metric"]
        objective_type = objective.get("type", "maximize")
        weight = objective.get("weight", 1.0)
        normalized = normalize_metric(performance.get(metric, 0), metric)
        score = (1 - normalized) * 100 if objective_type == "minimize" else normalized * 100
        weighted_score += score * weight
        total_weight += weight
    objective_score = weighted_score / total_weight if total_weight > 0 else 0

    total_penalty = 0.0
    for constraint in constraints:
        metric = constraint["metric"]
        constraint_type = constraint.get("type", "min")
        weight = constraint.get("weight", 1.0)
        value = performance.get(metric, 0)
        normalized = normalize_metric(value, metric)

        if constraint_type == "min" and value < constraint["value"]:
            target = normalize_metric(constraint["value"], metric)
            total_penalty += (target - normalized) * 100 * weight
        elif constraint_type == "max" and value > constraint["value"]:
            target = normalize_metric(constraint["value"], metric)
            total_penalty += (normalized - target) * 100 * weight
        elif constraint_type == "equal":
            target = normalize_metric(constraint["value"], metric)
            total_penalty += abs(normalized - target) * 100 * weight
        elif constraint_type == "range":
            lower = constraint["value"]
            upper = constraint.get("value2", lower)
            if value < lower:
                target = normalize_metric(lower, metric)
                total_penalty += (target - normalized) * 100 * weight
            elif value > upper:
                target = normalize_metric(upper, metric)
                total_penalty += (normalized - target) * 100 * weight

    return objective_score - total_penalty


@dataclass(frozen=True)
class ObjectivePolicy:
    """统一描述 pymoo 与 LLM 优化使用的目标和软/硬约束。"""

    objectives: tuple[dict[str, Any], ...]
    constraints: tuple[dict[str, Any], ...]
    constraint_mode: str = "soft"

    def __post_init__(self) -> None:
        mode = str(self.constraint_mode).lower()
        if mode not in CONSTRAINT_MODES:
            raise ValueError(f"constraint_mode 必须是 {sorted(CONSTRAINT_MODES)} 之一")
        object.__setattr__(self, "constraint_mode", mode)
        for constraint in self.constraints:
            tolerance = float(constraint.get("tolerance", DEFAULT_TOLERANCE))
            weight = float(constraint.get("penalty_weight", DEFAULT_PENALTY_WEIGHT))
            target = float(constraint["value"])
            if not np.isfinite(tolerance) or tolerance <= 0:
                raise ValueError("约束 tolerance 必须是大于 0 的有限数")
            if not np.isfinite(weight) or weight < 0:
                raise ValueError("约束 penalty_weight 必须是非负有限数")
            if not np.isfinite(target) or target <= 0:
                raise ValueError("相对误差约束的目标值必须是大于 0 的有限数")

    @staticmethod
    def _relative_error(predicted: float, target: float) -> float:
        return abs(predicted - target) / abs(target)

    @staticmethod
    def is_valid_performance(performance: Performance) -> bool:
        if "error" in performance:
            return False
        return all(
            np.isfinite(float(performance.get(metric, np.nan)))
            for metric in ("IsEff2", "MassOut", "PressRatio")
        )

    def base_objective(self, performance: Performance) -> float:
        """Return a minimization objective; default efficiency uses ``-IsEff2``."""

        if not self.is_valid_performance(performance):
            return FAILED_OBJECTIVE
        if (
            len(self.objectives) == 1
            and self.objectives[0].get("metric") == "IsEff2"
            and self.objectives[0].get("type", "maximize") == "maximize"
        ):
            return -float(performance["IsEff2"])

        weighted = 0.0
        total_weight = 0.0
        for objective in self.objectives:
            metric = str(objective["metric"])
            objective_type = str(objective.get("type", "maximize"))
            weight = float(objective.get("weight", 1.0))
            normalized = normalize_metric(float(performance.get(metric, 0.0)), metric)
            term = normalized if objective_type == "minimize" else -normalized
            weighted += weight * term
            total_weight += weight
        return weighted / total_weight if total_weight > 0 else 0.0

    def constraint_values(self, performance: Performance) -> np.ndarray:
        """返回 pymoo 的 ``G <= 0`` 不等式约束。"""

        if self.constraint_mode != "hard":
            return np.empty(0, dtype=float)
        if not self.is_valid_performance(performance):
            return np.full(len(self.constraints), FAILED_OBJECTIVE, dtype=float)
        values = []
        for constraint in self.constraints:
            tolerance = float(constraint.get("tolerance", DEFAULT_TOLERANCE))
            target = float(constraint["value"])
            value = (
                self._relative_error(
                    float(performance.get(constraint["metric"], 0.0)),
                    target,
                )
                - tolerance
            )
            if abs(value) <= max(1.0e-12, tolerance * 1.0e-9):
                value = 0.0
            values.append(value)
        return np.asarray(values, dtype=float)

    def objective_value(self, performance: Performance) -> float:
        base = self.base_objective(performance)
        if base >= FAILED_OBJECTIVE or self.constraint_mode == "hard":
            return base
        penalty = 0.0
        for constraint in self.constraints:
            target = float(constraint["value"])
            relative_error = self._relative_error(
                float(performance.get(constraint["metric"], 0.0)),
                target,
            )
            tolerance = float(constraint.get("tolerance", DEFAULT_TOLERANCE))
            weight = float(constraint.get("penalty_weight", DEFAULT_PENALTY_WEIGHT))
            penalty += weight * (relative_error / tolerance) ** 2
        return base + penalty

    def reward(self, performance: Performance) -> float:
        return -self.objective_value(performance)

    def feasibility(self, performance: Performance) -> dict[str, Any]:
        rows = []
        total_violation = 0.0
        valid = self.is_valid_performance(performance)
        for constraint in self.constraints:
            metric = str(constraint["metric"])
            target = float(constraint["value"])
            tolerance = float(constraint.get("tolerance", DEFAULT_TOLERANCE))
            predicted = float(performance.get(metric, np.nan))
            absolute_error = abs(predicted - target) if np.isfinite(predicted) else FAILED_OBJECTIVE
            relative_error = (
                self._relative_error(predicted, target)
                if np.isfinite(predicted)
                else FAILED_OBJECTIVE
            )
            raw_violation = relative_error - tolerance
            if abs(raw_violation) <= max(1.0e-12, tolerance * 1.0e-9):
                raw_violation = 0.0
            violation = max(raw_violation, 0.0)
            total_violation += violation
            rows.append(
                {
                    "metric": metric,
                    "target": target,
                    "predicted": predicted,
                    "absolute_error": absolute_error,
                    "relative_error": relative_error,
                    "tolerance": tolerance,
                    "violation": violation,
                    "feasible": bool(valid and violation <= 0.0),
                }
            )
        feasible = bool(valid and all(row["feasible"] for row in rows))
        return {
            "mode": self.constraint_mode,
            "feasible": feasible,
            "total_violation": float(total_violation),
            "constraints": rows,
        }

    def selection_key(self, performance: Performance) -> tuple[float, float, float]:
        if not self.is_valid_performance(performance):
            return (2.0, FAILED_OBJECTIVE, FAILED_OBJECTIVE)
        report = self.feasibility(performance)
        if self.constraint_mode == "hard":
            return (
                0.0 if report["feasible"] else 1.0,
                float(report["total_violation"]),
                self.objective_value(performance),
            )
        return (0.0, 0.0, self.objective_value(performance))


# Private aliases preserve the established numerical helper names.
_normalize_metric = normalize_metric
_params_to_unit = params_to_unit
_params_to_actual = params_to_actual
_calculate_reward = calculate_reward

__all__ = [
    "METRIC_RANGE",
    "NUM_PARAMS",
    "PARAM_BOUNDS",
    "CONSTRAINT_MODES",
    "DEFAULT_PENALTY_WEIGHT",
    "DEFAULT_TOLERANCE",
    "ObjectivePolicy",
    "calculate_reward",
    "evaluate",
    "evaluate_batch",
    "normalize_metric",
    "params_to_actual",
    "params_to_unit",
]
