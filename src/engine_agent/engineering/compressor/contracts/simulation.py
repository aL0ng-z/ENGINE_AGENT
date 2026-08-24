"""Infrastructure-neutral ordering rules for compressor simulation workflows."""

from __future__ import annotations

from collections.abc import Sequence

CFD_STAGES = (
    "geometry",
    "mesh_pre",
    "solve",
    "post",
    "cfd_visualization",
)
STRUCTURAL_STAGES = (
    "geometry",
    "structural_solve",
    "structural_visualization",
)


class SimulationTargetError(ValueError):
    """A requested target is outside a declared compressor workflow."""


def stages_through(target: str, stages: Sequence[str]) -> tuple[str, ...]:
    """Return the ordered domain stages required to reach ``target``."""

    if not isinstance(target, str) or not target:
        raise SimulationTargetError("simulation target must be a non-empty string")
    declared = tuple(stages)
    try:
        target_index = declared.index(target)
    except ValueError as exc:
        raise SimulationTargetError(
            f"unknown simulation target {target!r}; expected one of: " + ", ".join(declared)
        ) from exc
    return declared[: target_index + 1]


__all__ = [
    "CFD_STAGES",
    "STRUCTURAL_STAGES",
    "SimulationTargetError",
    "stages_through",
]
