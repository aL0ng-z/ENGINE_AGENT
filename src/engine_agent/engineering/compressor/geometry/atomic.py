"""Small geometry filesystem helpers shared by status and stage layers."""

from __future__ import annotations

import csv
from pathlib import Path

from ..context import current_compressor_runtime


class GeometryExecutableError(RuntimeError):
    """The centrifugal parameterization executable did not produce geometry."""


def _find_geometry_asset(name: str) -> str:
    path = current_compressor_runtime().paths.path("geometry", name)
    if not path.is_file():
        raise FileNotFoundError(f"centrifugal geometry asset does not exist: {path}")
    return str(path)


def _find_cfx_seed_file(name: str) -> str:
    """Resolve a CFX seed from the configured compressor asset directory."""

    path = current_compressor_runtime().paths.path("cfx", name)
    if not path.is_file():
        raise FileNotFoundError(f"centrifugal CFX seed does not exist: {path}")
    return str(path)


def get_csv_scheme_count(csv_path: str) -> int:
    path = Path(csv_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        sample = handle.read(4096)
        handle.seek(0)
        if not sample.strip():
            raise ValueError("design parameter file is empty")
        delimiter = "\t" if "\t" in sample.splitlines()[0] else ","
        rows = list(csv.DictReader(handle, delimiter=delimiter))
    return len(rows)


__all__ = [
    "GeometryExecutableError",
    "_find_cfx_seed_file",
    "_find_geometry_asset",
    "get_csv_scheme_count",
]
