"""Pymoo problem for 66D turbine ViT surrogate optimization."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from engine_agent.engineering.turbine.config import (
    TurbineOptimizationSettings,
    _UNSET,
    _UnsetType,
    load_optimization_settings,
)
from engine_agent.engineering.turbine.design.contracts import performance_vector
from engine_agent.engineering.turbine.design.parameter_space import (
    ParameterSpace,
    coerce_parameter_matrix,
    load_parameter_space,
)
from engine_agent.engineering.turbine.design.predictor import PerformancePredictor

CONSTRAINT_MODES = {"soft", "hard"}


def _relative_error(actual: Any, target: float, *, target_name: str) -> Any:
    reference = float(target)
    if not np.isfinite(reference) or reference <= 0:
        raise ValueError(f"{target_name} must be positive and finite")
    return abs(actual - reference) / reference


def _as_performance_list(result: Any) -> list[dict[str, float]]:
    values = [result] if isinstance(result, Mapping) else list(result)
    rows: list[dict[str, float]] = []
    for value in values:
        mass_flow, expansion_ratio, efficiency = performance_vector(value)
        rows.append(
            {
                "mass_flow": mass_flow,
                "expansion_ratio": expansion_ratio,
                "efficiency": efficiency,
            }
        )
    return rows


class TurbineDesignProblem:
    """Single-objective turbine geometry problem in soft or hard mode."""

    def __init__(
        self,
        *,
        target_mass_flow: float,
        target_expansion_ratio: float,
        target_efficiency: float | None = None,
        efficiency_tolerance: float | None = None,
        settings: TurbineOptimizationSettings | None = None,
        env_file: str | Path | None = None,
        mass_flow_tolerance: float | _UnsetType = _UNSET,
        expansion_ratio_tolerance: float | _UnsetType = _UNSET,
        constraint_mode: str | _UnsetType = _UNSET,
        penalty_weight: float | _UnsetType = _UNSET,
        device: str | None | _UnsetType = _UNSET,
        model_dir: str | Path | _UnsetType = _UNSET,
        predictor: Any | None = None,
    ) -> None:
        resolved = load_optimization_settings(
            settings,
            env_file=env_file,
            mass_flow_tolerance=mass_flow_tolerance,
            expansion_ratio_tolerance=expansion_ratio_tolerance,
            constraint_mode=constraint_mode,
            penalty_weight=penalty_weight,
            device=device,
            model_dir=model_dir,
        )
        for name, value in {
            "target_mass_flow": target_mass_flow,
            "target_expansion_ratio": target_expansion_ratio,
        }.items():
            if not np.isfinite(value) or float(value) <= 0:
                raise ValueError(f"{name} must be positive and finite")
        if target_efficiency is not None and (
            not np.isfinite(target_efficiency)
            or float(target_efficiency) <= 0
            or float(target_efficiency) > 1
        ):
            raise ValueError("target_efficiency must be a finite 0~1 fraction")
        if efficiency_tolerance is not None and (
            not np.isfinite(efficiency_tolerance)
            or float(efficiency_tolerance) < 0
        ):
            raise ValueError("efficiency_tolerance must be non-negative and finite")

        from pymoo.core.problem import Problem

        space = load_parameter_space()
        lower = space.lower_array()
        upper = space.upper_array()
        constraint_count = (
            3 if resolved.constraint_mode == "hard" and target_efficiency is not None
            else 2 if resolved.constraint_mode == "hard"
            else 0
        )

        class _PymooProblem(Problem):
            def __init__(self, owner: TurbineDesignProblem) -> None:
                super().__init__(
                    n_var=space.dimension,
                    n_obj=1,
                    n_ieq_constr=constraint_count,
                    xl=lower,
                    xu=upper,
                )
                self.owner = owner

            def _evaluate(self, X, out, *args, **kwargs) -> None:
                self.owner._evaluate(X, out)

        self.target_mass_flow = float(target_mass_flow)
        self.target_expansion_ratio = float(target_expansion_ratio)
        self.target_efficiency = (
            float(target_efficiency) if target_efficiency is not None else None
        )
        self.mass_flow_tolerance = float(resolved.mass_flow_tolerance)
        self.expansion_ratio_tolerance = float(
            resolved.expansion_ratio_tolerance
        )
        self.efficiency_tolerance = float(
            resolved.expansion_ratio_tolerance
            if efficiency_tolerance is None
            else efficiency_tolerance
        )
        self.constraint_mode = resolved.constraint_mode
        self.penalty_weight = float(resolved.penalty_weight)
        self.predictor = predictor or PerformancePredictor(
            model_dir=resolved.model_dir,
            device=resolved.device,
        )
        self.space: ParameterSpace = space
        self.xl = lower
        self.xu = upper
        self.pymoo_problem = _PymooProblem(self)
        self.evaluation_records: list[dict[str, Any]] = []

    def _predict(
        self,
        params_batch: Sequence[Sequence[float]],
    ) -> list[dict[str, float]]:
        if hasattr(self.predictor, "predict_batch"):
            result = self.predictor.predict_batch(params_batch)
        else:
            result = self.predictor(params_batch)
        rows = _as_performance_list(result)
        if len(rows) != len(params_batch):
            raise ValueError(
                "predictor returned a different number of rows than parameters"
            )
        return rows

    def _evaluate(self, X, out) -> None:
        matrix, _ = coerce_parameter_matrix(
            np.atleast_2d(np.asarray(X, dtype=float)),
            space=self.space,
        )
        params_batch = matrix.tolist()
        predictions = self._predict(params_batch)
        mass_flow = np.asarray(
            [row["mass_flow"] for row in predictions], dtype=float
        )
        expansion_ratio = np.asarray(
            [row["expansion_ratio"] for row in predictions], dtype=float
        )
        efficiency = np.asarray(
            [row["efficiency"] for row in predictions], dtype=float
        )
        mass_flow_error = _relative_error(
            mass_flow,
            self.target_mass_flow,
            target_name="target_mass_flow",
        )
        expansion_error = _relative_error(
            expansion_ratio,
            self.target_expansion_ratio,
            target_name="target_expansion_ratio",
        )
        efficiency_error = (
            _relative_error(
                efficiency,
                self.target_efficiency,
                target_name="target_efficiency",
            )
            if self.target_efficiency is not None
            else None
        )
        error_square_sum = mass_flow_error**2 + expansion_error**2
        if efficiency_error is not None:
            error_square_sum = error_square_sum + efficiency_error**2
        penalty = self.penalty_weight * error_square_sum
        objective = (
            error_square_sum
            if self.target_efficiency is not None
            else -efficiency + penalty
            if self.constraint_mode == "soft"
            else -efficiency
        )
        report_cv = self._positive_constraint_violation(
            mass_flow_error,
            expansion_error,
            efficiency_error,
        )

        out["F"] = objective.reshape(-1, 1)
        if self.constraint_mode == "hard":
            constraints = [
                mass_flow_error - self.mass_flow_tolerance,
                expansion_error - self.expansion_ratio_tolerance,
            ]
            if efficiency_error is not None:
                constraints.append(efficiency_error - self.efficiency_tolerance)
            out["G"] = np.column_stack(constraints)
        out["EFFICIENCY"] = efficiency.reshape(-1, 1)
        out["MASS_FLOW_RELATIVE_ERROR"] = mass_flow_error.reshape(-1, 1)
        out["EXPANSION_RATIO_RELATIVE_ERROR"] = expansion_error.reshape(-1, 1)
        if efficiency_error is not None:
            out["EFFICIENCY_RELATIVE_ERROR"] = efficiency_error.reshape(-1, 1)
        out["PENALTY"] = penalty.reshape(-1, 1)
        out["REPORT_CV"] = report_cv.reshape(-1, 1)

        for params, performance in zip(params_batch, predictions, strict=True):
            self.evaluation_records.append(
                {
                    "params_66d": [float(value) for value in params],
                    "predicted_performance": performance,
                    "constraint_violation": self.constraint_violation(performance),
                    "objective_details": self.objective_details(performance),
                }
            )

    def evaluate_batch(
        self,
        params_batch: Iterable[Iterable[float]],
    ) -> list[dict[str, Any]]:
        matrix, _ = coerce_parameter_matrix(
            list(params_batch),
            space=self.space,
        )
        predictions = self._predict(matrix.tolist())
        return [
            {
                "params_66d": [float(value) for value in params],
                "predicted_performance": performance,
                "constraint_violation": self.constraint_violation(performance),
                "objective_details": self.objective_details(performance),
            }
            for params, performance in zip(matrix, predictions, strict=True)
        ]

    def _positive_constraint_violation(
        self,
        mass_flow_error,
        expansion_error,
        efficiency_error=None,
    ):
        violation = np.maximum(
            mass_flow_error - self.mass_flow_tolerance,
            0.0,
        ) + np.maximum(
            expansion_error - self.expansion_ratio_tolerance,
            0.0,
        )
        if efficiency_error is not None:
            violation = violation + np.maximum(
                efficiency_error - self.efficiency_tolerance,
                0.0,
            )
        return violation

    def objective_details(
        self,
        performance: Mapping[str, float],
    ) -> dict[str, float]:
        mass_flow_error = _relative_error(
            float(performance["mass_flow"]),
            self.target_mass_flow,
            target_name="target_mass_flow",
        )
        expansion_error = _relative_error(
            float(performance["expansion_ratio"]),
            self.target_expansion_ratio,
            target_name="target_expansion_ratio",
        )
        efficiency = float(performance["efficiency"])
        efficiency_error = (
            _relative_error(
                efficiency,
                self.target_efficiency,
                target_name="target_efficiency",
            )
            if self.target_efficiency is not None
            else None
        )
        error_square_sum = mass_flow_error**2 + expansion_error**2
        if efficiency_error is not None:
            error_square_sum += efficiency_error**2
        penalty = self.penalty_weight * error_square_sum
        objective = (
            error_square_sum
            if self.target_efficiency is not None
            else -efficiency + penalty
            if self.constraint_mode == "soft"
            else -efficiency
        )
        return {
            "objective": float(objective),
            "efficiency_term": float(-efficiency),
            "efficiency_relative_error": (
                float(efficiency_error) if efficiency_error is not None else 0.0
            ),
            "penalty": float(penalty),
            "penalty_weight": self.penalty_weight,
            "mass_flow_relative_error": float(mass_flow_error),
            "expansion_ratio_relative_error": float(expansion_error),
        }

    def constraint_violation(
        self,
        performance: Mapping[str, float],
    ) -> dict[str, float | bool]:
        mass_flow_error = _relative_error(
            float(performance["mass_flow"]),
            self.target_mass_flow,
            target_name="target_mass_flow",
        )
        expansion_error = _relative_error(
            float(performance["expansion_ratio"]),
            self.target_expansion_ratio,
            target_name="target_expansion_ratio",
        )
        efficiency_error = (
            _relative_error(
                float(performance["efficiency"]),
                self.target_efficiency,
                target_name="target_efficiency",
            )
            if self.target_efficiency is not None
            else None
        )
        return {
            "mass_flow_relative_error": float(mass_flow_error),
            "expansion_ratio_relative_error": float(expansion_error),
            "mass_flow_tolerance": self.mass_flow_tolerance,
            "expansion_ratio_tolerance": self.expansion_ratio_tolerance,
            "efficiency_relative_error": (
                float(efficiency_error) if efficiency_error is not None else 0.0
            ),
            "efficiency_tolerance": self.efficiency_tolerance,
            "feasible": (
                mass_flow_error <= self.mass_flow_tolerance
                and expansion_error <= self.expansion_ratio_tolerance
                and (
                    efficiency_error is None
                    or efficiency_error <= self.efficiency_tolerance
                )
            ),
        }


__all__ = ["CONSTRAINT_MODES", "TurbineDesignProblem"]
