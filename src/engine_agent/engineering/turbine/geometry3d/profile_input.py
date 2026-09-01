"""Resolve current two-dimensional blade point files for 3D construction."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D


def load_points_2d(
    section_dir: str | Path,
    *,
    atol: float = 1e-10,
) -> Points2D:
    """Load formal JSON or compatible TXT points and reject conflicting copies."""

    directory = Path(section_dir)
    json_path = directory / "Points2D.json"
    suction_path = directory / "points_suction.txt"
    pressure_path = directory / "points_pressure.txt"
    txt_present = suction_path.exists() or pressure_path.exists()
    if txt_present and not (suction_path.exists() and pressure_path.exists()):
        raise FileNotFoundError(
            "points_suction.txt and points_pressure.txt must be provided together"
        )

    json_points = (
        Points2D.model_validate_json(json_path.read_text(encoding="utf-8"))
        if json_path.exists()
        else None
    )
    if json_points is not None:
        _validate_side(np.asarray(json_points.suction_points), "Points2D suction_points")
        _validate_side(
            np.asarray(json_points.pressure_points), "Points2D pressure_points"
        )
    txt_points = (
        Points2D(
            suction_points=_read_txt_side(suction_path),
            pressure_points=_read_txt_side(pressure_path),
        )
        if txt_present
        else None
    )
    if json_points is None and txt_points is None:
        raise FileNotFoundError(f"no 2D point files found in {directory}")
    if json_points is not None and txt_points is not None:
        _assert_points_agree(json_points, txt_points, atol=atol)
    if json_points is not None:
        return json_points
    assert txt_points is not None
    return txt_points


def _read_txt_side(path: Path) -> list[tuple[float, float]]:
    points = np.loadtxt(path, dtype=float, ndmin=2)
    _validate_side(points, path.name)
    return [tuple(point) for point in points]


def _validate_side(points: np.ndarray, label: str) -> None:
    if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 2:
        raise ValueError(f"{label} must contain at least two Nx2 points")
    if not np.isfinite(points).all():
        raise ValueError(f"{label} contains non-finite coordinates")


def _assert_points_agree(left: Points2D, right: Points2D, *, atol: float) -> None:
    for side_name in ("suction_points", "pressure_points"):
        left_side = np.asarray(getattr(left, side_name), dtype=float)
        right_side = np.asarray(getattr(right, side_name), dtype=float)
        if left_side.shape != right_side.shape or not np.allclose(
            left_side, right_side, rtol=0.0, atol=atol
        ):
            raise ValueError(
                f"Points2D.json {side_name} does not agree with compatible TXT input"
            )
