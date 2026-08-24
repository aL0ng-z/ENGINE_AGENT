"""Trusted filesystem loader for compressor NumPy and PyTorch assets."""

from __future__ import annotations

import os
from pathlib import Path
from os import PathLike
from typing import Any, Protocol, Sequence

import numpy as np
import torch


class ModelAssetLoader(Protocol):
    """Load trusted compressor model data without process-global configuration."""

    def signature(self, paths: Sequence[str | PathLike[str]]) -> tuple[tuple[str, int], ...]: ...

    def load_numpy(self, path: str | PathLike[str]) -> Any: ...

    def load_torch(self, path: str | PathLike[str], *, map_location: str) -> Any: ...


class FilesystemModelAssetLoader:
    def signature(self, paths: Sequence[str | PathLike[str]]) -> tuple[tuple[str, int], ...]:
        resolved = tuple(Path(path).expanduser().resolve() for path in paths)
        missing = [str(path) for path in resolved if not path.is_file()]
        if missing:
            raise FileNotFoundError("missing compressor model assets: " + ", ".join(missing))
        return tuple((os.fspath(path), path.stat().st_mtime_ns) for path in resolved)

    def load_numpy(self, path: str | PathLike[str]) -> Any:
        return np.load(Path(path).expanduser().resolve(), allow_pickle=False)

    def load_torch(self, path: str | PathLike[str], *, map_location: str) -> Any:
        return torch.load(
            Path(path).expanduser().resolve(),
            map_location=map_location,
            weights_only=True,
        )


__all__ = ["FilesystemModelAssetLoader", "ModelAssetLoader"]
