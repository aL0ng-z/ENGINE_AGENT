"""Portable orchestration for CFX-Pre batch and explicit-single projects."""

from __future__ import annotations

import csv
from concurrent.futures import Future, ThreadPoolExecutor
import io
import json
import os
from dataclasses import replace
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
from typing import Callable

from engine_agent.engineering.turbine.cfd.cfx_pre import CFXPreRequest, generate_cfx_pre_case
from engine_agent.engineering.turbine.cfd.cfx_profile import (
    build_cfx_profile,
    load_cfx_profile,
    resolve_cfx_template_package,
)
from engine_agent.engineering.turbine.cfd.cfx_stage_contracts import (
    CFXAttemptRecordV3,
    CFXCaseUpdate,
    CFXConditionManifestV3,
    CFXConditionSummaryV3,
    CFXPairRef,
    CFXPairRequest,
    CFXStageManifestV3,
    CFXStageRequest,
    CFXStageResult,
    load_cfx_condition_manifest,
)
UpdateCallback = Callable[[CFXCaseUpdate], None]
StopCallback = Callable[[], bool]


def run_cfx_stage(
    request: CFXStageRequest,
    *,
    on_case: UpdateCallback | None = None,
    should_stop: StopCallback | None = None,
) -> CFXStageResult:
    """Run selected CFX case/condition pairs without invoking upstream stages."""

    if request.profile is None:
        if request.template_root is None:
            raise ValueError("CFX stage requires template_root")
        request = replace(
            request,
            profile=build_cfx_profile(request.template_root),
        )
    if request.pairs:
        if request.condition_ids or request.operating_condition is not None:
            raise ValueError(
                "explicit CFX pairs cannot be combined with batch-wide conditions"
            )
        pair_case_ids = tuple(dict.fromkeys(item.case_id for item in request.pairs))
        if request.case_ids and tuple(request.case_ids) != pair_case_ids:
            raise ValueError("CFX case_ids differ from explicit pair selection")
        request = replace(request, case_ids=pair_case_ids)
    root, template_root, available, sources, mode, source_manifest = _prepare(request)
    stage_root = _stage_root(root, request.stage_dir)
    stage_root.mkdir(parents=True, exist_ok=True)
    _ensure_profile(stage_root, request.profile)
    selected = tuple(sources)
    pair_requests = (
        {(item.case_id, item.condition_id): item for item in request.pairs}
        if request.pairs
        else {}
    )
    if pair_requests:
        missing_pair_cases = sorted(
            {case_id for case_id, _condition_id in pair_requests} - set(selected)
        )
        if missing_pair_cases:
            raise ValueError(f"CFX pair cases are unavailable: {missing_pair_cases}")
        pairs = [(item.case_id, item.condition_id) for item in request.pairs]
    else:
        conditions = _select_conditions(request)
        pairs = [
            (case_id, condition_id)
            for case_id in selected
            for condition_id in conditions
        ]
    summaries: dict[tuple[str, str], CFXConditionSummaryV3] = {}
    stopped = False
    executor = (
        ThreadPoolExecutor(
            max_workers=request.worker_count,
            thread_name_prefix="cfx-case",
        )
        if request.worker_count > 1
        else None
    )
    try:
        for start in range(0, len(pairs), request.worker_count):
            chunk = pairs[start : start + request.worker_count]
            scheduled: list[
                tuple[
                    str,
                    str,
                    Future[CFXConditionSummaryV3] | CFXConditionSummaryV3,
                ]
            ] = []
            for case_id, condition_id in chunk:
                if should_stop is not None and should_stop():
                    stopped = True
                    summaries[(case_id, condition_id)] = CFXConditionSummaryV3(
                        case_id=case_id,
                        condition_id=condition_id,
                        status="stopped",
                    )
                    if on_case:
                        on_case(
                            CFXCaseUpdate(
                                case_id=case_id,
                                condition_id=condition_id,
                                status="stopped",
                                message="stopped before next CFX attempt",
                            )
                        )
                    continue
                arguments = (
                    request,
                    root,
                    stage_root,
                    template_root,
                    sources[case_id],
                    case_id,
                    condition_id,
                    pair_requests.get((case_id, condition_id)),
                    on_case,
                )
                result = (
                    executor.submit(_run_pair, *arguments)
                    if executor is not None
                    else _run_pair(*arguments)
                )
                scheduled.append((case_id, condition_id, result))
            for case_id, condition_id, result in scheduled:
                summaries[(case_id, condition_id)] = (
                    result.result() if isinstance(result, Future) else result
                )
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
    ordered = tuple(
        summaries.get(
            pair,
            _existing_summary(
                root,
                stage_root,
                pair[0],
                pair[1],
                pair_requests.get(pair),
            ),
        )
        for pair in pairs
    )
    selected_summaries = list(ordered)
    status = (
        "stopped"
        if stopped
        else "completed"
        if selected_summaries and all(item.status == "completed" for item in selected_summaries)
        else "partial"
    )
    case_table_path = stage_root / "cfx_cases.csv"
    _write_text(case_table_path, _case_table_csv(ordered))
    manifest = CFXStageManifestV3(
        mode=mode,
        status=status,
        profile_id=request.profile.profile_id,
        profile_path=(stage_root / "input" / "cfx_profile.json")
        .relative_to(root)
        .as_posix(),
        template_package_id=request.profile.template_package.package_id,
        template_root=template_root.relative_to(root).as_posix(),
        source_manifest=source_manifest,
        operating_condition_overrides_si=(
            request.operating_condition.as_dict()
            if request.operating_condition is not None
            else {}
        ),
        available_case_ids=available,
        last_selected_case_ids=selected,
        last_selected_condition_ids=tuple(
            dict.fromkeys(condition_id for _case_id, condition_id in pairs)
        ),
        last_selected_pairs=tuple(
            CFXPairRef(case_id=case_id, condition_id=condition_id)
            for case_id, condition_id in pairs
        ),
        last_worker_count=request.worker_count,
        conditions=ordered,
        case_table_path=case_table_path.relative_to(root).as_posix(),
    )
    manifest_path = stage_root / "cfx_stage_manifest.json"
    _write_json(manifest_path, manifest.model_dump(mode="json"))
    return CFXStageResult(root=root, manifest_path=manifest_path, manifest=manifest)


