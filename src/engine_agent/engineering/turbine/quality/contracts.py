"""Versioned contracts for independent two-dimensional profile quality."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


QualityStatus = Literal["passed", "failed"]
ThicknessStatus = Literal["passed", "ambiguous", "failed"]


class _FrozenStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ProfileQuality2DSettings(_FrozenStrictModel):
    station_count: int = Field(default=101, ge=11, le=401)
    max_trace_points: int = Field(default=401, ge=101, le=801)
    relative_length_tolerance: float = Field(default=1e-9, gt=0.0)
    relative_area_tolerance: float = Field(default=1e-12, gt=0.0)
    minimum_thickness_to_trailing_edge_ratio: float = Field(
        default=0.90,
        gt=0.0,
    )

    @model_validator(mode="after")
    def _validate_trace_count(self):
        if self.max_trace_points < self.station_count:
            raise ValueError("max_trace_points must be at least station_count")
        return self


class QualityCheck2D(_FrozenStrictModel):
    rule_key: str = Field(min_length=1)
    passed: bool
    value: float | None = None
    unit: str | None = None
    message: str = Field(min_length=1)


class ThicknessStation2D(_FrozenStrictModel):
    eta: float = Field(ge=0.0, le=1.0)
    thickness: float = Field(gt=0.0)
    medial_radius: float = Field(gt=0.0)
    center: tuple[float, float]
    pressure_contact: tuple[float, float]
    suction_contact: tuple[float, float]
    equal_distance_residual: float = Field(ge=0.0)


class ThicknessDistribution2D(_FrozenStrictModel):
    schema_version: Literal["inscribed_circle_thickness_v1"] = (
        "inscribed_circle_thickness_v1"
    )
    method: Literal["principal_two_sided_inscribed_circle_v1"] = (
        "principal_two_sided_inscribed_circle_v1"
    )
    status: ThicknessStatus
    reason_key: str | None = None
    message: str | None = None
    stations: tuple[ThicknessStation2D, ...] = ()
    minimum_thickness: float | None = None
    maximum_thickness: float | None = None
    leading_edge_radius: float
    trailing_edge_radius: float
    leading_edge_shape: str
    trailing_edge_shape: str
    leading_edge_fullness: float
    trailing_edge_fullness: float

    @model_validator(mode="after")
    def _validate_status(self):
        if self.status == "passed":
            if not self.stations:
                raise ValueError("passed thickness extraction requires stations")
            if self.reason_key is not None:
                raise ValueError("passed thickness extraction cannot have reason_key")
            values = [item.thickness for item in self.stations]
            if self.minimum_thickness != min(values):
                raise ValueError("minimum_thickness does not match stations")
            if self.maximum_thickness != max(values):
                raise ValueError("maximum_thickness does not match stations")
        elif self.reason_key is None:
            raise ValueError("non-passed thickness extraction requires reason_key")
        return self


class ProfileQuality2DReport(_FrozenStrictModel):
    schema_version: Literal["profile_quality_2d_v1"] = "profile_quality_2d_v1"
    status: QualityStatus
    cascade_index: int | None = Field(default=None, ge=0)
    section_index: int | None = Field(default=None, ge=0)
    length_tolerance: float = Field(gt=0.0)
    area_tolerance: float = Field(gt=0.0)
    checks: tuple[QualityCheck2D, ...]
    throat_error_pct: float | None = None
    thickness: ThicknessDistribution2D

    @model_validator(mode="after")
    def _validate_status(self):
        expected = "passed" if all(item.passed for item in self.checks) else "failed"
        if self.status != expected:
            raise ValueError("quality status does not match mandatory checks")
        return self
