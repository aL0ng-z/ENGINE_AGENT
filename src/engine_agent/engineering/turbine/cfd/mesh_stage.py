"""Portable AutoGrid stage orchestration for one project or one D9 batch."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from engine_agent.engineering.turbine.cfd.autogrid import (
    AutoGridRequest,
    generate_autogrid_mesh,
)
from engine_agent.engineering.turbine.cfd.mesh_profile import (
    MeshProfileV2,
    build_mesh_profile,
    load_mesh_profile,
    resolve_mesh_template_package,
)
from engine_agent.engineering.turbine.cfd.mesh_stage_contracts import (
    MeshAttemptRecordV3,
    MeshCaseManifestV3,
    MeshCaseSummaryV3,
    MeshCaseUpdate,
    MeshStageManifestV3,
    MeshStageRequest,
    MeshStageResult,
    load_mesh_case_manifest,
    load_mesh_stage_manifest,
)
from engine_agent.engineering.turbine.geometry3d.output_paths import validate_3d_output_path


@dataclass(frozen=True)
class _CaseSource:
    case_id: str
    path: Path
    relative_path: str


@dataclass(frozen=True)
class _StageContext:
    mode: str
    project_root: Path
    stage_root: Path
    profile_id: str
    template_package_id: str
    template_root: Path
    template_root_relative: str
    profile_path_relative: str
    available_case_ids: tuple[str, ...]
    selected_case_ids: tuple[str, ...]
    cases: dict[str, _CaseSource]
    source_batch_manifest: str | None
    flat_layout: bool


def run_mesh_stage(
    request: MeshStageRequest,
    *,
    on_case: Callable[[MeshCaseUpdate], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> MeshStageResult:
    """Run selected mesh cases without regenerating design-stage geometry."""

    if request.profile is None:
        if request.template_root is None:
            raise ValueError("mesh stage requires template_root")
        request = replace(
            request,
            profile=build_mesh_profile(request.template_root),
        )
    executable = Path(request.executable).expanduser().resolve()
    _require_nonempty_readable(executable, "NUMECA IGG executable")
    context = _prepare_context(request)
    previous = _load_existing_stage_manifest(context)
    started = previous.started_at_utc if previous is not None else _utc_now()
    reused_ids: set[str] = set()
    stopped_ids: set[str] = set()

    executor = (
        ThreadPoolExecutor(
            max_workers=request.worker_count,
            thread_name_prefix="mesh-case",
        )
        if request.worker_count > 1
        else None
    )
    try:
        for start in range(0, len(context.selected_case_ids), request.worker_count):
            case_ids = context.selected_case_ids[
                start : start + request.worker_count
            ]
            scheduled: list[
                tuple[
                    str,
                    Future[tuple[MeshCaseManifestV3 | None, bool, MeshCaseUpdate]]
                    | tuple[MeshCaseManifestV3 | None, bool, MeshCaseUpdate],
                ]
            ] = []
            for case_id in case_ids:
                source = context.cases[case_id]
                existing = _load_case_manifest(
                    context,
                    case_id,
                    source_relative_path=source.relative_path,
                )
                needs_run = (
                    existing is None
                    or existing.status in {"pending", "stopped"}
                    or (existing.status == "failed" and request.retry_failed)
                )
                if needs_run and should_stop is not None and should_stop():
                    stopped_ids.add(case_id)
                    update = MeshCaseUpdate(
                        case_id=case_id,
                        status="stopped",
                        message="stop requested before scheduling this case",
                    )
                    if on_case is not None:
                        on_case(update)
                    continue
                arguments = dict(
                    executable=executable,
                    profile=request.profile,
                    existing=existing,
                    retry_failed=request.retry_failed,
                )
                result = (
                    executor.submit(
                        _run_or_reuse_case,
                        context,
                        source,
                        **arguments,
                    )
                    if executor is not None
                    else _run_or_reuse_case(
                        context,
                        source,
                        **arguments,
                    )
                )
                scheduled.append((case_id, result))
            for case_id, result in scheduled:
                _case_manifest, reused, update = (
                    result.result() if isinstance(result, Future) else result
                )
                if reused:
                    reused_ids.add(case_id)
                if on_case is not None:
                    on_case(update)
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)

    summaries = _collect_case_summaries(
        context,
        previous=previous,
        reused_ids=reused_ids,
        stopped_ids=stopped_ids,
    )
    selected_statuses = {
        summary.status
        for summary in summaries
        if summary.case_id in context.selected_case_ids
    }
    if "stopped" in selected_statuses:
        status = "stopped"
    elif "failed" in selected_statuses:
        status = "partial"
    else:
        status = "completed"
    manifest = MeshStageManifestV3(
        mode=context.mode,
        status=status,
        profile_id=request.profile.profile_id,
        profile_path=context.profile_path_relative,
        template_package_id=request.profile.template_package.package_id,
        template_root=context.template_root_relative,
        source_batch_manifest=context.source_batch_manifest,
        available_case_ids=context.available_case_ids,
        last_selected_case_ids=context.selected_case_ids,
        last_worker_count=request.worker_count,
        cases=summaries,
        started_at_utc=started,
        updated_at_utc=_utc_now(),
    )
    manifest_path = context.stage_root / "mesh_stage_manifest.json"
    _atomic_write_json(manifest_path, manifest.model_dump_json(indent=2) + "\n")
    return MeshStageResult(
        project_root=context.project_root,
        stage_root=context.stage_root,
        manifest_path=manifest_path,
        manifest=manifest,
    )


def _prepare_context(request: MeshStageRequest) -> _StageContext:
    modes = sum(
        (
            request.batch_root is not None,
            request.geomturbo_path is not None,
            bool(request.geomturbo_cases),
        )
    )
    if modes != 1:
        raise ValueError(
            "mesh stage requires exactly one source: batch_root, geomturbo_path, "
            "or geomturbo_cases"
        )
    if request.batch_root is not None:
        return _prepare_batch_context(request)
    if request.geomturbo_cases:
        return _prepare_inventory_context(request)
    return _prepare_single_context(request)


def _prepare_batch_context(request: MeshStageRequest) -> _StageContext:
    from engine_agent.engineering.turbine.pipeline.contracts import (
        load_batch_manifest,
        load_design_stage_manifest,
    )

    if request.output_root is not None:
        raise ValueError("batch mesh mode uses its batch root; do not pass output_root")
    if request.template_root is None:
        raise ValueError("batch mesh mode requires template_root")
    if request.case_id is not None:
        raise ValueError("batch mesh mode uses case_ids, not case_id")
    root = Path(request.batch_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"design batch does not exist: {root}")
    validate_3d_output_path(root)
    batch_path = root / "batch_manifest.json"
    _require_nonempty_readable(batch_path, "DoE batch manifest")
    batch = load_batch_manifest(batch_path)
    design_path = root / batch.design_stage_manifest
    _require_nonempty_readable(design_path, "DoE design stage manifest")
    design = load_design_stage_manifest(design_path)
    if batch.status != "completed" or design.status != "completed":
        raise ValueError("mesh stage requires a completed DoE design batch")
    available = design.downstream_case_ids
    selected = _select_case_ids(available, request.case_ids)
    stage_root = root / "cfd" / "mesh"
    package_id = request.profile.template_package.package_id
    template_relative = f"cfd/mesh/input/templates/{package_id}"
    template_root = root / template_relative
    _ensure_template_snapshot(request, template_root)
    resolve_mesh_template_package(request.profile, template_root)
    cases: dict[str, _CaseSource] = {}
    for case_id in selected:
        relative = f"cases/{case_id}/{case_id}.geomTurbo"
        path = root / relative
        _require_nonempty_readable(path, f"DoE geomTurbo for {case_id}")
        cases[case_id] = _CaseSource(case_id, path, relative)
    profile_relative = "cfd/mesh/input/mesh_profile.json"
    _ensure_profile_snapshot(stage_root, request.profile)
    return _StageContext(
        mode="batch",
        project_root=root,
        stage_root=stage_root,
        profile_id=request.profile.profile_id,
        template_package_id=request.profile.template_package.package_id,
        template_root=template_root,
        template_root_relative=template_relative,
        profile_path_relative=profile_relative,
        available_case_ids=available,
        selected_case_ids=selected,
        cases=cases,
        source_batch_manifest="batch_manifest.json",
        flat_layout=False,
    )


def _prepare_inventory_context(request: MeshStageRequest) -> _StageContext:
    if request.output_root is None:
        raise ValueError("inventory mesh mode requires output_root")
    if request.template_root is None:
        raise ValueError("inventory mesh mode requires template_root")
    if request.batch_root is not None or request.geomturbo_path is not None:
        raise ValueError("inventory mesh mode cannot use legacy mesh sources")
    if request.case_id is not None:
        raise ValueError("inventory mesh mode uses case_ids, not case_id")
    if request.source_manifest is None:
        raise ValueError("inventory mesh mode requires source_manifest")

    project_root = validate_3d_output_path(request.output_root)
    source_manifest = Path(request.source_manifest).expanduser().resolve()
    _require_nonempty_readable(source_manifest, "inventory source manifest")
    try:
        source_manifest_relative = source_manifest.relative_to(project_root).as_posix()
    except ValueError as error:
        raise ValueError("inventory source manifest must be inside output_root") from error

    inventory: dict[str, Path] = {}
    for case_id, raw_path in request.geomturbo_cases:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", case_id):
            raise ValueError(f"inventory mesh case_id is invalid: {case_id!r}")
        if case_id in inventory:
            raise ValueError(f"inventory mesh case_id is duplicated: {case_id}")
        source = Path(raw_path).expanduser().resolve()
        _require_nonempty_readable(source, f"inventory geomTurbo for {case_id}")
        if source.suffix.lower() != ".geomturbo":
            raise ValueError(f"inventory geometry must use .geomTurbo: {source}")
        inventory[case_id] = source
    if not inventory:
        raise ValueError("inventory mesh mode requires at least one geometry")

    available = tuple(inventory)
    selected = _select_case_ids(available, request.case_ids)
    stage_root = project_root / "cfd" / "mesh"
    profile_relative = "cfd/mesh/input/mesh_profile.json"
    _ensure_profile_snapshot(stage_root, request.profile)
    package_id = request.profile.template_package.package_id
    template_relative = f"cfd/mesh/input/templates/{package_id}"
    frozen_template = project_root / template_relative
    _ensure_template_snapshot(request, frozen_template)
    resolve_mesh_template_package(request.profile, frozen_template)

    cases: dict[str, _CaseSource] = {}
    for case_id in selected:
        relative = f"cfd/mesh/input/geomturbo/{case_id}.geomTurbo"
        frozen_geom = project_root / relative
        if not frozen_geom.exists():
            _copy_file_atomic(inventory[case_id], frozen_geom)
        _require_nonempty_readable(frozen_geom, f"frozen geomTurbo for {case_id}")
        cases[case_id] = _CaseSource(case_id, frozen_geom, relative)
    return _StageContext(
        mode="batch",
        project_root=project_root,
        stage_root=stage_root,
        profile_id=request.profile.profile_id,
        template_package_id=request.profile.template_package.package_id,
        template_root=frozen_template,
        template_root_relative=template_relative,
        profile_path_relative=profile_relative,
        available_case_ids=available,
        selected_case_ids=selected,
        cases=cases,
        source_batch_manifest=source_manifest_relative,
        flat_layout=len(available) == 1,
    )


def _prepare_single_context(request: MeshStageRequest) -> _StageContext:
    if request.case_ids:
        raise ValueError("single mesh mode uses case_id, not case_ids")
    if request.case_id is None or not re.fullmatch(
        r"[A-Za-z0-9_-]+",
        request.case_id,
    ):
        raise ValueError("single mesh mode requires a valid case_id")
    if request.output_root is None:
        raise ValueError("single mesh mode requires output_root")
    project_root = validate_3d_output_path(request.output_root)
    stage_root = project_root / "cfd" / "mesh"
    profile_relative = "cfd/mesh/input/mesh_profile.json"
    _ensure_profile_snapshot(stage_root, request.profile)

    package_id = request.profile.template_package.package_id
    template_relative = f"cfd/mesh/input/templates/{package_id}"
    frozen_template = project_root / template_relative
    if request.template_root is None:
        raise ValueError("single mesh mode requires template_root")
    _ensure_template_snapshot(request, frozen_template)
    resolve_mesh_template_package(request.profile, frozen_template)

    frozen_geom_relative = (
        f"cfd/mesh/input/geomturbo/{request.case_id}.geomTurbo"
    )
    frozen_geom = project_root / frozen_geom_relative
    source_geom = Path(request.geomturbo_path).expanduser().resolve()
    if not frozen_geom.exists():
        _require_nonempty_readable(source_geom, "single-case geomTurbo")
        if source_geom.suffix.lower() != ".geomturbo":
            raise ValueError("single-case geometry must use .geomTurbo")
        _copy_file_atomic(source_geom, frozen_geom)
    _require_nonempty_readable(frozen_geom, "frozen single-case geomTurbo")
    source = _CaseSource(
        request.case_id,
        frozen_geom,
        frozen_geom_relative,
    )
    return _StageContext(
        mode="single",
        project_root=project_root,
        stage_root=stage_root,
        profile_id=request.profile.profile_id,
        template_package_id=request.profile.template_package.package_id,
        template_root=frozen_template,
        template_root_relative=template_relative,
        profile_path_relative=profile_relative,
        available_case_ids=(request.case_id,),
        selected_case_ids=(request.case_id,),
        cases={request.case_id: source},
        source_batch_manifest=None,
        flat_layout=True,
    )


def _run_or_reuse_case(
    context: _StageContext,
    source: _CaseSource,
    *,
    executable: Path,
    profile: MeshProfileV2,
    existing: MeshCaseManifestV3 | None,
    retry_failed: bool,
) -> tuple[MeshCaseManifestV3 | None, bool, MeshCaseUpdate]:
    if existing is not None and existing.status == "failed" and not retry_failed:
        return (
            existing,
            False,
            MeshCaseUpdate(
                case_id=source.case_id,
                status="failed",
                attempt_id=existing.attempts[-1].attempt_id,
                output_path=existing.attempts[-1].attempt_path,
                message="previous mesh attempt failed; enable retry_failed to rerun",
            ),
        )
    if existing is not None and existing.status == "completed":
        successful = _successful_attempt(existing)
        attempt_root = context.project_root / successful.attempt_path
        result = generate_autogrid_mesh(
            AutoGridRequest(
                case_id=source.case_id,
                executable=executable,
                geomturbo_path=source.path,
                template_root=context.template_root,
                profile=profile,
                output_root=attempt_root,
            )
        )
        if not result.reused:
            raise RuntimeError("completed mesh case unexpectedly regenerated")
        return (
            existing,
            True,
            MeshCaseUpdate(
                case_id=source.case_id,
                status="completed",
                attempt_id=successful.attempt_id,
                reused=True,
                output_path=successful.attempt_path,
                message="validated and reused completed mesh",
            ),
        )

    attempts = existing.attempts if existing is not None else ()
    attempt_id = f"A{len(attempts) + 1:04d}"
    attempt_relative = (
        context.stage_root.relative_to(context.project_root).as_posix()
        if context.flat_layout
        else f"cfd/mesh/{source.case_id}/attempt_{len(attempts) + 1:04d}"
    )
    attempt_root = context.project_root / attempt_relative
    try:
        result = generate_autogrid_mesh(
            AutoGridRequest(
                case_id=source.case_id,
                executable=executable,
                geomturbo_path=source.path,
                template_root=context.template_root,
                profile=profile,
                output_root=attempt_root,
                replace=context.flat_layout,
            )
        )
    except RuntimeError:
        failure_path = attempt_root / "failure_manifest.json"
        if not failure_path.is_file():
            raise
        _require_nonempty_readable(failure_path, "AutoGrid failure manifest")
        record = MeshAttemptRecordV3(
            attempt_id=attempt_id,
            status="failed",
            attempt_path=attempt_relative,
            manifest_path=f"{attempt_relative}/failure_manifest.json",
            reused=False,
            error="AutoGrid generation failed; see failure manifest",
        )
        manifest = _save_case_manifest(
            context,
            source,
            status="failed",
            attempts=(*attempts, record),
            successful_attempt_id=None,
        )
        return (
            manifest,
            False,
            MeshCaseUpdate(
                case_id=source.case_id,
                status="failed",
                attempt_id=attempt_id,
                output_path=attempt_relative,
                message=record.error or "",
            ),
        )
    _require_nonempty_readable(result.manifest_path, "AutoGrid mesh manifest")
    if context.flat_layout:
        (attempt_root / "failure_manifest.json").unlink(missing_ok=True)
    record = MeshAttemptRecordV3(
        attempt_id=attempt_id,
        status="completed",
        attempt_path=attempt_relative,
        manifest_path=f"{attempt_relative}/mesh_manifest.json",
        reused=result.reused,
    )
    manifest = _save_case_manifest(
        context,
        source,
        status="completed",
        attempts=(*attempts, record),
        successful_attempt_id=attempt_id,
    )
    return (
        manifest,
        result.reused,
        MeshCaseUpdate(
            case_id=source.case_id,
            status="completed",
            attempt_id=attempt_id,
            reused=result.reused,
            output_path=attempt_relative,
            message="mesh completed",
        ),
    )


def _successful_attempt(manifest: MeshCaseManifestV3) -> MeshAttemptRecordV3:
    return next(
        attempt
        for attempt in manifest.attempts
        if attempt.attempt_id == manifest.successful_attempt_id
    )


def _save_case_manifest(
    context: _StageContext,
    source: _CaseSource,
    *,
    status: str,
    attempts: tuple[MeshAttemptRecordV3, ...],
    successful_attempt_id: str | None,
) -> MeshCaseManifestV3:
    manifest = MeshCaseManifestV3(
        case_id=source.case_id,
        status=status,
        source_geomturbo_path=source.relative_path,
        attempts=attempts,
        successful_attempt_id=successful_attempt_id,
        updated_at_utc=_utc_now(),
    )
    path = _case_manifest_path(context, source.case_id)
    _atomic_write_json(path, manifest.model_dump_json(indent=2) + "\n")
    return manifest


def _load_case_manifest(
    context: _StageContext,
    case_id: str,
    *,
    source_relative_path: str | None = None,
) -> MeshCaseManifestV3 | None:
    path = _case_manifest_path(context, case_id)
    if not path.exists():
        return None
    _require_nonempty_readable(path, "mesh case manifest")
    payload = json.loads(path.read_text(encoding="utf-8"))
    legacy = (
        isinstance(payload, dict)
        and payload.get("schema_version") == "mesh_case_manifest_v2"
    )
    manifest = load_mesh_case_manifest(path)
    if manifest.case_id != case_id:
        raise ValueError(f"mesh case manifest input mismatch: {case_id}")
    if (
        source_relative_path is not None
        and manifest.source_geomturbo_path != source_relative_path
    ):
        raise ValueError(f"mesh case manifest input mismatch: {case_id}")
    for attempt in manifest.attempts:
        artifact = context.project_root / attempt.manifest_path
        _require_nonempty_readable(artifact, "mesh attempt manifest")
    if legacy:
        _atomic_write_json(path, manifest.model_dump_json(indent=2) + "\n")
    return manifest


def _collect_case_summaries(
    context: _StageContext,
    *,
    previous: MeshStageManifestV3 | None,
    reused_ids: set[str],
    stopped_ids: set[str],
) -> tuple[MeshCaseSummaryV3, ...]:
    summaries: list[MeshCaseSummaryV3] = []
    previous_by_id = (
        {summary.case_id: summary for summary in previous.cases}
        if previous is not None
        else {}
    )
    for case_id in context.available_case_ids:
        if case_id not in context.selected_case_ids:
            old = previous_by_id.get(case_id)
            summaries.append(
                old.model_copy(update={"reused": False})
                if old is not None
                else MeshCaseSummaryV3(case_id=case_id, status="pending")
            )
            continue
        manifest = _load_case_manifest(context, case_id)
        relative = _case_manifest_path(context, case_id).relative_to(
            context.project_root
        ).as_posix()
        if manifest is None:
            summaries.append(
                MeshCaseSummaryV3(
                    case_id=case_id,
                    status="stopped" if case_id in stopped_ids else "pending",
                )
            )
            continue
        summaries.append(
            MeshCaseSummaryV3(
                case_id=case_id,
                status="stopped" if case_id in stopped_ids else manifest.status,
                case_manifest_path=relative,
                successful_attempt_id=(
                    manifest.successful_attempt_id
                    if case_id not in stopped_ids
                    else None
                ),
                reused=case_id in reused_ids,
            )
        )
    return tuple(summaries)


def _load_existing_stage_manifest(
    context: _StageContext,
) -> MeshStageManifestV3 | None:
    path = context.stage_root / "mesh_stage_manifest.json"
    if not path.exists():
        return None
    _require_nonempty_readable(path, "mesh stage manifest")
    manifest = load_mesh_stage_manifest(path)
    expected = (
        context.mode,
        context.profile_id,
        context.profile_path_relative,
        context.template_package_id,
        context.template_root_relative,
        context.source_batch_manifest,
        context.available_case_ids,
    )
    actual = (
        manifest.mode,
        manifest.profile_id,
        manifest.profile_path,
        manifest.template_package_id,
        manifest.template_root,
        manifest.source_batch_manifest,
        manifest.available_case_ids,
    )
    if actual != expected:
        raise ValueError("existing mesh stage belongs to different frozen inputs")
    return manifest


def _ensure_profile_snapshot(stage_root: Path, profile: MeshProfileV2) -> None:
    path = stage_root / "input" / "mesh_profile.json"
    if path.exists():
        _require_nonempty_readable(path, "frozen mesh profile")
        frozen = load_mesh_profile(path)
        if frozen != profile:
            raise ValueError("mesh stage profile differs from its frozen snapshot")
        return
    _atomic_write_json(path, profile.model_dump_json(indent=2) + "\n")


def _ensure_template_snapshot(
    request: MeshStageRequest,
    frozen_template: Path,
) -> None:
    source_template = Path(request.template_root).expanduser().resolve()
    if not frozen_template.exists():
        source_package = resolve_mesh_template_package(request.profile, source_template)
        _copytree_atomic(source_package.root, frozen_template)
        return
    resolve_mesh_template_package(request.profile, frozen_template)


def _select_case_ids(
    available: tuple[str, ...],
    selected: tuple[str, ...],
) -> tuple[str, ...]:
    if not selected:
        return available
    if len(set(selected)) != len(selected):
        raise ValueError("mesh case selection contains duplicates")
    missing = [case_id for case_id in selected if case_id not in available]
    if missing:
        raise ValueError("mesh cases are not accepted by D9: " + ", ".join(missing))
    return selected


def _case_manifest_path(context: _StageContext, case_id: str) -> Path:
    if context.flat_layout:
        return context.stage_root / "mesh_case_manifest.json"
    return context.stage_root / case_id / "mesh_case_manifest.json"


def _copytree_atomic(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(
            prefix=f".{destination.name}.",
            dir=destination.parent,
        )
    )
    try:
        shutil.rmtree(staging)
        shutil.copytree(source, staging)
        os.replace(staging, destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _copy_file_atomic(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        dir=destination.parent,
    )
    os.close(handle)
    staging = Path(temporary)
    try:
        shutil.copy2(source, staging)
        os.replace(staging, destination)
    finally:
        if staging.exists():
            staging.unlink()


def _atomic_write_json(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(handle)
    staging = Path(temporary)
    try:
        staging.write_text(content, encoding="utf-8", newline="\n")
        os.replace(staging, path)
    finally:
        if staging.exists():
            staging.unlink()


def _require_nonempty_readable(path: Path, label: str) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"{label} does not exist: {path}")
    if path.stat().st_size == 0:
        raise ValueError(f"{label} is empty: {path}")
    try:
        with path.open("rb") as stream:
            stream.read(1)
    except OSError as error:
        raise PermissionError(f"{label} is not readable: {path}") from error


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
