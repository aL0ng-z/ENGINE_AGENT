"""Build C002 CFX/DEF cases from successful local meshes."""

from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.turbine.config import PipelineSettings
from engine_agent.engineering.turbine.context import RunContext
from engine_agent.engineering.turbine.cfd.cfx_profile import build_cfx_profile
from engine_agent.engineering.turbine.cfd.cfx_stage import run_cfx_stage as run_cfd_cfx_stage
from engine_agent.engineering.turbine.cfd.cfx_stage_contracts import (
    CFXStageRequest,
    CFXStageResult,
)
from engine_agent.engineering.turbine.cfd.mesh_stage_contracts import load_mesh_stage_manifest

from engine_agent.engineering.turbine.log import RunLogger

from .contracts import CFXOperatingCondition
from .io import atomic_write_json
from .resources import ResourceBundle, load_resource_bundle


def load_operating_condition(
    value: str | Path | CFXOperatingCondition | None,
) -> CFXOperatingCondition:
    if value is None:
        return CFXOperatingCondition()
    if isinstance(value, CFXOperatingCondition):
        return value
    return CFXOperatingCondition.model_validate_json(
        Path(value).expanduser().resolve().read_text(encoding="utf-8-sig")
    )


def run_cfx_pre_stage(
    run_dir: str | Path,
    *,
    operating_condition: str | Path | CFXOperatingCondition | None = None,
    settings: PipelineSettings | None = None,
    resources: ResourceBundle | None = None,
    case_ids: tuple[str, ...] = (),
    retry_failed: bool = False,
) -> CFXStageResult:
    """Build CFX and DEF files using successful M003 cases and frozen C002."""

    active_settings = settings or PipelineSettings()
    context = RunContext.resolve(run_dir, settings=active_settings, create=False)
    root = context.root
    bundle = resources or load_resource_bundle(settings=active_settings)
    condition = load_operating_condition(operating_condition)
    frozen_condition = context.cfx_dir / "input" / "operating_condition.json"
    _freeze_condition(frozen_condition, condition)
    mesh_manifest_path = context.mesh_dir / "mesh_stage_manifest.json"
    mesh_manifest = load_mesh_stage_manifest(mesh_manifest_path)
    available = tuple(
        item.case_id for item in mesh_manifest.cases if item.status == "completed"
    )
    if not available:
        raise ValueError("CFX-Pre stage has no successful mesh cases")
    selected = _select(available, case_ids)
    profile = build_cfx_profile(
        bundle.cfx_template,
        package_id=bundle.cfx_template_id,
    )
    profile = profile.model_copy(
        update={
            "execution": profile.execution.model_copy(
                update={"timeout_seconds": active_settings.cfx_pre_timeout_seconds}
            )
        }
    )
    if active_settings.cfx_pre_executable is None:
        raise ValueError("cfx_pre_executable is not configured")
    request = CFXStageRequest(
        executable=active_settings.cfx_pre_executable,
        batch_root=root,
        inventory_case_ids=available,
        source_manifest=mesh_manifest_path,
        case_ids=selected,
        condition_ids=("design",),
        retry_failed=retry_failed,
        template_root=bundle.cfx_template,
        profile=profile,
        operating_condition=condition.to_cfx_overrides(
            maximum_iterations=active_settings.maximum_iterations,
        ),
        worker_count=active_settings.cfx_pre_worker_count,
    )
    with RunLogger(context).timed_stage("cfx_pre") as outcome:
        result = run_cfd_cfx_stage(request)
        outcome.status = result.manifest.status
        return result


def _freeze_condition(path: Path, condition: CFXOperatingCondition) -> None:
    if path.is_file():
        existing = CFXOperatingCondition.model_validate_json(
            path.read_text(encoding="utf-8-sig")
        )
        if existing != condition:
            raise ValueError(
                "operating condition differs from this run's frozen condition; "
                "create a new run"
            )
        return
    atomic_write_json(path, condition.model_dump(mode="json"))


def _select(available: tuple[str, ...], selected: tuple[str, ...]) -> tuple[str, ...]:
    result = selected or available
    if len(result) != len(set(result)):
        raise ValueError("CFX-Pre case selection contains duplicates")
    missing = [case_id for case_id in result if case_id not in available]
    if missing:
        raise ValueError(f"CFX-Pre cases are unavailable: {missing}")
    return result
