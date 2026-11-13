"""FM-CFG centrifugal design generation and ViT ranking."""

from __future__ import annotations

import datetime as _datetime
import math
import os
from pathlib import Path
from typing import Any, Callable, MutableMapping, Protocol

import numpy as np
import torch

from ..contracts import (
    BLADE_22D_PARAM_BOUNDS,
    BLADE_22D_PARAM_NAMES,
    validate_params_22d,
)
from ..contracts import validate_task_id
from ..evaluation.service import predict_performance_batch_raw, resolve_device
from ..models.assets import ModelAssetLoader
from ..models.flow_matching import ConditionalFlowMatching

PERFORMANCE_FIELDS = ("IsEff2", "MassOut", "PressRatio")
DEFAULT_MASS_OUT_TOLERANCE = 0.005
DEFAULT_PRESS_RATIO_TOLERANCE = 0.005


class RuntimeProtocol(Protocol):
    config: Any
    model_loader: ModelAssetLoader
    geometry_artifact_writer: Callable[..., str]
    evaluation_cache: MutableMapping[Any, tuple]
    evaluation_lock: Any


class ExecutionContextProtocol(Protocol):
    def report(self, **event: Any) -> None: ...

    def check_cancelled(self) -> None: ...


ProgressReporter = Callable[[dict[str, Any]], None]


def _report(
    stage: str,
    progress: float,
    message: str,
    *,
    context: ExecutionContextProtocol | None,
    reporter: ProgressReporter | None,
) -> None:
    event = {"stage": stage, "progress": progress, "message": message}
    if context is not None:
        context.report(**event)
    elif reporter is not None:
        reporter(event)


def _target_vector(IsEff2: float, MassOut: float, PressRatio: float) -> np.ndarray:
    values = np.asarray([IsEff2, MassOut, PressRatio], dtype=np.float32)
    if not np.isfinite(values).all() or np.any(values <= 0):
        raise ValueError("IsEff2, MassOut and PressRatio must be positive and finite")
    if values[0] > 1:
        raise ValueError("IsEff2 must use a 0~1 fraction")
    return values


def _load_generator(
    runtime: RuntimeProtocol,
    checkpoint_path: Path,
    device: str,
) -> tuple[ConditionalFlowMatching, dict[str, Any]]:
    signature = runtime.model_loader.signature([checkpoint_path])
    key = (f"fm_cfg:{device}", signature)
    with runtime.evaluation_lock:
        cached = runtime.evaluation_cache.get(key)
        if cached is not None:
            return cached
        checkpoint = torch.load(
            checkpoint_path,
            map_location=device,
            weights_only=False,
        )
        required = {"state_dict", "model_config", "dimensions", "normalisation"}
        missing = sorted(required.difference(checkpoint))
        if missing:
            raise ValueError(f"FM-CFG checkpoint is missing keys: {missing}")
        dimensions = checkpoint["dimensions"]
        if int(dimensions["geom_dim"]) != 22 or int(dimensions["cond_dim"]) != 3:
            raise ValueError(
                f"FM-CFG dimensions must be geometry=22/condition=3, got {dimensions}"
            )
        model = ConditionalFlowMatching(22, 3, **checkpoint["model_config"]).to(device)
        model.load_state_dict(checkpoint["state_dict"])
        model.eval()
        resources = (model, checkpoint["normalisation"])
        # Keep both the current FM and the current ViT entries; drop stale FM entries.
        for cache_key in list(runtime.evaluation_cache):
            if isinstance(cache_key, tuple) and str(cache_key[0]).startswith("fm_cfg:"):
                runtime.evaluation_cache.pop(cache_key, None)
        runtime.evaluation_cache[key] = resources
        return resources


def _generate_candidates(
    model: ConditionalFlowMatching,
    normalisation: dict[str, Any],
    target: np.ndarray,
    *,
    n_samples: int,
    sampling_steps: int,
    random_seed: int | None,
) -> np.ndarray:
    condition_min = np.asarray(normalisation["condition_min"], dtype=np.float32)
    condition_max = np.asarray(normalisation["condition_max"], dtype=np.float32)
    condition = (target - condition_min) / (condition_max - condition_min + 1.0e-12)
    generator = torch.Generator(device=next(model.parameters()).device)
    if random_seed is None:
        generator.seed()
    else:
        generator.manual_seed(int(random_seed))
    normalized = model.sample(
        condition,
        n_samples=n_samples,
        guidance_scale=None,
        steps=sampling_steps,
        generator=generator,
    )
    geometry_min = np.asarray(normalisation["geometry_min"], dtype=np.float32)
    geometry_max = np.asarray(normalisation["geometry_max"], dtype=np.float32)
    candidates = normalized * (geometry_max - geometry_min) + geometry_min
    lower = np.asarray([bound[0] for bound in BLADE_22D_PARAM_BOUNDS], dtype=float)
    upper = np.asarray([bound[1] for bound in BLADE_22D_PARAM_BOUNDS], dtype=float)
    candidates = np.clip(np.asarray(candidates, dtype=float), lower, upper)
    candidates = candidates[np.isfinite(candidates).all(axis=1)]
    return candidates


