"""涡轮性能代理模型评估用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

import json
from pathlib import Path

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineParamsInput,
)
from engine_agent.engineering.turbine.design import predict_performance_from_params
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.runtime import TurbineRuntime, _design_settings
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus
from .source_inputs import parameter_source_metadata


def _evaluation_handler(
    payload: TurbineParamsInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="evaluation",
        metadata=parameter_source_metadata(context, payload),
    )
    try:
        performance = predict_performance_from_params(
            payload.params_66d,
            settings=_design_settings(runtime, seed=42),
        )
        output = run.bundle_dir / "predicted_performance.json"
        output.write_text(
            json.dumps(performance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        records = publish_component_run(
            run,
            result_name="turbine_performance_evaluation",
            explicit_files={"predicted_performance.json": "turbine_performance"},
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message="涡轮性能代理模型评估完成。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "params_66d": payload.params_66d,
                "performance": performance,
                "artifacts": artifact_payload(records),
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮性能评估失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
