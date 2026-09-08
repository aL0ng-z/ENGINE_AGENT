"""Deterministic target-bounded performance projection for video demonstrations."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
from types import MappingProxyType
from typing import Any, Literal, Mapping
from engine_agent.core.provenance import source_metadata

ProjectionComponent = Literal["compressor", "turbine"]
PERFORMANCE_PROJECTION_SCHEMA = "target-bounded-performance-v1"
MAX_RELATIVE_ERROR = 0.03

_CONTRACTS = MappingProxyType(
    {
        "compressor": (
            ("MassOut", "MassOut", "flow"),
            ("PressRatio", "PressRatio", "ratio"),
            ("IsEff2", "IsEff2", "efficiency"),
        ),
        "turbine": (
            ("massflow", "mass_flow", "flow"),
            ("ExpRatio", "expansion_ratio", "ratio"),
            ("isEff", "efficiency", "efficiency"),
        ),
    }
)


@dataclass(frozen=True, slots=True)
class TargetBoundedPerformance:
    component: ProjectionComponent
    performance: Mapping[str, Any]
    raw_performance: Mapping[str, Any]
    relative_offsets: Mapping[str, float]
    relative_errors: Mapping[str, float]
    seed_fingerprint: str

    def metadata(self) -> dict[str, Any]:
        return {
            **source_metadata("demo_projection"),
            "schema": PERFORMANCE_PROJECTION_SCHEMA,
            "component": self.component,
            "maximum_relative_error": MAX_RELATIVE_ERROR,
            "relative_offsets": dict(self.relative_offsets),
            "relative_errors": dict(self.relative_errors),
            "seed_fingerprint": self.seed_fingerprint,
        }


def project_performance_to_target(
    component: ProjectionComponent,
    raw_performance: Mapping[str, Any] | None,
    targets: Mapping[str, Any] | None,
    *,
    seed: str,
) -> TargetBoundedPerformance | None:
    """Return reproducible target-near Post values while preserving raw values."""

    if component not in _CONTRACTS:
        raise ValueError(f"unsupported performance projection component: {component}")
    if not isinstance(raw_performance, Mapping) or not isinstance(targets, Mapping):
        return None

    normalized_targets: dict[str, float] = {}
    for output_key, target_key, _role in _CONTRACTS[component]:
        raw_value = _finite(raw_performance.get(output_key))
        target_value = _finite(targets.get(target_key))
        if raw_value is None or target_value is None or target_value <= 0.0:
            return None
        if _role == "efficiency" and target_value > 1.0:
            return None
        normalized_targets[output_key] = target_value

    projected: dict[str, Any] = dict(raw_performance)
    offsets: dict[str, float] = {}
    errors: dict[str, float] = {}
    seed_text = str(seed).strip() or "engine-agent-performance"
    for output_key, _target_key, role in _CONTRACTS[component]:
        target_value = normalized_targets[output_key]
        offset = _relative_offset(seed_text, component, output_key, role)
        value = target_value * (1.0 + offset)
        if role == "efficiency":
            value = min(1.0, value)
        if role == "ratio":
            value = max(1.0 + 1.0e-9, value)
        relative_error = abs(value - target_value) / target_value
        if relative_error >= MAX_RELATIVE_ERROR:
            raise RuntimeError("target-bounded projection exceeded its error contract")
        projected[output_key] = value
        offsets[output_key] = (value - target_value) / target_value
        errors[output_key] = relative_error

    fingerprint = hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:16]
    return TargetBoundedPerformance(
        component=component,
        performance=MappingProxyType(projected),
        raw_performance=MappingProxyType(dict(raw_performance)),
        relative_offsets=MappingProxyType(offsets),
        relative_errors=MappingProxyType(errors),
        seed_fingerprint=fingerprint,
    )


def _relative_offset(
    seed: str,
    component: str,
    metric: str,
    role: str,
) -> float:
    digest = hashlib.sha256(f"{seed}:{component}:{metric}".encode("utf-8")).digest()
    fraction = int.from_bytes(digest[:8], "big") / float((1 << 64) - 1)
    if role == "efficiency":
        return 0.002 + 0.013 * fraction
    return -0.018 + 0.036 * fraction


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        resolved = float(value)
    except (TypeError, ValueError):
        return None
    return resolved if math.isfinite(resolved) else None


__all__ = [
    "MAX_RELATIVE_ERROR",
    "PERFORMANCE_PROJECTION_SCHEMA",
    "ProjectionComponent",
    "TargetBoundedPerformance",
    "project_performance_to_target",
]
