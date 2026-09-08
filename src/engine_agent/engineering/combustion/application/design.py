"""燃烧室目标驱动生成式设计用例（PLAN.md Phase 11B）。"""

from __future__ import annotations

from typing import Any

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionDesignInput,
)
from engine_agent.engineering.combustion.adapters.outbound.geometry_library import (
    _render_geometry,
)
from engine_agent.engineering.combustion.common import write_json_atomic
from engine_agent.engineering.combustion.design import (
    DesignTargets,
    choose_geometry_ids,
    export_design,
)
from engine_agent.engineering.combustion.domain.flow_contract import COMPONENT_ID
from engine_agent.engineering.combustion.runtime import CombustionRuntime
from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _design_handler(
    payload: CombustionDesignInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    run = begin_component_run(context, component_id=COMPONENT_ID, kind="design")
    try:
        context.report(
            type="progress",
            stage="combustion_design",
            progress=15,
            message="正在执行燃烧室目标驱动生成式设计",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        targets = DesignTargets(
            efficiency_target=payload.efficiency_target,
            pressure_loss_target_pct=payload.pressure_loss_target_pct,
            temperature_rise_target_k=payload.temperature_rise_target_k,
            air_mass_flow=payload.air_mass_flow_kg_s,
        )
        design_dir = run.bundle_dir / "design"
        geometry_ids = choose_geometry_ids(payload.candidate_count, seed=payload.seed)
        candidates: list[dict[str, Any]] = []
        explicit_files: dict[str, str] = {
            "design/design_batch.json": "combustion_design_batch",
            "combustor_geometry.png": "combustion_geometry_preview",
            "combustor_geometry.json": "combustion_geometry_scene",
        }
        for scheme_index, geometry_id in enumerate(geometry_ids, start=1):
            candidate_dir = design_dir / f"candidate_{scheme_index:02d}"
            design = export_design(
                targets,
                geometry_id=geometry_id,
                output=candidate_dir,
                catalog_path=runtime.paths.geometry_catalog,
            )
            design_params = {
                "main_hole_rows": design["main_hole_rows"],
                "dilution_hole_rows": design["dilution_hole_rows"],
                "cooling_hole_diameter_mm": design["cooling_hole_diameter_mm"],
            }
            candidates.append(
                {
                    "scheme_index": scheme_index,
                    "rank": scheme_index,
                    "selected": scheme_index == 1,
                    "geometry_id": geometry_id,
                    "design_params": design_params,
                }
            )
            relative_dir = f"design/candidate_{scheme_index:02d}"
            explicit_files.update(
                {
                    f"{relative_dir}/design.json": "combustion_design",
                    f"{relative_dir}/{geometry_id}_fluid.x_t": "combustion_fluid_geometry",
                    f"{relative_dir}/{geometry_id}_solid.STEP": "combustion_solid_geometry",
                }
            )
        write_json_atomic(
            design_dir / "design_batch.json",
            {
                "targets": targets.as_json(),
                "seed": payload.seed,
                "candidate_count": len(candidates),
                "candidates": candidates,
            },
        )
        selected = candidates[0]
        geometry_id = str(selected["geometry_id"])
        preview = _render_geometry(runtime, geometry_id, run.bundle_dir)
        records = publish_component_run(
            run,
            result_name="combustion_design",
            explicit_files=explicit_files,
        )
        image_url = artifact_url_for_name(records, "combustor_geometry.png")
        json_url = artifact_url_for_name(records, "combustor_geometry.json")
        message = (
            f"燃烧室目标驱动生成式设计完成，共生成 {len(candidates)} 个候选方案，" "当前为方案1。"
        )
        context.report(
            type="visualization",
            stage="combustion_design_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
            json_path=json_url,
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "geometry_id": geometry_id,
                "targets": targets.as_json(),
                "candidate_count": len(candidates),
                "generated_count": len(candidates),
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": selected["design_params"],
                "visualization_path": image_url,
                "visualization_json_path": json_url,
                "geometry_summary": preview,
                "artifacts": artifact_payload(records),
            },
            artifacts={
                key: value
                for key, value in {"image": image_url, "scene": json_url}.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"燃烧室生成式设计失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
