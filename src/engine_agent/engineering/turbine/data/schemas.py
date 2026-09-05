"""Pydantic schemas for project geometry data."""

from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, model_validator


class TipGapValues(BaseModel):
    """Resolved leading- and trailing-edge tip-gap widths in internal meters."""

    leading_edge_m: float = Field(ge=0.0)
    trailing_edge_m: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _validate_finite(self):
        values = np.asarray([self.leading_edge_m, self.trailing_edge_m], dtype=float)
        if not np.isfinite(values).all():
            raise ValueError("tip-gap widths must be finite")
        return self


class TipGapSpec(BaseModel):
    """Requested tip-gap behavior for one cascade."""

    mode: Literal["inherit", "explicit", "none"] = "inherit"
    leading_edge_m: float | None = Field(default=None, ge=0.0)
    trailing_edge_m: float | None = Field(default=None, ge=0.0)

    @model_validator(mode="after")
    def _validate_mode_values(self):
        if self.mode == "explicit":
            if self.leading_edge_m is None or self.trailing_edge_m is None:
                raise ValueError("explicit tip gap requires leading- and trailing-edge values")
            values = np.asarray(
                [self.leading_edge_m, self.trailing_edge_m], dtype=float
            )
            if not np.isfinite(values).all() or not np.any(values > 0.0):
                raise ValueError("explicit tip gap must contain a positive finite width")
        elif self.leading_edge_m is not None or self.trailing_edge_m is not None:
            raise ValueError(f"{self.mode} tip gap must not define width values")
        return self

    def explicit_values(self) -> TipGapValues:
        if self.mode != "explicit":
            raise ValueError("only explicit tip-gap requests contain width values")
        return TipGapValues(
            leading_edge_m=float(self.leading_edge_m),
            trailing_edge_m=float(self.trailing_edge_m),
        )

class ChannelCurve(BaseModel):
    """A hub or shroud curve in internal meters."""

    name: Literal["hub", "shroud"]
    points: list[list[float]] = Field(default_factory=list)
    coordinate_columns: list[str] = Field(default_factory=lambda: ["axial_m", "radial_m"])


class BladeSection(BaseModel):
    """One geomTurbo blade section in reference-style section order."""

    section_idx: int
    section_id: str
    suction_points: list[list[float]] = Field(default_factory=list)
    pressure_points: list[list[float]] = Field(default_factory=list)
    coordinate_columns: list[str] = Field(
        default_factory=lambda: ["axial_m", "tangential_m", "radial_m"]
    )


class BladeCascade(BaseModel):
    """One geomTurbo NIROW mapped to a reference-style cascade."""

    cascade_idx: int
    cascade_id: str
    name: str
    blade_name: str | None = None
    periodicity: int | None = None
    blade_count: int | None = None
    rpm: float | None = None
    tip_gap: TipGapValues | None = None
    sections: list[BladeSection] = Field(default_factory=list)


class GeomTurboProject(BaseModel):
    """A parsed geomTurbo project in EngineAgent turbine internal units."""

    source_path: str
    source_sha256: str
    source_line_count: int
    source_units: str
    units_factor: float | None = None
    source_to_internal_scale: float
    internal_length_unit: Literal["m"] = "m"
    blade_source_coordinate_columns: list[str] = Field(
        default_factory=lambda: ["tangential_source", "radial_source", "axial_source"]
    )
    blade_internal_coordinate_columns: list[str] = Field(
        default_factory=lambda: ["axial_m", "tangential_m", "radial_m"]
    )
    channel_curves: dict[str, ChannelCurve] = Field(default_factory=dict)
    cascades: list[BladeCascade] = Field(default_factory=list)
