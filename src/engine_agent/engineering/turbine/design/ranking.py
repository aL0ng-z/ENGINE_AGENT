"""Rank generated turbine designs by feasibility and surrogate efficiency."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from engine_agent.engineering.turbine.config import (
    TurbineDesignSettings,
    _UNSET,
    _UnsetType,
    load_design_settings,
)

from .contracts import performance_vector, validate_performance_target
from .parameter_space import (
    coerce_parameter_matrix,
    design_table_row,
    load_parameter_space,
    params_by_name,
)
from .predictor import PerformancePredictor, predict_performance_from_params


def _candidate_values(
    candidate: Mapping[str, Any] | Sequence[float], index: int
) -> tuple[int, str, Any]:
    if not isinstance(candidate, Mapping):
        return index, f"FM_CFG_{index:04d}", candidate
    candidate_id = int(candidate.get("candidate_id", index))
    design_id = str(candidate.get("design_id", f"FM_CFG_{candidate_id:04d}"))
    if "params_66d" in candidate:
        values = candidate["params_66d"]
    elif "params_by_name" in candidate:
        values = candidate["params_by_name"]
    else:
        raise ValueError(f"candidate {index} has no params_66d or params_by_name")
    return candidate_id, design_id, values


def rank_candidates(
    candidates: Sequence[Mapping[str, Any] | Sequence[float]],
    *,
    target_mass_flow: float,
    target_expansion_ratio: float,
    target_efficiency: float,
    settings: TurbineDesignSettings | None = None,
    env_file: str | Path | None = None,
    mass_flow_tolerance: float | _UnsetType = _UNSET,
    expansion_ratio_tolerance: float | _UnsetType = _UNSET,
    penalty_weight: float | _UnsetType = _UNSET,
    top_k: int | _UnsetType = _UNSET,
    predictor: Any | None = None,
    device: str | None | _UnsetType = _UNSET,
    model_dir: str | Path | _UnsetType = _UNSET,
) -> list[dict[str, Any]]:
    """Return feasible candidates first, using the shared soft objective otherwise."""

    if not candidates:
        raise ValueError("candidates must not be empty")
    target = validate_performance_target(
        target_mass_flow,
        target_expansion_ratio,
        target_efficiency,
    )
    resolved = load_design_settings(
        settings,
        env_file=env_file,
        ranking_top_k=top_k,
        mass_flow_tolerance=mass_flow_tolerance,
        expansion_ratio_tolerance=expansion_ratio_tolerance,
        penalty_weight=penalty_weight,
        device=device,
        model_dir=model_dir,
    )
    space = load_parameter_space()
    metadata: list[tuple[int, str]] = []
    raw_values: list[Any] = []
    for index, candidate in enumerate(candidates, start=1):
        candidate_id, design_id, values = _candidate_values(candidate, index)
        metadata.append((candidate_id, design_id))
        raw_values.append(values)
    matrix, _ = coerce_parameter_matrix(raw_values, space=space)
    active_predictor = predictor or PerformancePredictor(
        model_dir=resolved.model_dir,
        device=resolved.device,
    )
    predictions = predict_performance_from_params(
        matrix,
        settings=resolved,
        predictor=active_predictor,
    )
    if isinstance(predictions, Mapping):
        predictions = [dict(predictions)]
    if len(predictions) != len(matrix):
        raise ValueError(
            "predictor returned a different number of rows than candidates"
        )
    ranked: list[dict[str, Any]] = []
    for (candidate_id, design_id), values, prediction in zip(
        metadata,
        matrix,
        predictions,
        strict=True,
    ):
        mass_flow, expansion_ratio, efficiency = performance_vector(prediction)
        mass_flow_relative_error = abs(mass_flow - target["mass_flow"]) / target[
            "mass_flow"
        ]
        expansion_ratio_relative_error = abs(
            expansion_ratio - target["expansion_ratio"]
        ) / target["expansion_ratio"]
        feasible = (
            mass_flow_relative_error <= resolved.mass_flow_tolerance
            and expansion_ratio_relative_error
            <= resolved.expansion_ratio_tolerance
        )
        soft_objective = -efficiency + resolved.penalty_weight * (
            mass_flow_relative_error**2 + expansion_ratio_relative_error**2
        )
        params = [float(value) for value in values]
        ranked.append(
            {
                "candidate_id": candidate_id,
                "design_id": design_id,
                "params_66d": params,
                "params_by_name": params_by_name(params, space),
                "design_row": design_table_row(
                    design_id,
                    params,
                    target=target,
                    space=space,
                ),
                "predicted_performance": {
                    "mass_flow": mass_flow,
                    "expansion_ratio": expansion_ratio,
                    "efficiency": efficiency,
                },
                "mass_flow_relative_error": mass_flow_relative_error,
                "expansion_ratio_relative_error": expansion_ratio_relative_error,
                "soft_objective": soft_objective,
                "feasible": feasible,
                "efficiency_target_met": efficiency >= target["efficiency"],
            }
        )
    ranked.sort(
        key=lambda row: (
            not row["feasible"],
            0.0 if row["feasible"] else row["soft_objective"],
            -row["predicted_performance"]["efficiency"],
            row["candidate_id"],
            row["design_id"],
        )
    )
    selected = ranked[: min(resolved.ranking_top_k, len(ranked))]
    for rank, row in enumerate(selected, start=1):
        row["rank"] = rank
    return selected


__all__ = ["rank_candidates"]
