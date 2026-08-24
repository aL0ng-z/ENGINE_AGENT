"""Domain-owned ports for persisting compressor geometry artifacts."""

from __future__ import annotations

from os import PathLike
from typing import Any, Protocol, Sequence


class GeometryArtifactWriter(Protocol):
    """Persist one versioned design scheme and return its canonical path."""

    def __call__(
        self,
        task_id: str,
        scheme_idx: int,
        version: int,
        parameters: Sequence[float],
    ) -> str | PathLike[str]: ...


class GeometryDataLoader(Protocol):
    """Read numeric geometry rows without putting filesystem I/O in the domain."""

    def __call__(self, path: str | PathLike[str], *, skiprows: int) -> Any: ...


def load_geometry_data(path: str | PathLike[str], *, skiprows: int = 0) -> Any:
    from ..context import current_compressor_runtime

    return current_compressor_runtime().geometry_data_loader(path, skiprows=skiprows)


def write_versioned_scheme_csv(
    task_id: str,
    scheme_idx: int,
    version: int,
    parameters: Sequence[float],
) -> str:
    """Persist through the configured port without importing infrastructure."""

    from ..context import current_compressor_runtime

    writer = current_compressor_runtime().geometry_artifact_writer
    return str(writer(task_id, scheme_idx, version, parameters))


__all__ = [
    "GeometryArtifactWriter",
    "GeometryDataLoader",
    "load_geometry_data",
    "write_versioned_scheme_csv",
]
