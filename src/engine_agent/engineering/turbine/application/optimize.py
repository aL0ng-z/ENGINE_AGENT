"""涡轮 66 维方案优化用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

from typing import Any

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineOptimizationInput,
)
from engine_agent.engineering.turbine.design import predict_performance_from_params, PerformancePredictor
from engine_agent.engineering.turbine.design.contracts import TurbineDesignResult
from engine_agent.engineering.turbine.design.parameter_space import params_by_name
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.optimization import run_turbine_optimization_stage
from engine_agent.engineering.turbine.runtime import (
    TurbineRuntime,
    _design_settings,
    _optimization_settings,
)
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus
from .source_inputs import parameter_source_metadata


def _optimization_handler(
    payload: TurbineOptimizationInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="optimization",
        metadata=parameter_source_metadata(context, payload),
    )
    try:
        target = payload.target()
        design_settings = _design_settings(runtime, seed=payload.seed)
        predictor = PerformancePredictor(model_dir=design_settings.model_dir, device=design_settings.device)
        initial_prediction = predict_performance_from_params(
            payload.params_66d,
            settings=design_settings,
            predictor=predictor,
        )
        design = TurbineDesignResult(
            status="success",
            selected_params_66d=payload.params_66d,
            predicted_performance=dict(initial_prediction),
        )
        result = run_turbine_optimization_stage(
            design_result=design,
            target=target,
            output_dir=run.bundle_dir / "optimization",
            settings=_optimization_settings(
                runtime,
                seed=payload.seed,
                algorithm=payload.algorithm,
                population_size=payload.population_size,
                generations=payload.generations,
                relative_error_tolerance=payload.relative_error_tolerance,
            ),
            efficiency_tolerance=payload.relative_error_tolerance,
            predictor=predictor,
        )
        if not result.success:
            raise RuntimeError(result.message)
        records = publish_component_run(
            run,
            result_name="turbine_optimization",
            include_all_files=True,
        )
        plot_url = artifact_url_for_name(records, "optimization_convergence.png")
        return TaskResult(
            TaskStatus.SUCCESS,
            message=f"涡轮 {payload.algorithm.upper()} 优化完成。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": target,
                "params_66d": result.selected_params_66d,
                "active_design_ref": {
                    "component_id": COMPONENT_ID,
                    "source_run_id": run.run_id,
                    "run_id": run.run_id,
                    "candidate_id": 1,
                    "scheme_index": 1,
                },
                "design_params": params_by_name(result.selected_params_66d),
                "performance": result.predicted_performance,
                "visualization_path": plot_url,
                "warnings": result.warnings,
                "artifacts": artifact_payload(records),
            },
            artifacts={"convergence": plot_url} if plot_url else {},
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮优化失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
