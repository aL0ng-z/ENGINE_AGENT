"""Run M003 AutoGrid meshes from the validated geometry inventory."""

from __future__ import annotations

import csv
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil

from engine_agent.engineering.turbine.config import PipelineSettings
from engine_agent.engineering.turbine.context import RunContext
from engine_agent.engineering.turbine.cfd.mesh_profile import build_mesh_profile
from engine_agent.engineering.turbine.cfd.mesh_stage import run_mesh_stage as run_cfd_mesh_stage
from engine_agent.engineering.turbine.cfd.mesh_stage_contracts import (
    MeshAttemptRecordV3,
    MeshCaseManifestV3,
    MeshStageRequest,
    MeshStageResult,
    load_mesh_case_manifest,
)

from engine_agent.engineering.turbine.log import RunLogger

from .io import atomic_write_json, atomic_write_text
from .resources import ResourceBundle, load_resource_bundle

_NOMINAL_BLADE_EXPANSION = 0.15
_BLADE_EXPANSION_FALLBACKS = (0.10, 0.20)
_EXPANSION_RETRY_MANIFEST = "mesh_expansion_retry_manifest.json"
_INTERSECTION_ROW_PATTERNS = (
    re.compile(
        r"Error:\s*intersection problem for\s+(stator|rotor)\s*,",
        re.IGNORECASE,
    ),
    re.compile(
        r"intersection problem between blade\s*:\s*(stator|rotor)\b",
        re.IGNORECASE,
    ),
)


def run_mesh_stage(
    run_dir: str | Path,
    *,
    settings: PipelineSettings | None = None,
    resources: ResourceBundle | None = None,
    case_ids: tuple[str, ...] = (),
    retry_failed: bool = False,
) -> MeshStageResult:
    """Mesh all or selected geometry-success cases using the built-in M003 package."""

    active_settings = settings or PipelineSettings()
    context = RunContext.resolve(run_dir, settings=active_settings, create=False)
    root = context.root
    bundle = resources or load_resource_bundle(settings=active_settings)
    geometry_manifest = context.geometry_dir / "geometry_stage_manifest.json"
    payload = _read_json(geometry_manifest)
    if payload.get("schema_version") != "wp100_geometry_stage_v1":
        raise ValueError("unsupported geometry stage manifest")
    accepted = tuple(str(value) for value in payload.get("downstream_case_ids", ()))
    if not accepted:
        raise ValueError("geometry stage has no successful cases")
    selected = _select(accepted, case_ids)
    geometry_rows = _geometry_rows(context.geometry_dir / "geometry_cases.csv")
    inventory = tuple((case_id, root / geometry_rows[case_id]) for case_id in accepted)
    profile = build_mesh_profile(
        bundle.mesh_template,
        package_id=bundle.mesh_template_id,
    )
    profile = profile.model_copy(
        update={
            "execution": profile.execution.model_copy(
                update={"timeout_seconds": active_settings.mesh_timeout_seconds}
            )
        }
    )
    if active_settings.autogrid_executable is None:
        raise ValueError("autogrid_executable is not configured")
    request = MeshStageRequest(
        executable=active_settings.autogrid_executable,
        output_root=root,
        geomturbo_cases=inventory,
        source_manifest=geometry_manifest,
        case_ids=selected,
        template_root=bundle.mesh_template,
        retry_failed=retry_failed,
        profile=profile,
        worker_count=active_settings.mesh_worker_count,
    )
    with RunLogger(context).timed_stage("mesh") as outcome:
        result = run_cfd_mesh_stage(request)
        result = _recover_intersection_failures(
            root,
            request,
            result,
            selected_case_ids=selected,
            geometry_rows=geometry_rows,
        )
        outcome.status = result.manifest.status
        return result


