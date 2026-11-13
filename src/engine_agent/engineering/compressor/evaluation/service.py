"""Centrifugal 22D ViT performance inference."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, MutableMapping, Protocol

import numpy as np
import torch

from ..contracts import validate_blade_parameters
from ..models.assets import ModelAssetLoader
from ..models.centrifugal_vit import TARGET_COLUMNS, load_centrifugal_vit

CacheKey = tuple[str, tuple[tuple[str, int], ...]]


class RuntimeProtocol(Protocol):
    config: Any
    model_loader: ModelAssetLoader
    evaluation_cache: MutableMapping[CacheKey, tuple]
    evaluation_lock: threading.RLock


class ExecutionContextProtocol(Protocol):
    def check_cancelled(self) -> None: ...


@dataclass(frozen=True)
class EvaluationSession:
    model_loader: ModelAssetLoader
    model_dir: str
    cache: MutableMapping[CacheKey, tuple]
    cache_lock: threading.RLock
    device: str


def _mps_is_available() -> bool:
    try:
        return bool(
            hasattr(torch.backends, "mps")
            and torch.backends.mps.is_available()
            and torch.backends.mps.is_built()
        )
    except Exception:
        return False


def get_device() -> str:
    if torch.cuda.is_available():
        return "cuda"
    if _mps_is_available():
        return "mps"
    return "cpu"


def resolve_device(device: str | None = None) -> str:
    if device is None:
        return get_device()
    if not isinstance(device, str):
        raise ValueError("device must be cpu, cuda or mps")
    normalized = device.strip().lower()
    if normalized not in {"cpu", "cuda", "mps"}:
        raise ValueError("device must be cpu, cuda or mps")
    if normalized == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but is unavailable")
    if normalized == "mps" and not _mps_is_available():
        raise RuntimeError("MPS was requested but is unavailable")
    return normalized


def resolve_evaluation_session(
    *,
    runtime: RuntimeProtocol | None = None,
    model_loader: ModelAssetLoader | None = None,
    model_dir: str | os.PathLike[str] | None = None,
    cache: MutableMapping[CacheKey, tuple] | None = None,
    cache_lock: threading.RLock | None = None,
    device: str | None = None,
    local_cache_fallback: bool = False,
) -> EvaluationSession:
    loader = model_loader if model_loader is not None else getattr(runtime, "model_loader", None)
    runtime_config = getattr(runtime, "config", None)
    resolved_model_dir = model_dir or getattr(runtime_config, "model_dir", None)
    resolved_cache = cache if cache is not None else getattr(runtime, "evaluation_cache", None)
    resolved_lock = cache_lock if cache_lock is not None else getattr(runtime, "evaluation_lock", None)
    if local_cache_fallback and (resolved_cache is None or resolved_lock is None):
        resolved_cache = {}
        resolved_lock = threading.RLock()
    missing = [
        name
        for name, value in (
            ("model_loader", loader),
            ("model_dir", resolved_model_dir),
            ("evaluation_cache", resolved_cache),
            ("evaluation_lock", resolved_lock),
        )
        if value is None
    ]
    if missing:
        raise RuntimeError("performance evaluation missing dependencies: " + ", ".join(missing))
    return EvaluationSession(
        model_loader=loader,
        model_dir=os.fspath(resolved_model_dir),
        cache=resolved_cache,
        cache_lock=resolved_lock,
        device=resolve_device(device),
    )


def _model_paths(
    model_dir: str | os.PathLike[str],
    *,
    checkpoint_path: str | os.PathLike[str] | None = None,
    reference_path: str | os.PathLike[str] | None = None,
    range_path: str | os.PathLike[str] | None = None,
) -> tuple[str, str, str, str]:
    root = Path(model_dir)
    checkpoint = Path(checkpoint_path) if checkpoint_path else root / "best_model_in_validation.pth"
    reference = Path(reference_path) if reference_path else root / "design_parameters_results_delivery.csv"
    ranges = Path(range_path) if range_path else root / "model_input_parameter_ranges.csv"
    return tuple(os.fspath(path) for path in (checkpoint, reference, ranges, checkpoint.with_name("best_hyperparameters.json")))


def clear_model_cache(runtime: RuntimeProtocol) -> None:
    with runtime.evaluation_lock:
        runtime.evaluation_cache.clear()


def _load_resources(
    session: EvaluationSession,
    *,
    checkpoint_path: str | os.PathLike[str] | None = None,
    reference_path: str | os.PathLike[str] | None = None,
    range_path: str | os.PathLike[str] | None = None,
) -> tuple:
    paths = _model_paths(
        session.model_dir,
        checkpoint_path=checkpoint_path,
        reference_path=reference_path,
        range_path=range_path,
    )
    signature = session.model_loader.signature(paths)
    key: CacheKey = (session.device, signature)
    with session.cache_lock:
        cached = session.cache.get(key)
        if cached is not None:
            return cached
        checkpoint = session.model_loader.load_torch(paths[0], map_location=session.device)
        resources = load_centrifugal_vit(
            paths[0],
            paths[1],
            paths[2],
            device=session.device,
            checkpoint=checkpoint,
        )
        # 生成模型共享同一缓存；仅淘汰旧的 ViT 条目。
        for cache_key in list(session.cache):
            if isinstance(cache_key, tuple) and not str(cache_key[0]).startswith("fm_cfg:"):
                session.cache.pop(cache_key, None)
        session.cache[key] = resources
        return resources


def _validate_design_params(design_params: list[list[float]]) -> np.ndarray:
    if not isinstance(design_params, list) or not design_params:
        raise ValueError("design_params must be a non-empty 2D list")
    rows = [validate_blade_parameters(row) for row in design_params]
    array = np.asarray(rows, dtype=np.float32)
    if array.shape != (len(rows), 22):
        raise ValueError(f"design_params must have shape (N, 22), got {array.shape}")
    return array


def predict_performance_batch_raw(
    design_paras: list[list[float]],
    verbose: bool = True,
    *,
    runtime: RuntimeProtocol | None = None,
    context: ExecutionContextProtocol | None = None,
    model_loader: ModelAssetLoader | None = None,
    model_dir: str | os.PathLike[str] | None = None,
    cache: MutableMapping[CacheKey, tuple] | None = None,
    cache_lock: threading.RLock | None = None,
    device: str | None = None,
    checkpoint_path: str | os.PathLike[str] | None = None,
    reference_path: str | os.PathLike[str] | None = None,
    range_path: str | os.PathLike[str] | None = None,
    **legacy_paths: Any,
) -> np.ndarray:
    """Return raw columns in the native order IsEff2, MassOut, PressRatio."""

    if legacy_paths.get("geometry_path") is not None or legacy_paths.get("label_path") is not None:
        raise ValueError("axial geometry_path/label_path model inputs are no longer supported")
    design_array = _validate_design_params(design_paras)
    session = resolve_evaluation_session(
        runtime=runtime,
        model_loader=model_loader,
        model_dir=model_dir,
        cache=cache,
        cache_lock=cache_lock,
        device=device,
    )
    if context is not None:
        context.check_cancelled()
    model, feature_min, feature_range, target_min, target_range = _load_resources(
        session,
        checkpoint_path=checkpoint_path,
        reference_path=reference_path,
        range_path=range_path,
    )
    values = torch.as_tensor(design_array, dtype=torch.float32, device=session.device)
    with torch.inference_mode():
        normalized = (values - feature_min) / feature_range
        predictions = model(normalized.unsqueeze(-1)) * target_range + target_min
    result = predictions.detach().cpu().numpy()
    if context is not None:
        context.check_cancelled()
    if verbose:
        print(f"[离心性能评估] {len(result)} 个 22D 方案，设备={session.device.upper()}")
        for index, row in enumerate(result[:3], start=1):
            print(
                f"  方案 {index}: IsEff2={row[0]:.6f}, "
                f"MassOut={row[1]:.6f}, PressRatio={row[2]:.6f}"
            )
    return result


def blade_performance_evaluation(
    design_paras: list[list[float]],
    verbose: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    predictions = predict_performance_batch_raw(design_paras, verbose=verbose, **kwargs)
    rows = []
    for params, prediction in zip(design_paras, predictions, strict=True):
        rows.append(
            {
                "params_22d": list(validate_blade_parameters(params)),
                "performance": {
                    name: float(prediction[index])
                    for index, name in enumerate(TARGET_COLUMNS)
                },
            }
        )
    return {
        "status": "success",
        "parameter_contract": "centrifugal-22d-v1",
        "performance_fields": list(TARGET_COLUMNS),
        "predictions": rows,
    }


__all__ = [
    "EvaluationSession",
    "blade_performance_evaluation",
    "clear_model_cache",
    "get_device",
    "predict_performance_batch_raw",
    "resolve_device",
    "resolve_evaluation_session",
]
