"""Exact project-channel contract and geomTurbo conversion."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
from typing import Literal
import warnings

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from engine_agent.engineering.turbine.data.schemas import BladeSection, GeomTurboProject


_POINT_TOLERANCE_M = 1e-9


class ChannelUnits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    length: Literal["m"] = "m"


class ChannelSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["geomturbo", "one_d_design"] = "geomturbo"
    artifact_name: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("artifact_name")
    @classmethod
    def _validate_artifact_name(cls, value: str) -> str:
        if Path(value).name != value or "/" in value or "\\" in value:
            raise ValueError("channel source artifact_name must not contain a path")
        return value


class ChannelStation(BaseModel):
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
    hub_point: tuple[float, float]
    shroud_point: tuple[float, float]

    @model_validator(mode="after")
    def _validate_points(self):
        values = np.asarray((*self.hub_point, *self.shroud_point), dtype=float)
        if not np.isfinite(values).all():
            raise ValueError("channel station coordinates must be finite")
        return self


class CascadeRegion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    cascade_idx: int = Field(ge=0)
    cascade_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    leading_station_id: str = Field(min_length=1)
    trailing_station_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_station_ids(self):
        if self.leading_station_id == self.trailing_station_id:
            raise ValueError("cascade region requires different leading/trailing stations")
        return self


class ChannelGeometryV2(BaseModel):
    """Final evaluated channel geometry consumed by project workflows."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    format_version: Literal["channel_geometry_v2"] = "channel_geometry_v2"
    units: ChannelUnits = Field(default_factory=ChannelUnits)
    coordinate_columns: tuple[Literal["axial_m"], Literal["radial_m"]] = (
        "axial_m",
        "radial_m",
    )
    source: ChannelSource
    hub_points: tuple[tuple[float, float], ...] = Field(min_length=2)
    shroud_points: tuple[tuple[float, float], ...] = Field(min_length=2)
    stations: tuple[ChannelStation, ...] = Field(min_length=4)
    cascade_regions: tuple[CascadeRegion, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_geometry(self):
        hub = _validated_curve(self.hub_points, "hub")
        shroud = _validated_curve(self.shroud_points, "shroud")
        _validate_channel_clearance(hub, shroud)

        station_ids = [station.station_id for station in self.stations]
        if len(station_ids) != len(set(station_ids)):
            raise ValueError("channel geometry contains duplicate station IDs")
        stations = {station.station_id: station for station in self.stations}
        inlet = [station for station in self.stations if station.role == "channel_inlet"]
        outlet = [station for station in self.stations if station.role == "channel_outlet"]
        if len(inlet) != 1 or len(outlet) != 1:
            raise ValueError("channel geometry requires one inlet and one outlet station")
        if inlet[0].origin != "source_endpoint" or outlet[0].origin != "source_endpoint":
            raise ValueError("channel endpoint stations must use source_endpoint origin")
        if not _points_close(inlet[0].hub_point, hub[0]) or not _points_close(
            inlet[0].shroud_point, shroud[0]
        ):
            raise ValueError("channel inlet station must use boundary first points")
        if not _points_close(outlet[0].hub_point, hub[-1]) or not _points_close(
            outlet[0].shroud_point, shroud[-1]
        ):
            raise ValueError("channel outlet station must use boundary last points")

        for station in self.stations:
            if _point_polyline_distance(station.hub_point, hub) > _POINT_TOLERANCE_M:
                raise ValueError(f"station {station.station_id} hub point is off the hub")
            if (
                _point_polyline_distance(station.shroud_point, shroud)
                > _POINT_TOLERANCE_M
            ):
                raise ValueError(
                    f"station {station.station_id} shroud point is off the shroud"
                )

        indexes = [region.cascade_idx for region in self.cascade_regions]
        cascade_ids = [region.cascade_id for region in self.cascade_regions]
        if len(indexes) != len(set(indexes)):
            raise ValueError("channel geometry contains duplicate cascade indexes")
        if len(cascade_ids) != len(set(cascade_ids)):
            raise ValueError("channel geometry contains duplicate cascade IDs")
        if indexes != sorted(indexes):
            raise ValueError("cascade regions must be ordered by cascade_idx")

        referenced: set[str] = set()
        for region in self.cascade_regions:
            try:
                leading = stations[region.leading_station_id]
                trailing = stations[region.trailing_station_id]
            except KeyError as exc:
                raise ValueError(
                    f"cascade region references missing station {exc.args[0]}"
                ) from exc
            if leading.role != "cascade_leading_edge":
                raise ValueError("leading station role must be cascade_leading_edge")
            if trailing.role != "cascade_trailing_edge":
                raise ValueError("trailing station role must be cascade_trailing_edge")
            expected_origin = (
                "inferred_from_blade_extent"
                if self.source.kind == "geomturbo"
                else "designed_from_1d"
            )
            if (
                leading.origin != expected_origin
                or trailing.origin != expected_origin
            ):
                raise ValueError(
                    "cascade region station origin is inconsistent with channel source"
                )
            if (
                leading.hub_point[0] >= trailing.hub_point[0]
                or leading.shroud_point[0] >= trailing.shroud_point[0]
            ):
                raise ValueError(
                    f"cascade {region.cascade_idx} trailing edge must be downstream"
                )
            for station_id in (
                region.leading_station_id,
                region.trailing_station_id,
            ):
                if station_id in referenced:
                    raise ValueError("cascade regions must not share boundary stations")
                referenced.add(station_id)

        expected_station_ids = {
            inlet[0].station_id,
            outlet[0].station_id,
            *referenced,
        }
        if set(station_ids) != expected_station_ids:
            raise ValueError("channel geometry contains unreferenced stations")
        return self


@dataclass(frozen=True)
class ChannelGeometryComparison:
    boundaries_match: bool
    regions_match: bool
    regions_required: bool
    source_sha256_match: bool

    @property
    def matches(self) -> bool:
        return (
            self.boundaries_match
            and (self.regions_match or not self.regions_required)
            and self.source_sha256_match
        )

    def to_manifest(self) -> dict[str, bool]:
        return {
            "boundaries_match": self.boundaries_match,
            "regions_match": self.regions_match,
            "regions_required": self.regions_required,
            "source_sha256_match": self.source_sha256_match,
            "matches": self.matches,
        }

    def to_geometry_manifest(self) -> dict[str, bool]:
        """Serialize geometry checks without source-digest identity."""

        matches = self.boundaries_match and (
            self.regions_match or not self.regions_required
        )
        return {
            "boundaries_match": self.boundaries_match,
            "regions_match": self.regions_match,
            "regions_required": self.regions_required,
            "matches": matches,
        }


def channel_geometry_from_geomturbo(project: GeomTurboProject) -> ChannelGeometryV2:
    """Convert exact reader geometry and inferred blade regions to the project contract."""

    missing = [name for name in ("hub", "shroud") if name not in project.channel_curves]
    if missing:
        raise ValueError(f"geomTurbo channel is missing curves: {missing}")
    hub = _validated_curve(project.channel_curves["hub"].points, "hub")
    shroud = _validated_curve(project.channel_curves["shroud"].points, "shroud")
    radial_bounds = (
        min(float(np.min(hub[:, 1])), float(np.min(shroud[:, 1]))),
        max(float(np.max(hub[:, 1])), float(np.max(shroud[:, 1]))),
    )

    stations: list[ChannelStation] = [
        ChannelStation(
            station_id="channel_inlet",
            role="channel_inlet",
            origin="source_endpoint",
            hub_point=tuple(hub[0]),
            shroud_point=tuple(shroud[0]),
        )
    ]
    regions: list[CascadeRegion] = []
    previous_trailing: ChannelStation | None = None
    for cascade in sorted(project.cascades, key=lambda value: value.cascade_idx):
        if not cascade.sections:
            raise ValueError(f"cascade {cascade.cascade_idx} has no blade sections")
        leading_points = []
        trailing_points = []
        for section in cascade.sections:
            leading, trailing = _section_edge_points(section)
            leading_points.append(leading)
            trailing_points.append(trailing)
        leading = _region_station(
            station_id=f"{cascade.cascade_id}.leading_edge",
            role="cascade_leading_edge",
            edge_points=leading_points,
            hub=hub,
            shroud=shroud,
            radial_bounds=radial_bounds,
        )
        trailing = _region_station(
            station_id=f"{cascade.cascade_id}.trailing_edge",
            role="cascade_trailing_edge",
            edge_points=trailing_points,
            hub=hub,
            shroud=shroud,
            radial_bounds=radial_bounds,
        )
        if previous_trailing is not None and (
            previous_trailing.hub_point[0] > leading.hub_point[0]
            or previous_trailing.shroud_point[0] > leading.shroud_point[0]
        ):
            warnings.warn(
                f"cascade {cascade.cascade_idx} inferred region overlaps the previous row",
                UserWarning,
                stacklevel=2,
            )
        stations.extend((leading, trailing))
        regions.append(
            CascadeRegion(
                cascade_idx=cascade.cascade_idx,
                cascade_id=cascade.cascade_id,
                name=cascade.name,
                leading_station_id=leading.station_id,
                trailing_station_id=trailing.station_id,
            )
        )
        previous_trailing = trailing
    stations.append(
        ChannelStation(
            station_id="channel_outlet",
            role="channel_outlet",
            origin="source_endpoint",
            hub_point=tuple(hub[-1]),
            shroud_point=tuple(shroud[-1]),
        )
    )
    return ChannelGeometryV2(
        source=ChannelSource(
            artifact_name=Path(project.source_path).name,
            sha256=project.source_sha256,
        ),
        hub_points=tuple(tuple(point) for point in hub),
        shroud_points=tuple(tuple(point) for point in shroud),
        stations=tuple(stations),
        cascade_regions=tuple(regions),
    )


def compare_channel_geometry_to_geomturbo(
    channel: ChannelGeometryV2,
    project: GeomTurboProject,
) -> ChannelGeometryComparison:
    # Pipeline readers deliberately omit source digests. Reuse the already
    # validated channel provenance only to satisfy the shared authoring model;
    # no file content is read or summarized here.
    comparison_project = (
        project
        if project.source_sha256
        else project.model_copy(
            update={"source_sha256": channel.source.sha256},
            deep=True,
        )
    )
    expected = channel_geometry_from_geomturbo(comparison_project)
    expected_stations = {
        station.station_id: station for station in expected.stations
    }
    regions_match = channel.cascade_regions == expected.cascade_regions
    if regions_match and channel.source.kind == "one_d_design":
        regions_match = all(
            station.station_id in expected_stations
            and station.role == expected_stations[station.station_id].role
            and _points_close(
                station.hub_point,
                np.asarray(expected_stations[station.station_id].hub_point),
            )
            and _points_close(
                station.shroud_point,
                np.asarray(expected_stations[station.station_id].shroud_point),
            )
            for station in channel.stations
        )
    elif regions_match:
        regions_match = channel.stations == expected.stations
    one_d_source = channel.source.kind == "one_d_design"
    if one_d_source:
        boundaries_match = (
            _curve_contains_equivalent(
                expected.hub_points,
                channel.hub_points,
                name="hub",
            )
            and _curve_contains_equivalent(
                expected.shroud_points,
                channel.shroud_points,
                name="shroud",
            )
        )
    else:
        channel_hub = np.asarray(channel.hub_points, dtype=float)
        expected_hub = np.asarray(expected.hub_points, dtype=float)
        channel_shroud = np.asarray(channel.shroud_points, dtype=float)
        expected_shroud = np.asarray(expected.shroud_points, dtype=float)
        boundaries_match = (
            channel_hub.shape == expected_hub.shape
            and channel_shroud.shape == expected_shroud.shape
            and np.allclose(
                channel_hub,
                expected_hub,
                rtol=0.0,
                atol=_POINT_TOLERANCE_M,
            )
            and np.allclose(
                channel_shroud,
                expected_shroud,
                rtol=0.0,
                atol=_POINT_TOLERANCE_M,
            )
        )
    return ChannelGeometryComparison(
        boundaries_match=boundaries_match,
        regions_match=regions_match,
        regions_required=not one_d_source,
        source_sha256_match=(
            (
                not project.source_sha256
                or channel.source.sha256 == project.source_sha256
            )
            if channel.source.kind == "geomturbo"
            else True
        ),
    )


def load_channel_geometry(path: str | Path) -> ChannelGeometryV2:
    return ChannelGeometryV2.model_validate_json(Path(path).read_text(encoding="utf-8"))


def save_channel_geometry(channel: ChannelGeometryV2, path: str | Path) -> Path:
    target = Path(path)
    payload = ChannelGeometryV2.model_validate(channel).model_dump_json(indent=2) + "\n"
    _atomic_write_text(target, payload)
    return target


def _section_edge_points(
    section: BladeSection,
) -> tuple[tuple[float, float], tuple[float, float]]:
    suction = np.asarray(section.suction_points, dtype=float)
    pressure = np.asarray(section.pressure_points, dtype=float)
    for name, points in (("suction", suction), ("pressure", pressure)):
        if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 3:
            raise ValueError(f"section {section.section_id} {name} side must be Nx3")
        if not np.isfinite(points).all():
            raise ValueError(f"section {section.section_id} {name} side is non-finite")
    direct = (
        np.linalg.norm(suction[0] - pressure[0])
        + np.linalg.norm(suction[-1] - pressure[-1])
    )
    crossed = (
        np.linalg.norm(suction[0] - pressure[-1])
        + np.linalg.norm(suction[-1] - pressure[0])
    )
    pairs = (
        ((suction[0], pressure[0]), (suction[-1], pressure[-1]))
        if direct <= crossed
        else ((suction[0], pressure[-1]), (suction[-1], pressure[0]))
    )
    edge_points = [
        (
            float(0.5 * (left[0] + right[0])),
            float(0.5 * (left[2] + right[2])),
        )
        for left, right in pairs
    ]
    edge_points.sort(key=lambda point: point[0])
    if edge_points[1][0] <= edge_points[0][0]:
        raise ValueError(
            f"section {section.section_id} trailing edge must be downstream"
        )
    return edge_points[0], edge_points[1]


def _region_station(
    *,
    station_id: str,
    role: Literal["cascade_leading_edge", "cascade_trailing_edge"],
    edge_points: list[tuple[float, float]],
    hub: np.ndarray,
    shroud: np.ndarray,
    radial_bounds: tuple[float, float],
) -> ChannelStation:
    trajectory = _edge_trajectory(edge_points, radial_bounds)
    hub_intersections = _polyline_intersections(trajectory, hub)
    shroud_intersections = _polyline_intersections(trajectory, shroud)
    if len(hub_intersections) != 1:
        raise ValueError(
            f"{station_id} requires one hub intersection; "
            f"received {len(hub_intersections)}"
        )
    if len(shroud_intersections) != 1:
        raise ValueError(
            f"{station_id} requires one shroud intersection; "
            f"received {len(shroud_intersections)}"
        )
    return ChannelStation(
        station_id=station_id,
        role=role,
        origin="inferred_from_blade_extent",
        hub_point=tuple(hub_intersections[0]),
        shroud_point=tuple(shroud_intersections[0]),
    )


def _edge_trajectory(
    edge_points: list[tuple[float, float]],
    radial_bounds: tuple[float, float],
) -> np.ndarray:
    points = np.asarray(edge_points, dtype=float)
    order = np.argsort(points[:, 1])
    points = points[order]
    radii = np.unique(points[:, 1])
    collapsed = np.asarray(
        [
            [float(np.mean(points[points[:, 1] == radius, 0])), float(radius)]
            for radius in radii
        ],
        dtype=float,
    )
    lower, upper = radial_bounds
    if len(collapsed) == 1:
        return np.asarray(
            [[collapsed[0, 0], lower], [collapsed[0, 0], upper]],
            dtype=float,
        )

    def extrapolate(radius: float, left: np.ndarray, right: np.ndarray) -> list[float]:
        slope = (right[0] - left[0]) / (right[1] - left[1])
        return [float(left[0] + slope * (radius - left[1])), float(radius)]

    trajectory = collapsed.tolist()
    if lower < collapsed[0, 1]:
        trajectory.insert(0, extrapolate(lower, collapsed[0], collapsed[1]))
    if upper > collapsed[-1, 1]:
        trajectory.append(extrapolate(upper, collapsed[-1], collapsed[-2]))
    return np.asarray(trajectory, dtype=float)


def _polyline_intersections(left: np.ndarray, right: np.ndarray) -> list[np.ndarray]:
    intersections: list[np.ndarray] = []
    for left_start, left_end in zip(left[:-1], left[1:], strict=True):
        for right_start, right_end in zip(right[:-1], right[1:], strict=True):
            intersections.extend(
                _segment_intersections(
                    left_start,
                    left_end,
                    right_start,
                    right_end,
                )
            )
    unique: list[np.ndarray] = []
    for point in intersections:
        if not any(
            np.linalg.norm(point - existing) <= _POINT_TOLERANCE_M
            for existing in unique
        ):
            unique.append(point)
    return unique


def _segment_intersections(
    first_start: np.ndarray,
    first_end: np.ndarray,
    second_start: np.ndarray,
    second_end: np.ndarray,
) -> list[np.ndarray]:
    first_delta = first_end - first_start
    second_delta = second_end - second_start
    offset = second_start - first_start
    denominator = _cross_2d(first_delta, second_delta)
    tolerance = 1e-14
    if abs(denominator) <= tolerance:
        if abs(_cross_2d(offset, first_delta)) > tolerance:
            return []
        candidates = (first_start, first_end, second_start, second_end)
        return [
            point
            for point in candidates
            if _point_on_segment(point, first_start, first_end)
            and _point_on_segment(point, second_start, second_end)
        ]
    first_fraction = _cross_2d(offset, second_delta) / denominator
    second_fraction = _cross_2d(offset, first_delta) / denominator
    if (
        -tolerance <= first_fraction <= 1.0 + tolerance
        and -tolerance <= second_fraction <= 1.0 + tolerance
    ):
        return [first_start + first_fraction * first_delta]
    return []


def _cross_2d(left: np.ndarray, right: np.ndarray) -> float:
    return float(left[0] * right[1] - left[1] * right[0])


def _point_on_segment(
    point: np.ndarray,
    start: np.ndarray,
    end: np.ndarray,
) -> bool:
    delta = end - start
    if abs(_cross_2d(point - start, delta)) > 1e-14:
        return False
    return bool(
        np.all(point >= np.minimum(start, end) - _POINT_TOLERANCE_M)
        and np.all(point <= np.maximum(start, end) + _POINT_TOLERANCE_M)
    )


def _validated_curve(
    values: tuple[tuple[float, float], ...] | list[list[float]],
    name: str,
) -> np.ndarray:
    points = np.asarray(values, dtype=float)
    if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 2:
        raise ValueError(f"{name} curve must contain at least two Nx2 points")
    if not np.isfinite(points).all():
        raise ValueError(f"{name} curve contains non-finite coordinates")
    if len(np.unique(points[:, 0])) < 2:
        raise ValueError(f"{name} curve requires two distinct axial positions")
    if np.any(np.diff(points[:, 0]) < 0.0):
        raise ValueError(f"{name} curve axial coordinates must be non-decreasing")
    return points


def _collapse_curve(points: np.ndarray, *, inner: Literal["max", "min"]) -> np.ndarray:
    axial = np.unique(points[:, 0])
    radial = np.asarray(
        [
            (
                np.max(points[points[:, 0] == value, 1])
                if inner == "max"
                else np.min(points[points[:, 0] == value, 1])
            )
            for value in axial
        ],
        dtype=float,
    )
    return np.column_stack((axial, radial))


def _validate_channel_clearance(hub: np.ndarray, shroud: np.ndarray) -> None:
    hub_inner = _collapse_curve(hub, inner="max")
    shroud_inner = _collapse_curve(shroud, inner="min")
    lower = max(float(hub_inner[0, 0]), float(shroud_inner[0, 0]))
    upper = min(float(hub_inner[-1, 0]), float(shroud_inner[-1, 0]))
    if upper <= lower:
        raise ValueError("hub and shroud have no overlapping axial range")
    sample = np.unique(
        np.concatenate(
            (
                np.linspace(lower, upper, 201),
                hub_inner[(hub_inner[:, 0] >= lower) & (hub_inner[:, 0] <= upper), 0],
                shroud_inner[
                    (shroud_inner[:, 0] >= lower) & (shroud_inner[:, 0] <= upper), 0
                ],
            )
        )
    )
    hub_radius = np.interp(sample, hub_inner[:, 0], hub_inner[:, 1])
    shroud_radius = np.interp(sample, shroud_inner[:, 0], shroud_inner[:, 1])
    if np.any(shroud_radius <= hub_radius):
        raise ValueError("shroud radius must remain greater than hub radius")


def _point_polyline_distance(
    point: tuple[float, float],
    polyline: np.ndarray,
) -> float:
    target = np.asarray(point, dtype=float)
    distances = []
    for start, end in zip(polyline[:-1], polyline[1:], strict=True):
        delta = end - start
        denominator = float(np.dot(delta, delta))
        fraction = (
            0.0
            if denominator == 0.0
            else float(np.clip(np.dot(target - start, delta) / denominator, 0.0, 1.0))
        )
        distances.append(float(np.linalg.norm(target - (start + fraction * delta))))
    return min(distances)


def _points_close(left: tuple[float, float], right: np.ndarray) -> bool:
    return bool(
        np.allclose(left, right, rtol=0.0, atol=_POINT_TOLERANCE_M)
    )


def _curve_contains_equivalent(
    reference_values: tuple[tuple[float, float], ...],
    candidate_values: tuple[tuple[float, float], ...],
    *,
    name: str,
) -> bool:
    reference = _collapse_curve(
        _validated_curve(reference_values, f"reference {name}"),
        inner="max" if name == "hub" else "min",
    )
    candidate = _collapse_curve(
        _validated_curve(candidate_values, f"candidate {name}"),
        inner="max" if name == "hub" else "min",
    )
    lower = float(candidate[0, 0])
    upper = float(candidate[-1, 0])
    if (
        lower < float(reference[0, 0]) - _POINT_TOLERANCE_M
        or upper > float(reference[-1, 0]) + _POINT_TOLERANCE_M
    ):
        return False
    sample = np.unique(
        np.concatenate(
            (
                np.linspace(lower, upper, 201),
                candidate[:, 0],
                reference[
                    (reference[:, 0] >= lower) & (reference[:, 0] <= upper),
                    0,
                ],
            )
        )
    )
    return bool(
        np.allclose(
            np.interp(sample, candidate[:, 0], candidate[:, 1]),
            np.interp(sample, reference[:, 0], reference[:, 1]),
            rtol=0.0,
            atol=_POINT_TOLERANCE_M,
        )
    )


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(content)
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
