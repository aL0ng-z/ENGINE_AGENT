"""Run CFD-Post from the local Solver manifest and publish final tables."""

from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.turbine.config import PipelineSettings
from engine_agent.engineering.turbine.context import RunContext
from engine_agent.engineering.turbine.cfd.solver_contracts import load_solver_stage_manifest
from engine_agent.engineering.turbine.log import RunLogger
from engine_agent.engineering.turbine.postprocess import (
    PostprocessBatchRequest,
    PostprocessBatchResult,
    postprocess_inputs_from_solver_manifest,
    run_postprocess_batch,
)

from .results import (
    CORE_RESULT_NAMES,
    P001_RESULT_NAMES,
    publish_pipeline_results,
)
from .resources import ResourceBundle, load_resource_bundle


def run_postprocess_stage(
    run_root: str | Path,
    *,
    settings: PipelineSettings | None = None,
    resources: ResourceBundle | None = None,
    cfdpost_executable: str | Path | None = None,
    state_file: str | Path | None = None,
    worker_count: int | None = None,
    timeout_seconds: float | None = None,
    retry_failed: bool = False,
    solver_manifest_path: str | Path | None = None,
) -> PostprocessBatchResult:
    """Run or resume P001 for completed local Solver cases."""

    resolved_settings = settings or PipelineSettings()
    context = RunContext.resolve(
        run_root,
        settings=resolved_settings,
        create=False,
    )
    with RunLogger(context).timed_stage("postprocess") as outcome:
        result = _execute_postprocess_stage(
            context.root,
            settings=resolved_settings,
            resources=resources,
            cfdpost_executable=cfdpost_executable,
            state_file=state_file,
            worker_count=worker_count,
            timeout_seconds=timeout_seconds,
            retry_failed=retry_failed,
            solver_manifest_path=solver_manifest_path,
        )
        outcome.status = (
            "completed"
            if all(item.status == "success" for item in result.case_manifests)
            else "partial"
        )
        return result


def _execute_postprocess_stage(
    root: Path,
    *,
    settings: PipelineSettings,
    resources: ResourceBundle | None,
    cfdpost_executable: str | Path | None,
    state_file: str | Path | None,
    worker_count: int | None,
    timeout_seconds: float | None,
    retry_failed: bool,
    solver_manifest_path: str | Path | None,
) -> PostprocessBatchResult:
    bundle = resources or load_resource_bundle(settings=settings)
    executable = (
        Path(cfdpost_executable).expanduser().resolve()
        if cfdpost_executable is not None
        else settings.cfdpost_executable
    )
    if executable is None:
        raise ValueError("CFD-Post executable is not configured")
    template = (
        Path(state_file).expanduser().resolve()
        if state_file is not None
        else bundle.cfdpost_template
    )
    active_worker_count = (
        settings.postprocess_worker_count if worker_count is None else worker_count
    )
    active_timeout = (
        settings.postprocess_timeout_seconds
        if timeout_seconds is None
        else timeout_seconds
    )
    if solver_manifest_path is None:
        manifest_path = root / "cfd" / "solve" / "solver_stage_manifest.json"
    else:
        candidate = Path(solver_manifest_path).expanduser()
        manifest_path = (
            candidate if candidate.is_absolute() else root / candidate
        ).resolve()
    solver_manifest = load_solver_stage_manifest(manifest_path)
    inputs = postprocess_inputs_from_solver_manifest(root, solver_manifest)
    if not inputs:
        raise ValueError("Solver stage has no completed cases for CFD-Post")
    result = run_postprocess_batch(
        PostprocessBatchRequest(
            run_root=root,
            output_root=root / "cfd" / "post",
            state_file=template,
            cfdpost_executable=executable,
            worker_count=active_worker_count,
            timeout_seconds=active_timeout,
            expected_metric_count=len(P001_RESULT_NAMES),
            expected_metric_names=P001_RESULT_NAMES,
            required_metric_names=CORE_RESULT_NAMES,
            retry_failed=retry_failed,
        ),
        inputs,
    )
    if result.metric_names != P001_RESULT_NAMES:
        raise ValueError("P001 result names or order differ from the fixed template")
    for manifest in result.case_manifests:
        if manifest.status == "success" and len(manifest.metrics) != len(
            P001_RESULT_NAMES
        ):
            raise ValueError(f"P001 metric count differs for {manifest.case_id}")
    publish_pipeline_results(root, solver_manifest, result)
    return result


__all__ = ["run_postprocess_stage"]
