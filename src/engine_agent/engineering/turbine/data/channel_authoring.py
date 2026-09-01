"""Editable project-channel authoring state and deterministic evaluation."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.interpolate import make_interp_spline

from engine_agent.engineering.turbine.data.channel_geometry import (
    CascadeRegion,
    ChannelGeometryV2,
    ChannelSource,
    ChannelStation,
)


DEFAULT_CHANNEL_FIT_TARGET_M = 3.0e-5


class ChannelCurveAuthorState(BaseModel):
    """Editable state for one axial/radial channel boundary."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["exact_polyline", "bspline"]
    original_points: tuple[tuple[float, float], ...] = Field(min_length=2)
    editable_points: tuple[tuple[float, float], ...] = Field(min_length=2)
    degree: int | None = Field(default=None, ge=1)
    knots: tuple[float, ...] = ()
    coefficients: tuple[float, ...] = ()
    evaluation_axial_m: tuple[float, ...] = Field(min_length=2)
    evaluated_points: tuple[tuple[float, float], ...] = Field(min_length=2)
    rmse_m: float = Field(ge=0.0)
    max_error_m: float = Field(ge=0.0)
    fit_target_m: float | None = Field(default=None, gt=0.0)

    @model_validator(mode="after")
    def _validate_curve(self):
        original = _curve_array(self.original_points, "original_points")
        editable = _curve_array(self.editable_points, "editable_points")
        evaluated = _curve_array(self.evaluated_points, "evaluated_points")
        evaluation_x = np.asarray(self.evaluation_axial_m, dtype=float)
        if not np.isfinite(evaluation_x).all():
            raise ValueError("evaluation axial positions must be finite")
        if len(evaluation_x) != len(evaluated):
            raise ValueError("evaluation axial positions and evaluated points must align")
        if not np.allclose(evaluation_x, evaluated[:, 0], rtol=0.0, atol=1e-12):
            raise ValueError("evaluated point axial positions do not match evaluation grid")
        if self.mode == "exact_polyline":
            if self.degree is not None or self.knots or self.coefficients:
                raise ValueError("exact_polyline must not contain B-spline parameters")
            if self.fit_target_m is not None:
                raise ValueError("exact_polyline must not define a fit target")
            if not np.array_equal(original, editable) or not np.array_equal(
                original, evaluated
            ):
                raise ValueError("exact_polyline must preserve the original point array")
            if self.rmse_m != 0.0 or self.max_error_m != 0.0:
                raise ValueError("exact_polyline errors must be zero")
        else:
            if self.degree is None:
                raise ValueError("bspline degree is required")
            if len(self.knots) != len(self.coefficients) + self.degree + 1:
                raise ValueError("invalid B-spline knot/coefficient dimensions")
            if self.fit_target_m is None:
                raise ValueError("bspline fit target is required")
        return self


class ChannelStationAuthorState(BaseModel):
    """Editable axial controls for a station projected onto both boundaries."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    station_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    role: Literal[
        "channel_inlet",
        "channel_outlet",
        "cascade_leading_edge",
        "cascade_trailing_edge",
    ]
    origin: Literal[
        "source_endpoint",
        "inferred_from_blade_extent",
        "designed_from_1d",
    ]
    hub_axial_m: float
    shroud_axial_m: float


class ChannelAuthorStateV1(BaseModel):
    """Restorable editable state that produces one ``ChannelGeometryV2``."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    format_version: Literal["channel_author_state_v1"] = "channel_author_state_v1"
    source: ChannelSource
    hub: ChannelCurveAuthorState
    shroud: ChannelCurveAuthorState
    stations: tuple[ChannelStationAuthorState, ...] = Field(min_length=4)
    cascade_regions: tuple[CascadeRegion, ...] = Field(min_length=1)
    accepted_channel_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )

    @model_validator(mode="after")
    def _validate_structure(self):
        ids = [station.station_id for station in self.stations]
        if len(ids) != len(set(ids)):
            raise ValueError("channel author state contains duplicate station IDs")
        referenced = {
            station_id
            for region in self.cascade_regions
            for station_id in (
                region.leading_station_id,
                region.trailing_station_id,
            )
        }
        available = set(ids)
        if not referenced.issubset(available):
            raise ValueError("channel author state has missing region stations")
        return self


