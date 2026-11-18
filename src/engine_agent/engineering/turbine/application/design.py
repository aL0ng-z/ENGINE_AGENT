"""涡轮目标驱动生成式设计用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

import csv
import secrets
from pathlib import Path
from typing import Any

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineDesignInput,
)
from engine_agent.engineering.turbine.design import run_turbine_design_stage
from engine_agent.engineering.turbine.design.parameter_space import (
    load_parameter_space,
    params_by_name,
)
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.runtime import TurbineRuntime, _design_settings
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _read_ranked_design_candidates(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    names = list(load_parameter_space().names)
    candidates: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                rank = int(row["rank"])
                params = [float(row[name]) for name in names]
                performance = {
                    "mass_flow": float(row["mass_flow"]),
                    "expansion_ratio": float(row["expansion_ratio"]),
                    "efficiency": float(row["efficiency"]),
                }
            except (KeyError, TypeError, ValueError):
                continue
            candidates.append(
                {
                    "scheme_index": rank,
                    "rank": rank,
                    "candidate_id": int(row.get("candidate_id") or rank),
                    "design_id": row.get("design_id") or f"turbine_{rank:04d}",
                    "params_66d": params,
                    "design_params": params_by_name(params),
                    "performance": performance,
                    "predicted_performance": performance,
                    "feasible": str(row.get("feasible") or "").strip().lower()
                    in {"1", "true", "yes"},
                    "selected": rank == 1,
                }
            )
    candidates.sort(key=lambda item: int(item["rank"]))
    return candidates


def _design_handler(
    payload: TurbineDesignInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    settings = context.metadata.get("settings") or runtime.settings
    defaults = {
        "candidate_count": settings.turbine_design_candidate_count,
        "batch_size": settings.turbine_design_batch_size,
        "sampling_steps": settings.turbine_design_sampling_steps,
    }
    payload = payload.model_copy(update={
        key: value for key, value in defaults.items() if key not in payload.model_fields_set
    })
    if "seed" not in payload.model_fields_set:
        payload = payload.model_copy(update={"seed": secrets.randbits(32)})
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="design",
        metadata={"generation_seed": payload.seed},
    )
    try:
        context.report(
            type="progress",
            stage="turbine_design",
            progress=10,
            message="正在执行涡轮 66 维目标驱动生成式设计",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        result = run_turbine_design_stage(
            target=payload.target(),
            output_dir=run.bundle_dir / "design",
            settings=_design_settings(
                runtime,
                seed=payload.seed,
                candidate_count=payload.candidate_count,
                batch_size=payload.batch_size,
                sampling_steps=payload.sampling_steps,
            ),
            run_ranking=True,
        )
        if not result.success:
            raise RuntimeError(result.message)
        # Publishing atomically relocates the work bundle into the managed
        # result directory.  Read the ranked table while its stage path is
        # still valid so all generated candidates reach the agent and Web UI.
        candidates = _read_ranked_design_candidates(result.ranked_top_k_csv)
        records = publish_component_run(
            run,
            result_name="turbine_design",
            include_all_files=True,
            result_metadata={"generation_seed": payload.seed},
        )
        message = f"涡轮目标驱动生成式设计完成，已从 {result.generated_count} 个候选中选定方案。"
        context.report(
            type="progress",
            stage="turbine_design_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": payload.target(),
                "params_66d": result.selected_params_66d,
                "design_params": params_by_name(result.selected_params_66d),
                "performance": result.predicted_performance,
                "predicted_performance": result.predicted_performance,
                "generated_count": result.generated_count,
                "candidate_count": len(candidates),
                "_config": {
                    "candidate_count": payload.candidate_count,
                    "batch_size": max(payload.batch_size, payload.candidate_count),
                    "sampling_steps": payload.sampling_steps,
                    "seed": payload.seed,
                },
                "candidates": candidates,
                "selected_scheme_index": 1,
                "active_design_ref": {
                    "component_id": COMPONENT_ID,
                    "source_run_id": run.run_id,
                    "run_id": run.run_id,
                    "scheme_index": 1,
                    **({"candidate_id": candidates[0]["candidate_id"]} if candidates else {}),
                },
                "warnings": result.warnings,
                "artifacts": artifact_payload(records),
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮生成式设计失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
