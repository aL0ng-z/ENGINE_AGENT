"""WP100 map based weakly coupled whole-engine off-design calculation."""

from __future__ import annotations
from engine_agent.core.provenance import source_metadata

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .model_adapter import (
    WP100_WEAK_COUPLING_PROFILE,
    extract_compressor_inlet_mass_flow,
    extract_performance,
    result_error_total,
    run_offdesign_point,
    write_csv_rows,
    write_json,
)

WeakCouplingRunner = Callable[..., tuple[Any, Any, bool]]


@dataclass(frozen=True, slots=True)
class WeakCouplingOutputs:
    status: str
    converged: bool
    condition: tuple[float, float, float]
    control_steps: int
    performance: Mapping[str, float]
    compressor_inlet_mass_flow_kg_s: float | None
    error_total: float | None
    profile: Mapping[str, Any]
    summary_csv: Path
    result_json: Path
    history_json: Path

    @property
    def results_usable(self) -> bool:
        return self.status == "success"

    def as_dict(self) -> dict[str, Any]:
        altitude, mach, shaft_speed = self.condition
        return {
            "status": self.status,
            "converged": self.converged,
            "results_usable": self.results_usable,
            "condition": {
                "altitude_m": altitude,
                "mach": mach,
                "shaft_speed_rpm": shaft_speed,
            },
            "control_steps": self.control_steps,
            "performance": dict(self.performance),
            "compressor_inlet_mass_flow_kg_s": self.compressor_inlet_mass_flow_kg_s,
            "error_total": self.error_total,
            "profile": dict(self.profile),
            "summary_csv": str(self.summary_csv),
            "result_json": str(self.result_json),
            "history_json": str(self.history_json),
        }


def calculate_wp100_weak_coupling(
    design_result: Mapping[str, Any],
    condition: Sequence[float],
    output_dir: str | Path,
    *,
    control_steps: int = 5,
    runner: WeakCouplingRunner = run_offdesign_point,
) -> WeakCouplingOutputs:
    """Run one real 0D off-design point with the two packaged WP100 maps."""

    if (
        not isinstance(design_result, Mapping)
        or not {
            "ref_params",
            "ind_vars",
        }
        <= design_result.keys()
    ):
        raise ValueError("design_result must contain ref_params and ind_vars")
    normalized_condition = _condition(condition)
    normalized_steps = _non_negative_integer(control_steps, "control_steps")
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    result, history, converged = runner(
        dict(design_result),
        normalized_condition,
        control_steps=normalized_steps,
        quiet=True,
        profile=WP100_WEAK_COUPLING_PROFILE,
    )
    performance: dict[str, float] = {}
    mass_flow: float | None = None
    if result is not None:
        performance = extract_performance(result)
        mass_flow = extract_compressor_inlet_mass_flow(result)
    error_total = result_error_total(result)
    usable = bool(converged and performance and mass_flow is not None and error_total is not None)
    status = "success" if usable else "not_converged"

    profile = WP100_WEAK_COUPLING_PROFILE.as_dict()
    result_json = write_json(
        root / "weak_coupling_result.json",
        {
            "schema": "engine-agent-weak-coupling-v1",
            **source_metadata(
                "reduced_order_model",
                reference={"name": "WP100 0D model", "maps": ["CompMap_WP100", "TurbMap_WP100"]},
            ),
            "status": status,
            "converged": bool(converged),
            "condition": {
                "altitude_m": normalized_condition[0],
                "mach": normalized_condition[1],
                "shaft_speed_rpm": normalized_condition[2],
            },
            "control_steps": normalized_steps,
            "profile": profile,
            "performance": performance,
            "compressor_inlet_mass_flow_kg_s": mass_flow,
            "error_total": error_total,
            "raw_result": result,
        },
    )
    history_json = write_json(
        root / "weak_coupling_history.json",
        {
            "schema": "engine-agent-weak-coupling-history-v1",
            "converged": bool(converged),
            "history": history,
        },
    )
    summary_csv = write_csv_rows(
        root / "weak_coupling_summary.csv",
        (
            "altitude_m",
            "mach",
            "shaft_speed_rpm",
            "control_steps",
            "status",
            "converged",
            "compressor_inlet_mass_flow_kg_s",
            "ExpanRatio_Turb",
            "Actual_Thrust",
            "SFC",
            "Thrust_Specific",
            "error_total",
            "compressor_map_name",
            "turbine_map_name",
        ),
        [
            {
                "altitude_m": normalized_condition[0],
                "mach": normalized_condition[1],
                "shaft_speed_rpm": normalized_condition[2],
                "control_steps": normalized_steps,
                "status": status,
                "converged": str(bool(converged)).lower(),
                "compressor_inlet_mass_flow_kg_s": mass_flow,
                **performance,
                "error_total": error_total,
                "compressor_map_name": profile["compressor_map_name"],
                "turbine_map_name": profile["turbine_map_name"],
            }
        ],
    )
    return WeakCouplingOutputs(
        status=status,
        converged=bool(converged),
        condition=normalized_condition,
        control_steps=normalized_steps,
        performance=performance,
        compressor_inlet_mass_flow_kg_s=mass_flow,
        error_total=error_total,
        profile=profile,
        summary_csv=summary_csv,
        result_json=result_json,
        history_json=history_json,
    )


def _condition(value: Sequence[float]) -> tuple[float, float, float]:
    if len(value) != 3:
        raise ValueError("condition must contain altitude, Mach and shaft speed")
    altitude = _finite(value[0], "altitude_m")
    mach = _finite(value[1], "mach")
    shaft_speed = _finite(value[2], "shaft_speed_rpm")
    if altitude < 0.0 or mach < 0.0 or shaft_speed <= 0.0:
        raise ValueError("weak-coupling condition is outside the physical contract")
    return altitude, mach, shaft_speed


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _non_negative_integer(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a non-negative integer")
    try:
        parsed = int(value)
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a non-negative integer") from exc
    if not math.isfinite(numeric) or parsed != numeric or parsed < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return parsed


__all__ = ["WeakCouplingOutputs", "calculate_wp100_weak_coupling"]
