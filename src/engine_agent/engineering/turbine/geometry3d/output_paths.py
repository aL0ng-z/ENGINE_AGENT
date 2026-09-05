"""Repository-safe path validation for formal three-dimensional outputs."""

from __future__ import annotations

from pathlib import Path


def validate_3d_output_path(
    path: str | Path,
    *,
    source_geomturbo: str | Path | None = None,
) -> Path:
    """Resolve one formal output path and protect source files from overwrite.

    Formal pipeline output may live below the project ``runs`` directory.  Other
    source-tree destinations remain forbidden so an ad-hoc geometry call cannot
    overwrite templates or Python modules.
    """

    target = Path(path).expanduser().resolve()
    repository_root = Path(__file__).resolve().parents[3]
    runs_root = (repository_root / "runs").resolve()
    inside_repository = target == repository_root or target.is_relative_to(
        repository_root
    )
    inside_runs = target == runs_root or target.is_relative_to(runs_root)
    if inside_repository and not inside_runs:
        raise ValueError(
            "3D outputs inside the project must be written below the runs directory"
        )
    if source_geomturbo is not None:
        source = Path(source_geomturbo).expanduser().resolve()
        if target == source:
            raise ValueError("geomTurbo output cannot overwrite the source geomTurbo")
    return target
