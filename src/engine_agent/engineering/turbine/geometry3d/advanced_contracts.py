"""Explicit locked and advanced 3D build requests."""

from __future__ import annotations

from typing import Annotated, Literal, TypeAlias

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from engine_agent.engineering.turbine.data.schemas import TipGapSpec
from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D

from .contracts import DesignInput3D, SectionModeType


class Locked3DRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["baseline_locked"] = "baseline_locked"
    cascade_idx: int = Field(ge=0)
    profiles: list[Points2D] = Field(min_length=1)
    design: DesignInput3D | None = None
    tip_gap: TipGapSpec = Field(default_factory=TipGapSpec)


class Advanced3DRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["advanced_unlocked"] = "advanced_unlocked"
    cascade_idx: int = Field(ge=0)
    surface_mode: Literal[
        "project_channel",
        "source_surface",
        "constant_radius",
    ] = "project_channel"
    design: DesignInput3D
    profiles: list[Points2D] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_advanced_request(self):
        positions = np.asarray(self.design.section_r, dtype=float)
        if (
            len(positions) < 2
            or not np.isfinite(positions).all()
            or np.any(positions < 0.0)
            or np.any(positions > 1.0)
            or np.any(np.diff(positions) <= 0.0)
        ):
            raise ValueError("section_r must be finite, strictly increasing, and in [0,1]")
        if self.design.design_mode == SectionModeType.single and len(self.profiles) != 1:
            raise ValueError("single design mode requires exactly one profile")
        if (
            self.design.design_mode == SectionModeType.multi
            and len(self.profiles) != len(positions)
        ):
            raise ValueError("multi design mode requires one profiles entry per section_r")
        scale = np.asarray(self.design.scale_curve_control_points, dtype=float)
        if scale.ndim != 2 or scale.shape[1] != 2 or np.any(scale[:, 1] <= 0.0):
            raise ValueError("scale control values must be positive")
        if self.surface_mode == "constant_radius":
            blade_height = float(self.design.blade_height)
            mean_radius = float(self.design.mean_radius)
            if not np.isfinite([blade_height, mean_radius]).all() or blade_height <= 0.0:
                raise ValueError("constant-radius design requires a positive finite blade_height")
            if mean_radius <= 0.0 or mean_radius - blade_height / 2.0 <= 0.0:
                raise ValueError(
                    "constant-radius design requires mean_radius above half blade_height"
                )
        return self


Blade3DBuildRequest: TypeAlias = Annotated[
    Locked3DRequest | Advanced3DRequest,
    Field(discriminator="mode"),
]