def exact_channel_author_state(channel: ChannelGeometryV2) -> ChannelAuthorStateV1:
    """Create an unmodified exact-polyline candidate from a final channel."""

    return ChannelAuthorStateV1(
        source=channel.source,
        hub=_exact_curve(channel.hub_points),
        shroud=_exact_curve(channel.shroud_points),
        stations=tuple(
            ChannelStationAuthorState(
                station_id=station.station_id,
                role=station.role,
                origin=station.origin,
                hub_axial_m=station.hub_point[0],
                shroud_axial_m=station.shroud_point[0],
            )
            for station in channel.stations
        ),
        cascade_regions=channel.cascade_regions,
    )


def fit_channel_author_state(
    channel: ChannelGeometryV2,
    *,
    fit_target_m: float = DEFAULT_CHANNEL_FIT_TARGET_M,
    initial_keypoints: int = 8,
    keypoint_step: int = 4,
) -> ChannelAuthorStateV1:
    """Fit both boundaries adaptively until the requested maximum error is met."""

    if fit_target_m <= 0.0:
        raise ValueError("fit_target_m must be positive")
    if initial_keypoints < 4:
        raise ValueError("initial_keypoints must be at least 4")
    if keypoint_step < 1:
        raise ValueError("keypoint_step must be positive")
    exact = exact_channel_author_state(channel)
    return exact.model_copy(
        update={
            "hub": _fit_curve(
                channel.hub_points,
                fit_target_m=fit_target_m,
                initial_keypoints=initial_keypoints,
                keypoint_step=keypoint_step,
            ),
            "shroud": _fit_curve(
                channel.shroud_points,
                fit_target_m=fit_target_m,
                initial_keypoints=initial_keypoints,
                keypoint_step=keypoint_step,
            ),
        }
    )


def update_bspline_keypoints(
    state: ChannelAuthorStateV1,
    *,
    boundary: Literal["hub", "shroud"],
    editable_points: tuple[tuple[float, float], ...],
) -> ChannelAuthorStateV1:
    """Rebuild one fitted boundary after manual keypoint editing."""

    curve = getattr(state, boundary)
    if curve.mode != "bspline":
        raise ValueError(f"{boundary} is not in bspline mode")
    updated = _bspline_curve(
        original_points=curve.original_points,
        editable_points=editable_points,
        evaluation_axial_m=curve.evaluation_axial_m,
        fit_target_m=curve.fit_target_m or DEFAULT_CHANNEL_FIT_TARGET_M,
    )
    return state.model_copy(
        update={
            boundary: updated,
            "accepted_channel_sha256": None,
        }
    )


def update_station_axial_positions(
    state: ChannelAuthorStateV1,
    positions: dict[str, tuple[float, float]],
) -> ChannelAuthorStateV1:
    """Update station ``(hub_x, shroud_x)`` controls without changing identities."""

    unknown = set(positions) - {station.station_id for station in state.stations}
    if unknown:
        raise ValueError(f"unknown channel station IDs: {sorted(unknown)}")
    stations = tuple(
        station.model_copy(
            update={
                "hub_axial_m": positions[station.station_id][0],
                "shroud_axial_m": positions[station.station_id][1],
            }
        )
        if station.station_id in positions
        else station
        for station in state.stations
    )
    return state.model_copy(
        update={"stations": stations, "accepted_channel_sha256": None}
    )


