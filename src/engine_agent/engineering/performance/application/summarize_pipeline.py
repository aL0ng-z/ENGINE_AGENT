"""整机验收摘要发布用例（PLAN.md Phase 11A）。"""

from __future__ import annotations

import json
import shutil

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.performance.adapters.inbound.tool_specs import (
    OverallPipelineSummaryInput,
)
from engine_agent.engineering.performance.adapters.outbound.report_writer import (
    _build_whole_engine_design_report,
)
from engine_agent.engineering.performance.domain.target import COMPONENT_ID
from engine_agent.engineering.performance.runtime import PerformanceRuntime
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus


def _pipeline_summary_handler(
    payload: OverallPipelineSummaryInput,
    context: ExecutionContext,
    runtime: PerformanceRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="pipeline_summary",
        metadata={
            "target_type": "whole_engine",
            "pipeline_version": payload.pipeline_version,
        },
    )
    try:
        document = payload.model_dump(mode="json")
        document["summary_run_id"] = run.run_id
        summary_path = run.bundle_dir / "whole_engine_summary.json"
        summary_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        report_path = run.bundle_dir / "whole_engine_design_report.md"
        report_path.write_text(
            _build_whole_engine_design_report(
                payload,
                summary_run_id=run.run_id,
            ),
            encoding="utf-8",
        )
        shutil.copy2(runtime.image_path, run.bundle_dir / "engine_cutaway.png")
        records = publish_component_run(
            run,
            result_name="whole_engine_pipeline_summary",
            domain_status=payload.pipeline_status,
            explicit_files={
                "whole_engine_summary.json": "whole_engine_pipeline_summary",
                "whole_engine_design_report.md": "whole_engine_design_report",
                "engine_cutaway.png": "overall_engine_image",
            },
        )
        summary_url = artifact_url_for_name(records, "whole_engine_summary.json")
        report_url = artifact_url_for_name(records, "whole_engine_design_report.md")
        image_url = artifact_url_for_name(records, "engine_cutaway.png")
        status = {
            "success": TaskStatus.SUCCESS,
            "partial": TaskStatus.PARTIAL,
            "failed": TaskStatus.ERROR,
        }[payload.pipeline_status]
        message = {
            "success": "整机流程完成，全部部件均形成可用结果。",
            "partial": "整机流程完成，部分部件结果可用并已保留诊断。",
            "failed": "整机流程结束，但没有形成完整可用的部件结果。",
        }[payload.pipeline_status]
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "pipeline_version": payload.pipeline_version,
                "pipeline_status": payload.pipeline_status,
                "summary": document,
                "summary_path": summary_url,
                "design_report_path": report_url,
                "visualization_path": image_url,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "summary": summary_url,
                    "design_report": report_url,
                    "engine_image": image_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"整机汇总失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
