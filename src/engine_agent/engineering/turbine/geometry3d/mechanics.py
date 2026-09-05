"""Pure engineering estimates derived from validated turbine inputs."""

from __future__ import annotations

import math


def root_centrifugal_stress_mpa(
    *,
    rpm: float,
    density_kg_m3: float,
    mean_diameter_m: float,
    blade_height_m: float,
    root_to_tip_area_ratio: float,
    correction_factor: float = 0.98,
) -> float:
    """Estimate blade-root centrifugal stress using the reference formula."""

    values = {
        "rpm": float(rpm),
        "density_kg_m3": float(density_kg_m3),
        "mean_diameter_m": float(mean_diameter_m),
        "blade_height_m": float(blade_height_m),
        "root_to_tip_area_ratio": float(root_to_tip_area_ratio),
        "correction_factor": float(correction_factor),
    }
    for name, value in values.items():
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
    if values["density_kg_m3"] <= 0.0:
        raise ValueError("density_kg_m3 must be positive")
    if values["mean_diameter_m"] <= 0.0:
        raise ValueError("mean_diameter_m must be positive")
    if values["blade_height_m"] <= 0.0:
        raise ValueError("blade_height_m must be positive")
    if values["root_to_tip_area_ratio"] < 0.0:
        raise ValueError("root_to_tip_area_ratio must be non-negative")
    if values["correction_factor"] <= 0.0:
        raise ValueError("correction_factor must be positive")
    omega = abs(values["rpm"]) * 2.0 * math.pi / 60.0
    stress_pa = (
        values["density_kg_m3"]
        * omega**2
        * values["mean_diameter_m"]
        * values["blade_height_m"]
        * (1.0 + values["root_to_tip_area_ratio"])
        / (4.0 * values["correction_factor"])
    )
    return stress_pa * 1e-6
