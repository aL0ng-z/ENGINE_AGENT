"""Compressor runtime paths with opt-in migration/rollback lookups.

This module owns low-level path contracts without importing compressor
simulation orchestration.

All path-producing ``get_*`` methods target the configured runtime data root.
Historical checkout data is considered only when migration tooling explicitly
enables legacy reads; it is never moved or modified by this module.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import re
from typing import Any, ClassVar, Dict, Iterable, Mapping, Optional, Tuple

from engine_agent.engineering.compressor.contracts.tasks import (
    TASK_ID_PATTERN,
    validate_positive_index,
    validate_task_id,
)
from engine_agent.platform.settings import Settings

_DEFAULT_CFX_PRE_EXE = r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5pre.exe"
_DEFAULT_CFX_SOLVE_EXE = r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5solve.exe"
_DEFAULT_CFX_POST_EXE = r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe"
_DEFAULT_CFX_STOP_EXE = r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5stop.exe"
_DEFAULT_NUMECA_EXE = r"D:\NUMECA_SOFTWARE\fine171\bin64\iggx86_64.exe"


_SUCCESSFUL_RUN_STATUSES = frozenset({"succeeded", "recovered"})


class DesignVersionConflictError(RuntimeError):
    """Raised when an immutable design version would be overwritten."""


def design_storage_id(design_task_id: str) -> str:
    """Map a public design task ID to its stable short filesystem ID."""

    validate_task_id(design_task_id)
    digest = hashlib.sha256(design_task_id.encode("utf-8")).hexdigest()[:16]
    return f"d_{digest}"


def _current_manifest_dependencies() -> tuple[Any, Any, str | None, Path] | None:
    """Resolve request-scoped run metadata dependencies without a global singleton."""

    # Import lazily because context owns the runtime that in turn owns the
    # bound path facade from this module.
    from .context import current_engineering_context

    context = current_engineering_context(required=False)
    if context is None:
        return None
    metadata = context.metadata
    run_manager = metadata.get("run_manager")
    repository = metadata.get("session_repository") or metadata.get("repository")
    if repository is None and run_manager is not None:
        repository = getattr(run_manager, "repository", None)
    if repository is None:
        return None

    runtime_root = getattr(repository, "runtime_root", None)
    if runtime_root is None and run_manager is not None:
        runtime_paths = getattr(run_manager, "runtime_paths", None)
        runtime_root = getattr(runtime_paths, "data_dir", None)
    if runtime_root is None:
        return None
    return run_manager, repository, context.session_id, Path(runtime_root).resolve(strict=False)


def _manifest_path(runtime_root: Path, relative_path: Any) -> str | None:
    """Resolve one manifest-relative path while retaining runtime containment."""

    if not isinstance(relative_path, str) or not relative_path:
        return None
    relative = Path(relative_path)
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        return None
    resolved = (runtime_root / relative).resolve(strict=False)
    try:
        resolved.relative_to(runtime_root)
    except ValueError:
        return None
    return str(resolved)


def _artifact_result_path(
    run_manager: Any,
    repository: Any,
    run: Mapping[str, Any],
    *,
    kind: str,
    runtime_root: Path,
) -> str | None:
    """Select a published result from the artifact manifest, never the directory tree."""

    list_artifacts = getattr(repository, "list_artifacts", None)
    artifacts = list_artifacts(run_id=run["run_id"]) if callable(list_artifacts) else []
    candidates = [
        artifact
        for artifact in artifacts
        if artifact.get("role") == "result"
        and artifact.get("status") in {"ready", "published", "available"}
    ]
    if kind == "geomturbo":
        candidates = [
            artifact
            for artifact in candidates
            if str(artifact.get("relative_path", "")).lower().endswith(".geomturbo")
        ]
    else:
        directories = [artifact for artifact in candidates if artifact.get("is_directory")]
        exact_kind = [artifact for artifact in directories if artifact.get("kind") == kind]
        candidates = exact_kind or directories

    verifier = getattr(run_manager, "verify_artifact_record", None)
    if not callable(verifier):
        return None
    verified: list[tuple[Mapping[str, Any], Path]] = []
    for artifact in candidates:
        try:
            verified.append((artifact, Path(verifier(artifact))))
        except (OSError, TypeError, ValueError):
            continue
    if verified:
        selected, verified_path = max(
            verified,
            key=lambda item: (
                len(Path(str(item[0].get("relative_path", ""))).parts),
                item[0].get("created_at") or "",
                item[0]["artifact_id"],
            ),
        )
        path = _manifest_path(runtime_root, selected.get("relative_path"))
        if path is not None and Path(path) == verified_path:
            return path
    return None


def _successful_manifest_result(
    task_id: str,
    scheme_idx: int,
    kind: str,
    *,
    design_version: int | None = None,
) -> Optional[Tuple[str, int]]:
    """Query the request-scoped DB for the newest successful design version."""

    dependencies = _current_manifest_dependencies()
    if dependencies is None:
        return None
    run_manager, repository, session_id, runtime_root = dependencies
    list_runs = getattr(repository, "list_runs", None)
    if not callable(list_runs):
        return None
    runs = list_runs(session_id=session_id, design_task_id=task_id, kind=kind)
    candidates = [
        run
        for run in runs
        if run.get("status") in _SUCCESSFUL_RUN_STATUSES
        and run.get("scheme_index") == scheme_idx
        and isinstance(run.get("design_version"), int)
        and 1 <= run["design_version"] <= 9999
        and (design_version is None or run["design_version"] == design_version)
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda run: (
            int(run["design_version"]),
            run.get("finished_at") or run.get("updated_at") or run.get("created_at") or "",
            int(run.get("attempt") or 1),
            str(run.get("run_id") or ""),
        ),
        reverse=True,
    )
    for run in candidates:
        result_path = _artifact_result_path(
            run_manager,
            repository,
            run,
            kind=kind,
            runtime_root=runtime_root,
        )
        if result_path is not None:
            return result_path, int(run["design_version"])
    return None


def _latest_successful_manifest_result(
    task_id: str,
    scheme_idx: int,
    kind: str,
) -> Optional[Tuple[str, int]]:
    return _successful_manifest_result(task_id, scheme_idx, kind)


def _unique_real_paths(paths: Iterable[str | os.PathLike[str]]) -> tuple[str, ...]:
    result: list[str] = []
    for path in paths:
        resolved = os.path.realpath(os.fspath(path))
        if resolved not in result:
            result.append(resolved)
    return tuple(result)


class CFDPaths:
    """Legacy CFD path API backed by the canonical runtime data directory."""

    LEGACY_TIMESTAMP_PATTERN = re.compile(r"^\d{8}_\d{6}(?:_[A-Za-z0-9_-]+)?$")

    PROJECT_ROOT = ""
    GEOMETRY_DIR = ""
    CSV_DIR = os.path.join(GEOMETRY_DIR, "csv_files")
    DAT_DIR = os.path.join(GEOMETRY_DIR, "dat_files")
    GEOMTURBO_DIR = os.path.join(GEOMETRY_DIR, "geomturbo_files")
    CFD_RESULTS_DIR = os.path.join(GEOMETRY_DIR, "cfd_results")
    STRUCTURAL_RESULTS_DIR = os.path.join(GEOMETRY_DIR, "structural_results")

    # Machine-local executables and large seed files live in var/assets (or an
    # explicit environment override), never in the source/runtime tree.
    LEGACY_GEOMETRY_DIR = ""
    ALLOW_LEGACY = False
    CFD_DEPENDENT_DIR = ""
    GEOMETRY_DEPENDENT_DIR = ""

    CFX_PRE_EXE = _DEFAULT_CFX_PRE_EXE
    CFX_SOLVE_EXE = _DEFAULT_CFX_SOLVE_EXE
    CFX_POST_EXE = _DEFAULT_CFX_POST_EXE
    CFX_STOP_EXE = _DEFAULT_CFX_STOP_EXE
    NUMECA_EXE = _DEFAULT_NUMECA_EXE

    @classmethod
    def get_task_dir(cls, task_timestamp: str) -> str:
        """Return the canonical output directory for a legacy timestamp task."""

        if not isinstance(task_timestamp, str) or not cls.LEGACY_TIMESTAMP_PATTERN.fullmatch(
            task_timestamp
        ):
            raise ValueError(f"非法 task_timestamp: {task_timestamp!r}")
        root = os.path.realpath(cls.CFD_RESULTS_DIR)
        task_dir = os.path.realpath(os.path.join(root, f"task_{task_timestamp}"))
        if os.path.commonpath([root, task_dir]) != root:
            raise ValueError("任务路径越出 CFD 结果目录")
        return task_dir

    @staticmethod
    def validate_scheme_index(scheme_index: int) -> None:
        if (
            isinstance(scheme_index, bool)
            or not isinstance(scheme_index, int)
            or not 1 <= scheme_index <= 9999
        ):
            raise ValueError(f"scheme_index 必须是 1-9999 的整数: {scheme_index!r}")

    @classmethod
    def get_mesh_dir(cls, task_timestamp: str) -> str:
        return os.path.join(cls.get_task_dir(task_timestamp), "mesh")

    @classmethod
    def get_solve_dir(cls, task_timestamp: str) -> str:
        return os.path.join(cls.get_task_dir(task_timestamp), "solve")

    @classmethod
    def get_post_dir(cls, task_timestamp: str, scheme_index: int) -> str:
        cls.validate_scheme_index(scheme_index)
        return os.path.join(cls.get_task_dir(task_timestamp), "post", f"scheme{scheme_index}")

    @classmethod
    def get_flowfield_dir(cls, task_timestamp: str, scheme_index: int) -> str:
        return os.path.join(cls.get_post_dir(task_timestamp, scheme_index), "flow_field")

    @classmethod
    def ensure_dirs(cls, task_timestamp: str, scheme_index: int) -> None:
        cls.validate_scheme_index(scheme_index)
        os.makedirs(cls.get_mesh_dir(task_timestamp), exist_ok=True)
        os.makedirs(cls.get_solve_dir(task_timestamp), exist_ok=True)
        os.makedirs(cls.get_flowfield_dir(task_timestamp, scheme_index), exist_ok=True)

    @classmethod
    def read_task_candidates(cls, task_timestamp: str) -> tuple[str, ...]:
        """Return canonical then legacy task directories without creating them."""

        canonical = cls.get_task_dir(task_timestamp)
        if not cls.ALLOW_LEGACY:
            return (os.path.realpath(canonical),)
        legacy_root = os.path.join(cls.LEGACY_GEOMETRY_DIR, "cfd_results")
        legacy = os.path.join(legacy_root, f"task_{task_timestamp}")
        return _unique_real_paths((canonical, legacy))

    @classmethod
    def find_existing_task_dir(cls, task_timestamp: str) -> str | None:
        return next(
            (path for path in cls.read_task_candidates(task_timestamp) if os.path.isdir(path)),
            None,
        )


class VersionedPaths:
    """Versioned engineering output paths and legacy read lookup helpers."""

    PROJECT_ROOT = ""
    GEOMETRY_DIR = ""
    LEGACY_GEOMETRY_DIR = ""
    ALLOW_LEGACY = False
    DESIGNS_DIR = str()
    READ_DESIGNS_DIR = str()
    TASK_ID_PATTERN = TASK_ID_PATTERN

    @classmethod
    def validate_components(
        cls,
        task_id: str,
        scheme_idx: int | None = None,
        version: int | None = None,
    ) -> None:
        validate_task_id(task_id)
        if scheme_idx is not None:
            validate_positive_index(scheme_idx, name="scheme_idx")
        if version is not None:
            validate_positive_index(version, name="version")

    @classmethod
    def _task_dir(cls, base_dir: str, task_id: str) -> str:
        cls.validate_components(task_id)
        root = os.path.realpath(base_dir)
        task_dir = os.path.realpath(os.path.join(root, task_id))
        if os.path.commonpath([root, task_dir]) != root:
            raise ValueError("任务路径越出结果目录")
        return task_dir

    @classmethod
    def _read_geometry_roots(cls) -> tuple[str, ...]:
        if not cls.ALLOW_LEGACY:
            return (os.path.realpath(cls.GEOMETRY_DIR),)
        return _unique_real_paths((cls.GEOMETRY_DIR, cls.LEGACY_GEOMETRY_DIR))

    @classmethod
    def get_geometry_read_dirs(cls) -> tuple[str, ...]:
        """Expose canonical then legacy geometry roots for read-only consumers."""

        return cls._read_geometry_roots()

    @classmethod
    def get_csv_read_dirs(cls) -> tuple[str, ...]:
        return cls._read_base_dirs("csv_files")

    @classmethod
    def get_geomturbo_read_dirs(cls) -> tuple[str, ...]:
        return cls._read_base_dirs("geomturbo_files")

    @classmethod
    def get_dat_read_dirs(cls) -> tuple[str, ...]:
        return cls._read_base_dirs("dat_files")

    @classmethod
    def get_cfd_read_dirs(cls) -> tuple[str, ...]:
        return cls._read_base_dirs("cfd_results")

    @classmethod
    def get_structural_read_dirs(cls) -> tuple[str, ...]:
        return cls._read_base_dirs("structural_results")

    @classmethod
    def _read_base_dirs(cls, child: str) -> tuple[str, ...]:
        return tuple(os.path.join(root, child) for root in cls._read_geometry_roots())

    @classmethod
    def get_csv_base_dir(cls) -> str:
        return os.path.join(cls.GEOMETRY_DIR, "csv_files")

    @classmethod
    def get_geomturbo_base_dir(cls) -> str:
        return os.path.join(cls.GEOMETRY_DIR, "geomturbo_files")

    @classmethod
    def get_dat_base_dir(cls) -> str:
        return os.path.join(cls.GEOMETRY_DIR, "dat_files")

    @classmethod
    def get_cfd_base_dir(cls) -> str:
        return os.path.join(cls.GEOMETRY_DIR, "cfd_results")

    @classmethod
    def get_structural_base_dir(cls) -> str:
        return os.path.join(cls.GEOMETRY_DIR, "structural_results")

    @classmethod
    def get_versioned_cfd_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        cls.validate_components(task_id, scheme_idx, version)
        output_dir = os.path.join(
            cls._task_dir(cls.get_cfd_base_dir(), task_id),
            f"scheme{scheme_idx}_v{version}",
        )
        os.makedirs(output_dir, exist_ok=True)
        return output_dir

    @classmethod
    def get_versioned_cfd_mesh_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return os.path.join(cls.get_versioned_cfd_dir(task_id, scheme_idx, version), "mesh")

    @classmethod
    def get_versioned_cfd_solve_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return os.path.join(cls.get_versioned_cfd_dir(task_id, scheme_idx, version), "solve")

    @classmethod
    def get_versioned_cfd_flowfield_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return os.path.join(cls.get_versioned_cfd_dir(task_id, scheme_idx, version), "flow_field")

    @classmethod
    def get_versioned_structural_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        cls.validate_components(task_id, scheme_idx, version)
        output_dir = os.path.join(
            cls._task_dir(cls.get_structural_base_dir(), task_id),
            f"scheme{scheme_idx}_v{version}",
        )
        os.makedirs(output_dir, exist_ok=True)
        return output_dir

    @classmethod
    def get_characteristic_base_dir(cls) -> str:
        return os.path.join(cls.GEOMETRY_DIR, "characteristic_results")

    @classmethod
    def get_versioned_characteristic_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        cls.validate_components(task_id, scheme_idx, version)
        output_dir = os.path.join(
            cls._task_dir(cls.get_characteristic_base_dir(), task_id),
            f"scheme{scheme_idx}_v{version}",
        )
        os.makedirs(output_dir, exist_ok=True)
        return output_dir

    @classmethod
    def get_characteristic_speed_dir(
        cls,
        task_id: str,
        scheme_idx: int,
        version: int,
        speed_frac: float,
    ) -> str:
        cls.validate_components(task_id, scheme_idx, version)
        if (
            isinstance(speed_frac, bool)
            or not isinstance(speed_frac, (int, float))
            or not math.isfinite(speed_frac)
            or speed_frac <= 0
        ):
            raise ValueError(f"speed_frac 必须是有限正数: {speed_frac!r}")
        speed_label = f"speed_{speed_frac:.2f}".replace(".", "_")
        output_dir = os.path.join(
            cls.get_versioned_characteristic_dir(task_id, scheme_idx, version),
            speed_label,
        )
        os.makedirs(output_dir, exist_ok=True)
        return output_dir

    @classmethod
    def _versioned_read_candidates(
        cls,
        child: str,
        task_id: str,
        scheme_idx: int,
        version: int,
        *tail: str,
    ) -> tuple[str, ...]:
        cls.validate_components(task_id, scheme_idx, version)
        version_dir = f"scheme{scheme_idx}_v{version}"
        return _unique_real_paths(
            os.path.join(root, task_id, version_dir, *tail) for root in cls._read_base_dirs(child)
        )

    @staticmethod
    def _first_existing(candidates: Iterable[str], *, directory: bool = False) -> str | None:
        predicate = os.path.isdir if directory else os.path.isfile
        return next((path for path in candidates if predicate(path)), None)

    @classmethod
    def find_existing_versioned_cfd_dir(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        return cls._first_existing(
            cls._versioned_read_candidates("cfd_results", task_id, scheme_idx, version),
            directory=True,
        )

    @classmethod
    def find_existing_versioned_cfd_flowfield_dir(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        return cls._first_existing(
            cls._versioned_read_candidates(
                "cfd_results", task_id, scheme_idx, version, "flow_field"
            ),
            directory=True,
        )

    @classmethod
    def find_existing_versioned_structural_dir(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        return cls._first_existing(
            cls._versioned_read_candidates("structural_results", task_id, scheme_idx, version),
            directory=True,
        )

    @classmethod
    def find_latest_geomturbo(cls, task_id: str, scheme_idx: int) -> Optional[Tuple[str, int]]:
        """Return the newest successful geometry recorded in the DB manifest."""

        cls.validate_components(task_id, scheme_idx)
        return _latest_successful_manifest_result(task_id, scheme_idx, "geomturbo")

    @classmethod
    def find_successful_geomturbo(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> Optional[Tuple[str, int]]:
        cls.validate_components(task_id, scheme_idx, version)
        return _successful_manifest_result(
            task_id, scheme_idx, "geomturbo", design_version=version
        )

    @classmethod
    def find_latest_geomturbo_legacy(
        cls, task_id: str, scheme_idx: int
    ) -> Optional[Tuple[str, int]]:
        """Scan historical layouts for explicit migration and rollback tooling only."""

        cls.validate_components(task_id, scheme_idx)
        max_version = 0
        latest_path: str | None = None

        for root in cls._read_base_dirs("geomturbo_files"):
            if not os.path.isdir(root):
                continue
            task_dir = cls._task_dir(root, task_id)
            pattern = re.compile(rf"scheme{scheme_idx}_v(\d+)")
            if os.path.isdir(task_dir):
                for entry in os.scandir(task_dir):
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    match = pattern.fullmatch(entry.name)
                    if not match:
                        continue
                    version = int(match.group(1))
                    candidate = os.path.join(entry.path, f"scheme{scheme_idx}_v{version}.geomTurbo")
                    if 1 <= version <= 9999 and version > max_version and os.path.isfile(candidate):
                        max_version = version
                        latest_path = candidate

            legacy_pattern = re.compile(
                rf"{re.escape(task_id)}_scheme{scheme_idx}_v(\d+)\.geomTurbo"
            )
            for entry in os.scandir(root):
                if not entry.is_file(follow_symlinks=False):
                    continue
                match = legacy_pattern.fullmatch(entry.name)
                if not match:
                    continue
                version = int(match.group(1))
                if 1 <= version <= 9999 and version > max_version:
                    max_version = version
                    latest_path = entry.path

        return (latest_path, max_version) if latest_path else None

    @classmethod
    def find_latest_cfd_result(cls, task_id: str, scheme_idx: int) -> Optional[Tuple[str, int]]:
        """Return the newest successful CFD run recorded in the DB manifest."""

        cls.validate_components(task_id, scheme_idx)
        return _latest_successful_manifest_result(task_id, scheme_idx, "cfd")

    @classmethod
    def find_successful_cfd_result(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> Optional[Tuple[str, int]]:
        cls.validate_components(task_id, scheme_idx, version)
        return _successful_manifest_result(task_id, scheme_idx, "cfd", design_version=version)

    @classmethod
    def find_latest_cfd_result_legacy(
        cls, task_id: str, scheme_idx: int
    ) -> Optional[Tuple[str, int]]:
        """Scan historical layouts for explicit migration and rollback tooling only."""

        cls.validate_components(task_id, scheme_idx)
        pattern = re.compile(rf"scheme{scheme_idx}_v(\d+)")
        max_version = 0
        latest_path: str | None = None
        for root in cls._read_base_dirs("cfd_results"):
            task_dir = cls._task_dir(root, task_id)
            if not os.path.isdir(task_dir):
                continue
            for entry in os.scandir(task_dir):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                match = pattern.fullmatch(entry.name)
                if not match:
                    continue
                version = int(match.group(1))
                flowfield = os.path.join(entry.path, "flow_field")
                if (
                    1 <= version <= 9999
                    and version > max_version
                    and os.path.isdir(flowfield)
                    and os.listdir(flowfield)
                ):
                    max_version = version
                    latest_path = entry.path
        return (latest_path, max_version) if latest_path else None

    @classmethod
    def find_latest_structural_result(
        cls, task_id: str, scheme_idx: int
    ) -> Optional[Tuple[str, int]]:
        """Return the newest successful structural run recorded in the DB manifest."""

        cls.validate_components(task_id, scheme_idx)
        return _latest_successful_manifest_result(task_id, scheme_idx, "structural")

    @classmethod
    def find_successful_structural_result(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> Optional[Tuple[str, int]]:
        cls.validate_components(task_id, scheme_idx, version)
        return _successful_manifest_result(
            task_id, scheme_idx, "structural", design_version=version
        )

    @classmethod
    def find_latest_structural_result_legacy(
        cls, task_id: str, scheme_idx: int
    ) -> Optional[Tuple[str, int]]:
        """Scan historical layouts for explicit migration and rollback tooling only."""

        cls.validate_components(task_id, scheme_idx)
        pattern = re.compile(rf"scheme{scheme_idx}_v(\d+)")
        max_version = 0
        latest_path: str | None = None
        for root in cls._read_base_dirs("structural_results"):
            task_dir = cls._task_dir(root, task_id)
            if not os.path.isdir(task_dir):
                continue
            for entry in os.scandir(task_dir):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                match = pattern.fullmatch(entry.name)
                if not match:
                    continue
                version = int(match.group(1))
                has_result = any(
                    item.is_file(follow_symlinks=False) and item.name.endswith(".plt")
                    for item in os.scandir(entry.path)
                )
                if 1 <= version <= 9999 and version > max_version and has_result:
                    max_version = version
                    latest_path = entry.path
        return (latest_path, max_version) if latest_path else None

    @classmethod
    def get_designs_base_dir(cls) -> str:
        """Return the canonical root for immutable design objects."""

        configured = cls.DESIGNS_DIR or os.path.join(cls.GEOMETRY_DIR, "designs")
        return os.path.realpath(configured)

    @classmethod
    def get_read_designs_base_dir(cls) -> str:
        configured = cls.READ_DESIGNS_DIR or cls.get_designs_base_dir()
        return os.path.realpath(configured)

    @classmethod
    def get_read_design_version_dir(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str:
        cls.validate_components(task_id, scheme_idx, version)
        root = cls.get_read_designs_base_dir()
        task_dir = os.path.realpath(os.path.join(root, cls.get_design_storage_id(task_id)))
        version_dir = os.path.realpath(
            os.path.join(task_dir, f"scheme_{scheme_idx:04d}", f"v{version:04d}")
        )
        if os.path.commonpath([root, version_dir]) != root:
            raise ValueError("design read path escapes the configured designs root")
        return version_dir

    @classmethod
    def get_design_storage_id(cls, task_id: str) -> str:
        return design_storage_id(task_id)

    @classmethod
    def get_design_task_dir(cls, task_id: str, *, create: bool = False) -> str:
        cls.validate_components(task_id)
        root = cls.get_designs_base_dir()
        task_dir = os.path.realpath(os.path.join(root, cls.get_design_storage_id(task_id)))
        if os.path.commonpath([root, task_dir]) != root:
            raise ValueError("design task path escapes the configured designs root")
        if create:
            os.makedirs(task_dir, exist_ok=True)
        return task_dir

    @classmethod
    def get_design_version_dir(
        cls,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        create: bool = True,
    ) -> str:
        cls.validate_components(task_id, scheme_idx, version)
        task_dir = cls.get_design_task_dir(task_id, create=create)
        version_dir = os.path.realpath(
            os.path.join(task_dir, f"scheme_{scheme_idx:04d}", f"v{version:04d}")
        )
        if os.path.commonpath([task_dir, version_dir]) != task_dir:
            raise ValueError("design version path escapes its task directory")
        if create:
            os.makedirs(version_dir, exist_ok=True)
        return version_dir

    @classmethod
    def get_design_task_manifest_path(cls, task_id: str) -> str:
        return os.path.join(cls.get_design_task_dir(task_id), "design.json")

    @classmethod
    def get_design_version_manifest_path(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return os.path.join(
            cls.get_design_version_dir(task_id, scheme_idx, version),
            "manifest.json",
        )

    @classmethod
    def describe_design_version(cls, task_id: str, scheme_idx: int, version: int) -> Dict[str, Any]:
        cls.validate_components(task_id, scheme_idx, version)
        storage_id = cls.get_design_storage_id(task_id)
        relative = Path(
            "designs", storage_id, f"scheme_{scheme_idx:04d}", f"v{version:04d}"
        ).as_posix()
        return {
            "design_storage_id": storage_id,
            "design_task_id": task_id,
            "scheme_index": scheme_idx,
            "design_version": version,
            "relative_path": relative,
        }

    @classmethod
    def get_versioned_csv_dir(
        cls,
        task_id: str,
        scheme_idx: int | None = None,
        version: int | None = None,
    ) -> str:
        if scheme_idx is None and version is None:
            return cls.get_design_task_dir(task_id, create=True)
        if scheme_idx is None or version is None:
            raise ValueError("scheme_idx and version must be supplied together")
        return cls.get_design_version_dir(task_id, scheme_idx, version)

    @classmethod
    def get_versioned_csv_path(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return os.path.join(
            cls.get_design_version_dir(task_id, scheme_idx, version),
            f"scheme{scheme_idx}_v{version}.csv",
        )

    @classmethod
    def get_versioned_geomturbo_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return cls.get_design_version_dir(task_id, scheme_idx, version)

    @classmethod
    def get_versioned_geomturbo_path(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return os.path.join(
            cls.get_design_version_dir(task_id, scheme_idx, version),
            f"scheme{scheme_idx}_v{version}.geomTurbo",
        )

    @classmethod
    def get_versioned_dat_dir(cls, task_id: str, scheme_idx: int, version: int) -> str:
        return cls.get_design_version_dir(task_id, scheme_idx, version)

    @classmethod
    def find_existing_versioned_csv_path(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        cls.validate_components(task_id, scheme_idx, version)
        candidate = os.path.join(
            cls.get_read_design_version_dir(task_id, scheme_idx, version),
            f"scheme{scheme_idx}_v{version}.csv",
        )
        return candidate if os.path.isfile(candidate) else None

    @classmethod
    def find_existing_versioned_geomturbo_path(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        cls.validate_components(task_id, scheme_idx, version)
        candidate = os.path.join(
            cls.get_read_design_version_dir(task_id, scheme_idx, version),
            f"scheme{scheme_idx}_v{version}.geomTurbo",
        )
        return candidate if os.path.isfile(candidate) else None

    @classmethod
    def find_existing_versioned_dat_dir(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        candidate = cls.get_read_design_version_dir(task_id, scheme_idx, version)
        if not os.path.isdir(candidate):
            return None
        return (
            candidate
            if any(name.lower().endswith(".dat") for name in os.listdir(candidate))
            else None
        )

    @classmethod
    def find_existing_versioned_csv_path_legacy(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        cls.validate_components(task_id, scheme_idx, version)
        filename = f"scheme{scheme_idx}_v{version}.csv"
        candidates = (
            os.path.join(root, task_id, filename) for root in cls._read_base_dirs("csv_files")
        )
        return cls._first_existing(_unique_real_paths(candidates))

    @classmethod
    def find_existing_versioned_geomturbo_path_legacy(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        cls.validate_components(task_id, scheme_idx, version)
        filename = f"scheme{scheme_idx}_v{version}.geomTurbo"
        candidates: list[str] = []
        for root in cls._read_base_dirs("geomturbo_files"):
            candidates.append(
                os.path.join(root, task_id, f"scheme{scheme_idx}_v{version}", filename)
            )
            candidates.append(os.path.join(root, f"{task_id}_{filename}"))
        return cls._first_existing(_unique_real_paths(candidates))

    @classmethod
    def find_existing_versioned_dat_dir_legacy(
        cls, task_id: str, scheme_idx: int, version: int
    ) -> str | None:
        return cls._first_existing(
            cls._versioned_read_candidates("dat_files", task_id, scheme_idx, version),
            directory=True,
        )

    @classmethod
    def ensure_versioned_dirs(cls, task_id: str, scheme_idx: int, version: int) -> Dict[str, str]:
        design_dir = cls.get_design_version_dir(task_id, scheme_idx, version)
        dirs = {
            "design_dir": design_dir,
            "csv_dir": design_dir,
            "dat_dir": design_dir,
            "cfd_dir": cls.get_versioned_cfd_dir(task_id, scheme_idx, version),
            "cfd_mesh_dir": cls.get_versioned_cfd_mesh_dir(task_id, scheme_idx, version),
            "cfd_solve_dir": cls.get_versioned_cfd_solve_dir(task_id, scheme_idx, version),
            "cfd_flowfield_dir": cls.get_versioned_cfd_flowfield_dir(task_id, scheme_idx, version),
            "structural_dir": cls.get_versioned_structural_dir(task_id, scheme_idx, version),
            "characteristic_dir": cls.get_versioned_characteristic_dir(
                task_id, scheme_idx, version
            ),
        }
        for path in dirs.values():
            os.makedirs(path, exist_ok=True)
        return dirs

    @classmethod
    def parse_legacy_csv_path(cls, csv_path: str) -> Optional[Dict[str, Any]]:
        basename = os.path.basename(csv_path)
        match = re.match(r"^design_(\d{8}_\d{6})_", basename)
        if not match:
            match = re.match(r"^(\d{8}_\d{6})", basename)
        if not match:
            return None
        timestamp = match.group(1)
        return {
            "task_id": f"task_{timestamp}",
            "timestamp": timestamp,
            "csv_path": csv_path,
        }

    @classmethod
    def generate_task_id(cls) -> str:
        return f"task_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"


@dataclass(frozen=True, slots=True)
class CompressorPaths:
    """一个压气机组件的路径视图及其隔离路径门面。"""

    project_root: Path
    data_dir: Path
    designs_dir: Path
    asset_dir: Path
    geometry_dir: Path
    legacy_geometry_dir: Path
    model_dir: Path
    geometry_asset_dir: Path
    cfx_seed_dir: Path
    structural_asset_dir: Path
    allow_legacy: bool
    cfd: type[CFDPaths]
    versioned: type[VersionedPaths]

    _ASSET_AREAS: ClassVar[dict[str, str]] = {
        "models": "model_dir",
        "geometry": "geometry_asset_dir",
        "cfx": "cfx_seed_dir",
        "structural": "structural_asset_dir",
    }

    @property
    def cases_dir(self) -> Path:
        return self.geometry_dir

    def root(self, area: str) -> Path:
        """Return one compressor-owned machine-asset root."""

        try:
            return getattr(self, self._ASSET_AREAS[area])
        except KeyError as exc:
            allowed = ", ".join(sorted(self._ASSET_AREAS))
            raise ValueError(
                f"Unknown compressor asset area {area!r}; expected one of: {allowed}"
            ) from exc

    def path(
        self,
        area: str,
        *parts: str | os.PathLike[str],
        create_parent: bool = False,
    ) -> Path:
        root = self.root(area)
        candidate = (root.joinpath(*(Path(part) for part in parts))).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"Compressor asset path escapes configured root {root}") from exc
        if create_parent:
            candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def read_candidates(
        self,
        area: str,
        *parts: str | os.PathLike[str],
    ) -> tuple[Path, ...]:
        if area not in {"geometry", "cases"}:
            raise ValueError(f"unsupported compressor runtime area: {area!r}")
        current = (self.geometry_dir.joinpath(*(Path(part) for part in parts))).resolve()
        current.relative_to(self.geometry_dir)
        if not self.allow_legacy:
            return (current,)
        legacy = (self.legacy_geometry_dir.joinpath(*(Path(part) for part in parts))).resolve()
        legacy.relative_to(self.legacy_geometry_dir)
        return (current,) if current == legacy else (current, legacy)

    def find_existing(
        self,
        area: str,
        *parts: str | os.PathLike[str],
    ) -> Path | None:
        return next(
            (candidate for candidate in self.read_candidates(area, *parts) if candidate.exists()),
            None,
        )

    def for_geometry_root(
        self,
        geometry_root: str | os.PathLike[str],
        *,
        designs_root: str | os.PathLike[str] | None = None,
        allow_legacy: bool = False,
    ) -> "CompressorPaths":
        """Return an invocation-local path view rooted below a run work tree.

        The returned facade owns fresh ``CFDPaths``/``VersionedPaths`` subclasses,
        so concurrent requests never mutate process-global class attributes.  The
        immutable design store and every machine-asset path remain bound to their
        canonical roots; only legacy engineering work directories are redirected.
        """

        geometry_dir = Path(geometry_root).expanduser().resolve(strict=False)
        write_designs_dir = (
            self.designs_dir
            if designs_root is None
            else Path(designs_root).expanduser().resolve(strict=False)
        )
        common = {
            "PROJECT_ROOT": str(self.project_root),
            "GEOMETRY_DIR": str(geometry_dir),
            "LEGACY_GEOMETRY_DIR": str(self.legacy_geometry_dir),
            "ALLOW_LEGACY": bool(allow_legacy),
            "DESIGNS_DIR": str(write_designs_dir),
            "READ_DESIGNS_DIR": str(self.designs_dir),
        }
        cfd_type = type(
            "ScopedCFDPaths",
            (self.cfd,),
            {
                **common,
                "CSV_DIR": str(geometry_dir / "csv_files"),
                "DAT_DIR": str(geometry_dir / "dat_files"),
                "GEOMTURBO_DIR": str(geometry_dir / "geomturbo_files"),
                "CFD_RESULTS_DIR": str(geometry_dir / "cfd_results"),
                "STRUCTURAL_RESULTS_DIR": str(geometry_dir / "structural_results"),
                "__module__": __name__,
            },
        )
        versioned_type = type(
            "ScopedVersionedPaths",
            (self.versioned,),
            {**common, "__module__": __name__},
        )
        return CompressorPaths(
            project_root=self.project_root,
            data_dir=self.data_dir,
            designs_dir=write_designs_dir,
            asset_dir=self.asset_dir,
            geometry_dir=geometry_dir,
            legacy_geometry_dir=self.legacy_geometry_dir,
            model_dir=self.model_dir,
            geometry_asset_dir=self.geometry_asset_dir,
            cfx_seed_dir=self.cfx_seed_dir,
            structural_asset_dir=self.structural_asset_dir,
            allow_legacy=bool(allow_legacy),
            cfd=cfd_type,
            versioned=versioned_type,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "CompressorPaths":
        project_root = settings.project_root.resolve()
        data_dir = settings.data_dir.resolve()
        geometry_dir = (data_dir / "components" / "compressor" / "geometry_generate").resolve()
        legacy_geometry_dir = (project_root / "geometry_generate").resolve()
        designs_dir = (data_dir / "designs").resolve()
        common = {
            "PROJECT_ROOT": str(project_root),
            "GEOMETRY_DIR": str(geometry_dir),
            "LEGACY_GEOMETRY_DIR": str(legacy_geometry_dir),
            "ALLOW_LEGACY": settings.allow_legacy_paths,
        }
        common["DESIGNS_DIR"] = str(designs_dir)
        common["READ_DESIGNS_DIR"] = str(designs_dir)
        cfd_type = type(
            "BoundCFDPaths",
            (CFDPaths,),
            {
                **common,
                "CSV_DIR": str(geometry_dir / "csv_files"),
                "DAT_DIR": str(geometry_dir / "dat_files"),
                "GEOMTURBO_DIR": str(geometry_dir / "geomturbo_files"),
                "CFD_RESULTS_DIR": str(geometry_dir / "cfd_results"),
                "STRUCTURAL_RESULTS_DIR": str(geometry_dir / "structural_results"),
                "CFD_DEPENDENT_DIR": str(settings.cfx_seed_dir.resolve()),
                "GEOMETRY_DEPENDENT_DIR": str(settings.geometry_asset_dir.resolve()),
                "CFX_PRE_EXE": settings.cfx_pre_executable or _DEFAULT_CFX_PRE_EXE,
                "CFX_SOLVE_EXE": settings.cfx_solve_executable or _DEFAULT_CFX_SOLVE_EXE,
                "CFX_POST_EXE": settings.cfx_post_executable or _DEFAULT_CFX_POST_EXE,
                "CFX_STOP_EXE": settings.cfx_stop_executable or _DEFAULT_CFX_STOP_EXE,
                "NUMECA_EXE": settings.numeca_executable or _DEFAULT_NUMECA_EXE,
                "__module__": __name__,
            },
        )
        versioned_type = type(
            "BoundVersionedPaths",
            (VersionedPaths,),
            {**common, "__module__": __name__},
        )
        return cls(
            project_root=project_root,
            data_dir=data_dir,
            designs_dir=designs_dir,
            asset_dir=settings.asset_dir.resolve(),
            geometry_dir=geometry_dir,
            legacy_geometry_dir=legacy_geometry_dir,
            model_dir=settings.model_dir.resolve(),
            geometry_asset_dir=settings.geometry_asset_dir.resolve(),
            cfx_seed_dir=settings.cfx_seed_dir.resolve(),
            structural_asset_dir=settings.structural_asset_dir.resolve(),
            allow_legacy=settings.allow_legacy_paths,
            cfd=cfd_type,
            versioned=versioned_type,
        )


class _CurrentPathFacade:
    """把旧的 classmethod 调用解析到当前请求绑定的路径实例。"""

    __slots__ = ("_attribute",)

    def __init__(self, attribute: str) -> None:
        self._attribute = attribute

    def __getattr__(self, name: str) -> Any:
        from .context import current_compressor_runtime

        bound = getattr(current_compressor_runtime().paths, self._attribute)
        return getattr(bound, name)


current_cfd_paths = _CurrentPathFacade("cfd")
current_versioned_paths = _CurrentPathFacade("versioned")


__all__ = [
    "DesignVersionConflictError",
    "design_storage_id",
    "CFDPaths",
    "CompressorPaths",
    "VersionedPaths",
    "current_cfd_paths",
    "current_versioned_paths",
]
