"""Target-driven FM-CFG generation, ViT ranking, and Design artifacts."""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from engine_agent.engineering.turbine.config import (
    TurbineDesignSettings,
    _UNSET,
    _UnsetType,
    load_design_settings,
)

from .contracts import TRACE_COLUMNS, TurbineDesignResult, validate_performance_target
from .generator import GenerativeDesigner, generate_params_from_performance
from .parameter_space import (
    coerce_parameter_matrix,
    design_table_row,
    load_parameter_space,
    params_by_name,
)
from .predictor import PerformancePredictor, predict_performance_from_params
from .ranking import rank_candidates


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "tolist"):
        return value.tolist()
    if hasattr(value, "item"):
        return value.item()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _write_json(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=_json_default) + "\n",
        encoding="utf-8",
    )
    return path


def _candidate_parts(
    candidate: Mapping[str, Any] | Sequence[float],
    index: int,
) -> tuple[int, str, list[float]]:
    if isinstance(candidate, Mapping):
        candidate_id = int(candidate.get("candidate_id", index))
        design_id = str(candidate.get("design_id", f"FM_CFG_{candidate_id:04d}"))
        if "params_66d" in candidate:
            raw = candidate["params_66d"]
        elif "params_by_name" in candidate:
            raw = candidate["params_by_name"]
        else:
            raise ValueError(f"candidate {index} has no params_66d or params_by_name")
    else:
        candidate_id = index
        design_id = f"FM_CFG_{candidate_id:04d}"
        raw = candidate
    matrix, _ = coerce_parameter_matrix(raw)
    return candidate_id, design_id, [float(value) for value in matrix[0]]


def _write_generated_candidates(
    path: Path,
    candidates: Sequence[Mapping[str, Any] | Sequence[float]],
    target: Mapping[str, float],
) -> Path:
    space = load_parameter_space()
    fields = ["candidate_id", "design_id", *space.names, *TRACE_COLUMNS]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for index, candidate in enumerate(candidates, start=1):
            candidate_id, design_id, params = _candidate_parts(candidate, index)
            writer.writerow(
                {
                    "candidate_id": candidate_id,
                    **design_table_row(
                        design_id,
                        params,
                        target=target,
                        space=space,
                    ),
                }
            )
    return path