def _recover_intersection_failures(
    root: Path,
    request: MeshStageRequest,
    result: MeshStageResult,
    *,
    selected_case_ids: tuple[str, ...],
    geometry_rows: dict[str, str],
) -> MeshStageResult:
    mesh_root = root / "cfd" / "mesh"
    retry_path = mesh_root / _EXPANSION_RETRY_MANIFEST
    retry_payload = _load_retry_manifest(retry_path)
    while True:
        _reconcile_retry_records(root, retry_payload)
        scheduled: list[str] = []
        for case_id in selected_case_ids:
            case_manifest_path = _retry_case_manifest_path(mesh_root, case_id)
            if not case_manifest_path.is_file():
                continue
            case_manifest = load_mesh_case_manifest(case_manifest_path)
            if case_manifest.status != "failed":
                continue
            trigger = case_manifest.attempts[-1]
            pending = _pending_retry(retry_payload, case_id, trigger.attempt_id)
            if pending is not None:
                _set_row_expansion(
                    root / str(pending["mesh_geomturbo_path"]),
                    str(pending["row"]),
                    float(pending["to_hub_factor"]),
                    float(pending["to_shroud_factor"]),
                )
                scheduled.append(case_id)
                continue
            row = _intersection_failure_row(root, trigger)
            if row is None:
                continue
            frozen_geomturbo = (
                mesh_root / "input" / "geomturbo" / f"{case_id}.geomTurbo"
            )
            current_hub, current_shroud = _read_row_expansion(
                frozen_geomturbo,
                row,
            )
            target = _next_expansion_factor(current_hub, current_shroud)
            if target is None:
                continue
            trigger = _archive_flat_failure_attempt(
                root,
                case_manifest_path,
                case_manifest,
            )
            retry_attempt_id = f"A{len(case_manifest.attempts) + 1:04d}"
            record: dict[str, object] = {
                "case_id": case_id,
                "row": row,
                "nominal_geomturbo_path": geometry_rows[case_id],
                "mesh_geomturbo_path": frozen_geomturbo.relative_to(root).as_posix(),
                "trigger_attempt_id": trigger.attempt_id,
                "trigger_failure_manifest_path": trigger.manifest_path,
                "trigger_stdout_path": (f"{trigger.attempt_path}/autogrid.stdout.log"),
                "detected_failure": (
                    "mesh_3d cannot compute blade/flow-path intersection on all layers"
                ),
                "from_hub_factor": current_hub,
                "from_shroud_factor": current_shroud,
                "to_hub_factor": target,
                "to_shroud_factor": target,
                "retry_attempt_id": retry_attempt_id,
                "retry_status": "pending",
            }
            retry_payload["retries"].append(record)
            _save_retry_manifest(retry_path, retry_payload)
            _set_row_expansion(frozen_geomturbo, row, target, target)
            scheduled.append(case_id)
        if not scheduled:
            break
        result = run_cfd_mesh_stage(
            replace(
                request,
                case_ids=tuple(scheduled),
                retry_failed=True,
            )
        )
        _reconcile_retry_records(root, retry_payload)
        _save_retry_manifest(retry_path, retry_payload)
    if retry_payload["retries"]:
        _save_retry_manifest(retry_path, retry_payload)
    return _restore_stage_selection(result, selected_case_ids)


def _intersection_failure_row(
    root: Path,
    attempt: MeshAttemptRecordV3,
) -> str | None:
    stdout_path = root / attempt.attempt_path / "autogrid.stdout.log"
    if not stdout_path.is_file():
        return None
    text = stdout_path.read_text(encoding="utf-8", errors="replace")
    return _intersection_failure_row_from_text(text)


def _intersection_failure_row_from_text(text: str) -> str | None:
    """Return the failed row for both supported AutoGrid intersection messages."""

    if "AUTOGRID_STAGE mesh_3d (0," not in text:
        return None
    markers = (
        "cannot compute intersection on all layers",
        "intersection problem between blade",
    )
    lowered = text.lower()
    if not any(marker in lowered for marker in markers):
        return None
    matches = {
        value.lower()
        for pattern in _INTERSECTION_ROW_PATTERNS
        for value in pattern.findall(text)
    }
    return matches.pop() if len(matches) == 1 else None


def _read_row_expansion(path: Path, row: str) -> tuple[float, float]:
    block = _geomturbo_row_block(path.read_text(encoding="utf-8-sig"), row)
    values: list[float] = []
    for boundary in ("hub", "shroud"):
        matches = re.findall(
            rf"(?im)^\s*blade_expansion_factor_{boundary}\s+([^\s#]+)",
            block,
        )
        if len(matches) != 1:
            raise ValueError(
                f"GeomTurbo row {row!r} must define one {boundary} expansion"
            )
        values.append(float(matches[0]))
    return values[0], values[1]


