"""Adapter contracts for platform-specific characteristic-line execution.

The request objects and protocol keep the formal CFX execution policy behind a
narrow seam so the deterministic search orchestration can be tested without
launching commercial software.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any, Callable, Mapping, MutableMapping, Protocol, runtime_checkable


@dataclass(frozen=True)
class PostProcessRequest:
    """Inputs needed to extract performance data from an existing result file."""

    result_file: str
    pressure: int
    work_dir: str
    post_executable: str
    timeout: int = 600


@dataclass(frozen=True)
class PointSolveRequest:
    """Platform-neutral inputs for one solve-and-post-process operation."""

    case_id: int
    pressure: int
    work_dir: str
    ccl_template: str
    definition_file: str
    initial_result_file: str
    solver_executable: str
    post_executable: str
    partition: int
    angular_velocity: float | None = None
    design_angular_velocity: float = 61000.0
    solve_timeout: int | None = 7200
    post_timeout: int = 600
    stop_event: Any = None
    search_phase: str | None = None
    point_monitor: Any = None


@dataclass(frozen=True)
class PointSolveTemplate:
    """Pressure-independent request fields shared by one search line."""

    case_id: int
    work_dir: str
    ccl_template: str
    definition_file: str
    solver_executable: str
    post_executable: str
    partition: int
    angular_velocity: float | None = None
    design_angular_velocity: float = 61000.0
    solve_timeout: int | None = 7200
    post_timeout: int = 600
    stop_event: Any = None
    point_monitor: Any = None

    def bind(
        self,
        pressure: int,
        initial_result_file: str,
        search_phase: str | None = None,
    ) -> PointSolveRequest:
        return PointSolveRequest(
            case_id=self.case_id,
            pressure=pressure,
            work_dir=self.work_dir,
            ccl_template=self.ccl_template,
            definition_file=self.definition_file,
            initial_result_file=initial_result_file,
            solver_executable=self.solver_executable,
            post_executable=self.post_executable,
            partition=self.partition,
            angular_velocity=self.angular_velocity,
            design_angular_velocity=self.design_angular_velocity,
            solve_timeout=self.solve_timeout,
            post_timeout=self.post_timeout,
            stop_event=self.stop_event,
            search_phase=search_phase,
            point_monitor=self.point_monitor,
        )


@runtime_checkable
class CharacteristicExecutionAdapter(Protocol):
    """Boundary implemented by the formal CFX characteristic execution policy."""

    def post_process(self, request: PostProcessRequest) -> dict[str, Any]:
        """Extract a performance record from an existing result file."""

    def solve_point(self, request: PointSolveRequest) -> dict[str, Any]:
        """Solve and post-process one backpressure point."""


@dataclass(frozen=True)
class SearchCallbacks:
    """Callbacks consumed by the platform-neutral search state machine."""

    solve_point: Callable[[int, str | None], dict[str, Any]]
    record_success: Callable[[int, dict[str, Any]], None]


def build_search_callbacks(
    adapter: CharacteristicExecutionAdapter,
    request_template: PointSolveTemplate,
    *,
    success_results: MutableMapping[int, str],
    success_results_lock: Any,
    select_initial_field: Callable[[int, Mapping[int, str]], str],
    format_pressure: Callable[[int], str],
    initial_field_selected: Callable[[int, str], None] | None = None,
) -> SearchCallbacks:
    """Bind an adapter to a locked initial-field/result-file registry."""

    def solve_point(
        pressure: int,
        search_phase: str | None = None,
    ) -> dict[str, Any]:
        with success_results_lock:
            initial_result = select_initial_field(pressure, success_results)
        if initial_field_selected is not None:
            initial_field_selected(pressure, initial_result)
        return adapter.solve_point(
            request_template.bind(
                pressure,
                initial_result,
                search_phase=search_phase,
            )
        )

    def record_success(pressure: int, _result: dict[str, Any]) -> None:
        pressure_token = format_pressure(pressure)
        result_file = os.path.join(
            request_template.work_dir,
            f"{request_template.case_id}_{pressure_token}.res",
        )
        with success_results_lock:
            success_results[pressure] = result_file

    return SearchCallbacks(solve_point=solve_point, record_success=record_success)


__all__ = [
    "CharacteristicExecutionAdapter",
    "PointSolveRequest",
    "PointSolveTemplate",
    "PostProcessRequest",
    "SearchCallbacks",
    "build_search_callbacks",
]
