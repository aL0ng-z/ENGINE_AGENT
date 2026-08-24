"""Filesystem-backed numeric geometry data loader."""

from __future__ import annotations

from os import PathLike

import numpy as np


def load_numeric_geometry_data(
    path: str | PathLike[str],
    *,
    skiprows: int,
):
    return np.loadtxt(path, skiprows=skiprows)


__all__ = ["load_numeric_geometry_data"]
