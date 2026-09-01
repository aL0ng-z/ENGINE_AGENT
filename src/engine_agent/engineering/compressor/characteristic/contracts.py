"""Immutable contracts for characteristic-line parameters and execution plans."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from numbers import Real
from typing import Any, Mapping, Sequence

DEFAULT_INITIAL_BACK_PRESSURE = 182496
DEFAULT_PRESSURE_STEP = 5000
DEFAULT_MIN_CHOKE_PRESSURE = 100000
DEFAULT_MAX_STALL_PRESSURE = 250000
DEFAULT_MAX_ITERATIONS = 50
DEFAULT_BINARY_SEARCH_TOLERANCE = 500
DEFAULT_DESIGN_SPEED_RPM = 61000.0
CHARACTERISTIC_CACHE_SCHEMA_VERSION = 1
CHARACTERISTIC_ALGORITHM_VERSION = 1


class CharacteristicValidationError(ValueError):
    """Raised when a characteristic request cannot be normalized safely."""


def _integer(value: Any, *, name: str, positive: bool = False) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not math.isfinite(float(value))
        or int(value) != value
    ):
        raise CharacteristicValidationError(f"{name} 必须是有限整数")
    result = int(value)
    if positive and result <= 0:
        raise CharacteristicValidationError(f"{name} 必须为正整数")
    return result


def _positive_float(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(float(value)):
        raise CharacteristicValidationError(f"{name} 必须是有限正数")
    result = float(value)
    if result <= 0:
        raise CharacteristicValidationError(f"{name} 必须是有限正数")
    return result


def normalize_speed_fractions(
    value: Sequence[float] | str | None,
    *,
    mode: str,
) -> tuple[float, ...]:
    """Parse finite positive speed fractions and de-duplicate in user order."""

    if value is None:
        if mode == "line":
            return (1.0,)
        raise CharacteristicValidationError("map 模式必须明确提供 speed_fractions")

    raw_values: Sequence[Any]
    if isinstance(value, str):
        if not value.strip():
            raise CharacteristicValidationError("speed_fractions 不能为空")
        raw_values = tuple(part.strip() for part in value.split(","))
        if any(not part for part in raw_values):
            raise CharacteristicValidationError("speed_fractions 包含空值")
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        if not value:
            raise CharacteristicValidationError("speed_fractions 不能为空")
        raw_values = value
    else:
        raise CharacteristicValidationError("speed_fractions 必须是数值列表或逗号分隔字符串")

    normalized: list[float] = []
    for item in raw_values:
        if isinstance(item, bool):
            raise CharacteristicValidationError(f"speed_fractions 包含非法转速比例: {item!r}")
        try:
            speed = float(item)
        except (TypeError, ValueError) as exc:
            raise CharacteristicValidationError(
                f"speed_fractions 包含非法转速比例: {item!r}"
            ) from exc
        if not math.isfinite(speed) or speed <= 0:
            raise CharacteristicValidationError(
                f"speed_fractions 中的转速比例必须是有限正数: {item!r}"
            )
        if speed not in normalized:
            normalized.append(speed)
    if not normalized:
        raise CharacteristicValidationError("speed_fractions 不能为空")
    return tuple(normalized)


@dataclass(frozen=True, slots=True)
class CharacteristicParameters:
    """Canonical, validated characteristic request snapshot."""

    mode: str
    speed_fractions: tuple[float, ...]
    design_speed_rpm: float
    initial_back_pressure: int
    pressure_step: int
    min_choke_pressure: int
    max_stall_pressure: int
    max_iterations: int
    binary_search_tolerance: int
    generate_plots: bool

    @classmethod
    def from_inputs(
        cls,
        *,
        mode: str | None = None,
        speed_fractions: Sequence[float] | str | None = None,
        design_speed_rpm: float = DEFAULT_DESIGN_SPEED_RPM,
        initial_back_pressure: int = DEFAULT_INITIAL_BACK_PRESSURE,
        pressure_step: int = DEFAULT_PRESSURE_STEP,
        min_choke_pressure: int = DEFAULT_MIN_CHOKE_PRESSURE,
        max_stall_pressure: int = DEFAULT_MAX_STALL_PRESSURE,
        max_iterations: int = DEFAULT_MAX_ITERATIONS,
        binary_search_tolerance: int = DEFAULT_BINARY_SEARCH_TOLERANCE,
        generate_plots: bool = True,
    ) -> "CharacteristicParameters":
        if mode is None:
            normalized_speeds = normalize_speed_fractions(
                speed_fractions,
                mode="line",
            )
            normalized_mode = "line" if len(normalized_speeds) == 1 else "map"
        else:
            if not isinstance(mode, str) or mode.strip().lower() not in {"line", "map"}:
                raise CharacteristicValidationError("mode 必须是 line 或 map")
            normalized_mode = mode.strip().lower()
            normalized_speeds = normalize_speed_fractions(
                speed_fractions,
                mode=normalized_mode,
            )
        initial = _integer(initial_back_pressure, name="initial_back_pressure")
        minimum = _integer(min_choke_pressure, name="min_choke_pressure")
        maximum = _integer(max_stall_pressure, name="max_stall_pressure")
        step = _integer(pressure_step, name="pressure_step", positive=True)
        iterations = _integer(max_iterations, name="max_iterations", positive=True)
        tolerance = _integer(
            binary_search_tolerance,
            name="binary_search_tolerance",
            positive=True,
        )
        if not minimum < initial < maximum:
            raise CharacteristicValidationError(
                "背压边界必须满足 min_choke_pressure < "
                "initial_back_pressure < max_stall_pressure"
            )
        if not isinstance(generate_plots, bool):
            raise CharacteristicValidationError("generate_plots 必须是布尔值")
        if normalized_mode == "line" and len(normalized_speeds) != 1:
            raise CharacteristicValidationError("line 模式必须且只能提供一个转速比例")
        if normalized_mode == "map" and len(normalized_speeds) < 2:
            raise CharacteristicValidationError("map 模式至少需要两个不同转速比例")
        return cls(
            mode=normalized_mode,
            speed_fractions=normalized_speeds,
            design_speed_rpm=_positive_float(
                design_speed_rpm,
                name="design_speed_rpm",
            ),
            initial_back_pressure=initial,
            pressure_step=step,
            min_choke_pressure=minimum,
            max_stall_pressure=maximum,
            max_iterations=iterations,
            binary_search_tolerance=tolerance,
            generate_plots=generate_plots,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "speed_fractions": list(self.speed_fractions),
            "design_speed_rpm": self.design_speed_rpm,
            "initial_back_pressure": self.initial_back_pressure,
            "pressure_step": self.pressure_step,
            "min_choke_pressure": self.min_choke_pressure,
            "max_stall_pressure": self.max_stall_pressure,
            "max_iterations": self.max_iterations,
            "binary_search_tolerance": self.binary_search_tolerance,
            "generate_plots": self.generate_plots,
        }

    def fingerprint(
        self,
        *,
        source_cfd: Mapping[str, Any] | None = None,
        solver_config: Mapping[str, Any] | None = None,
    ) -> str:
        payload = {
            "schema": "engine-agent-characteristic-input",
            "version": 1,
            "cache_schema": {
                "name": "engine-agent-characteristic-point-cache",
                "version": CHARACTERISTIC_CACHE_SCHEMA_VERSION,
            },
            "algorithm_version": CHARACTERISTIC_ALGORITHM_VERSION,
            "parameters": self.to_dict(),
            "source_cfd": dict(source_cfd or {}),
            "solver_config": dict(solver_config or {}),
        }
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class CharacteristicSpeedPlan:
    speed_index: int
    speed_fraction: float
    rpm: float
    initial_back_pressure: int
    min_choke_pressure: int
    max_stall_pressure: int
    seed_attempt_budget: int
    stall_attempt_budget: int
    stall_bisection_budget: int
    choke_attempt_budget: int
    max_case_budget: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "speed_index": self.speed_index,
            "speed_fraction": self.speed_fraction,
            "rpm": self.rpm,
            "initial_back_pressure": self.initial_back_pressure,
            "min_choke_pressure": self.min_choke_pressure,
            "max_stall_pressure": self.max_stall_pressure,
            "seed_attempt_budget": self.seed_attempt_budget,
            "stall_attempt_budget": self.stall_attempt_budget,
            "stall_bisection_budget": self.stall_bisection_budget,
            "choke_attempt_budget": self.choke_attempt_budget,
            "max_case_budget": self.max_case_budget,
            "max_point_budget": self.max_case_budget,
        }


@dataclass(frozen=True, slots=True)
class CharacteristicExecutionPlan:
    """Immutable pre-solver speed plan with conservative point budgets."""

    lines: tuple[CharacteristicSpeedPlan, ...]
    total_speeds: int
    max_case_budget: int

    @classmethod
    def build(cls, parameters: CharacteristicParameters) -> "CharacteristicExecutionPlan":
        seed_budget = min(
            parameters.max_iterations,
            (
                (parameters.initial_back_pressure - parameters.min_choke_pressure)
                // parameters.pressure_step
            )
            + 1,
        )
        if parameters.pressure_step <= parameters.binary_search_tolerance:
            bisection_budget = 0
        else:
            bisection_budget = min(
                parameters.max_iterations,
                math.ceil(math.log2(parameters.pressure_step / parameters.binary_search_tolerance)),
            )
        lines: list[CharacteristicSpeedPlan] = []
        for index, fraction in enumerate(parameters.speed_fractions, start=1):
            point_budget = seed_budget + parameters.max_iterations + parameters.max_iterations
            lines.append(
                CharacteristicSpeedPlan(
                    speed_index=index,
                    speed_fraction=fraction,
                    rpm=parameters.design_speed_rpm * fraction,
                    initial_back_pressure=parameters.initial_back_pressure,
                    min_choke_pressure=parameters.min_choke_pressure,
                    max_stall_pressure=parameters.max_stall_pressure,
                    seed_attempt_budget=seed_budget,
                    stall_attempt_budget=parameters.max_iterations,
                    stall_bisection_budget=bisection_budget,
                    choke_attempt_budget=parameters.max_iterations,
                    max_case_budget=point_budget,
                )
            )
        return cls(
            lines=tuple(lines),
            total_speeds=len(lines),
            max_case_budget=sum(line.max_case_budget for line in lines),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "engine-agent-characteristic-execution-plan",
            "version": 1,
            "planned_speeds": [line.speed_fraction for line in self.lines],
            "total_speeds": self.total_speeds,
            "max_case_budget": self.max_case_budget,
            "max_point_budget": self.max_case_budget,
            "strategy": {
                "speed_lines": "serial",
                "directions_per_speed": "parallel",
                "back_pressure_points": "adaptive",
                "initial_field": "previous_speed_converged_result",
                "seed_recovery": "decrease_back_pressure",
            },
            "lines": [line.to_dict() for line in self.lines],
        }


__all__ = [
    "CharacteristicExecutionPlan",
    "CharacteristicParameters",
    "CharacteristicSpeedPlan",
    "CharacteristicValidationError",
    "CHARACTERISTIC_ALGORITHM_VERSION",
    "CHARACTERISTIC_CACHE_SCHEMA_VERSION",
    "DEFAULT_BINARY_SEARCH_TOLERANCE",
    "DEFAULT_DESIGN_SPEED_RPM",
    "DEFAULT_INITIAL_BACK_PRESSURE",
    "DEFAULT_MAX_ITERATIONS",
    "DEFAULT_MAX_STALL_PRESSURE",
    "DEFAULT_MIN_CHOKE_PRESSURE",
    "DEFAULT_PRESSURE_STEP",
    "normalize_speed_fractions",
]
