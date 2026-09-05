"""Verified read boundary for immutable design versions."""

from __future__ import annotations

from collections.abc import Mapping
import csv
import json
import math
import os
from pathlib import Path
from typing import Any

from ..paths import design_storage_id


_VISIBLE_STATUSES = frozenset({"ready", "published", "available"})


class DesignReferenceError(ValueError):
    """A design identity did not resolve to a registered immutable artifact."""


def _load_json(path: Path, *, label: str) -> Mapping[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DesignReferenceError(f"invalid {label}") from exc
    if not isinstance(value, Mapping):
        raise DesignReferenceError(f"invalid {label}")
    return value


def _registered_artifact(
    manager: Any,
    *,
    relative_path: str,
    session_id: str | None,
    task_id: str,
    scheme_index: int,
    version: int,
    directory: bool,
) -> Mapping[str, Any]:
    matches = []
    for artifact in manager.repository.list_artifacts():
        if artifact.get("relative_path") != relative_path:
            continue
        if artifact.get("status") not in _VISIBLE_STATUSES:
            continue
        if session_id is not None and artifact.get("session_id") != session_id:
            continue
        if (
            artifact.get("design_task_id") != task_id
            or int(artifact.get("scheme_index") or 0) != scheme_index
            or int(artifact.get("design_version") or 0) != version
            or bool(artifact.get("is_directory")) is not directory
        ):
            continue
        try:
            manager.verify_artifact_record(artifact)
        except (OSError, TypeError, ValueError):
            continue
        matches.append(artifact)
    if not matches:
        raise DesignReferenceError(
            f"design version is not registered: {task_id}/scheme{scheme_index}/v{version}"
        )
    matches.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return matches[0]


def _resolve_legacy_reference(
    manager: Any,
    reference: str | os.PathLike[str] | None,
    *,
    session_id: str | None,
    task_id: str,
    scheme_index: int,
    version: int,
) -> Path | None:
    if reference is None:
        return None
    raw = os.fspath(reference)
    artifact = None
    if raw.startswith("/api/artifacts/"):
        artifact = manager.repository.get_artifact(raw.rsplit("/", 1)[-1])
    elif os.path.isabs(raw):
        try:
            relative = Path(os.path.abspath(raw)).relative_to(
                manager.runtime_paths.data_dir
            ).as_posix()
        except ValueError:
            return None
        artifact = next(
            (
                item
                for item in manager.repository.list_artifacts()
                if item.get("relative_path") == relative
                and item.get("status") in _VISIBLE_STATUSES
            ),
            None,
        )
    if artifact is None:
        return None
    if (
        (session_id is not None and artifact.get("session_id") != session_id)
        or artifact.get("design_task_id") != task_id
        or int(artifact.get("scheme_index") or 0) != scheme_index
        or int(artifact.get("design_version") or 0) != version
        or artifact.get("is_directory") is not False
    ):
        raise DesignReferenceError("legacy design reference identity mismatch")
    path = manager.verify_artifact_record(artifact)
    expected_name = f"scheme{scheme_index}_v{version}.csv"
    if path.name != expected_name:
        raise DesignReferenceError("legacy design reference is not the canonical CSV")
    return path


def resolve_design_version_csv(
    runtime: Any,
    manager: Any,
    task_id: str,
    scheme_index: int,
    version: int,
    *,
    session_id: str | None = None,
    legacy_reference: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve one CSV only after identity, manifest, digest, and DB checks."""

    runtime.paths.versioned.validate_components(task_id, scheme_index, version)
    storage_id = design_storage_id(task_id)
    version_dir = Path(
        runtime.paths.versioned.get_read_design_version_dir(
            task_id, scheme_index, version
        )
    )
    expected_root = Path(manager.runtime_paths.designs_dir).resolve()
    try:
        version_dir.resolve().relative_to(expected_root)
    except ValueError as exc:
        raise DesignReferenceError("design version is outside the canonical designs root") from exc

    if not version_dir.is_dir():
        legacy = _resolve_legacy_reference(
            manager,
            legacy_reference,
            session_id=session_id,
            task_id=task_id,
            scheme_index=scheme_index,
            version=version,
        )
        if legacy is not None:
            return legacy
        raise DesignReferenceError(
            f"design version does not exist: {task_id}/scheme{scheme_index}/v{version}"
        )
    manager._validate_entry(version_dir)
    task_dir = version_dir.parents[1]
    identity = _load_json(task_dir / "design.json", label="design identity")
    expected_identity = {
        "schema_version": 2,
        "parameter_contract": "centrifugal-22d-v1",
        "design_storage_id": storage_id,
        "design_task_id": task_id,
    }
    if any(identity.get(key) != value for key, value in expected_identity.items()):
        raise DesignReferenceError("design identity does not match the requested task")

    manifest = _load_json(version_dir / "manifest.json", label="design manifest")
    expected_relative = Path(
        "designs",
        storage_id,
        f"scheme_{scheme_index:04d}",
        f"v{version:04d}",
    ).as_posix()
    expected_manifest = {
        "schema_version": 2,
        "parameter_contract": "centrifugal-22d-v1",
        "design_storage_id": storage_id,
        "design_task_id": task_id,
        "scheme_index": scheme_index,
        "design_version": version,
        "relative_path": expected_relative,
        "status": "succeeded",
    }
    if any(manifest.get(key) != value for key, value in expected_manifest.items()):
        raise DesignReferenceError("design manifest identity mismatch")
    csv_name = f"scheme{scheme_index}_v{version}.csv"
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list):
        raise DesignReferenceError("design manifest artifacts are invalid")
    entry = next(
        (
            item
            for item in artifacts
            if isinstance(item, Mapping) and item.get("name") == csv_name
        ),
        None,
    )
    if entry is None:
        raise DesignReferenceError("design manifest does not register its canonical CSV")
    csv_path = version_dir / csv_name
    if not csv_path.is_file():
        raise DesignReferenceError("canonical design CSV is missing")
    size, digest = manager._file_digest(csv_path)
    if entry.get("size_bytes") != size or entry.get("sha256") != digest:
        raise DesignReferenceError("canonical design CSV digest mismatch")
    csv_relative = (Path(expected_relative) / csv_name).as_posix()
    _registered_artifact(
        manager,
        relative_path=csv_relative,
        session_id=session_id,
        task_id=task_id,
        scheme_index=scheme_index,
        version=version,
        directory=False,
    )
    return csv_path


def read_design_version_params(
    runtime: Any,
    manager: Any,
    task_id: str,
    scheme_index: int,
    version: int,
    *,
    session_id: str | None = None,
    legacy_reference: str | os.PathLike[str] | None = None,
) -> list[float]:
    """Read exactly 22 finite centrifugal parameters through the verified boundary."""

    path = resolve_design_version_csv(
        runtime,
        manager,
        task_id,
        scheme_index,
        version,
        session_id=session_id,
        legacy_reference=legacy_reference,
    )
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            first_line = stream.readline()
            stream.seek(0)
            reader = csv.reader(stream, delimiter="\t" if "\t" in first_line else ",")
            next(reader)
            row = next(reader)
    except (OSError, UnicodeError, StopIteration, csv.Error) as exc:
        raise DesignReferenceError("canonical design CSV is unreadable") from exc
    start = 1 if row and row[0].strip().isdigit() else 0
    try:
        values = [float(value) for value in row[start : start + 22]]
    except (TypeError, ValueError) as exc:
        raise DesignReferenceError("canonical design CSV contains non-numeric parameters") from exc
    if len(values) != 22 or not all(math.isfinite(value) for value in values):
        raise DesignReferenceError("canonical design CSV must contain 22 finite parameters")
    return values


def describe_design_version(
    runtime: Any,
    manager: Any,
    task_id: str,
    scheme_index: int,
    version: int,
    *,
    session_id: str | None = None,
    legacy_reference: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return the path-free public reference for one verified design version."""

    resolve_design_version_csv(
        runtime,
        manager,
        task_id,
        scheme_index,
        version,
        session_id=session_id,
        legacy_reference=legacy_reference,
    )
    relative = Path(
        "designs",
        design_storage_id(task_id),
        f"scheme_{scheme_index:04d}",
        f"v{version:04d}",
    ).as_posix()
    artifact = _registered_artifact(
        manager,
        relative_path=relative,
        session_id=session_id,
        task_id=task_id,
        scheme_index=scheme_index,
        version=version,
        directory=True,
    )
    return {
        "scheme_index": scheme_index,
        "design_version": version,
        "artifact_id": artifact["artifact_id"],
    }


__all__ = [
    "DesignReferenceError",
    "describe_design_version",
    "read_design_version_params",
    "resolve_design_version_csv",
]