def evaluate_channel_author_state(
    state: ChannelAuthorStateV1,
) -> ChannelGeometryV2:
    """Evaluate curves, reproject stations, and validate the final channel."""

    hub = _curve_array(state.hub.evaluated_points, "hub evaluated_points")
    shroud = _curve_array(state.shroud.evaluated_points, "shroud evaluated_points")
    stations_by_id = {station.station_id: station for station in state.stations}
    _validate_station_order(state, stations_by_id, hub, shroud)

    stations: list[ChannelStation] = []
    for station in state.stations:
        if station.role == "channel_inlet":
            hub_point = tuple(hub[0])
            shroud_point = tuple(shroud[0])
        elif station.role == "channel_outlet":
            hub_point = tuple(hub[-1])
            shroud_point = tuple(shroud[-1])
        else:
            hub_point = (
                station.hub_axial_m,
                float(np.interp(station.hub_axial_m, hub[:, 0], hub[:, 1])),
            )
            shroud_point = (
                station.shroud_axial_m,
                float(np.interp(station.shroud_axial_m, shroud[:, 0], shroud[:, 1])),
            )
        stations.append(
            ChannelStation(
                station_id=station.station_id,
                role=station.role,
                origin=station.origin,
                hub_point=hub_point,
                shroud_point=shroud_point,
            )
        )
    return ChannelGeometryV2(
        source=state.source,
        hub_points=tuple(tuple(point) for point in hub),
        shroud_points=tuple(tuple(point) for point in shroud),
        stations=tuple(stations),
        cascade_regions=state.cascade_regions,
    )


def bind_accepted_channel(
    state: ChannelAuthorStateV1,
    channel_path: str | Path,
) -> ChannelAuthorStateV1:
    """Bind authoring state to the exact bytes of an accepted V2 channel."""

    return state.model_copy(
        update={"accepted_channel_sha256": file_sha256(channel_path)}
    )


def validate_author_state_binding(
    state: ChannelAuthorStateV1,
    channel_path: str | Path,
) -> None:
    """Reject editing when author state no longer describes the accepted V2 file."""

    if state.accepted_channel_sha256 is None:
        raise ValueError("channel author state has not been accepted")
    actual = file_sha256(channel_path)
    if actual != state.accepted_channel_sha256:
        raise ValueError(
            "channel author state does not match channel_geometry.json; "
            f"expected {state.accepted_channel_sha256}, got {actual}"
        )


def load_channel_author_state(path: str | Path) -> ChannelAuthorStateV1:
    return ChannelAuthorStateV1.model_validate_json(
        Path(path).read_text(encoding="utf-8")
    )


def save_channel_author_state(
    state: ChannelAuthorStateV1,
    path: str | Path,
) -> Path:
    target = Path(path)
    payload = state.model_dump_json(indent=2) + "\n"
    _atomic_write_text(target, payload)
    return target


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _exact_curve(
    points: tuple[tuple[float, float], ...],
) -> ChannelCurveAuthorState:
    values = tuple(tuple(float(value) for value in point) for point in points)
    return ChannelCurveAuthorState(
        mode="exact_polyline",
        original_points=values,
        editable_points=values,
        evaluation_axial_m=tuple(point[0] for point in values),
        evaluated_points=values,
        rmse_m=0.0,
        max_error_m=0.0,
    )


def _fit_curve(
    points: tuple[tuple[float, float], ...],
    *,
    fit_target_m: float,
    initial_keypoints: int,
    keypoint_step: int,
) -> ChannelCurveAuthorState:
    original = _curve_array(points, "channel points")
    count = min(len(original), initial_keypoints)
    while True:
        indices = _select_key_indices(original, count)
        curve = _bspline_curve(
            original_points=tuple(tuple(point) for point in original),
            editable_points=tuple(tuple(point) for point in original[indices]),
            evaluation_axial_m=tuple(float(value) for value in original[:, 0]),
            fit_target_m=fit_target_m,
        )
        if curve.max_error_m <= fit_target_m or count == len(original):
            return curve
        count = min(len(original), count + keypoint_step)