def _set_row_expansion(
    path: Path,
    row: str,
    hub_factor: float,
    shroud_factor: float,
) -> None:
    text = path.read_text(encoding="utf-8-sig")
    block = _geomturbo_row_block(text, row)
    updated = block
    for boundary, value in (("hub", hub_factor), ("shroud", shroud_factor)):
        updated, count = re.subn(
            rf"(?im)^(\s*blade_expansion_factor_{boundary}\s+)[^\s#]+",
            rf"\g<1>{value:.2f}",
            updated,
        )
        if count != 1:
            raise ValueError(
                f"GeomTurbo row {row!r} must define one {boundary} expansion"
            )
    if updated != block:
        atomic_write_text(path, text.replace(block, updated, 1))


def _geomturbo_row_block(text: str, row: str) -> str:
    blocks = re.findall(
        r"(?ims)^\s*NI_BEGIN\s+NIBlade\b.*?^\s*NI_END\s+NIBlade\s*$",
        text,
    )
    marker = re.compile(rf"(?im)^\s*NAME\s+{re.escape(row)}_blade\s*$")
    matches = [block for block in blocks if marker.search(block)]
    if len(matches) != 1:
        raise ValueError(f"GeomTurbo must contain one NIBlade block for row {row!r}")
    return matches[0]


def _next_expansion_factor(hub_factor: float, shroud_factor: float) -> float | None:
    if hub_factor != shroud_factor:
        return None
    sequence = (_NOMINAL_BLADE_EXPANSION, *_BLADE_EXPANSION_FALLBACKS)
    for current, following in zip(sequence, sequence[1:]):
        if abs(hub_factor - current) <= 1e-12:
            return following
    return None