def _prepare(
    request: CFXStageRequest,
) -> tuple[
    Path,
    Path,
    tuple[str, ...],
    dict[str, dict[str, str | None]],
    str,
    str | None,
]:
    if (request.batch_root is None) == (request.cgns_path is None):
        raise ValueError("choose exactly one CFX mode: batch_root or cgns_path")
    if request.batch_root is not None:
        if request.template_root is None:
            raise ValueError("batch CFX mode requires template_root")
        root = request.batch_root.expanduser().resolve()
        source_manifest: str | None
        if request.inventory_case_ids:
            if request.source_manifest is None:
                raise ValueError("inventory CFX mode requires source_manifest")
            manifest_path = request.source_manifest.expanduser().resolve()
            _require_nonempty(manifest_path, "inventory CFX source manifest")
            try:
                source_manifest = manifest_path.relative_to(root).as_posix()
            except ValueError as error:
                raise ValueError(
                    "inventory CFX source manifest must be inside batch_root"
                ) from error
            accepted = _validate_inventory_case_ids(request.inventory_case_ids)
        else:
            from engine_agent.engineering.turbine.pipeline.contracts import (
                load_batch_manifest,
                load_design_stage_manifest,
            )

            batch_path = root / "batch_manifest.json"
            batch = load_batch_manifest(batch_path)
            design_path = root / batch.design_stage_manifest
            design = load_design_stage_manifest(design_path)
            if batch.status != "completed" or design.status != "completed":
                raise ValueError("CFX batch mode requires a completed D9 batch")
            accepted = design.downstream_case_ids
            source_manifest = "batch_manifest.json"
        package_id = request.profile.template_package.package_id
        template_root = (
            _stage_root(root, request.stage_dir)
            / "input"
            / "templates"
            / package_id
        )
        _ensure_template_snapshot(request, template_root)
        mesh_stage = _read_json(root / "cfd" / "mesh" / "mesh_stage_manifest.json")
        if mesh_stage.get("schema_version") not in {
            "mesh_stage_manifest_v2",
            "mesh_stage_manifest_v3",
        }:
            raise ValueError("CFX batch requires a supported Mesh stage manifest")
        completed_mesh = {
            str(item["case_id"]): item
            for item in mesh_stage.get("cases", ())
            if item.get("status") == "completed"
        }
        available = tuple(case_id for case_id in accepted if case_id in completed_mesh)
        if not available:
            raise ValueError("CFX batch has no mesh-completed cases")
        selected = _select_cases(available, request.case_ids)
        sources = {
            case_id: _mesh_source(root, case_id, completed_mesh[case_id]) for case_id in selected
        }
        return root, template_root, available, sources, "batch", source_manifest
    if request.case_id is None or request.output_root is None or request.template_root is None:
        raise ValueError("single CFX mode requires case_id, output_root, and template_root")
    root = request.output_root.expanduser().resolve()
    stage_root = _stage_root(root, request.stage_dir)
    package_id = request.profile.template_package.package_id
    template_root = stage_root / "input" / "templates" / package_id
    frozen_cgns = (
        stage_root / "input" / "cases" / request.case_id / f"{request.case_id}.cgns"
    )
    _ensure_template_snapshot(request, template_root)
    if not frozen_cgns.exists():
        _copy_file(request.cgns_path.expanduser().resolve(), frozen_cgns)
    else:
        _require_nonempty(frozen_cgns, "frozen CFX input")
    return (
        root,
        template_root,
        (request.case_id,),
        {
            request.case_id: {
                "path": frozen_cgns.relative_to(root).as_posix(),
                "mesh_manifest": None,
            }
        },
        "single",
        None,
    )


