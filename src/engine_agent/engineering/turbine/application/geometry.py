"""涡轮参数化几何与全周可视化用例（PLAN.md Phase 11C）。"""

from __future__ import annotations

from typing import Any
from pathlib import Path
import json
import shutil

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineGeometryInput,
    TurbineVisualizationInput,
)
from engine_agent.engineering.turbine.adapters.outbound.geometry_library import (
    _find_geomturbo,
    _write_design_table,
)
from engine_agent.engineering.turbine.design.parameter_space import params_by_name
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.geometry_preview import (
    render_turbine_diagnostics,
    render_turbine_preview,
)
from engine_agent.engineering.turbine.pipeline import run_geometry_stage
from engine_agent.engineering.turbine.runtime import TurbineRuntime, _pipeline_settings
from engine_agent.tooling.contracts import (
    ExecutionContext,
    ExecutionCancelled,
    TaskResult,
    TaskStatus,
)
from engine_agent.engineering.geometry_references import resolve_geometry_reference
from .source_inputs import parameter_source_metadata


def _quality_summary(path: Path) -> dict[str, Any] | None:
    """从同次几何的报告提取可交接事实，不推断未执行的三维/网格检查。"""
    if not path.is_file():
        return None
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    sections = report["sections"]
    checks = [check for section in sections for check in section["checks"]]
    return {
        "scope": "profile_2d",
        "status": report["status"],
        "section_count": len(sections),
        "passed_checks": sum(check["passed"] is True for check in checks),
        "total_checks": len(checks),
        "failed_rules": sorted({check["rule_key"] for check in checks if not check["passed"]}),
    }


def _published_quality(summary, records):
    reference = artifact_url_for_name(records, "quality_2d.json")
    if summary is not None:
        summary = {**summary, "report_artifact_id": reference.rsplit("/", 1)[-1] if reference else None}
    return summary, reference


