"""Authoritative radial-stacking data contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RadialDistributionConfig(BaseModel):
    """Fixed-axial generalized-vortex radial initialization configuration."""

    model_config = ConfigDict(extra="forbid")
    n_sections: int = Field(default=5, ge=3, le=21)
    psi_zweifel: float = Field(default=0.8, ge=0.4, le=1.5)
    vortex_law: Literal[
        "free_vortex",
        "constant_reaction",
        "generalized",
    ] = "free_vortex"
    vortex_exponent: float | None = None
    radius_in_scale_exponent: float = Field(default=0.0, ge=-2.0, le=2.0)
    radius_out_scale_exponent: float = Field(default=0.0, ge=-2.0, le=2.0)
    min_solidity: float = Field(default=0.65, ge=0.2, le=3.0)
    max_solidity: float = Field(default=2.2, ge=0.5, le=5.0)
    max_mach: float = Field(default=0.92, ge=0.2, le=2.0)
    target_loss: float = Field(default=0.08, ge=0.0, le=1.0)
    min_throat_ratio: float = Field(default=0.18, ge=0.02, le=0.95)

    @model_validator(mode="after")
    def _validate_vortex_selection(self):
        if self.vortex_law == "generalized":
            if self.vortex_exponent is None:
                raise ValueError(
                    "generalized vortex law requires vortex_exponent"
                )
        elif self.vortex_exponent is not None:
            raise ValueError(
                "vortex_exponent is only valid for generalized vortex law"
            )
        if (
            self.vortex_exponent is not None
            and not float("-inf") < self.vortex_exponent < float("inf")
        ):
            raise ValueError("vortex_exponent must be finite")
        if self.min_solidity >= self.max_solidity:
            raise ValueError("min_solidity must be lower than max_solidity")
        return self

    @property
    def resolved_vortex_exponent(self) -> float:
        if self.vortex_law == "free_vortex":
            return -1.0
        if self.vortex_law == "constant_reaction":
            return 1.0
        assert self.vortex_exponent is not None
        return self.vortex_exponent


class LegacyRadialDistributionConfig(BaseModel):
    """Read-only schema for historical authority-v1 radial artifacts."""

    model_config = ConfigDict(extra="forbid")
    n_sections: int = Field(default=5, ge=3, le=21)
    blade_count: int | None = None
    psi_zweifel: float = Field(default=0.8, ge=0.4, le=1.5)
    chord_method: Literal[
        "constant",
        "pitch_ratio",
        "aero_ratio",
        "zweifel",
        "target_iterative",
    ] = "target_iterative"
    pitch_ratio_exponent: float = Field(default=0.0, ge=0.0, le=1.0)
    target_solidity: float = Field(default=1.35, ge=0.4, le=3.5)
    min_solidity: float = Field(default=0.65, ge=0.2, le=3.0)
    max_solidity: float = Field(default=2.2, ge=0.5, le=5.0)
    max_mach: float = Field(default=0.92, ge=0.2, le=2.0)
    target_loss: float = Field(default=0.08, ge=0.0, le=1.0)
    min_throat_ratio: float = Field(default=0.18, ge=0.02, le=0.95)
    iteration_relaxation: float = Field(default=0.45, ge=0.05, le=1.0)
    max_iterations: int = Field(default=40, ge=1, le=200)


class VortexDistributionEvidence(BaseModel):
    """Resolved stage-level generalized-vortex coefficients and assumptions."""

    model_config = ConfigDict(extra="forbid")
    stage_idx: int = Field(ge=0)
    law: Literal["free_vortex", "constant_reaction", "generalized"]
    exponent: float
    reference_radius: float = Field(gt=0.0)
    cu1_mid: float
    cu2_mid: float
    coefficient_a: float
    coefficient_b: float
    meridional_velocity_model: Literal["mean_line_constant"] = (
        "mean_line_constant"
    )


class SectionDesignParams(BaseModel):
    """Two-dimensional design parameters for one radial section."""

    h_percent: float = Field(ge=0.0, le=1.0)
    radius: float = Field(gt=0.0)
    chord: float = Field(gt=0.0)
    axial_chord: float = Field(gt=0.0)
    pitch: float = Field(gt=0.0)
    stagger: float
    theta_in: float
    theta_out: float
    radius_in: float = Field(gt=0.0)
    radius_out: float = Field(gt=0.0)
    t_max: float = Field(gt=0.0)
    opening: float = Field(gt=0.0)
    zweifel: float | None = None
    solidity: float | None = None
    mach_out: float | None = None
    mach_rel_out: float | None = None
    loading: float | None = None
    reaction: float | None = None
    loss_estimate: float | None = None
    throat_ratio: float | None = None
    iteration_count: int | None = None
    constraint_warnings: list[str] = Field(default_factory=list)


class RadialStackingResult(BaseModel):
    """Complete radial initialization result for one cascade."""

    algorithm_version: Literal[
        "authority_v1",
        "fixed_axial_generalized_v2",
    ] = "authority_v1"
    cascade_idx: int
    cascade_type: str
    blade_count: int | None = Field(default=None, gt=0)
    config: RadialDistributionConfig | LegacyRadialDistributionConfig
    vortex: VortexDistributionEvidence | None = None
    sections: list[SectionDesignParams]

    @model_validator(mode="after")
    def _validate_algorithm_evidence(self):
        if self.algorithm_version == "fixed_axial_generalized_v2":
            if not isinstance(self.config, RadialDistributionConfig):
                raise ValueError(
                    "fixed-axial result requires the current radial config"
                )
            if self.vortex is None:
                raise ValueError(
                    "fixed-axial result requires vortex evidence"
                )
            if self.blade_count is None:
                raise ValueError(
                    "fixed-axial result requires the resolved blade count"
                )
        return self