def rank_generated_candidates(
    candidates: np.ndarray,
    predictions: np.ndarray,
    *,
    target_IsEff2: float,
    target_MassOut: float,
    target_PressRatio: float,
    top_k: int,
    mass_out_tolerance: float = DEFAULT_MASS_OUT_TOLERANCE,
    press_ratio_tolerance: float = DEFAULT_PRESS_RATIO_TOLERANCE,
) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    """Rank native ViT outputs without axial metric aliases."""

    candidate_array = np.asarray(candidates, dtype=float)
    prediction_array = np.asarray(predictions, dtype=float)
    if candidate_array.ndim != 2 or candidate_array.shape[1] != 22:
        raise ValueError(f"candidates must have shape (N, 22), got {candidate_array.shape}")
    if prediction_array.shape != (len(candidate_array), 3):
        raise ValueError(f"predictions must have shape (N, 3), got {prediction_array.shape}")
    if not np.isfinite(candidate_array).all():
        raise ValueError("candidates contain NaN or infinite values")
    if not np.isfinite(prediction_array).all():
        raise ValueError("predictions contain NaN or infinite values")
    targets = np.asarray(
        [target_IsEff2, target_MassOut, target_PressRatio], dtype=float
    )
    if not np.isfinite(targets).all() or np.any(targets <= 0):
        raise ValueError("ranking targets must be positive and finite")
    if target_IsEff2 > 1:
        raise ValueError("target_IsEff2 must use a 0~1 fraction")
    if (
        not math.isfinite(mass_out_tolerance)
        or not math.isfinite(press_ratio_tolerance)
        or mass_out_tolerance < 0
        or press_ratio_tolerance < 0
    ):
        raise ValueError("ranking tolerances must be finite and non-negative")
    if not 1 <= top_k <= len(candidate_array):
        raise ValueError("top_k must be within the candidate count")
    ranking: list[dict[str, Any]] = []
    for index, prediction in enumerate(prediction_array):
        mass_error = abs(float(prediction[1]) - target_MassOut) / target_MassOut
        ratio_error = abs(float(prediction[2]) - target_PressRatio) / target_PressRatio
        feasible = mass_error <= mass_out_tolerance and ratio_error <= press_ratio_tolerance
        soft_objective = -float(prediction[0]) + 0.01 * (
            mass_error**2 + ratio_error**2
        )
        ranking.append(
            {
                "index": index,
                "feasible": feasible,
                "soft_objective": soft_objective,
                "MassOut_relative_error": mass_error,
                "PressRatio_relative_error": ratio_error,
                "IsEff2_target_met": float(prediction[0]) >= target_IsEff2,
            }
        )
    ranking.sort(
        key=lambda row: (
            not row["feasible"],
            row["soft_objective"],
            -float(prediction_array[row["index"], 0]),
            row["index"],
        )
    )
    selected = ranking[:top_k]
    indices = np.asarray([row["index"] for row in selected], dtype=int)
    return candidate_array[indices], prediction_array[indices], selected


