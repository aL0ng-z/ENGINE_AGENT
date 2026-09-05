"""Explicit radial-stacking to two-dimensional design adapter."""

from __future__ import annotations

import math

from engine_agent.engineering.turbine.design1d.radial_contracts import RadialStackingResult

from .schems import DesignInput2D


def design_input_2d_from_radial_section(
    base_design: DesignInput2D,
    radial_stacking: RadialStackingResult,
    section_idx: int,
) -> DesignInput2D:
    """Apply only formal radial fields while preserving authored 2D shape state."""

    if section_idx < 0 or section_idx >= len(radial_stacking.sections):
        raise IndexError(
            f"section_idx {section_idx} is out of range for "
            f"{len(radial_stacking.sections)} radial sections"
        )
    section = radial_stacking.sections[section_idx]
    updated = base_design.model_copy(deep=True)
    updated.chord = section.chord
    updated.axial_chord = section.axial_chord
    updated.open = section.opening
    updated.stagger = math.degrees(section.stagger)
    updated.theta_in = math.degrees(section.theta_in)
    updated.theta_out = math.degrees(section.theta_out)
    updated.radius_in = section.radius_in
    updated.radius_out = section.radius_out
    updated.pitch = section.pitch
    updated.radius = section.radius
    blade_count = radial_stacking.blade_count
    if blade_count is None:
        blade_count = getattr(radial_stacking.config, "blade_count", None)
    updated.blade_count = blade_count
    return DesignInput2D.model_validate(
        updated.model_dump(mode="python", exclude_none=True)
    )