def _load_retry_manifest(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {
            "schema_version": "wp100_mesh_expansion_retry_v1",
            "nominal_factor": _NOMINAL_BLADE_EXPANSION,
            "fallback_factors": list(_BLADE_EXPANSION_FALLBACKS),
            "status": "pending",
            "retries": [],
        }
    payload = _read_json(path)
    if payload.get("schema_version") != "wp100_mesh_expansion_retry_v1":
        raise ValueError("unsupported mesh expansion retry manifest")
    if payload.get("nominal_factor") != _NOMINAL_BLADE_EXPANSION:
        raise ValueError("mesh expansion retry nominal factor differs")
    if payload.get("fallback_factors") != list(_BLADE_EXPANSION_FALLBACKS):
        raise ValueError("mesh expansion retry fallback factors differ")
    if not isinstance(payload.get("retries"), list):
        raise ValueError("mesh expansion retry records must be a list")
    return payload


def _pending_retry(
    payload: dict[str, object],
    case_id: str,
    trigger_attempt_id: str,
) -> dict[str, object] | None:
    matches = [
        record
        for record in payload["retries"]
        if record.get("case_id") == case_id
        and record.get("trigger_attempt_id") == trigger_attempt_id
        and record.get("retry_status") == "pending"
    ]
    if len(matches) > 1:
        raise ValueError(
            "mesh expansion retry manifest contains duplicate pending records"
        )
    return matches[0] if matches else None


def _reconcile_retry_records(root: Path, payload: dict[str, object]) -> None:
    mesh_root = root / "cfd" / "mesh"
    for record in payload["retries"]:
        if record.get("retry_status") != "pending":
            continue
        case_id = str(record["case_id"])
        case_manifest_path = _retry_case_manifest_path(mesh_root, case_id)
        if not case_manifest_path.is_file():
            continue
        case_manifest = load_mesh_case_manifest(case_manifest_path)
        retry_attempt_id = str(record["retry_attempt_id"])
        matching = [
            attempt
            for attempt in case_manifest.attempts
            if attempt.attempt_id == retry_attempt_id
        ]
        if matching:
            record["retry_status"] = matching[0].status


def _retry_case_manifest_path(mesh_root: Path, case_id: str) -> Path:
    """Resolve both multi-case and single-case flat mesh layouts."""

    nested = mesh_root / case_id / "mesh_case_manifest.json"
    if nested.is_file():
        return nested
    return mesh_root / "mesh_case_manifest.json"


def _archive_flat_failure_attempt(
    root: Path,
    case_manifest_path: Path,
    case_manifest: MeshCaseManifestV3,
) -> MeshAttemptRecordV3:
    """Keep flat-layout failure diagnostics before AutoGrid replaces the directory."""

    trigger = case_manifest.attempts[-1]
    if trigger.attempt_path != "cfd/mesh":
        return trigger
    archive_relative = f"cfd/mesh/{case_manifest.case_id}/attempt_{len(case_manifest.attempts):04d}"
    archive_root = root / archive_relative
    archive_root.mkdir(parents=True, exist_ok=True)
    source_root = root / trigger.attempt_path
    for name in (
        "failure_manifest.json",
        "autogrid.stdout.log",
        "autogrid.stderr.log",
        "autogrid_batch.py",
    ):
        source = source_root / name
        if source.is_file():
            shutil.copy2(source, archive_root / name)
    archived_manifest = archive_root / "failure_manifest.json"
    if not archived_manifest.is_file():
        raise FileNotFoundError(
            f"AutoGrid failure manifest is missing before retry: {archived_manifest}"
        )
    archived_trigger = trigger.model_copy(
        update={
            "attempt_path": archive_relative,
            "manifest_path": f"{archive_relative}/failure_manifest.json",
        }
    )
    updated = case_manifest.model_copy(
        update={
            "attempts": (*case_manifest.attempts[:-1], archived_trigger),
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    )
    atomic_write_text(case_manifest_path, updated.model_dump_json(indent=2) + "\n")
    return archived_trigger


def _save_retry_manifest(path: Path, payload: dict[str, object]) -> None:
    statuses = [str(record["retry_status"]) for record in payload["retries"]]
    latest_by_case = {
        str(record["case_id"]): str(record["retry_status"])
        for record in payload["retries"]
    }
    payload["status"] = (
        "running"
        if "pending" in statuses
        else (
            "completed"
            if latest_by_case
            and all(status == "completed" for status in latest_by_case.values())
            else "partial"
        )
    )
    payload["updated_at_utc"] = datetime.now(timezone.utc).isoformat()
    atomic_write_json(path, payload)


def _restore_stage_selection(
    result: MeshStageResult,
    selected_case_ids: tuple[str, ...],
) -> MeshStageResult:
    selected = {
        summary.status
        for summary in result.manifest.cases
        if summary.case_id in selected_case_ids
    }
    if "stopped" in selected:
        status = "stopped"
    elif "failed" in selected:
        status = "partial"
    else:
        status = "completed"
    manifest = type(result.manifest).model_validate(
        {
            **result.manifest.model_dump(mode="python"),
            "status": status,
            "last_selected_case_ids": selected_case_ids,
        }
    )
    atomic_write_text(result.manifest_path, manifest.model_dump_json(indent=2) + "\n")
    return MeshStageResult(
        project_root=result.project_root,
        stage_root=result.stage_root,
        manifest_path=result.manifest_path,
        manifest=manifest,
    )


def _geometry_rows(path: Path) -> dict[str, str]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = tuple(csv.DictReader(stream))
    result = {
        str(row["case_id"]): str(row["geomturbo_path"])
        for row in rows
        if row.get("status") == "success" and row.get("geomturbo_path")
    }
    if len(result) != len(rows) - sum(row.get("status") != "success" for row in rows):
        raise ValueError("geometry case table contains duplicated success case IDs")
    return result


def _select(available: tuple[str, ...], selected: tuple[str, ...]) -> tuple[str, ...]:
    result = selected or available
    if len(result) != len(set(result)):
        raise ValueError("mesh case selection contains duplicates")
    missing = [case_id for case_id in result if case_id not in available]
    if missing:
        raise ValueError(f"mesh cases are unavailable: {missing}")
    return result


def _read_json(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise FileNotFoundError(f"geometry stage manifest is missing: {path}")
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("geometry stage manifest root must be an object")
    return payload
