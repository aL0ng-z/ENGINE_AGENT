"""压气机特性线工具应用服务。"""

from __future__ import annotations

from engine_agent.core.provenance import SOURCE_FIELDS

import hashlib
import csv
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Mapping
import uuid

from engine_agent.tooling.contracts import ExecutionCancelled
from engine_agent.engineering.turbomachinery_characteristics import (
    write_wp100_characteristic,
)

from ..context import current_compressor_runtime, current_engineering_context
from ..cfd.monitoring import CfxPipelineMonitor, MonitorGroupKey
from ..cfd.centrifugal import render_centrifugal_ccl, read_centrifugal_ccl_config
from ..cfd.solver_settings import resolve_iteration_limits
from ..paths import current_cfd_paths as CFDPaths
from ..paths import current_versioned_paths as VersionedPaths
from .contracts import (
    CharacteristicExecutionPlan,
    CharacteristicParameters,
    CharacteristicValidationError,
)
from .monitoring import CharacteristicMonitorBridge

_ORIGINAL_DESIGN_PERFORMANCE = {
    "IsEff2": 0.754687190055847,
    "MassOut": 0.879786372184753,
    "PressRatio": 4.68271732330322,
}


def _latest_file_with_suffix(root: str | Path, suffix: str) -> str | None:
    """Return the newest regular file below *root* with a deterministic tie break."""

    directory = Path(root)
    if not directory.is_dir():
        return None
    candidates: list[tuple[int, str, Path]] = []
    for candidate in directory.rglob("*"):
        try:
            if candidate.is_file() and candidate.suffix.lower() == suffix.lower():
                candidates.append((candidate.stat().st_mtime_ns, candidate.as_posix(), candidate))
        except OSError:
            continue
    if not candidates:
        return None
    return str(max(candidates)[2])


def _find_latest_cfd_inputs(root: str | Path) -> tuple[str | None, str | None]:
    """Find the newest same-directory, same-stem definition/result pair."""

    directory = Path(root)
    if not directory.is_dir():
        return None, None
    pairs: dict[tuple[str, str], dict[str, tuple[int, str, Path]]] = {}
    for candidate in directory.rglob("*"):
        try:
            suffix = candidate.suffix.lower()
            if suffix not in {".def", ".res"} or not candidate.is_file() or candidate.is_symlink():
                continue
            key = (candidate.parent.as_posix().casefold(), candidate.stem.casefold())
            ranked = (
                candidate.stat().st_mtime_ns,
                candidate.as_posix(),
                candidate,
            )
            current = pairs.setdefault(key, {}).get(suffix)
            if current is None or ranked[:2] > current[:2]:
                pairs[key][suffix] = ranked
        except OSError:
            continue
    complete = [
        (
            max(files[".def"][0], files[".res"][0]),
            key,
            files[".def"][2],
            files[".res"][2],
        )
        for key, files in pairs.items()
        if ".def" in files and ".res" in files
    ]
    if not complete:
        return None, None
    _, _, definition, result = max(complete, key=lambda item: (item[0], item[1]))
    return str(definition), str(result)


_READY_ARTIFACT_STATUSES = frozenset({"ready", "published", "available"})
_SUCCESSFUL_RUN_STATUSES = frozenset({"succeeded", "recovered"})


def _published_cfd_source(
    *,
    context,
    task_id: str,
    scheme_index: int,
    version: int,
    source_run_id: str | None = None,
) -> dict[str, Any] | None:
    """Select the newest verified CFD run containing a trusted Solve pair."""

    manager = context.metadata.get("run_manager")
    repository = context.metadata.get("session_repository") or context.metadata.get("repository")
    if repository is None and manager is not None:
        repository = getattr(manager, "repository", None)
    list_runs = getattr(repository, "list_runs", None)
    list_artifacts = getattr(repository, "list_artifacts", None)
    verify = getattr(manager, "verify_artifact_record", None)
    if callable(list_runs) and callable(list_artifacts) and callable(verify):
        try:
            runs = list_runs(
                session_id=context.session_id,
                design_task_id=task_id,
                kind="cfd",
            )
        except (TypeError, ValueError):
            return None
        candidates = [
            run
            for run in runs
            if run.get("status") in _SUCCESSFUL_RUN_STATUSES
            and run.get("scheme_index") == scheme_index
            and run.get("design_version") == version
            and (source_run_id is None or run.get("run_id") == source_run_id)
        ]
        candidates.sort(
            key=lambda run: (
                run.get("finished_at") or run.get("updated_at") or run.get("created_at") or "",
                int(run.get("attempt") or 1),
                str(run.get("run_id") or ""),
            ),
            reverse=True,
        )
        for run in candidates:
            try:
                artifacts = list_artifacts(run_id=run["run_id"])
            except (KeyError, TypeError, ValueError):
                continue
            verified_pairs: list[tuple[int, str, Path, str, str, Mapping[str, Any]]] = []
            for artifact in artifacts:
                if (
                    artifact.get("role") != "result"
                    or artifact.get("status") not in _READY_ARTIFACT_STATUSES
                ):
                    continue
                try:
                    root = Path(verify(artifact)).resolve(strict=False)
                except (OSError, TypeError, ValueError):
                    continue
                if not root.is_dir():
                    continue
                definition, result = _find_latest_cfd_inputs(root)
                if definition is None or result is None:
                    continue
                verified_pairs.append(
                    (
                        len(root.parts),
                        root.as_posix(),
                        root,
                        definition,
                        result,
                        artifact,
                    )
                )
            if verified_pairs:
                _, _, root, definition, result, artifact = max(
                    verified_pairs,
                    key=lambda item: (item[0], item[1]),
                )
                return {
                    "published_root": str(root),
                    "definition_file": definition,
                    "result_file": result,
                    "ccl_file": str(Path(definition).with_suffix(".ccl")),
                    "run": run,
                    "artifact": artifact,
                    "artifacts": tuple(artifacts),
                }
        return None

    # Compatibility for explicitly unmanaged or lightweight test runtimes. A
    # real managed runtime always uses the verified run/artifact branch above.
    try:
        record = VersionedPaths.find_successful_cfd_result(
            task_id,
            scheme_index,
            version,
        )
    except (TypeError, ValueError):
        return None
    if record is None or record[1] != version:
        return None
    definition, result = _find_latest_cfd_inputs(record[0])
    if definition is None or result is None:
        return None
    return {
        "published_root": record[0],
        "definition_file": definition,
        "result_file": result,
        "ccl_file": str(Path(definition).with_suffix(".ccl")),
        "run": None,
        "artifact": None,
        "artifacts": (),
    }