def _stage_root(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    target = root.joinpath(*path.parts).resolve()
    if target == root or root not in target.parents:
        raise ValueError("CFX stage directory escapes the run root")
    return target


def _mesh_source(
    root: Path,
    case_id: str,
    stage_record: dict,
) -> dict[str, str | None]:
    relative_case_path = str(stage_record.get("case_manifest_path") or "")
    if not relative_case_path:
        raise ValueError(f"mesh case manifest path is missing: {case_id}")
    case_path = root.joinpath(*PurePosixPath(relative_case_path).parts)
    if not case_path.is_relative_to(root):
        raise ValueError(f"mesh case manifest path is invalid: {case_id}")
    case = _read_json(case_path)
    if case.get("status") != "completed" or not case.get("successful_attempt_id"):
        raise ValueError(f"mesh case is not completed: {case_id}")
    attempt_id = str(case["successful_attempt_id"])
    record = next(
        (item for item in case.get("attempts", ()) if item.get("attempt_id") == attempt_id),
        None,
    )
    if record is None or record.get("status") != "completed":
        raise ValueError(f"mesh successful attempt is invalid: {case_id}")
    mesh_manifest_path = root / str(record["manifest_path"])
    mesh = _read_json(mesh_manifest_path)
    if (
        mesh.get("schema_version") != "autogrid_mesh_manifest_v5"
        or mesh.get("adapter_contract") != "autogrid_adapter_v5"
        or mesh.get("status") != "completed"
    ):
        raise ValueError(
            f"mesh attempt was not generated by the safe AutoGrid v5 adapter: {case_id}"
        )
    cgns_name = f"{case_id}.cgns"
    cgns = mesh_manifest_path.parent / cgns_name
    _require_nonempty(cgns, "mesh CGNS")
    return {
        "path": cgns.relative_to(root).as_posix(),
        "mesh_manifest": mesh_manifest_path.relative_to(root).as_posix(),
    }


def _run_pair(
    request: CFXStageRequest,
    root: Path,
    stage_root: Path,
    template_root: Path,
    source: dict[str, str | None],
    case_id: str,
    condition_id: str,
    pair_request: CFXPairRequest | None,
    on_case: UpdateCallback | None,
) -> CFXConditionSummaryV3:
    pair_root = _pair_root(
        root,
        stage_root,
        case_id,
        condition_id,
        pair_request,
    )
    flat_output = pair_request is not None and pair_request.output_dir is not None
    condition_suffix = _condition_suffix(condition_id)
    operating_condition = (
        pair_request.operating_condition
        if pair_request is not None
        else request.operating_condition
    )
    template_condition_id = (
        pair_request.template_condition_id
        if pair_request is not None
        else condition_id
    )
    condition_path = pair_root / "cfx_condition_manifest.json"
    old = load_cfx_condition_manifest(condition_path) if condition_path.is_file() else None
    if old is not None and old.status == "completed":
        attempt = next(
            item for item in old.attempts if item.attempt_id == old.successful_attempt_id
        )
        result = generate_cfx_pre_case(
            CFXPreRequest(
                case_id=case_id,
                executable=request.executable,
                profile=request.profile,
                template_root=template_root,
                cgns_path=root / str(source["path"]),
                output_root=root / attempt.attempt_path,
                condition_id=condition_id,
                template_condition_id=template_condition_id,
                operating_condition=operating_condition,
            )
        )
        if not result.reused:
            raise RuntimeError("completed CFX attempt was unexpectedly rebuilt")
        return _summary(root, condition_path, old, reused=True)
    if old is not None and old.status == "failed" and not request.retry_failed:
        return _summary(root, condition_path, old, reused=False)
    attempt_no = 1 if old is None else len(old.attempts) + 1
    attempt_id = f"A{attempt_no:04d}"
    attempt_root = pair_root if flat_output else pair_root / f"attempt_{attempt_no:04d}"
    if on_case:
        on_case(
            CFXCaseUpdate(
                case_id=case_id,
                condition_id=condition_id,
                status="running",
                attempt_id=attempt_id,
            )
        )
    records = list(old.attempts if old else ())
    try:
        result = generate_cfx_pre_case(
            CFXPreRequest(
                case_id=case_id,
                executable=request.executable,
                profile=request.profile,
                template_root=template_root,
                cgns_path=root / str(source["path"]),
                output_root=attempt_root,
                condition_id=condition_id,
                template_condition_id=template_condition_id,
                operating_condition=operating_condition,
            )
        )
        manifest_path = result.manifest_path
        records.append(
            CFXAttemptRecordV3(
                attempt_id=attempt_id,
                status="completed",
                attempt_path=attempt_root.relative_to(root).as_posix(),
                manifest_path=manifest_path.relative_to(root).as_posix(),
                case_path=result.case_path.relative_to(root).as_posix(),
                definition_path=result.definition_path.relative_to(root).as_posix(),
            )
        )
        manifest = _condition_manifest(
            request,
            root,
            source,
            case_id,
            condition_id,
            template_condition_id,
            operating_condition,
            records,
            status="completed",
            successful_attempt_id=attempt_id,
        )
        message = "completed"
    except Exception as error:
        failure = attempt_root / f"failure_manifest{condition_suffix}.json"
        if not failure.is_file():
            pair_root.mkdir(parents=True, exist_ok=True)
            attempt_root.mkdir(parents=True, exist_ok=True)
            _write_json(failure, {"status": "failed", "error": str(error)})
        records.append(
            CFXAttemptRecordV3(
                attempt_id=attempt_id,
                status="failed",
                attempt_path=attempt_root.relative_to(root).as_posix(),
                manifest_path=failure.relative_to(root).as_posix(),
                error=str(error),
            )
        )
        manifest = _condition_manifest(
            request,
            root,
            source,
            case_id,
            condition_id,
            template_condition_id,
            operating_condition,
            records,
            status="failed",
            successful_attempt_id=None,
        )
        message = str(error)
    pair_root.mkdir(parents=True, exist_ok=True)
    _write_json(condition_path, manifest.model_dump(mode="json"))
    status = manifest.status
    if on_case:
        on_case(
            CFXCaseUpdate(
                case_id=case_id,
                condition_id=condition_id,
                status=status,
                attempt_id=attempt_id,
                message=message,
            )
        )
    return _summary(root, condition_path, manifest, reused=False)


def _condition_manifest(
    request: CFXStageRequest,
    root: Path,
    source: dict[str, str | None],
    case_id: str,
    condition_id: str,
    template_condition_id: str,
    operating_condition,
    attempts: list[CFXAttemptRecordV3],
    *,
    status: str,
    successful_attempt_id: str | None,
) -> CFXConditionManifestV3:
    return CFXConditionManifestV3(
        case_id=case_id,
        condition_id=condition_id,
        status=status,
        source_cgns_path=str(source["path"]),
        source_mesh_attempt_manifest=source["mesh_manifest"],
        profile_id=request.profile.profile_id,
        template_condition_id=template_condition_id,
        operating_condition_overrides_si=(
            operating_condition.as_dict()
            if operating_condition is not None
            else {}
        ),
        attempts=tuple(attempts),
        successful_attempt_id=successful_attempt_id,
    )


def _summary(
    root: Path,
    path: Path,
    manifest: CFXConditionManifestV3,
    *,
    reused: bool,
) -> CFXConditionSummaryV3:
    successful = (
        next(
            item for item in manifest.attempts if item.attempt_id == manifest.successful_attempt_id
        )
        if manifest.successful_attempt_id is not None
        else None
    )
    return CFXConditionSummaryV3(
        case_id=manifest.case_id,
        condition_id=manifest.condition_id,
        status=manifest.status,
        condition_manifest_path=path.relative_to(root).as_posix(),
        successful_attempt_id=manifest.successful_attempt_id,
        case_path=successful.case_path if successful is not None else None,
        definition_path=(successful.definition_path if successful is not None else None),
        operating_condition_overrides_si=(
            manifest.operating_condition_overrides_si
        ),
        reused=reused,
    )


def _condition_suffix(condition_id: str) -> str:
    return "" if condition_id == "design" else f"_{condition_id}"


def _condition_manifest_path(
    stage_root: Path,
    case_id: str,
    condition_id: str,
) -> Path:
    return stage_root / case_id / condition_id / "cfx_condition_manifest.json"


def _pair_root(
    root: Path,
    stage_root: Path,
    case_id: str,
    condition_id: str,
    pair_request: CFXPairRequest | None,
) -> Path:
    if pair_request is not None and pair_request.output_dir is not None:
        return root.joinpath(*PurePosixPath(pair_request.output_dir).parts)
    return stage_root / case_id / condition_id


def _existing_summary(
    root: Path,
    stage_root: Path,
    case_id: str,
    condition_id: str,
    pair_request: CFXPairRequest | None = None,
) -> CFXConditionSummaryV3:
    path = (
        _pair_root(root, stage_root, case_id, condition_id, pair_request)
        / "cfx_condition_manifest.json"
    )
    if not path.is_file():
        return CFXConditionSummaryV3(
            case_id=case_id,
            condition_id=condition_id,
            status="pending",
        )
    manifest = load_cfx_condition_manifest(path)
    return _summary(root, path, manifest, reused=False)


def _case_table_csv(conditions: tuple[CFXConditionSummaryV3, ...]) -> str:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(
        (
            "geometry_case_id",
            "condition_id",
            "status",
            "cfx_path",
            "def_path",
            "attempt_id",
        )
    )
    for item in conditions:
        writer.writerow(
            (
                item.case_id,
                item.condition_id,
                item.status,
                item.case_path or "",
                item.definition_path or "",
                item.successful_attempt_id or "",
            )
        )
    return stream.getvalue()


def _select_cases(available: tuple[str, ...], selected: tuple[str, ...]) -> tuple[str, ...]:
    result = selected or available
    missing = [item for item in result if item not in available]
    if missing:
        raise ValueError(f"CFX cases are unavailable: {missing}")
    return tuple(dict.fromkeys(result))


def _validate_inventory_case_ids(case_ids: tuple[str, ...]) -> tuple[str, ...]:
    if not case_ids:
        raise ValueError("inventory CFX mode requires at least one case")
    result = tuple(dict.fromkeys(case_ids))
    if len(result) != len(case_ids):
        raise ValueError("inventory CFX case IDs must be unique")
    invalid = [
        case_id
        for case_id in result
        if not re.fullmatch(r"[A-Za-z0-9_-]+", case_id)
    ]
    if invalid:
        raise ValueError(f"inventory CFX case IDs are invalid: {invalid}")
    return result


def _select_conditions(request: CFXStageRequest) -> tuple[str, ...]:
    available = tuple(item.condition_id for item in request.profile.template_package.conditions)
    result = request.condition_ids or available
    missing = [item for item in result if item not in available]
    if missing:
        raise ValueError(f"CFX conditions are unavailable: {missing}")
    return tuple(dict.fromkeys(result))


def _ensure_profile(stage_root: Path, profile) -> None:
    path = stage_root / "input" / "cfx_profile.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        existing = load_cfx_profile(path)
        if existing != profile:
            raise ValueError("CFX stage profile differs from its frozen snapshot")
        return
    path.write_text(profile.model_dump_json(indent=2) + "\n", encoding="utf-8")


def _ensure_template_snapshot(
    request: CFXStageRequest,
    frozen_template: Path,
) -> None:
    source = request.template_root.expanduser().resolve()
    condition_ids = tuple(
        condition.condition_id for condition in request.profile.template_package.conditions
    )
    if not frozen_template.exists():
        for condition_id in condition_ids:
            resolve_cfx_template_package(request.profile, source, condition_id)
        _copytree(source, frozen_template)
        return
    for condition_id in condition_ids:
        resolve_cfx_template_package(request.profile, frozen_template, condition_id)
    if not source.exists():
        return
    for condition_id in condition_ids:
        resolve_cfx_template_package(request.profile, source, condition_id)


def _copytree(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".{target.name}."))
    shutil.rmtree(staging)
    shutil.copytree(source, staging)
    os.replace(staging, target)


def _copy_file(source: Path, target: Path) -> None:
    if not source.is_file() or source.stat().st_size == 0:
        raise FileNotFoundError(f"CFX input does not exist or is empty: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(f".{target.name}.tmp")
    shutil.copy2(source, staging)
    os.replace(staging, target)


def _read_json(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"required CFX source manifest does not exist: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _require_nonempty(path: Path, label: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise FileNotFoundError(f"{label} does not exist or is empty: {path}")


def _write_json(path: Path, payload: dict) -> None:
    _write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.tmp")
    staging.write_text(content, encoding="utf-8", newline="\n")
    os.replace(staging, path)
