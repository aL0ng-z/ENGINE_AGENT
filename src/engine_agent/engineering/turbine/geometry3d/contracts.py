"""Reference-compatible contracts for turbine blade 3D geometry."""

from __future__ import annotations

from enum import Enum
from typing import Literal

import numpy as np

from engine_agent.engineering.turbine.data.schemas import TipGapSpec

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
)


class DisplayEnum(str, Enum):
    """String enum carrying the labels used by the reference UI."""

    def __new__(cls, value: str, label: str | None = None):
        member = str.__new__(cls, value)
        member._value_ = value
        member.label = label or value
        return member

    @classmethod
    def get_options(cls) -> list[dict[str, str]]:
        return [{"label": member.label, "value": member.value} for member in cls]


class SectionModeType(DisplayEnum):
    """Reference single-profile or multi-profile section mode."""

    single = ("single", "单截面模式")
    multi = ("multi", "多截面模式")


class StackingModeType(DisplayEnum):
    """Reference point used to place each blade section."""

    leading_edge = ("leading_edge", "前缘积叠")
    trailing_edge = ("trailing_edge", "尾缘积叠")
    centroid = ("centroid", "重心积叠")


class DesignInput3D(BaseModel):
    """Reference-compatible 3D blade design input."""

    points_suction: str | None = None
    points_pressure: str | None = None
    blade_height: float = Field(default=0.1, json_schema_extra={"unit": "m"})
    mean_radius: float = Field(default=1.0, json_schema_extra={"unit": "m"})
    blade_num: float = 30
    tip_clearance: float = Field(
        default=0.0,
        ge=0.0,
        json_schema_extra={"unit": "m"},
    )
    tip_gap: TipGapSpec | None = None
    rho: float = Field(default=7880.0, json_schema_extra={"unit": "kg/m3"})
    inlet_extension_factor: float = 1.5
    outlet_extension_factor: float = 1.0
    section_r: list[float] = Field(default_factory=lambda: [0.0, 0.5, 1.0])
    stacking_curve_control_points: list[list[float]] = Field(
        default_factory=lambda: [
            [0.0, 0.0, 0.0],
            [0.0, 0.0, 0.5],
            [0.0, 0.0, 1.0],
        ]
    )
    stacking_curve_degree: int = 2
    stacking_curve_delta: float = 0.01
    stacking_curve_mode: Literal["direct", "components"] = "direct"
    stacking_component_origin: list[float] = Field(
        default_factory=lambda: [0.0, 0.0]
    )
    sweep_curve_control_points: list[list[float]] = Field(
        default_factory=lambda: [[0.0, 0.0], [0.5, 0.0], [1.0, 0.0]]
    )
    lean_curve_control_points: list[list[float]] = Field(
        default_factory=lambda: [[0.0, 0.0], [0.5, 0.0], [1.0, 0.0]]
    )
    bow_curve_control_points: list[list[float]] = Field(
        default_factory=lambda: [[0.0, 0.0], [0.5, 0.0], [1.0, 0.0]]
    )
    stacking_component_curve_degree: int = 2
    stacking_component_curve_delta: float = 0.01
    twist_curve_control_points: list[list[float]] = Field(
        default_factory=lambda: [[0.0, 0.0], [0.5, 0.0], [1.0, 0.0]]
    )
    twist_curve_degree: int = 2
    twist_curve_delta: float = 0.01
    scale_curve_control_points: list[list[float]] = Field(
        default_factory=lambda: [[0.0, 1.0], [0.5, 1.0], [1.0, 1.0]]
    )
    scale_curve_degree: int = 2
    scale_curve_delta: float = 0.01
    design_mode: SectionModeType = SectionModeType.multi
    stacking_mode: StackingModeType = StackingModeType.leading_edge
    coordinate_source: Literal["local_1d_offset", "geomturbo_absolute"] = (
        "local_1d_offset"
    )
    def resolved_tip_gap_spec(self) -> TipGapSpec:
        """Resolve the new nested contract with legacy scalar compatibility."""

        if self.tip_gap is not None:
            return self.tip_gap.model_copy(deep=True)
        if self.tip_clearance > 0.0:
            return TipGapSpec(
                mode="explicit",
                leading_edge_m=self.tip_clearance,
                trailing_edge_m=self.tip_clearance,
            )
        return TipGapSpec(mode="none")


class Blade3DFilepath(BaseModel):
    """Paths produced by the reference 3D workflow."""

    data_filepath: str | None = None
    stp_filepath: str | None = None
    properties_filepath: str | None = None
    outer_data_filepath: str | None = None
    geomturbo_filepath: str | None = None
    geomturbo_all_filepath: str | None = None


class Blade3DProperties(BaseModel):
    """Reference solid and cascade properties with the original units."""

    blade_num: int
    volume_mm3: float
    mass_kg: float
    centroid_radius_mm: float
    density_kg_m3: float
    single_blade_volume_mm3: float
    single_blade_mass_kg: float
    cascade_volume_mm3: float
    cascade_mass_kg: float
    centroid_x_mm: float
    centroid_y_mm: float
    centroid_z_mm: float


class Blade3DSection(BaseModel):
    """One reference-compatible 3D section in internal coordinate order."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    radial_position: float
    twist_angle: float
    stacking_point: list[float]
    scale_factor: float
    suction_side: np.ndarray
    pressure_side: np.ndarray

    @field_validator("radial_position", "twist_angle", "scale_factor")
    @classmethod
    def _validate_scalar(cls, value: float) -> float:
        scalar = float(value)
        if not np.isfinite(scalar):
            raise ValueError("section scalar metadata must be finite")
        return scalar

    @field_validator("stacking_point", mode="before")
    @classmethod
    def _validate_stacking_point(cls, value) -> list[float]:
        point = [float(component) for component in value]
        if len(point) != 3 or not np.isfinite(point).all():
            raise ValueError("stacking_point must contain three finite coordinates")
        return point

    @field_validator("suction_side", "pressure_side", mode="before")
    @classmethod
    def _validate_side(cls, value) -> np.ndarray:
        points = np.asarray(value, dtype=float)
        if points.ndim != 2 or points.shape[1] != 3 or points.shape[0] == 0:
            raise ValueError("blade side must be a non-empty Nx3 point array")
        if not np.isfinite(points).all():
            raise ValueError("blade side contains non-finite coordinates")
        return points

    @field_serializer("suction_side", "pressure_side")
    def _serialize_side(self, value: np.ndarray) -> list[list[float]]:
        return value.tolist()


class Blade3DSectionsData(BaseModel):
    """All generated sections using the reference JSON field name."""

    Blade3DSections: list[Blade3DSection] = Field(min_length=1)