def _write_ranked_candidates(
    path: Path,
    ranked: Sequence[Mapping[str, Any]],
) -> Path:
    space = load_parameter_space()
    fields = [
        "rank",
        "candidate_id",
        "design_id",
        "mass_flow",
        "expansion_ratio",
        "efficiency",
        "mass_flow_relative_error",
        "expansion_ratio_relative_error",
        "soft_objective",
        "feasible",
        "efficiency_target_met",
        *space.names,
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in ranked:
            performance = row["predicted_performance"]
            writer.writerow(
                {
                    "rank": row["rank"],
                    "candidate_id": row["candidate_id"],
                    "design_id": row["design_id"],
                    "mass_flow": performance["mass_flow"],
                    "expansion_ratio": performance["expansion_ratio"],
                    "efficiency": performance["efficiency"],
                    "mass_flow_relative_error": row["mass_flow_relative_error"],
                    "expansion_ratio_relative_error": row[
                        "expansion_ratio_relative_error"
                    ],
                    "soft_objective": row["soft_objective"],
                    "feasible": row["feasible"],
                    "efficiency_target_met": row["efficiency_target_met"],
                    **row["params_by_name"],
                }
            )
    return path


def _write_selected_parameters(
    path: Path,
    selected: Mapping[str, Any],
    target: Mapping[str, float],
) -> Path:
    space = load_parameter_space()
    fields = ["design_id", *space.names, *TRACE_COLUMNS]
    row = design_table_row(
        str(selected["design_id"]),
        selected["params_66d"],
        target=target,
        space=space,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerow(row)
    return path


def prediction_warnings(
    prediction: Mapping[str, float] | None,
    target: Mapping[str, float],
    settings: Any,
) -> list[str]:
    """Report surrogate target misses without changing stage success semantics."""

    if prediction is None:
        return []
    mass_flow_error = abs(
        float(prediction["mass_flow"]) - float(target["mass_flow"])
    ) / float(target["mass_flow"])
    expansion_error = abs(
        float(prediction["expansion_ratio"])
        - float(target["expansion_ratio"])
    ) / float(target["expansion_ratio"])
    warnings: list[str] = []
    if mass_flow_error > settings.mass_flow_tolerance:
        warnings.append(
            "selected design predicted mass-flow relative error "
            f"{mass_flow_error:g} exceeds tolerance "
            f"{settings.mass_flow_tolerance:g}"
        )
    if expansion_error > settings.expansion_ratio_tolerance:
        warnings.append(
            "selected design predicted expansion-ratio relative error "
            f"{expansion_error:g} exceeds tolerance "
            f"{settings.expansion_ratio_tolerance:g}"
        )
    if float(prediction["efficiency"]) < float(target["efficiency"]):
        warnings.append(
            f"selected design predicted efficiency {float(prediction['efficiency']):g} "
            f"is below target {float(target['efficiency']):g}"
        )
    return warnings


def generate_ranked_designs(
    *,
    mass_flow: float,
    expansion_ratio: float,
    efficiency: float,
    settings: TurbineDesignSettings | None = None,
    env_file: str | Path | None = None,
    batch_size: int | _UnsetType = _UNSET,
    sampling_steps: int | None | _UnsetType = _UNSET,
    guidance_scale: float | None | _UnsetType = _UNSET,
    ranking_top_k: int | _UnsetType = _UNSET,
    mass_flow_tolerance: float | _UnsetType = _UNSET,
    expansion_ratio_tolerance: float | _UnsetType = _UNSET,
    penalty_weight: float | _UnsetType = _UNSET,
    random_seed: int | None | _UnsetType = _UNSET,
    design_id_prefix: str = "FM_CFG",
    designer: Any | None = None,
    predictor: Any | None = None,
    device: str | None | _UnsetType = _UNSET,
    model_dir: str | Path | _UnsetType = _UNSET,
    progress_callback: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Generate candidates, predict performance, and apply turbine ranking rules."""

    resolved = load_design_settings(
        settings,
        env_file=env_file,
        batch_size=batch_size,
        sampling_steps=sampling_steps,
        guidance_scale=guidance_scale,
        ranking_top_k=ranking_top_k,
        mass_flow_tolerance=mass_flow_tolerance,
        expansion_ratio_tolerance=expansion_ratio_tolerance,
        penalty_weight=penalty_weight,
        random_seed=random_seed,
        device=device,
        model_dir=model_dir,
    )
    active_designer = designer or GenerativeDesigner(
        model_dir=resolved.model_dir,
        device=resolved.device,
    )
    generation = generate_params_from_performance(
        mass_flow=mass_flow,
        expansion_ratio=expansion_ratio,
        efficiency=efficiency,
        settings=resolved,
        design_id_prefix=design_id_prefix,
        designer=active_designer,
        progress_callback=progress_callback,
    )
    active_predictor = predictor or PerformancePredictor(
        model_dir=resolved.model_dir,
        device=resolved.device,
    )
    ranked = rank_candidates(
        generation["candidates"],
        target_mass_flow=mass_flow,
        target_expansion_ratio=expansion_ratio,
        target_efficiency=efficiency,
        settings=resolved,
        predictor=active_predictor,
    )
    warnings = list(generation.get("warnings") or [])
    warnings.extend(
        prediction_warnings(
            ranked[0]["predicted_performance"],
            generation["target"],
            resolved,
        )
    )
    return {
        "target": generation["target"],
        "feature_names": generation["feature_names"],
        "generation_settings": generation["generation_settings"],
        "warnings": list(dict.fromkeys(warnings)),
        "generated_count": len(generation["candidates"]),
        "candidates": list(generation["candidates"]),
        "ranked_candidates": ranked,
        "best_design": ranked[0],
    }


def run_turbine_design_stage(
    *,
    target: Mapping[str, float],
    output_dir: str | Path,
    settings: TurbineDesignSettings | None = None,
    run_ranking: bool = True,
    env_file: str | Path | None = None,
    batch_size: int | _UnsetType = _UNSET,
    sampling_steps: int | None | _UnsetType = _UNSET,
    guidance_scale: float | None | _UnsetType = _UNSET,
    ranking_top_k: int | _UnsetType = _UNSET,
    mass_flow_tolerance: float | _UnsetType = _UNSET,
    expansion_ratio_tolerance: float | _UnsetType = _UNSET,
    penalty_weight: float | _UnsetType = _UNSET,
    random_seed: int | None | _UnsetType = _UNSET,
    design_id_prefix: str = "FM_CFG",
    designer: Any | None = None,
    predictor: Any | None = None,
    device: str | None | _UnsetType = _UNSET,
    model_dir: str | Path | _UnsetType = _UNSET,
    progress_callback: Callable[..., None] | None = None,
) -> TurbineDesignResult:
    """Generate candidates and optionally rank them before selecting one design."""

    root = Path(output_dir).expanduser().resolve()
    target_json = root / "target.json"
    generated_csv = root / "generated_candidates.csv"
    ranked_csv = root / "ranked_top_k.csv"
    selected_json = root / "selected_candidate.json"
    selected_csv = root / "selected_design_parameters.csv"
    stage = TurbineDesignResult(
        status="pending",
        message="turbine design pending",
        target_json=target_json,
        generated_candidates_csv=generated_csv,
        ranked_top_k_csv=ranked_csv if run_ranking else None,
        selected_candidate_json=selected_json,
        selected_parameters_csv=selected_csv,
    )
    try:
        stage.target = validate_performance_target(
            target["mass_flow"],
            target["expansion_ratio"],
            target["efficiency"],
        )
        resolved = load_design_settings(
            settings,
            env_file=env_file,
            batch_size=batch_size,
            sampling_steps=sampling_steps,
            guidance_scale=guidance_scale,
            ranking_top_k=ranking_top_k,
            mass_flow_tolerance=mass_flow_tolerance,
            expansion_ratio_tolerance=expansion_ratio_tolerance,
            penalty_weight=penalty_weight,
            random_seed=random_seed,
            device=device,
            model_dir=model_dir,
        )
        root.mkdir(parents=True, exist_ok=True)
        _write_json(target_json, stage.target)
        if run_ranking:
            raw = generate_ranked_designs(
                mass_flow=stage.target["mass_flow"],
                expansion_ratio=stage.target["expansion_ratio"],
                efficiency=stage.target["efficiency"],
                settings=resolved,
                design_id_prefix=design_id_prefix,
                designer=designer,
                predictor=predictor,
                progress_callback=progress_callback,
            )
            candidates = list(raw["candidates"])
            ranked = list(raw["ranked_candidates"])
            selected = dict(raw["best_design"])
            warnings = list(raw.get("warnings") or [])
            source = "ranked_top_1"
        else:
            generation = generate_params_from_performance(
                mass_flow=stage.target["mass_flow"],
                expansion_ratio=stage.target["expansion_ratio"],
                efficiency=stage.target["efficiency"],
                settings=resolved,
                design_id_prefix=design_id_prefix,
                designer=designer,
                progress_callback=progress_callback,
            )
            candidates = list(generation.get("candidates") or [])
            if not candidates:
                raise RuntimeError("generator returned no 66D candidates")
            candidate_id, design_id, params = _candidate_parts(candidates[0], 1)
            prediction = predict_performance_from_params(
                params,
                settings=resolved,
                predictor=predictor,
            )
            if not isinstance(prediction, Mapping):
                raise RuntimeError("single turbine candidate prediction is not a mapping")
            selected = {
                "candidate_id": candidate_id,
                "design_id": design_id,
                "params_66d": params,
                "params_by_name": params_by_name(params),
                "predicted_performance": dict(prediction),
            }
            ranked = []
            warnings = list(generation.get("warnings") or [])
            warnings.extend(prediction_warnings(prediction, stage.target, resolved))
            warnings = list(dict.fromkeys(warnings))
            source = "generated_candidate_1"
        stage.generated_count = len(candidates)
        stage.selected_params_66d = [float(value) for value in selected["params_66d"]]
        stage.predicted_performance = dict(selected["predicted_performance"])
        stage.warnings = warnings
        _write_generated_candidates(generated_csv, candidates, stage.target)
        if run_ranking:
            _write_ranked_candidates(ranked_csv, ranked)
        else:
            ranked_csv.unlink(missing_ok=True)
        _write_selected_parameters(selected_csv, selected, stage.target)
        selected_payload = {
            "source": source,
            "candidate_id": selected["candidate_id"],
            "design_id": selected["design_id"],
            "params_66d": stage.selected_params_66d,
            "params_by_name": selected["params_by_name"],
            "predicted_performance": stage.predicted_performance,
            "warnings": stage.warnings,
        }
        if run_ranking:
            selected_payload.update(
                {
                    "mass_flow_relative_error": selected[
                        "mass_flow_relative_error"
                    ],
                    "expansion_ratio_relative_error": selected[
                        "expansion_ratio_relative_error"
                    ],
                    "soft_objective": selected["soft_objective"],
                    "feasible": selected["feasible"],
                    "efficiency_target_met": selected["efficiency_target_met"],
                }
            )
        _write_json(
            selected_json,
            selected_payload,
        )
        stage.status = "success"
        stage.message = "turbine design completed"
    except Exception as exc:
        stage.status = "error"
        stage.message = str(exc) or exc.__class__.__name__
    return stage


__all__ = [
    "generate_ranked_designs",
    "prediction_warnings",
    "run_turbine_design_stage",
]
