"""导出燃烧室库中已有 STEP 几何，不执行参数化生成。"""

import shutil

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.combustion.adapters.outbound.geometry_library import _geometry_source
from engine_agent.tooling.contracts import ExecutionCancelled, TaskResult, TaskStatus


def geometry_handler(payload, context, runtime):
    run = begin_component_run(
        context, component_id="combustion", kind="geometry", scheme_index=payload.scheme_index
    )
    try:
        context.check_cancelled()
        source = _geometry_source(runtime, payload.geometry_id)
        output = run.bundle_dir / source.name
        shutil.copy2(source, output)
        records = publish_component_run(
            run, result_name="combustion_geometry", include_all_files=True
        )
        reference = artifact_url_for_name(records, source.name)
        return TaskResult(
            TaskStatus.SUCCESS,
            message="已导出库中已有燃烧室STEP几何，未生成新参数化方案",
            data={
                "component_id": "combustion",
                "run_id": run.run_id,
                "geometry_id": payload.geometry_id,
                "geometry_reference": reference,
                "source_mode": "geometry_library",
                "solver_started": False,
                "artifacts": artifact_payload(records),
            },
            artifacts={"geometry": reference} if reference else {},
        )
    except ExecutionCancelled as exc:
        fail_component_run(run, exc)
        raise
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR, message=str(exc), data={"error": str(exc), "run_id": run.run_id}
        )