def _geometry_handler(
    payload: TurbineGeometryInput | TurbineVisualizationInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
    *,
    kind: str,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind=kind,
        scheme_index=payload.scheme_index,
        metadata=parameter_source_metadata(context, payload),
    )
    try:
        if kind == "visualization":
            context.report(
                type="visualization",
                stage="visualization_start",
                progress=0,
                message="开始生成完整两排涡轮全周几何可视化",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                generation_id=run.run_id,
            )
        context.check_cancelled()
        if kind == "geometry":
            table = _write_design_table(
                run.bundle_dir / "geometry" / "input" / "design_table.csv",
                payload.params_66d,
                payload.target(),
            )
            result = run_geometry_stage(
                table,
                run.bundle_dir,
                settings=_pipeline_settings(runtime, run.bundle_dir.parent),
                run_id=run.bundle_dir.name,
            )
            quality = _quality_summary(run.bundle_dir / "geometry" / "quality_2d.json")
            if len(result.downstream_case_ids) != 1:
                records = publish_component_run(
                    run, result_name="turbine_geometry", domain_status="error", include_all_files=True
                )
                quality, quality_reference = _published_quality(quality, records)
                return TaskResult(
                    TaskStatus.ERROR,
                    message="涡轮参数化几何未通过质量门控",
                    data={
                        "component_id": COMPONENT_ID, "run_id": run.run_id,
                        "quality_summary": quality, "artifacts": artifact_payload(records),
                        "solver_started": False,
                    },
                    artifacts={"quality_report": quality_reference} if quality_reference else {},
                )
            geomturbo = _find_geomturbo(run.bundle_dir)
            records = publish_component_run(
                run, result_name="turbine_geometry", include_all_files=True
            )
            reference = artifact_url_for_name(records, Path(geomturbo).name)
            quality, quality_reference = _published_quality(quality, records)
            return TaskResult(
                TaskStatus.SUCCESS,
                message="涡轮几何已生成，尚未绘图或求解",
                data={
                    "component_id": COMPONENT_ID,
                    "run_id": run.run_id,
                    "params_66d": payload.params_66d,
                    "target": payload.target(),
                    "geometry_reference": reference,
                    "quality_summary": quality,
                    "selected_scheme_index": payload.scheme_index,
                    "artifacts": artifact_payload(records),
                    "solver_started": False,
                },
                artifacts={
                    key: value for key, value in {
                        "geometry": reference, "quality_report": quality_reference
                    }.items() if value
                },
            )
        geomturbo = resolve_geometry_reference(
            payload.geometry_reference, context, component=COMPONENT_ID
        )
        quality_path = geomturbo.parent / "quality_2d.json"
        quality = _quality_summary(quality_path)
        if quality is not None:
            shutil.copy2(quality_path, run.bundle_dir / "quality_2d.json")
        if not payload.geometry_reference.startswith("/api/artifacts/"):
            shutil.copy2(geomturbo, run.bundle_dir / geomturbo.name)
        diagnostic_summary = render_turbine_diagnostics(
            geomturbo,
            run.bundle_dir / "turbine_2d_sections_meridional.png",
        )
        summary = render_turbine_preview(
            geomturbo,
            run.bundle_dir / "turbine_geometry.png",
            run.bundle_dir / "turbine_geometry.json",
        )
        summary["section_view"] = diagnostic_summary
        records = publish_component_run(
            run,
            result_name="turbine_geometry",
            include_all_files=True,
        )
        diagnostic_image_url = artifact_url_for_name(records, "turbine_2d_sections_meridional.png")
        image_url = artifact_url_for_name(records, "turbine_geometry.png")
        json_url = artifact_url_for_name(records, "turbine_geometry.json")
        quality, quality_reference = _published_quality(quality, records)
        context.report(
            type="visualization",
            stage="visualization_image",
            progress=50,
            message="涡轮真实二维叶型截面与完整子午面已生成。",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=diagnostic_image_url,
            json_path="",
            label=f"方案{payload.scheme_index}：二维叶型截面与子午面",
            scheme_index=payload.scheme_index,
            version=1,
            generation_id=run.run_id,
        )
        message = "完整两排涡轮全周几何已生成并加载到工作区。"
        context.report(
            type="visualization",
            stage="visualization_image",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
            json_path=json_url,
            label=f"方案{payload.scheme_index}：完整两排涡轮三维造型",
            scheme_index=payload.scheme_index,
            version=1,
            generation_id=run.run_id,
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "geometry_reference": (
                    payload.geometry_reference
                    if payload.geometry_reference.startswith("/api/artifacts/")
                    else artifact_url_for_name(records, geomturbo.name)
                ),
                "solver_started": False,
                "selected_scheme_index": payload.scheme_index,
                "visualization_path": image_url,
                "visualization_json_path": json_url,
                "diagnostic_visualization_path": diagnostic_image_url,
                "visualization_all_schemes": [
                    {
                        "scheme": payload.scheme_index,
                        "type": "visualization",
                        "view": "section_meridional_2d",
                        "label": (f"方案{payload.scheme_index}：二维叶型截面与子午面"),
                        "image_path": diagnostic_image_url,
                        "json_path": "",
                        "run_id": run.run_id,
                    },
                    {
                        "scheme": payload.scheme_index,
                        "type": "visualization",
                        "view": "full_annulus_3d",
                        "label": (f"方案{payload.scheme_index}：完整两排涡轮三维造型"),
                        "image_path": image_url,
                        "json_path": json_url,
                        "run_id": run.run_id,
                    },
                ],
                "geometry_summary": summary,
                "quality_summary": quality,
                "artifacts": artifact_payload(records),
            },
            artifacts={
                key: value
                for key, value in {
                    "image": image_url, "scene": json_url, "quality_report": quality_reference
                }.items()
                if value
            },
        )
    except ExecutionCancelled as exc:
        fail_component_run(run, exc)
        raise
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮几何生成失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
