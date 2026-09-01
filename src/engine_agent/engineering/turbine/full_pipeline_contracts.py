"""Aggregate result contracts for the formal turbine pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .cfd.convergence import TurbineCfdConvergenceAssessment
from .cfd.target import TurbineCfdTargetAssessment
from .design import TurbineDesignResult
from .optimization import TurbineOptimizationResult
from .pipeline.contracts import TurbineCfdCondition


@dataclass(slots=True)
class TurbineConditionResult:
    """Execution and numerical acceptance for one turbine CFD condition."""

    condition: TurbineCfdCondition
    cfx_pre: Any | None = None
    solver: Any | None = None
    postprocess: Any | None = None
    terminal_evidence: Any | None = None
    performance: dict[str, float] = field(default_factory=dict)
    monitor_records: list[dict[str, Any]] = field(default_factory=list)
    convergence_assessment: TurbineCfdConvergenceAssessment | None = None
    target_assessment: TurbineCfdTargetAssessment | None = None
    accepted: bool = False
    rejection_reason: str | None = None
    execution_status: str = "pending"
    message: str = ""
    initial_field: Any | None = None


@dataclass(slots=True)
class TurbinePipelineResult:
    """Complete result of one target-driven turbine pipeline run."""

    status: str
    message: str = ""
    run_dir: Path | None = None
    target: dict[str, float] = field(default_factory=dict)
    design: TurbineDesignResult | None = None
    optimization: TurbineOptimizationResult | None = None
    selected_params_66d: list[float] = field(default_factory=list)
    selected_parameters_csv: Path | None = None
    predicted_performance: dict[str, float] | None = None
    geometry: Any | None = None
    mesh: Any | None = None
    cfx_pre: Any | None = None
    cfd_design_point: TurbineConditionResult | None = None
    conditions: list[TurbineConditionResult] = field(default_factory=list)
    postprocess: list[Any] = field(default_factory=list)
    condition_status_csv: Path | None = None
    characteristic_csv: Path | None = None
    characteristic_png: Path | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.status == "success"


__all__ = ["TurbineConditionResult", "TurbinePipelineResult"]
