"""燃烧室几何可视化用例（PLAN.md Phase 11B）。"""

from __future__ import annotations

from typing import Any

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionVisualizationInput,
)
from engine_agent.engineering.combustion.adapters.outbound.geometry_library import (
    _render_geometry,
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


def _visualization_handler(
    payload: CombustionVisualizationInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="visualization",
        scheme_index=payload.scheme_index,
    )
    try:
        summary = _render_geometry(runtime, payload.geometry_id, run.bundle_dir)
        records = publish_component_run(
            run,
            result_name="combustion_visualization",
            explicit_files={
                "combustor_geometry.png": "combustion_geometry_preview",
                "combustor_geometry.json": "combustion_geometry_scene",
            },
        )
        image_url = artifact_url_for_name(records, "combustor_geometry.png")
        json_url = artifact_url_for_name(records, "combustor_geometry.json")
        return TaskResult(
            TaskStatus.SUCCESS,
            message=f"燃烧室方案 {payload.geometry_id} 已载入工作区。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "geometry_id": payload.geometry_id,
                "visualization_path": image_url,
                "visualization_json_path": json_url,
                "geometry_summary": summary,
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
            message=f"燃烧室几何可视化失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
