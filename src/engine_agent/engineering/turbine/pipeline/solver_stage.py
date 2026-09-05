"""Pipeline-facing adapter for the local CFX Solver stage."""

from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.turbine.cfd.solver import run_solver_stage as _run_solver_stage
from engine_agent.engineering.turbine.cfd.solver_contracts import SolverStageRequest, SolverStageResult
from engine_agent.engineering.turbine.config import PipelineSettings
from engine_agent.engineering.turbine.context import RunContext
from engine_agent.engineering.turbine.log import RunLogger


def run_solver_stage(
    run_dir: str | Path,
    *,
    settings: PipelineSettings | None = None,
    case_ids: tuple[str, ...] = (),
    retry_failed: bool = False,
) -> SolverStageResult:
    """Run or resume local Solver attempts for successful CFX-Pre cases."""

    active = settings or PipelineSettings()
    if active.cfx_solver_executable is None:
        raise ValueError(
            "CFX Solver executable is not configured; set "
            "ENGINE_AGENT_TURBINE_CFX_SOLVER_EXECUTABLE"
        )
    context = RunContext.resolve(run_dir, settings=active, create=False)
    root = Path(context.root).resolve()
    with RunLogger(context).timed_stage("solver") as outcome:
        result = _run_solver_stage(
            SolverStageRequest(
                executable=active.cfx_solver_executable,
                cfx_stop_executable=active.cfx_stop_executable,
                run_root=root,
                source_manifest=(
                    root / "cfd" / "pre" / "cfx_stage_manifest.json"
                ),
                case_ids=case_ids,
                retry_failed=retry_failed,
                worker_count=active.solver_worker_count,
                partition_count=active.solver_partitions,
                timeout_seconds=active.solver_timeout_seconds,
            )
        )
        outcome.status = result.manifest.status
        return result


__all__ = ["run_solver_stage"]