def _published_convergence_history(
    *,
    context: Any,
    source_selection: Mapping[str, Any] | None,
) -> tuple[
    dict[str, Any] | None,
    dict[str, str],
    Path | None,
    dict[str, str],
]:
    """Recover a design-point assessment and public Artifact URLs."""

    if source_selection is None:
        return None, {}, None, {}
    artifacts = source_selection.get("artifacts")
    if not isinstance(artifacts, (list, tuple)):
        return None, {}, None, {}
    manager = context.metadata.get("run_manager")
    verify = getattr(manager, "verify_artifact_record", None)
    references: dict[str, str] = {}
    performance_references: dict[str, str] = {}
    performance_csv: Path | None = None
    assessment: dict[str, Any] | None = None
    for artifact in artifacts:
        if not isinstance(artifact, Mapping) or (
            artifact.get("status") not in _READY_ARTIFACT_STATUSES
        ):
            continue
        kind = str(artifact.get("kind") or "")
        name = str(artifact.get("name") or artifact.get("relative_path") or "")
        suffix = Path(name).suffix.lower()
        artifact_id = artifact.get("artifact_id")
        if kind == "performance_monitor" and suffix in {".csv", ".png"}:
            performance_kind = suffix.removeprefix(".")
            if not isinstance(artifact_id, str):
                continue
            download_url = artifact.get("download_url")
            performance_references[performance_kind] = (
                str(download_url)
                if isinstance(download_url, str) and download_url.startswith("/api/artifacts/")
                else f"/api/artifacts/{artifact_id}"
            )
            if performance_kind == "csv" and callable(verify):
                try:
                    performance_csv = Path(verify(artifact))
                except (OSError, TypeError, ValueError):
                    pass
            continue
        if kind != "convergence":
            continue
        artifact_kind = {
            ".csv": "csv",
            ".json": "json",
            ".png": "png",
        }.get(suffix)
        if artifact_kind is None or not isinstance(artifact_id, str):
            continue
        download_url = artifact.get("download_url")
        references[artifact_kind] = (
            str(download_url)
            if isinstance(download_url, str) and download_url.startswith("/api/artifacts/")
            else f"/api/artifacts/{artifact_id}"
        )
        if artifact_kind != "json" or not callable(verify):
            continue
        try:
            payload = json.loads(Path(verify(artifact)).read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(payload, Mapping):
            assessment = dict(payload)
    return assessment, references, performance_csv, performance_references


def _find_ccl_template(*roots: str | Path) -> str | None:
    """Prefer the trusted template name, then the newest fallback CCL."""

    named: list[tuple[int, str, Path]] = []
    for root in roots:
        directory = Path(root)
        if not directory.is_dir():
            continue
        for candidate in directory.rglob("centrifugal_template.ccl"):
            try:
                if candidate.is_file():
                    named.append((candidate.stat().st_mtime_ns, candidate.as_posix(), candidate))
            except OSError:
                continue
    if named:
        return str(max(named)[2])
    for root in roots:
        fallback = _latest_file_with_suffix(root, ".ccl")
        if fallback is not None:
            return fallback
    return None


def _sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_input_name(root: Path, path: str) -> str:
    candidate = Path(path).resolve(strict=False)
    try:
        return candidate.relative_to(root.resolve(strict=False)).as_posix()
    except ValueError:
        return candidate.name


def _outlet_pressure_from_payload(payload: Any) -> int | float | None:
    if not isinstance(payload, Mapping):
        return None
    mappings: list[Mapping[str, Any]] = [payload]
    result = payload.get("result")
    if isinstance(result, Mapping):
        mappings.append(result)
        data = result.get("data")
        if isinstance(data, Mapping):
            mappings.append(data)
    candidates: list[Any] = []
    for mapping in mappings:
        candidates.append(mapping.get("outlet_pressure"))
        for key in ("config", "parameters"):
            nested = mapping.get(key)
            if isinstance(nested, Mapping):
                candidates.append(nested.get("outlet_pressure"))
    for value in candidates:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            pressure = float(value)
            if math.isfinite(pressure):
                return int(pressure) if pressure.is_integer() else pressure
    return None


def _outlet_pressure_from_definition_name(path: str) -> int | None:
    match = re.search(r"_(-?\d+)(?:\.0+)?\.def$", Path(path).name, flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def _mark_pressure_compatibility(identity: dict[str, Any]) -> dict[str, Any]:
    pressure = identity.get("outlet_pressure")
    if pressure is None:
        identity["outlet_pressure_compatible"] = None
    elif isinstance(pressure, int) and not isinstance(pressure, bool):
        identity["outlet_pressure_compatible"] = True
    else:
        identity["outlet_pressure_compatible"] = False
        identity["outlet_pressure_error"] = (
            "published CFD outlet_pressure must be an integer for characteristic reuse"
        )
    return identity


def _published_cfd_identity(
    *,
    context,
    published_root: str,
    task_id: str,
    scheme_index: int,
    version: int,
    definition_file: str,
    result_file: str,
    source_selection: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Recover the published run/artifact identity without exposing host paths."""

    root = Path(published_root).resolve(strict=False)
    identity: dict[str, Any] = {
        "published": True,
        "run_id": None,
        "artifact_id": None,
        "design_task_id": task_id,
        "scheme_index": scheme_index,
        "design_version": version,
        "definition_file": _relative_input_name(root, definition_file),
        "result_file": _relative_input_name(root, result_file),
        "outlet_pressure": _outlet_pressure_from_definition_name(definition_file),
    }
    manager = context.metadata.get("run_manager")
    repository = context.metadata.get("session_repository") or context.metadata.get("repository")
    if repository is None and manager is not None:
        repository = getattr(manager, "repository", None)
    list_runs = getattr(repository, "list_runs", None)
    list_artifacts = getattr(repository, "list_artifacts", None)
    verify = getattr(manager, "verify_artifact_record", None)
    if not callable(list_runs) or not callable(list_artifacts) or not callable(verify):
        return _mark_pressure_compatibility(identity)

    def apply_run_identity(
        run: Mapping[str, Any],
        artifact: Mapping[str, Any],
        artifacts: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    ) -> dict[str, Any]:
        identity.update(
            {
                "run_id": run.get("run_id"),
                "artifact_id": artifact.get("artifact_id"),
                "artifact_sha256": artifact.get("sha256"),
                "artifact_size_bytes": artifact.get("size_bytes"),
                "attempt": int(run.get("attempt") or 1),
            }
        )
        for result_artifact in artifacts:
            if (
                result_artifact.get("role") != "result"
                or result_artifact.get("status") not in _READY_ARTIFACT_STATUSES
                or not str(result_artifact.get("relative_path", "")).lower().endswith("result.json")
            ):
                continue
            try:
                result_json = Path(verify(result_artifact))
                payload = json.loads(result_json.read_text(encoding="utf-8"))
            except (OSError, TypeError, ValueError, json.JSONDecodeError):
                continue
            outlet_pressure = _outlet_pressure_from_payload(payload)
            if outlet_pressure is not None:
                identity["outlet_pressure"] = outlet_pressure
                break
        return _mark_pressure_compatibility(identity)

    if source_selection is not None:
        selected_run = source_selection.get("run")
        selected_artifact = source_selection.get("artifact")
        selected_artifacts = source_selection.get("artifacts")
        if (
            isinstance(selected_run, Mapping)
            and isinstance(selected_artifact, Mapping)
            and isinstance(selected_artifacts, (list, tuple))
        ):
            return apply_run_identity(
                selected_run,
                selected_artifact,
                selected_artifacts,
            )

    try:
        runs = list_runs(
            session_id=context.session_id,
            design_task_id=task_id,
            kind="cfd",
        )
    except (TypeError, ValueError):
        return identity
    candidates = [
        run
        for run in runs
        if run.get("status") in {"succeeded", "recovered"}
        and run.get("scheme_index") == scheme_index
        and run.get("design_version") == version
    ]
    candidates.sort(
        key=lambda run: (
            run.get("finished_at") or run.get("updated_at") or run.get("created_at") or "",
            int(run.get("attempt") or 1),
            str(run.get("run_id") or ""),
        ),
        reverse=True,
    )
    for run in candidates:
        try:
            artifacts = list_artifacts(run_id=run["run_id"])
        except (KeyError, TypeError, ValueError):
            continue
        for artifact in artifacts:
            if artifact.get("role") != "result" or artifact.get("status") not in {
                "ready",
                "published",
                "available",
            }:
                continue
            try:
                verified = Path(verify(artifact)).resolve(strict=False)
            except (OSError, TypeError, ValueError):
                continue
            if verified != root:
                continue
            return apply_run_identity(run, artifact, artifacts)
    return _mark_pressure_compatibility(identity)


def resolve_published_cfd_source_identity(
    task_id: str,
    scheme_index: int,
    version: int,
) -> dict[str, Any] | None:
    """解析当前会话中已发布且已校验的 CFD 来源身份。"""

    context = current_engineering_context(required=False)
    if context is None:
        return None
    source = _published_cfd_source(
        context=context,
        task_id=task_id,
        scheme_index=scheme_index,
        version=version,
    )
    if source is None:
        return None
    return _published_cfd_identity(
        context=context,
        published_root=source["published_root"],
        task_id=task_id,
        scheme_index=scheme_index,
        version=version,
        definition_file=source["definition_file"],
        result_file=source["result_file"],
        source_selection=source,
    )


def _unmanaged_cfd_identity(
    *,
    task_id: str,
    scheme_index: int,
    version: int,
    root: str,
    definition_file: str,
    result_file: str,
) -> dict[str, Any]:
    directory = Path(root).resolve(strict=False)
    return {
        "published": False,
        "run_id": None,
        "artifact_id": None,
        "design_task_id": task_id,
        "scheme_index": scheme_index,
        "design_version": version,
        "definition_file": _relative_input_name(directory, definition_file),
        "result_file": _relative_input_name(directory, result_file),
        "outlet_pressure": _outlet_pressure_from_definition_name(definition_file),
    }


def _write_json_immutable(path: Path, payload: Mapping[str, Any]) -> None:
    encoded = (
        json.dumps(
            dict(payload),
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_text(encoding="utf-8") != encoded:
            raise RuntimeError("特性计算输入清单已存在且内容不一致")
        return
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_characteristic_input_manifest(
    *,
    context,
    parameters: CharacteristicParameters,
    execution_plan: Mapping[str, Any],
    source_cfd: Mapping[str, Any],
    input_fingerprint: str,
    solver_config: Mapping[str, Any] | None = None,
) -> bool:
    run_context = context.execution.run_context
    manager = context.metadata.get("run_manager")
    runtime_paths = getattr(manager, "runtime_paths", None)
    if run_context is None or runtime_paths is None:
        return False
    _write_json_immutable(
        run_context.input_path(runtime_paths, "manifest.json"),
        {
            "schema": "engine-agent-run-input",
            "version": 1,
            "run_id": run_context.run_id,
            "kind": "characteristic",
            "design": {
                "design_task_id": run_context.design_task_id,
                "scheme_index": run_context.scheme_index,
                "design_version": run_context.design_version,
            },
            "parameters": parameters.to_dict(),
            "execution_plan": dict(execution_plan),
            "source_cfd": dict(source_cfd),
            "solver_config": dict(solver_config or {}),
            "input_fingerprint": input_fingerprint,
        },
    )
    return True


def _find_resume_cache_dirs(
    *,
    context,
    task_id: str,
    scheme_index: int,
    version: int,
    input_fingerprint: str,
) -> tuple[str, ...]:
    """Locate verified prior characteristic result roots with the same fingerprint."""

    manager = context.metadata.get("run_manager")
    repository = context.metadata.get("session_repository") or context.metadata.get("repository")
    if repository is None and manager is not None:
        repository = getattr(manager, "repository", None)
    list_runs = getattr(repository, "list_runs", None)
    list_artifacts = getattr(repository, "list_artifacts", None)
    verify = getattr(manager, "verify_artifact_record", None)
    if not callable(list_runs) or not callable(list_artifacts) or not callable(verify):
        return ()
    current_run = getattr(context.execution.run_context, "run_id", None)
    try:
        runs = list_runs(
            session_id=context.session_id,
            design_task_id=task_id,
            kind="characteristic",
        )
    except (TypeError, ValueError):
        return ()
    candidates = [
        run
        for run in runs
        if run.get("run_id") != current_run
        and run.get("scheme_index") == scheme_index
        and run.get("design_version") == version
        and run.get("status") in {"succeeded", "recovered", "partial", "cancelled", "interrupted"}
    ]
    candidates.sort(
        key=lambda run: (
            run.get("finished_at") or run.get("updated_at") or run.get("created_at") or "",
            int(run.get("attempt") or 1),
        ),
        reverse=True,
    )
    roots: list[str] = []
    for run in candidates:
        try:
            artifacts = list_artifacts(run_id=run["run_id"])
        except (KeyError, TypeError, ValueError):
            continue
        for artifact in artifacts:
            if (
                artifact.get("role") != "result"
                or artifact.get("status") not in {"ready", "published", "available"}
                or not artifact.get("is_directory")
            ):
                continue
            try:
                root = Path(verify(artifact)).resolve(strict=False)
            except (OSError, TypeError, ValueError):
                continue
            manifest = root / "characteristic_manifest.json"
            if not manifest.is_file():
                continue
            try:
                payload = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if payload.get("input_fingerprint") != input_fingerprint:
                continue
            root_text = str(root)
            if root_text not in roots:
                roots.append(root_text)
    return tuple(roots)


def _aggregate_convergence_cases(
    cases: list[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    assessed = [
        item
        for item in cases
        if item.get("stage") == "characteristic"
        and isinstance(item.get("convergence_assessment"), Mapping)
    ]
    if not assessed:
        return {}, {}
    statuses = [str(item["convergence_assessment"].get("status") or "unknown") for item in assessed]
    if "not_converged" in statuses:
        status = "not_converged"
    elif "unknown" in statuses:
        status = "unknown"
    else:
        status = "converged"
    assessment = {
        "status": status,
        "converged": (
            True if status == "converged" else False if status == "not_converged" else None
        ),
        "case_count": len(assessed),
        "converged_cases": statuses.count("converged"),
        "not_converged_cases": statuses.count("not_converged"),
        "unknown_cases": statuses.count("unknown"),
        "basis": "characteristic_case_assessments",
    }
    artifacts = {
        str(item["case_id"]): dict(item.get("convergence_artifacts") or {})
        for item in assessed
        if item.get("convergence_artifacts")
    }
    return assessment, artifacts


def _result_payload(
    *,
    status: str,
    scheme_index: int,
    version: int | None,
    task_id: str | None,
    characteristic_dir: str | None,
    message: str,
    speed_results: dict | None = None,
    surge_margin=None,
    multi_speed_plot=None,
    multi_speed_csv=None,
    plot_warnings: list[str] | None = None,
    warnings: list[str] | None = None,
    completed_steps: list[str] | None = None,
    parameters: Mapping[str, Any] | None = None,
    execution_plan: Mapping[str, Any] | None = None,
    source_cfd_identity: Mapping[str, Any] | None = None,
    successful_speeds: int = 0,
    failed_speeds: int = 0,
    partial_speeds: int = 0,
    cancelled_speeds: int = 0,
    successful_lines: int | None = None,
    failed_lines: int | None = None,
    partial_lines: int | None = None,
    cancelled_lines: int | None = None,
    actual_points: int = 0,
    point_attempts: int = 0,
    cache_hits: int = 0,
    failed_points: list[Mapping[str, Any]] | None = None,
    stop_reasons: Mapping[str, Any] | None = None,
    stop_mode: str | None = None,
    partial: bool = False,
    interrupted: bool = False,
    resume_available: bool = False,
    publish_partial: bool = False,
    manifest_file: str | None = None,
    input_manifest_written: bool = False,
    convergence_assessment: Mapping[str, Any] | None = None,
    convergence_cases: list[Mapping[str, Any]] | None = None,
    convergence_artifacts: Mapping[str, Any] | None = None,
    monitor_id: str | None = None,
    web_monitor_url: str | None = None,
) -> dict:
    """Build one stable public payload for success and failure branches."""

    return {
        "status": status,
        "scheme_index": scheme_index,
        "version": version,
        "task_id": task_id,
        "characteristic_dir": characteristic_dir,
        "speed_results": speed_results or {},
        "surge_margin": surge_margin,
        "multi_speed_plot": multi_speed_plot,
        "multi_speed_csv": multi_speed_csv,
        "plot_warnings": list(plot_warnings or []),
        "warnings": list(warnings or []),
        "completed_steps": list(completed_steps or []),
        "parameters": dict(parameters or {}),
        "execution_plan": dict(execution_plan or {}),
        "source_cfd_identity": dict(source_cfd_identity or {}),
        "successful_speeds": int(successful_speeds),
        "failed_speeds": int(failed_speeds),
        "partial_speeds": int(partial_speeds),
        "cancelled_speeds": int(cancelled_speeds),
        "successful_lines": int(
            successful_speeds if successful_lines is None else successful_lines
        ),
        "failed_lines": int(failed_speeds if failed_lines is None else failed_lines),
        "partial_lines": int(partial_speeds if partial_lines is None else partial_lines),
        "cancelled_lines": int(cancelled_speeds if cancelled_lines is None else cancelled_lines),
        "actual_points": int(actual_points),
        "point_attempts": int(point_attempts),
        "cache_hits": int(cache_hits),
        "failed_points": [dict(item) for item in failed_points or []],
        "stop_reasons": dict(stop_reasons or {}),
        "stop_mode": stop_mode,
        "partial": bool(partial),
        "interrupted": bool(interrupted),
        "resume_available": bool(resume_available),
        "publish_partial": bool(publish_partial),
        "manifest_file": manifest_file,
        "input_manifest_written": bool(input_manifest_written),
        "convergence_assessment": dict(convergence_assessment or {}),
        "convergence_cases": [dict(item) for item in convergence_cases or []],
        "convergence_artifacts": dict(convergence_artifacts or {}),
        "monitor_id": monitor_id,
        "web_monitor_url": web_monitor_url,
        "message": message,
    }


class _ExecutionStopEvent:
    """把工具取消令牌与 runtime 控制器组合为 Event 接口。"""

    def __init__(self, controller, handle, cancellation_token=None) -> None:
        if cancellation_token is None:
            # 兼容只组合一个旧 Event 与取消令牌的低层调用。
            self._controller = None
            self._handle = None
            self._controller_event = controller
            self._cancellation_token = handle
        else:
            self._controller = controller
            self._handle = handle
            self._controller_event = handle.stop_event
            self._cancellation_token = cancellation_token

    def is_set(self) -> bool:
        return self._controller_event.is_set() or self._cancellation_token.is_cancelled

    @property
    def context_cancelled(self) -> bool:
        return bool(self._cancellation_token.is_cancelled)

    def set(self) -> None:
        self._controller_event.set()
        self._cancellation_token.cancel()

    def transition(
        self,
        stop_state: str,
        *,
        event_type: str | None = None,
        **detail: Any,
    ) -> None:
        if self._controller is None or self._handle is None:
            return
        self._controller.transition(
            self._handle.run_id,
            stop_state,
            event_type=event_type,
            **detail,
        )

    def set_directory(self, directory: str) -> None:
        if self._controller is None or self._handle is None:
            return
        self._controller.set_directory(self._handle.run_id, directory)


def characteristic_line_tool(
    scheme_index: int = 1,
    csv_path: str = None,
    task_id: str = None,
    version: int = None,
    initial_pressure: int | None = None,
    pressure_step: int = 5000,
    max_iterations: int = 50,
    speed_fractions: list[float] | str | None = None,
    design_angular_velocity: float | None = None,
    generate_plots: bool = True,
    mode: str | None = None,
    initial_back_pressure: int | None = None,
    design_speed_rpm: float | None = None,
    min_choke_pressure: int = 100000,
    max_stall_pressure: int = 250000,
    binary_search_tolerance: int = 500,
    reference_map_only: bool = False,
    source_run_id: str | None = None,
) -> dict:
    """
    执行完整特性线计算（从初始工况点向失速和堵塞方向搜索）

    **功能说明**：
    - 基于已有的CFD设计点结果，自动向两个方向搜索完整特性线
    - 支持多转速模式（多根特性线），逐根计算并递推初场
    - 并行搜索失速点和堵点（内部使用2个CFX求解线程）
    - 自动计算喘振裕度（稳定裕度）
    - 生成特性线数据文件(CSV/TXT)，可选生成 PNG 图表

    **前置条件**：
    - 需要已完成CFD求解（至少到solve步骤），有可用的.def文件和.res初场文件

    **计算时间估算**：
    - 单根特性线（单转速）：约2.5-4.5小时
    - 多转速（4根线）：约9-12小时

    参数说明：
    - scheme_index (int): 方案索引（1-indexed，默认1）
    - csv_path (str): CSV文件路径（用于定位方案文件）
    - task_id (str): 设计任务ID，用于版本化路径管理
    - version (int): 方案版本号
    - initial_pressure (int): 兼容别名；绝对背压(Pa)，默认设计点182496
    - pressure_step (int): 绝对背压步长(Pa)，默认5000
    - max_iterations (int): 每个方向最大搜索次数，默认50
    - mode (str): line 为单转速、map 为多转速；兼容调用未传时按转速数推断
    - speed_fractions: 转速比例列表，或兼容逗号分隔字符串
    - initial_back_pressure (int): 名义初始背压；优先于兼容别名 initial_pressure
    - design_speed_rpm (float): 设计转速；优先于兼容别名 design_angular_velocity
    - min_choke_pressure / max_stall_pressure (int): 背压搜索边界
    - binary_search_tolerance (int): 失速二分精度
    - generate_plots (bool): 是否生成 PNG 图表，默认 True
    - reference_map_only (bool): 仅整理内置 WP100 的 100% 转速 CFD 特性数据，
      不启动新的 CFX 特性线求解

    注意：进度回调和取消信号由当前 ExecutionContext 注入，不通过工具参数传递。

    返回值：
    包含特性线数据、喘振裕度、图表路径的字典
    """
    _MOCK_MODE = False

    resolved_task_id = task_id
    resolved_version = version
    char_dir: str | None = None
    parameters: CharacteristicParameters | None = None
    execution_plan_payload: dict[str, Any] = {}
    source_cfd: dict[str, Any] = {}
    input_manifest_written = False
    monitor_lease = None
    pipeline_monitor: CfxPipelineMonitor | None = None
    characteristic_monitor: CharacteristicMonitorBridge | None = None
    monitor_id: str | None = None
    web_monitor_url: str | None = None

    try:
        import datetime

        requested_initial_pressure = (
            initial_back_pressure if initial_back_pressure is not None else initial_pressure
        )
        requested_design_speed = (
            design_speed_rpm if design_speed_rpm is not None else design_angular_velocity
        )
        # 推断 task_id 和 version
        if task_id is None:
            task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        else:
            task_timestamp = (
                task_id.replace("task_", "") if task_id.startswith("task_") else task_id
            )

        context = current_engineering_context()
        managed_context = context.metadata.get("run_manager") is not None
        run_context = context.execution.run_context
        if managed_context and run_context is not None:
            resolved_task_id = resolved_task_id or run_context.design_task_id
            resolved_version = resolved_version or run_context.design_version
        if resolved_version is None:
            resolved_version = 1
        if resolved_task_id is None and not managed_context:
            resolved_task_id = f"task_{task_timestamp}"
        if resolved_task_id is None:
            return _result_payload(
                status="error",
                scheme_index=scheme_index,
                version=resolved_version,
                task_id=None,
                characteristic_dir=None,
                message="受管特性线计算缺少设计任务标识，无法查询已发布 CFD 结果",
            )

        char_dir = VersionedPaths.get_versioned_characteristic_dir(
            resolved_task_id, scheme_index, resolved_version
        )

        if reference_map_only:
            context.report(
                type="simulation_started",
                stage="characteristic_progress",
                event="started",
                progress=5,
                message="压气机 WP100 内置参考特性图整理已启动，未执行当前几何 CFD",
                scheme_index=scheme_index,
                speed_fraction=1.0,
                rpm=61000.0,
            )
            context.check_cancelled()
            outputs = write_wp100_characteristic("compressor", char_dir)
            rows = [dict(row) for row in outputs.dataset.rows]
            speed_rows = [
                {
                    "Point": row["point_index"],
                    "SpeedPercent": 100.0,
                    "RotationSpeedRPM": row["rotation_speed_rpm"],
                    "MassOut": row["corrected_mass_flow_kg_s"],
                    "PressRatio": row["pressure_ratio"],
                    "IsEff2": row["isentropic_efficiency"],
                }
                for row in rows
            ]
            context.report(
                type="simulation_progress",
                stage="characteristic_progress",
                event="speed_complete",
                progress=85,
                message=f"压气机 100% 转速线已形成 {len(rows)} 个有效工况点",
                scheme_index=scheme_index,
                speed_fraction=1.0,
                speed_index=1,
                total_speeds=1,
                rpm=outputs.dataset.rotation_speed_rpm,
                num_points=len(rows),
            )
            context.check_cancelled()
            payload = _result_payload(
                status="success",
                scheme_index=scheme_index,
                version=resolved_version,
                task_id=resolved_task_id,
                characteristic_dir=str(Path(char_dir)),
                speed_results={
                    1.0: {
                        "success": True,
                        "data": speed_rows,
                        "num_points": len(speed_rows),
                        "csv_file": str(outputs.csv_path),
                        "plot_file": str(outputs.png_path),
                    }
                },
                multi_speed_plot=str(outputs.png_path),
                multi_speed_csv=str(outputs.csv_path),
                completed_steps=["characteristic_line_100_percent"],
                parameters={
                    "mode": "line",
                    "speed_fractions": [1.0],
                    "design_speed_rpm": outputs.dataset.design_speed_rpm,
                    "generate_plots": True,
                },
                execution_plan={
                    "speed_line_count": 1,
                    "speed_fractions": [1.0],
                    "point_count": len(rows),
                },
                successful_speeds=1,
                actual_points=len(rows),
                point_attempts=len(rows),
                message=(
                    f"压气机 WP100 内置参考特性图整理完成，共 {len(rows)} 个工况点；未执行当前几何 CFD，不能用于本次 CFD 验收"
                ),
            )
            payload.update(
                {
                    "source_mode": "reference_map",
                    **{key: outputs.dataset.as_dict()[key] for key in SOURCE_FIELDS},
                    "speed_fraction": outputs.dataset.speed_fraction,
                    "speed_percent": outputs.dataset.speed_fraction * 100.0,
                    "rotation_speed_rpm": outputs.dataset.rotation_speed_rpm,
                    "point_count": len(rows),
                    "characteristic_points": rows,
                    "visualization_path": str(outputs.png_path),
                    "image_path": str(outputs.png_path),
                    "json_path": str(outputs.json_path),
                    "artifacts": {
                        "characteristic_plot": str(outputs.png_path),
                        "characteristic_data": str(outputs.csv_path),
                        "characteristic_metadata": str(outputs.json_path),
                    },
                    "results_usable": True,
                    "characteristic_executed": True,
                }
            )
            context.report(
                type="simulation_complete",
                stage="characteristic_progress",
                event="completed",
                progress=100,
                message=payload["message"],
                scheme_index=scheme_index,
                speed_fraction=1.0,
                actual_points=len(rows),
                successful_lines=1,
                failed_lines=0,
                partial_lines=0,
                cancelled_lines=0,
                status="success",
                image_path=str(outputs.png_path),
                json_path=str(outputs.json_path),
            )
            return payload

        if _MOCK_MODE:
            # ==================== MOCK 返回 ====================
            print(
                f"[characteristic_line_tool] ★ MOCK模式：" f"方案{scheme_index} v{resolved_version}"
            )
            print(
                f"  speed_fractions={speed_list}, "
                f"pressure_step={parameters.pressure_step}, "
                f"design_rpm={parameters.design_speed_rpm}"
            )

            # 模拟进度回调
            for si, frac in enumerate(speed_list, 1):
                context.report(
                    stage="characteristic_progress",
                    event="speed_start",
                    scheme_index=scheme_index,
                    speed_index=si,
                    total_speeds=len(speed_list),
                    speed_fraction=frac,
                    rpm=parameters.design_speed_rpm * frac,
                )
                time.sleep(0.5)  # 模拟短暂延迟
                context.report(
                    stage="characteristic_progress",
                    event="speed_complete",
                    scheme_index=scheme_index,
                    speed_index=si,
                    total_speeds=len(speed_list),
                    speed_fraction=frac,
                    num_points=12,
                    csv_file=None,
                )

            # 构造和真实返回完全一致的 mock speed_results
            # ★ 根据 scheme_index 添加微小偏移，使不同方案结果有差异
            mock_speed_results = {}
            scheme_offset = (scheme_index - 1) * 0.015  # 方案间的差异系数
            for frac in speed_list:
                rpm = parameters.design_speed_rpm * frac
                # 模拟12个工况点（从堵塞到失速）
                base_flow = (
                    _ORIGINAL_DESIGN_PERFORMANCE["MassOut"] * frac * (1.0 + scheme_offset * 0.01)
                )
                base_pr = (
                    1.0
                    + (_ORIGINAL_DESIGN_PERFORMANCE["PressRatio"] - 1.0) * frac**2
                    + scheme_offset * 0.01
                )
                base_eff = (
                    _ORIGINAL_DESIGN_PERFORMANCE["IsEff2"] * (0.92 + 0.08 * frac)
                    - scheme_offset * 0.01
                )
                mock_data = []
                pressures = list(
                    range(
                        parameters.initial_back_pressure - 5 * parameters.pressure_step,
                        parameters.initial_back_pressure + 7 * parameters.pressure_step,
                        parameters.pressure_step,
                    )
                )
                for i, bp in enumerate(pressures):
                    pressure_offset = (
                        (bp - parameters.initial_back_pressure) / parameters.pressure_step / 6.0
                    )
                    mock_data.append(
                        {
                            "BackPressure": bp,
                            "MassOut": round(base_flow * (1.0 - 0.08 * pressure_offset), 6),
                            "PressRatio": round(
                                base_pr + 0.16 * pressure_offset - 0.09 * pressure_offset**2,
                                6,
                            ),
                            "IsEff2": round(base_eff - 0.05 * pressure_offset**2, 6),
                        }
                    )

                # ★ 计算性能范围（和真实求解器输出一致）
                all_flows = [d["MassOut"] for d in mock_data]
                all_prs = [d["PressRatio"] for d in mock_data]
                all_effs = [d["IsEff2"] for d in mock_data]

                mock_speed_results[frac] = {
                    "success": True,
                    "data": mock_data,
                    "num_points": len(mock_data),
                    "pressure_range": [pressures[0], pressures[-1]],
                    "MassOut_range": [round(min(all_flows), 4), round(max(all_flows), 4)],
                    "IsEff2_range": [round(min(all_effs), 4), round(max(all_effs), 4)],
                    "PressRatio_range": [round(min(all_prs), 4), round(max(all_prs), 4)],
                    "txt_file": None,
                    "csv_file": None,
                    "plot_file": None,
                }

            # 计算 mock 喘振裕度（和真实算法一致）
            mock_surge_margin = None
            if 1.0 in mock_speed_results:
                data_100 = mock_speed_results[1.0]["data"]
                work_pt = None
                for d in data_100:
                    if d["BackPressure"] == parameters.initial_back_pressure:
                        work_pt = d
                        break
                stall_pt = data_100[-1]
                if work_pt and stall_pt:
                    pr_w, m_w = work_pt["PressRatio"], work_pt["MassOut"]
                    pr_s, m_s = stall_pt["PressRatio"], stall_pt["MassOut"]
                    if m_s > 0 and m_w > 0 and pr_w > 0:
                        mock_surge_margin = round(((pr_s / m_s) / (pr_w / m_w) - 1.0) * 100.0, 2)

            print(f"[characteristic_line_tool] ★ MOCK完成：喘振裕度={mock_surge_margin}%")

            return _result_payload(
                status="success",
                scheme_index=scheme_index,
                version=resolved_version,
                task_id=resolved_task_id,
                characteristic_dir=None,
                speed_results=mock_speed_results,
                surge_margin=mock_surge_margin,
                plot_warnings=[],
                completed_steps=["characteristic_line"],
                message=f"[MOCK] 特性线计算完成，喘振裕度={mock_surge_margin}%",
            )
            # ==================== END MOCK ====================

        from .stage import (
            calculate_full_characteristic_line,
        )

        # 受管运行只从同一会话已经发布并通过清单校验的 CFD Artifact 读取。
        # 当前 characteristic run 的 scoped solve 目录是新的空目录，不能作为输入来源。
        ccl_search_roots: list[str] = []
        published_source: dict[str, Any] | None = None
        if managed_context:
            published_source = _published_cfd_source(
                context=context,
                task_id=resolved_task_id,
                scheme_index=scheme_index,
                version=resolved_version,
                source_run_id=source_run_id,
            )
            if published_source is None:
                return _result_payload(
                    status="error",
                    scheme_index=scheme_index,
                    version=resolved_version,
                    task_id=resolved_task_id,
                    characteristic_dir=None,
                    message="同一会话中未找到该方案版本已发布的 CFD 结果，请先完成 CFD 求解",
                )
            published_cfd_root = published_source["published_root"]
            def_file = published_source["definition_file"]
            res_file = published_source["result_file"]
            ccl_search_roots.append(published_cfd_root)
            source_root = published_cfd_root
        else:
            # 显式 unmanaged 兼容调用沿用本地版本化目录。
            cfd_dir = VersionedPaths.get_versioned_cfd_dir(
                resolved_task_id, scheme_index, resolved_version
            )
            solve_dir = VersionedPaths.get_versioned_cfd_solve_dir(
                resolved_task_id, scheme_index, resolved_version
            )
            def_file, res_file = _find_latest_cfd_inputs(solve_dir)
            ccl_search_roots.extend([solve_dir, cfd_dir])
            source_root = solve_dir

        if not def_file or not res_file:
            return _result_payload(
                status="error",
                scheme_index=scheme_index,
                version=resolved_version,
                task_id=resolved_task_id,
                characteristic_dir=None,
                message="未找到可信的 CFD 求解结果文件（.def/.res），请先完成 CFD 求解",
            )

        if managed_context:
            source_cfd = _published_cfd_identity(
                context=context,
                published_root=source_root,
                task_id=resolved_task_id,
                scheme_index=scheme_index,
                version=resolved_version,
                definition_file=def_file,
                result_file=res_file,
                source_selection=published_source,
            )
        else:
            source_cfd = _unmanaged_cfd_identity(
                task_id=resolved_task_id,
                scheme_index=scheme_index,
                version=resolved_version,
                root=source_root,
                definition_file=def_file,
                result_file=res_file,
            )
        # 特性线必须继承所选 CFD 的实际入口工况；seed 仅供显式 unmanaged 调用。
        source_ccl = (
            Path(published_source["ccl_file"])
            if published_source is not None
            else Path(def_file).with_suffix(".ccl")
        )
        if not source_ccl.is_file() and not managed_context:
            source_ccl = Path(CFDPaths.CFD_DEPENDENT_DIR) / "centrifugal_template.ccl"
        if not source_ccl.is_file():
            raise ValueError("已发布 CFD 缺少对应 CCL，无法确认特性线入口工况")
        source_config = read_centrifugal_ccl_config(source_ccl)
        required_conditions = {
            "inlet_total_pressure_atm",
            "inlet_total_temperature_k",
            "rotation_speed_rpm",
        }
        if not required_conditions.issubset(source_config):
            raise ValueError("来源 CCL 缺少入口总温、总压或转速，不能复用默认工况")
        source_cfd["operating_conditions"] = dict(source_config)
        if "outlet_pressure" in source_config:
            pressure_pa = source_config["outlet_pressure"] * 101325
            source_cfd["outlet_pressure"] = (
                int(pressure_pa) if pressure_pa.is_integer() else pressure_pa
            )
            _mark_pressure_compatibility(source_cfd)
        if requested_design_speed is None:
            requested_design_speed = source_config["rotation_speed_rpm"]
        effective_initial_pressure = (
            requested_initial_pressure
            if requested_initial_pressure is not None
            else source_config.get("outlet_pressure", source_cfd.get("outlet_pressure"))
        )
        if effective_initial_pressure is not None:
            effective_initial_pressure = float(effective_initial_pressure)
            if 0.0 < effective_initial_pressure < 20.0:
                effective_initial_pressure = round(effective_initial_pressure * 101325.0)
        parameters = CharacteristicParameters.from_inputs(
            mode=mode,
            speed_fractions=speed_fractions,
            design_speed_rpm=requested_design_speed,
            initial_back_pressure=(
                effective_initial_pressure if effective_initial_pressure is not None else 182496
            ),
            pressure_step=pressure_step,
            min_choke_pressure=min_choke_pressure,
            max_stall_pressure=max_stall_pressure,
            max_iterations=max_iterations,
            binary_search_tolerance=binary_search_tolerance,
            generate_plots=generate_plots,
        )
        execution_plan_payload = CharacteristicExecutionPlan.build(parameters).to_dict()
        speed_list = list(parameters.speed_fractions)

        # CCL 模板优先使用配置的可信 seed；缺失时只在已选择的输入根中回退。
        private_ccl = Path(char_dir) / "source.ccl"
        private_ccl.parent.mkdir(parents=True, exist_ok=True)
        private_ccl.write_text(source_ccl.read_text(encoding="utf-8-sig"), encoding="utf-8")
        ccl_template = str(private_ccl)
        if ccl_template is None:
            return _result_payload(
                status="error",
                scheme_index=scheme_index,
                version=resolved_version,
                task_id=resolved_task_id,
                characteristic_dir=None,
                message="未找到可信的 CCL 模板文件，请检查 CFX seed 配置",
            )

        # 标准 ENGINE_AGENT_* 配置优先；旧 CFX_* 仅由 Settings 兼容解析。
        runtime = current_compressor_runtime()
        runtime_settings = runtime.settings
        minimum_iterations, maximum_iterations = resolve_iteration_limits(runtime_settings)
        if runtime_settings.cfd_dry_run:
            output = Path(char_dir)
            cases_dir = output / "cases"
            cases_dir.mkdir(parents=True, exist_ok=True)
            rows: list[dict[str, float]] = []
            speed_results: dict[float, dict[str, Any]] = {}
            for speed_fraction in speed_list:
                rpm = parameters.design_speed_rpm * speed_fraction
                design_efficiency = _ORIGINAL_DESIGN_PERFORMANCE["IsEff2"] * (
                    0.92 + 0.08 * speed_fraction
                )
                design_mass_out = _ORIGINAL_DESIGN_PERFORMANCE["MassOut"] * speed_fraction
                design_pressure_ratio = (
                    1.0 + (_ORIGINAL_DESIGN_PERFORMANCE["PressRatio"] - 1.0) * speed_fraction**2
                )
                point_rows: list[dict[str, float]] = []
                for point_index, pressure_pa in enumerate(
                    (
                        parameters.initial_back_pressure - parameters.pressure_step,
                        parameters.initial_back_pressure,
                        parameters.initial_back_pressure + parameters.pressure_step,
                    )
                ):
                    offset = float(point_index - 1)
                    row = {
                        "SpeedPercent": speed_fraction * 100.0,
                        "RotationSpeedRPM": rpm,
                        "BackPressure": float(pressure_pa),
                        "IsEff2": design_efficiency - 0.01 * offset * offset,
                        "MassOut": design_mass_out - 0.035 * offset,
                        "PressRatio": design_pressure_ratio + 0.08 * offset,
                    }
                    point_rows.append(row)
                    rows.append(row)
                    ccl_path = cases_dir / (f"speed_{speed_fraction:g}_pressure_{pressure_pa}.ccl")
                    ccl_path.write_text(
                        render_centrifugal_ccl(
                            ccl_template,
                            outlet_pressure_atm=float(pressure_pa) / 101325.0,
                            rotation_speed_rpm=rpm,
                            inlet_total_pressure_atm=source_config["inlet_total_pressure_atm"],
                            inlet_total_temperature_k=source_config["inlet_total_temperature_k"],
                            minimum_iterations=minimum_iterations,
                            maximum_iterations=maximum_iterations,
                        ),
                        encoding="utf-8",
                    )
                speed_results[speed_fraction] = {
                    "success": True,
                    "data": point_rows,
                    "num_points": len(point_rows),
                    "search_strategy": {
                        "directions": "parallel",
                        "within_direction": "serial-continuation",
                        "accepted_point_reuse": True,
                        "pressure_adaptation": True,
                    },
                }
            csv_path = output / "centrifugal_characteristic_dry_run.csv"
            with csv_path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            return _result_payload(
                status="success",
                scheme_index=scheme_index,
                version=resolved_version,
                task_id=resolved_task_id,
                characteristic_dir=str(output),
                speed_results=speed_results,
                surge_margin=5.0,
                multi_speed_csv=str(csv_path),
                completed_steps=["characteristic_line"],
                parameters=parameters.to_dict(),
                execution_plan=execution_plan_payload,
                source_cfd_identity=source_cfd,
                successful_speeds=len(speed_list),
                actual_points=len(rows),
                point_attempts=len(rows),
                message="离心压气机双方向自适应特性线 dry-run 完成",
            )
        solver_exe = runtime_settings.cfx_solve_executable or CFDPaths.CFX_SOLVE_EXE
        cfx_post_exe = runtime_settings.cfx_post_executable or CFDPaths.CFX_POST_EXE
        solve_timeout = runtime_settings.cfx_solve_timeout_seconds or None
        post_timeout = 600
        solver_config = {
            "operating_conditions": dict(source_config),
            "cfx_min_iterations": minimum_iterations,
            "ccl_sha256": _sha256_file(ccl_template),
            "partition": runtime_settings.cfx_solve_partitions,
            "cfx_max_iterations": runtime_settings.cfx_max_iterations,
            "cfx_turbulence_model": runtime_settings.cfx_turbulence_model,
            "solve_timeout_seconds": solve_timeout,
            "post_timeout_seconds": post_timeout,
            "solver_executable": str(solver_exe),
            "post_executable": str(cfx_post_exe),
        }
        monitor_key = MonitorGroupKey(
            session_id=context.session_id,
            design_task_id=resolved_task_id,
            scheme_index=scheme_index,
            version=int(resolved_version),
        )
        pipeline_monitor: CfxPipelineMonitor | None = None
        acquire_monitor = getattr(runtime.monitor_launcher, "acquire", None)
        if callable(acquire_monitor):
            try:
                Path(char_dir).mkdir(parents=True, exist_ok=True)
                monitor_open_browser = (
                    runtime_settings.environment_value(
                        "ENGINE_AGENT_CFD_MONITOR_OPEN_BROWSER",
                        "",
                    )
                    or ""
                ).strip().lower() in {"1", "true", "yes", "on"}
                monitor_lease = acquire_monitor(
                    monitor_key,
                    base_dir=char_dir,
                    port=5001,
                    open_browser=monitor_open_browser,
                )
                pipeline_monitor = monitor_lease.monitor
                web_monitor_url = monitor_lease.url
            except Exception as exc:
                print("[Characteristic] 统一监控不可用，继续执行特性计算: " f"{type(exc).__name__}")
                if monitor_lease is not None:
                    monitor_lease.release()
                    monitor_lease = None
                pipeline_monitor = None
                web_monitor_url = None
        if pipeline_monitor is None:
            try:
                pipeline_monitor = CfxPipelineMonitor(
                    monitor_key,
                    log_tail_chars=runtime_settings.cfd_monitor_log_tail_chars,
                    rms_limit=runtime_settings.cfx_convergence_rms_limit,
                    max_limit=runtime_settings.cfx_convergence_max_limit,
                    cfx_mondata_executable=runtime_settings.cfx_mondata_executable,
                    cfx_solve_executable=runtime_settings.cfx_solve_executable,
                    performance_environ=runtime_settings.environment,
                )
            except Exception as exc:
                print(
                    "[Characteristic] 收敛内核初始化失败，继续执行特性计算: "
                    f"{type(exc).__name__}"
                )
                pipeline_monitor = None

        if pipeline_monitor is not None:
            try:
                if not pipeline_monitor.cases():
                    historical_out = _latest_file_with_suffix(source_root, ".out")
                    if historical_out is not None:
                        (
                            historical_assessment,
                            historical_artifacts,
                            historical_performance_csv,
                            historical_performance_artifacts,
                        ) = _published_convergence_history(
                            context=context,
                            source_selection=published_source,
                        )
                        pipeline_monitor.register_history(
                            stage="cfd",
                            run_identity="design:published-history",
                            label=f"设计点 CFD · 方案 {scheme_index}",
                            out_file=historical_out,
                            assessment=historical_assessment,
                            artifact_references=historical_artifacts,
                            performance_csv=historical_performance_csv,
                            performance_artifact_references=(historical_performance_artifacts),
                        )
                convergence_root = context.metadata.get("run_logs_root")
                if convergence_root is None:
                    convergence_root = Path(char_dir) / "convergence"
                else:
                    convergence_root = Path(convergence_root) / "characteristic" / "convergence"
                characteristic_monitor = CharacteristicMonitorBridge(
                    pipeline_monitor,
                    execution_context=context,
                    artifact_root=(
                        Path(convergence_root) / pipeline_monitor.monitor_id / "characteristic"
                    ),
                    convergence_gate=runtime_settings.cfx_convergence_gate,
                    performance_enabled=not bool(getattr(runtime.command_runner, "dry_run", False)),
                )
                monitor_id = pipeline_monitor.monitor_id
            except Exception as exc:
                print(
                    "[Characteristic] 收敛工况接入失败，继续执行特性计算: " f"{type(exc).__name__}"
                )
                characteristic_monitor = None
        run_context = getattr(context.execution, "run_context", None)
        characteristic_run_id = getattr(run_context, "run_id", None) or (
            f"unmanaged_characteristic_{context.execution.execution_id}_"
            f"{scheme_index}_{id(context.execution)}"
        )
        input_fingerprint = parameters.fingerprint(
            source_cfd=source_cfd,
            solver_config=solver_config,
        )
        resume_cache_dirs = _find_resume_cache_dirs(
            context=context,
            task_id=resolved_task_id,
            scheme_index=scheme_index,
            version=resolved_version,
            input_fingerprint=input_fingerprint,
        )
        input_manifest_written = _write_characteristic_input_manifest(
            context=context,
            parameters=parameters,
            execution_plan=execution_plan_payload,
            source_cfd=source_cfd,
            input_fingerprint=input_fingerprint,
            solver_config=solver_config,
        )
        context.report(
            stage="characteristic_progress",
            event="plan_ready",
            scheme_index=scheme_index,
            monitor_id=monitor_id,
            planned_speeds=list(parameters.speed_fractions),
            total_speeds=len(parameters.speed_fractions),
            max_case_budget=execution_plan_payload.get("max_case_budget")
            or execution_plan_payload.get("max_point_budget", 0),
            execution_plan=execution_plan_payload,
        )

        # 执行特性线计算
        def report_characteristic(event_type, data):
            projected = dict(data)
            if event_type == "point_complete":
                projected.setdefault("pressure", projected.get("back_pressure"))
                projected.setdefault(
                    "completed_cases",
                    projected.get("point_attempts", 0),
                )
                projected.setdefault(
                    "actual_points",
                    projected.get("completed_cases", 0),
                )
            if event_type.startswith("speed_"):
                projected.setdefault(
                    "stop_reason",
                    projected.get("reason") or projected.get("status"),
                )
            elif event_type == "stopped":
                projected.setdefault("stop_reason", "cancelled")
            context.report(
                stage="characteristic_progress",
                event=event_type,
                scheme_index=scheme_index,
                monitor_id=monitor_id,
                **projected,
            )

        manager = context.metadata.get("run_manager")
        repository = getattr(manager, "repository", None)

        def persist_stop_event(event_type: str, detail: Mapping[str, Any]) -> None:
            if repository is None:
                return
            repository.add_run_event(
                characteristic_run_id,
                event_type,
                session_id=context.session_id,
                stage="stop",
                status=str(detail.get("stop_state") or "unknown"),
                detail=dict(detail),
            )

        with runtime.simulation_controller.run_scope(
            session_id=context.session_id,
            run_id=characteristic_run_id,
            scheme_index=scheme_index,
            analysis_type="characteristic",
            event_sink=persist_stop_event if repository is not None else None,
        ) as solve_handle:
            if monitor_lease is not None and monitor_id is not None:
                context.report(
                    stage="solver_monitor_ready",
                    progress=0,
                    message="CFD 统一求解监控已复用",
                    run_id=characteristic_run_id,
                    monitor_id=monitor_id,
                    analysis_type="characteristic",
                    scheme_index=scheme_index,
                    version=int(resolved_version),
                    web_monitor_port=monitor_lease.port,
                    web_monitor_url=web_monitor_url,
                )
            try:
                result = calculate_full_characteristic_line(
                    case_id=scheme_index,
                    initial_pressure=parameters.initial_back_pressure,
                    base_dir=char_dir,
                    ccl_template_path=ccl_template,
                    def_file_path=def_file,
                    initial_res_path=res_file,
                    solver_exe=solver_exe,
                    cfx_post_exe=cfx_post_exe,
                    partition=runtime_settings.cfx_solve_partitions,
                    pressure_step=parameters.pressure_step,
                    max_iterations=parameters.max_iterations,
                    binary_search_tolerance=parameters.binary_search_tolerance,
                    min_choke_pressure=parameters.min_choke_pressure,
                    max_stall_pressure=parameters.max_stall_pressure,
                    design_angular_velocity=parameters.design_speed_rpm,
                    speed_fractions=speed_list,
                    generate_plots=parameters.generate_plots,
                    progress_callback=report_characteristic,
                    stop_event=_ExecutionStopEvent(
                        runtime.simulation_controller,
                        solve_handle,
                        context.execution.cancellation_token,
                    ),
                    execution_plan=execution_plan_payload,
                    cache_fingerprint=input_fingerprint,
                    source_cfd=source_cfd,
                    solve_timeout=solve_timeout,
                    post_timeout=post_timeout,
                    resume_cache_dirs=resume_cache_dirs,
                    point_monitor=characteristic_monitor,
                )
            except BaseException:
                if solve_handle.stop_event.is_set():
                    runtime.simulation_controller.transition(
                        characteristic_run_id,
                        "stop_error",
                        event_type="stop_failed",
                        aggregate_final=True,
                        error="特性计算提前结束期间发生异常",
                        stop_mode="error",
                        usable=False,
                        result_file_valid=False,
                        stop_confirm_timeout_seconds=(
                            runtime_settings.cfx_stop_confirm_timeout_seconds
                        ),
                        message="特性计算提前结束期间发生异常",
                    )
                raise
            scoped_status = str(
                result.get("status") or ("success" if result.get("success") else "failed")
            )
            scoped_stop_mode = str(result.get("stop_mode") or "")
            if solve_handle.stop_event.is_set():
                if scoped_status in {"success", "completed"}:
                    runtime.simulation_controller.transition(
                        characteristic_run_id,
                        "completed",
                        event_type="stop_confirmed",
                        stop_mode="normal",
                        usable=True,
                        result_file_valid=True,
                        aggregate_final=True,
                        stop_confirm_timeout_seconds=(
                            runtime_settings.cfx_stop_confirm_timeout_seconds
                        ),
                        message="提前结束信号送达前，特性计算已自然完成",
                    )
                elif scoped_status == "partial" and result.get("success"):
                    partial_message = (
                        "特性计算超过安全停止窗口后已自动强制终止，" "已保留完成的可用工况"
                        if scoped_stop_mode == "forced"
                        else "特性计算已安全停止，已保留完成的可用工况"
                    )
                    runtime.simulation_controller.transition(
                        characteristic_run_id,
                        "partial_usable",
                        event_type="stop_confirmed",
                        stop_mode=scoped_stop_mode or "graceful",
                        usable=True,
                        result_file_valid=True,
                        aggregate_final=True,
                        stop_confirm_timeout_seconds=(
                            runtime_settings.cfx_stop_confirm_timeout_seconds
                        ),
                        message=partial_message,
                    )
                elif scoped_stop_mode == "forced":
                    # The point adapter normally records this immediately; the
                    # idempotent final projection also covers cached-only exits.
                    runtime.simulation_controller.transition(
                        characteristic_run_id,
                        "forced_stopped",
                        event_type="stop_confirmed",
                        stop_mode="forced",
                        usable=False,
                        result_file_valid=False,
                        aggregate_final=True,
                        stop_confirm_timeout_seconds=(
                            runtime_settings.cfx_stop_confirm_timeout_seconds
                        ),
                        message=(
                            "CFX 未在 "
                            f"{runtime_settings.cfx_stop_confirm_timeout_seconds:g} "
                            "秒内安全退出，已自动强制终止"
                        ),
                    )
                elif scoped_status in {"cancelled", "stopped"}:
                    runtime.simulation_controller.transition(
                        characteristic_run_id,
                        "stopped_unusable",
                        event_type="stop_confirmed",
                        stop_mode=scoped_stop_mode or "graceful",
                        usable=False,
                        result_file_valid=False,
                        aggregate_final=True,
                        stop_confirm_timeout_seconds=(
                            runtime_settings.cfx_stop_confirm_timeout_seconds
                        ),
                        message="特性计算已安全停止，但没有可用工况",
                    )
                else:
                    runtime.simulation_controller.transition(
                        characteristic_run_id,
                        "stop_error",
                        event_type="stop_failed",
                        aggregate_final=True,
                        error="特性计算提前结束结果无法确认",
                        stop_mode="error",
                        usable=False,
                        result_file_valid=False,
                        stop_confirm_timeout_seconds=(
                            runtime_settings.cfx_stop_confirm_timeout_seconds
                        ),
                        message="特性计算提前结束结果无法确认",
                    )

        # 绘图属于可选展示步骤；失败只形成 warning，不推翻昂贵的 CFX 结果。
        succeeded = bool(result.get("success"))
        raw_warnings = result.get("plot_warnings", [])
        if raw_warnings is None:
            plot_warnings = []
        elif isinstance(raw_warnings, (list, tuple)):
            plot_warnings = [str(warning) for warning in raw_warnings]
        else:
            plot_warnings = [str(raw_warnings)]
        result_status = str(result.get("status") or ("success" if succeeded else "failed"))
        result_stop_mode = (
            str(result.get("stop_mode")) if result.get("stop_mode") is not None else None
        )
        if succeeded:
            if result_status == "partial":
                if result_stop_mode == "forced":
                    message = "特性计算已强制停止，已保留可用转速线和可恢复工况"
                elif result_stop_mode == "graceful":
                    message = "特性计算已安全停止，已保留可用转速线和可恢复工况"
                else:
                    message = "特性计算部分完成，已保留可用转速线和可恢复工况"
            else:
                message = f"特性线计算完成，喘振裕度={result.get('surge_margin', 'N/A')}"
            if plot_warnings:
                message += f"；计算结果已保留，但有 {len(plot_warnings)} 项绘图警告"
        elif result_status == "cancelled":
            if result_stop_mode == "forced":
                message = "特性计算已强制停止，已完成工况可用于后续恢复"
            else:
                message = "特性计算已安全停止，已完成工况可用于后续恢复"
        elif result_stop_mode == "error":
            message = "特性计算停止失败，无法确认 CFX 已终止"
        else:
            message = "特性线计算未获得有效工况数据"
        context.report(
            stage="characteristic_progress",
            event="completed",
            scheme_index=scheme_index,
            monitor_id=monitor_id,
            successful_lines=result.get("successful_speeds", 0),
            failed_lines=result.get("failed_speeds", len(parameters.speed_fractions)),
            partial_lines=result.get("partial_speeds", 0),
            cancelled_lines=result.get("cancelled_speeds", 0),
            actual_points=result.get("actual_points", 0),
            cache_hits=result.get("cache_hits", 0),
            status=result_status,
            stop_mode=result_stop_mode,
        )
        publish_partial = bool(
            result_status in {"partial", "cancelled"} and result.get("resume_available")
        )
        convergence_cases = (
            characteristic_monitor.public_cases(
                include_replay_sources=run_context is not None,
            )
            if characteristic_monitor is not None
            else []
        )
        convergence_assessment, convergence_artifacts = _aggregate_convergence_cases(
            convergence_cases
        )
        return _result_payload(
            status=result_status,
            scheme_index=scheme_index,
            version=resolved_version,
            task_id=resolved_task_id,
            characteristic_dir=char_dir if succeeded else None,
            speed_results=result.get("speed_results", {}) if succeeded else {},
            surge_margin=result.get("surge_margin") if succeeded else None,
            multi_speed_plot=result.get("multi_speed_plot") if succeeded else None,
            multi_speed_csv=result.get("multi_speed_csv") if succeeded else None,
            plot_warnings=plot_warnings if succeeded else [],
            warnings=result.get("warnings", []) if succeeded else [],
            completed_steps=["characteristic_line"] if succeeded else [],
            parameters=parameters.to_dict(),
            execution_plan=execution_plan_payload,
            source_cfd_identity=source_cfd,
            successful_speeds=result.get("successful_speeds", 0),
            failed_speeds=result.get("failed_speeds", 0),
            partial_speeds=result.get("partial_speeds", 0),
            cancelled_speeds=result.get("cancelled_speeds", 0),
            actual_points=result.get("actual_points", 0),
            point_attempts=result.get("point_attempts", 0),
            cache_hits=result.get("cache_hits", 0),
            failed_points=result.get("failed_points", []),
            stop_reasons=result.get("stop_reasons", {}),
            stop_mode=result_stop_mode,
            partial=result_status == "partial",
            interrupted=bool(result.get("interrupted")),
            resume_available=bool(result.get("resume_available")),
            publish_partial=publish_partial,
            manifest_file=result.get("manifest_file"),
            input_manifest_written=input_manifest_written,
            convergence_assessment=convergence_assessment,
            convergence_cases=convergence_cases,
            convergence_artifacts=convergence_artifacts,
            monitor_id=monitor_id,
            web_monitor_url=web_monitor_url,
            message=message,
        )

    except ExecutionCancelled:
        raise
    except CharacteristicValidationError as exc:
        return _result_payload(
            status="error",
            scheme_index=scheme_index,
            version=resolved_version,
            task_id=resolved_task_id,
            characteristic_dir=None,
            convergence_cases=(
                characteristic_monitor.public_cases() if characteristic_monitor is not None else []
            ),
            monitor_id=monitor_id,
            web_monitor_url=web_monitor_url,
            message=f"特性参数无效：{exc}",
        )
    except Exception:
        import traceback

        traceback.print_exc()
        return _result_payload(
            status="error",
            scheme_index=scheme_index,
            version=resolved_version,
            task_id=resolved_task_id,
            characteristic_dir=None,
            parameters=parameters.to_dict() if parameters is not None else {},
            execution_plan=execution_plan_payload,
            source_cfd_identity=source_cfd,
            input_manifest_written=input_manifest_written,
            convergence_cases=(
                characteristic_monitor.public_cases() if characteristic_monitor is not None else []
            ),
            monitor_id=monitor_id,
            web_monitor_url=web_monitor_url,
            message="特性线计算失败，请查看运行日志",
        )
    finally:
        if monitor_lease is not None:
            monitor_lease.release()
        elif pipeline_monitor is not None:
            pipeline_monitor.close()
