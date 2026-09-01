"""Lazy PyTorch helpers shared by the turbine design models."""

from __future__ import annotations

import warnings
from collections.abc import Mapping
from pathlib import Path


_GPU_FALLBACK_WARNED = False


def import_torch():
    try:
        import torch
    except ImportError as exc:  # pragma: no cover - depends on optional environment
        raise ImportError(
            "turbine design models require the EngineAgent PyTorch dependencies"
        ) from exc
    return torch


def resolve_device(device: str | None = "gpu"):
    torch = import_torch()
    requested = "gpu" if device is None else str(device).strip().lower()
    if requested == "gpu":
        if torch.cuda.is_available():
            return torch.device("cuda")
        global _GPU_FALLBACK_WARNED
        if not _GPU_FALLBACK_WARNED:
            warnings.warn(
                "device='gpu' requested but CUDA is unavailable; falling back to CPU",
                RuntimeWarning,
                stacklevel=2,
            )
            _GPU_FALLBACK_WARNED = True
        return torch.device("cpu")
    resolved = torch.device(requested)
    if resolved.type == "cuda" and not torch.cuda.is_available():
        raise ValueError(f"CUDA device requested but unavailable: {device}")
    return resolved


def load_checkpoint(path: str | Path, *, device):
    torch = import_torch()
    return torch.load(Path(path), map_location=device, weights_only=True)


def load_state_dict_compatible(model, state_dict: Mapping) -> None:
    try:
        model.load_state_dict(state_dict)
        return
    except RuntimeError:
        pass
    model.load_state_dict(
        {key.removeprefix("module."): value for key, value in state_dict.items()}
    )


def release_torch_memory() -> None:
    try:
        import gc

        torch = import_torch()
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


__all__ = [
    "import_torch",
    "load_checkpoint",
    "load_state_dict_compatible",
    "release_torch_memory",
    "resolve_device",
]