def blade_design(
    IsEff2: float,
    MassOut: float,
    PressRatio: float,
    *,
    save_path: bool = True,
    batch_size: int = 200,
    timesteps: int = 200,
    top_k: int = 1,
    device: str | None = None,
    design_task_id: str | None = None,
    random_seed: int | None = None,
    runtime: RuntimeProtocol | None = None,
    context: ExecutionContextProtocol | None = None,
    reporter: ProgressReporter | None = None,
    generative_model_path: str | os.PathLike[str] | None = None,
    **rejected_axial_inputs: Any,
) -> dict[str, Any]:
    """Generate and rank centrifugal designs using FM-CFG and the 22D ViT."""

    if rejected_axial_inputs:
        raise ValueError(
            "unsupported axial design arguments: " + ", ".join(sorted(rejected_axial_inputs))
        )
    target = _target_vector(IsEff2, MassOut, PressRatio)
    if runtime is None:
        raise RuntimeError("blade design requires an explicit compressor runtime")
    if not isinstance(batch_size, int) or not 1 <= batch_size <= 10_000:
        raise ValueError("batch_size must be an integer in [1, 10000]")
    if not isinstance(timesteps, int) or not 1 <= timesteps <= 5_000:
        raise ValueError("timesteps must be an integer in [1, 5000]")
    if not isinstance(top_k, int) or not 1 <= top_k <= batch_size:
        raise ValueError("top_k must be an integer in [1, batch_size]")
    if not isinstance(save_path, bool):
        raise ValueError("save_path must be boolean")
    resolved_device = resolve_device(device)
    model_root = Path(runtime.config.model_dir)
    checkpoint_path = Path(generative_model_path) if generative_model_path else model_root / "fm_cfg.pth"
    _report("loading_models", 5, "正在加载离心 FM-CFG 模型", context=context, reporter=reporter)
    model, normalisation = _load_generator(runtime, checkpoint_path, resolved_device)
    if context is not None:
        context.check_cancelled()
    _report("sampling", 25, "正在生成 22 维离心候选方案", context=context, reporter=reporter)
    candidates = _generate_candidates(
        model,
        normalisation,
        target,
        n_samples=batch_size,
        sampling_steps=timesteps,
        random_seed=random_seed,
    )
    if len(candidates) < top_k:
        raise RuntimeError(f"valid generated candidates {len(candidates)} are fewer than top_k={top_k}")
    if context is not None:
        context.check_cancelled()
    _report("evaluation", 75, "正在使用离心 ViT 评估候选方案", context=context, reporter=reporter)
    predictions = predict_performance_batch_raw(
        candidates.tolist(),
        verbose=False,
        runtime=runtime,
        context=context,
        device=resolved_device,
    )
    selected_params, selected_predictions, ranking = rank_generated_candidates(
        candidates,
        predictions,
        target_IsEff2=float(target[0]),
        target_MassOut=float(target[1]),
        target_PressRatio=float(target[2]),
        top_k=top_k,
    )
    task_id = validate_task_id(design_task_id) if design_task_id is not None else None
    scheme_csv_paths: dict[int, str] = {}
    if save_path:
        if task_id is None:
            raise ValueError("save_path=True requires design_task_id")
        for index, parameters in enumerate(selected_params, start=1):
            scheme_csv_paths[index] = runtime.geometry_artifact_writer(
                task_id,
                index,
                1,
                parameters.tolist(),
            )
    designs = []
    for rank, (parameters, prediction, rank_info) in enumerate(
        zip(selected_params, selected_predictions, ranking, strict=True), start=1
    ):
        designs.append(
            {
                "rank": rank,
                "params_22d": validate_params_22d(parameters),
                "params_by_name": dict(zip(BLADE_22D_PARAM_NAMES, parameters.tolist())),
                "predicted_performance": dict(
                    zip(PERFORMANCE_FIELDS, (float(value) for value in prediction))
                ),
                "feasible": bool(rank_info["feasible"]),
                "MassOut_relative_error": float(rank_info["MassOut_relative_error"]),
                "PressRatio_relative_error": float(rank_info["PressRatio_relative_error"]),
                "IsEff2_target_met": bool(rank_info["IsEff2_target_met"]),
                "csv_path": scheme_csv_paths.get(rank, ""),
            }
        )
    csv_dir = os.path.dirname(next(iter(scheme_csv_paths.values()))) if scheme_csv_paths else None
    result = {
        "status": "success",
        "parameter_contract": "centrifugal-22d-v1",
        "performance_fields": list(PERFORMANCE_FIELDS),
        "target_performance": dict(zip(PERFORMANCE_FIELDS, (float(value) for value in target))),
        "designs": designs,
        "scheme_count": len(designs),
        "scheme_csv_paths": scheme_csv_paths,
        "csv_path": scheme_csv_paths.get(1, ""),
        "csv_dir": csv_dir,
        "csv_timestamp": _datetime.datetime.now().strftime("%Y%m%d_%H%M%S"),
        "task_id": task_id,
        "device": resolved_device,
    }
    _report("design_complete", 100, "离心压气机设计完成", context=context, reporter=reporter)
    return result


__all__ = ["PERFORMANCE_FIELDS", "blade_design", "rank_generated_candidates"]