def _bspline_curve(
    *,
    original_points: tuple[tuple[float, float], ...],
    editable_points: tuple[tuple[float, float], ...],
    evaluation_axial_m: tuple[float, ...],
    fit_target_m: float,
) -> ChannelCurveAuthorState:
    original = _curve_array(original_points, "original_points")
    editable = _curve_array(editable_points, "editable_points")
    evaluation_x = np.asarray(evaluation_axial_m, dtype=float)
    degree = min(3, len(editable) - 1)
    spline = make_interp_spline(editable[:, 0], editable[:, 1], k=degree)
    evaluated = np.column_stack((evaluation_x, spline(evaluation_x)))
    reference_r = np.interp(evaluation_x, original[:, 0], original[:, 1])
    error = evaluated[:, 1] - reference_r
    return ChannelCurveAuthorState(
        mode="bspline",
        original_points=tuple(tuple(point) for point in original),
        editable_points=tuple(tuple(point) for point in editable),
        degree=degree,
        knots=tuple(float(value) for value in spline.t),
        coefficients=tuple(float(value) for value in spline.c),
        evaluation_axial_m=tuple(float(value) for value in evaluation_x),
        evaluated_points=tuple(tuple(float(value) for value in point) for point in evaluated),
        rmse_m=float(np.sqrt(np.mean(error**2))),
        max_error_m=float(np.max(np.abs(error))),
        fit_target_m=fit_target_m,
    )


def _select_key_indices(points: np.ndarray, count: int) -> np.ndarray:
    if count >= len(points):
        return np.arange(len(points), dtype=int)
    scale = np.ptp(points, axis=0)
    scale[scale == 0.0] = 1.0
    normalized = (points - np.min(points, axis=0)) / scale
    vectors = np.diff(normalized, axis=0)
    scores = np.zeros(len(points), dtype=float)
    if len(vectors) >= 2:
        angles = np.arctan2(vectors[:, 1], vectors[:, 0])
        scores[1:-1] = np.abs(np.diff(np.unwrap(angles)))

    selected = {0, len(points) - 1}
    for index in np.linspace(0, len(points) - 1, max(2, count // 2), dtype=int):
        selected.add(int(index))
    for index in np.argsort(scores)[::-1]:
        if len(selected) >= count:
            break
        selected.add(int(index))
    for index in np.linspace(0, len(points) - 1, count, dtype=int):
        if len(selected) >= count:
            break
        selected.add(int(index))
    return np.asarray(sorted(selected), dtype=int)


def _validate_station_order(
    state: ChannelAuthorStateV1,
    stations: dict[str, ChannelStationAuthorState],
    hub: np.ndarray,
    shroud: np.ndarray,
) -> None:
    inlet = [station for station in state.stations if station.role == "channel_inlet"]
    outlet = [station for station in state.stations if station.role == "channel_outlet"]
    if len(inlet) != 1 or len(outlet) != 1:
        raise ValueError("channel requires one inlet and one outlet")
    ordered = []
    for region in state.cascade_regions:
        try:
            ordered.extend(
                (
                    stations[region.leading_station_id],
                    stations[region.trailing_station_id],
                )
            )
        except KeyError as exc:
            raise ValueError(f"missing channel station {exc.args[0]}") from exc
    for boundary, curve, field in (
        ("hub", hub, "hub_axial_m"),
        ("shroud", shroud, "shroud_axial_m"),
    ):
        values = [curve[0, 0], *(getattr(station, field) for station in ordered), curve[-1, 0]]
        if any(value < curve[0, 0] or value > curve[-1, 0] for value in values):
            raise ValueError(f"{boundary} station lies outside the channel range")
        if any(right <= left for left, right in zip(values[:-1], values[1:], strict=True)):
            raise ValueError(
                f"{boundary} stations must be strictly ordered without row overlap"
            )


def _curve_array(
    points: tuple[tuple[float, float], ...],
    name: str,
) -> np.ndarray:
    values = np.asarray(points, dtype=float)
    if values.ndim != 2 or values.shape[1] != 2 or len(values) < 2:
        raise ValueError(f"{name} must be an Nx2 point array")
    if not np.isfinite(values).all():
        raise ValueError(f"{name} must contain finite values")
    if np.any(np.diff(values[:, 0]) <= 0.0):
        raise ValueError(f"{name} axial positions must be strictly increasing")
    return values


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
