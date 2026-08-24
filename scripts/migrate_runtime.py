#!/usr/bin/env python3
"""Manifest-driven EngineAgent 0.2 runtime and asset migration.

The public CLI exposes explicit ``plan``, ``copy``, ``verify``, ``cutover``,
``quarantine``, ``rollback`` and ``purge`` stages.  The immutable plan hashes
only whitelisted project-local sources; every mutating stage is no-clobber and
gated by the evidence produced by the preceding stage.  The older in-process
``build_migration_plan``/``apply_migration`` helpers remain for 0.1 test
compatibility, but are intentionally not exposed by the 0.2 CLI.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import ntpath
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Iterable, Mapping, MutableMapping, Sequence

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[1]
AREA_NAMES = ("sessions", "outputs", "geometry", "scenes")
GEOMETRY_GENERATED_SUBDIRS = (
    "csv_files",
    "dat_files",
    "geomturbo_files",
    "output_files",
    "cfd_results",
    "structural_results",
    "characteristic_results",
)
_COPY_BUFFER_BYTES = 1024 * 1024
MANIFEST_SCHEMA_VERSION = 2
STATE_SCHEMA_VERSION = 1
MIN_QUARANTINE_DAYS = 7
PIPELINE_COMMANDS = frozenset(
    {"plan", "copy", "verify", "cutover", "quarantine", "rollback", "purge"}
)

_SESSION_BACKUP_PATTERN = re.compile(r"\.json\.bak(?:\d*)?$", re.IGNORECASE)
_SCENE_PATTERN = re.compile(r"^scene_.*\.(?:html|png)$", re.IGNORECASE)
_TIMESTAMP_PATTERN = re.compile(r"^\d{8}T\d{6}Z(?:-[A-Za-z0-9_-]+)?$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Only values stored under these schema-owned fields may be rewritten.  Free
# text, including conversation messages, is deliberately excluded.
KNOWN_SESSION_PATH_FIELDS = frozenset(
    {
        "csv_dir",
        "csv_path",
        "dat_path",
        "file_path",
        "geometry_path",
        "geomturbo_path",
        "history_path",
        "image_file",
        "image_path",
        "input_path",
        "json_file",
        "json_path",
        "model_path",
        "output_dir",
        "output_path",
        "path",
        "plot_path",
        "result_dir",
        "result_path",
        "scene_path",
        "structural_result_path",
        "cfd_result_path",
    }
)
KNOWN_SESSION_PATH_CONTAINERS = frozenset({"scheme_csv_paths", "file_paths", "artifact_paths"})

_GEOMETRY_EDITABLE_TEMPLATES = frozenset(
    {"1.5.geomturbo", "1.5_pre.txt", "bgin.dat", "liansuan1.ccl", "rotor-bh13.txt"}
)
_CFX_EDITABLE_TEMPLATES = frozenset({"1.5_pre.txt"})
_STRUCTURAL_EDITABLE_TEMPLATES = frozenset(
    {"bladename.dat", "meshpar.dat", "strbc.dat", "strmat.dat"}
)


class MigrationError(RuntimeError):
    """Base class for a safe migration refusal."""


class UnsafePathError(MigrationError):
    """A source or destination contains a symlink or escapes its root."""


class MigrationConflictError(MigrationError):
    """A destination already contains different data."""


class ManifestError(MigrationError):
    """A migration manifest is malformed, changed, or unsafe."""


class InsufficientSpaceError(MigrationError):
    """The destination filesystem cannot safely hold the pending copy."""


class VerificationError(MigrationError):
    """Source, destination, or session verification failed."""


class CutoverError(MigrationError):
    """The injected cutover validation command failed."""


class QuarantineError(MigrationError):
    """A quarantine or rollback operation cannot proceed safely."""


class PurgeError(MigrationError):
    """A quarantine cannot yet be permanently removed."""


@dataclass(frozen=True, slots=True)
class FileIdentity:
    size: int
    mtime_ns: int
    device: int
    inode: int


@dataclass(frozen=True, slots=True)
class MigrationItem:
    area: str
    source: Path
    destination: Path
    relative_path: Path
    identity: FileIdentity
    status: str
    content_sha256: str | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class MigrationPlan:
    project_root: Path
    data_dir: Path
    areas: tuple[str, ...]
    items: tuple[MigrationItem, ...]
    missing_sources: tuple[Path, ...]

    @property
    def pending(self) -> tuple[MigrationItem, ...]:
        return tuple(item for item in self.items if item.status == "pending")

    @property
    def current(self) -> tuple[MigrationItem, ...]:
        return tuple(item for item in self.items if item.status == "current")

    @property
    def conflicts(self) -> tuple[MigrationItem, ...]:
        return tuple(item for item in self.items if item.status == "conflict")


@dataclass(frozen=True, slots=True)
class ApplySummary:
    copied: int
    skipped: int
    copied_bytes: int


@dataclass(frozen=True, slots=True)
class _SourceSpec:
    area: str
    source_root: Path
    destination_root: Path
    recursive: bool
    accepts: Callable[[Path], bool]


@dataclass(frozen=True, slots=True)
class _PipelineSourceSpec:
    category: str
    source_root: PurePosixPath
    destination_root: PurePosixPath
    recursive: bool
    accepts: Callable[[Path], bool]
    role: str = "runtime"
    backup_root: PurePosixPath | None = None


@dataclass(frozen=True, slots=True)
class VerificationSummary:
    files: int
    bytes: int
    rewritten_sessions: int
    original_session_backups: int


@dataclass(frozen=True, slots=True)
class CutoverSummary:
    command: tuple[str, ...]
    returncode: int
    stdout_sha256: str
    stderr_sha256: str


@dataclass(frozen=True, slots=True)
class QuarantineSummary:
    root: Path
    moved: int
    reused: int


@dataclass(frozen=True, slots=True)
class PurgeSummary:
    root: Path
    deleted: int


def _lexical_absolute(path: str | os.PathLike[str], *, base: Path | None = None) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = (base or Path.cwd()) / candidate
    return Path(os.path.abspath(os.fspath(candidate)))


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        common = os.path.commonpath((os.fspath(path), os.fspath(root)))
        return os.path.normcase(common) == os.path.normcase(os.fspath(root))
    except ValueError:
        return False


def _paths_overlap(first: Path, second: Path) -> bool:
    return _path_is_within(first, second) or _path_is_within(second, first)


def _existing_components(path: Path) -> Iterable[Path]:
    components = (path.anchor, *path.parts[1:]) if path.anchor else path.parts
    current = Path(components[0])
    yield current
    for component in components[1:]:
        current = current / component
        yield current


def _reject_symlink_components(path: Path) -> None:
    for component in _existing_components(path):
        if component.exists() or component.is_symlink():
            if _is_reparse_path(component):
                raise UnsafePathError(
                    f"symlink, junction, or reparse path component is not allowed: {component}"
                )


def _is_reparse_stat(metadata: os.stat_result) -> bool:
    attributes = int(getattr(metadata, "st_file_attributes", 0))
    marker = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    return bool(attributes & marker)


def _is_reparse_path(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return path.is_symlink()
    return stat.S_ISLNK(metadata.st_mode) or _is_reparse_stat(metadata)


def _reject_reparse_entry(path: Path, metadata: os.stat_result) -> None:
    if stat.S_ISLNK(metadata.st_mode) or _is_reparse_stat(metadata):
        raise UnsafePathError(f"symlink, junction, or reparse point is not allowed: {path}")


def _identity(path: Path) -> FileIdentity:
    metadata = path.stat(follow_symlinks=False)
    _reject_reparse_entry(path, metadata)
    if not stat.S_ISREG(metadata.st_mode):
        raise UnsafePathError(f"runtime source is not a regular file: {path}")
    return FileIdentity(
        size=metadata.st_size,
        mtime_ns=metadata.st_mtime_ns,
        device=metadata.st_dev,
        inode=metadata.st_ino,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_COPY_BUFFER_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _accept_all(_path: Path) -> bool:
    return True


def _accept_session(path: Path) -> bool:
    return path.suffix.lower() == ".json"


def _accept_scene(path: Path) -> bool:
    return path.name.startswith("scene_") and path.suffix.lower() in {".html", ".png"}


def _source_specs(
    project_root: Path, data_dir: Path, areas: Sequence[str]
) -> tuple[_SourceSpec, ...]:
    selected = set(areas)
    specs: list[_SourceSpec] = []
    if "sessions" in selected:
        specs.append(
            _SourceSpec(
                "sessions",
                project_root / "sessions",
                data_dir / "sessions",
                False,
                _accept_session,
            )
        )
    if "outputs" in selected:
        specs.append(
            _SourceSpec(
                "outputs",
                project_root / "outputs",
                data_dir / "outputs",
                True,
                _accept_all,
            )
        )
    if "geometry" in selected:
        for child in GEOMETRY_GENERATED_SUBDIRS:
            specs.append(
                _SourceSpec(
                    "geometry",
                    project_root / "geometry_generate" / child,
                    data_dir / "geometry_generate" / child,
                    True,
                    _accept_all,
                )
            )
    if "scenes" in selected:
        specs.append(
            _SourceSpec(
                "scenes",
                project_root / "Web_flow _visualization_V3" / "static",
                data_dir / "scenes",
                False,
                _accept_scene,
            )
        )
    return tuple(specs)


def _scan_source(spec: _SourceSpec) -> Iterable[tuple[Path, Path]]:
    root = spec.source_root
    if root.is_symlink():
        raise UnsafePathError(f"legacy source root is a symlink: {root}")
    if not root.exists():
        return
    if not root.is_dir():
        raise UnsafePathError(f"legacy source root is not a directory: {root}")

    pending_directories = [root]
    while pending_directories:
        directory = pending_directories.pop()
        for entry in sorted(os.scandir(directory), key=lambda item: item.name):
            path = Path(entry.path)
            if entry.is_symlink():
                raise UnsafePathError(f"symlink in legacy runtime data: {path}")
            if entry.is_dir(follow_symlinks=False):
                if spec.recursive:
                    pending_directories.append(path)
                continue
            if not entry.is_file(follow_symlinks=False):
                raise UnsafePathError(f"non-regular entry in legacy runtime data: {path}")
            if not spec.accepts(path):
                continue
            try:
                relative = path.relative_to(root)
            except ValueError as exc:
                raise UnsafePathError(f"source path escapes legacy root: {path}") from exc
            yield path, relative


def _classify_target(
    *,
    area: str,
    source: Path,
    destination: Path,
    relative: Path,
    identity: FileIdentity,
) -> MigrationItem:
    _reject_symlink_components(destination)
    if destination.exists():
        if destination.is_symlink() or not destination.is_file():
            return MigrationItem(
                area,
                source,
                destination,
                relative,
                identity,
                "conflict",
                detail="destination is not a regular file",
            )
        if destination.stat().st_size != identity.size:
            return MigrationItem(
                area,
                source,
                destination,
                relative,
                identity,
                "conflict",
                detail="destination size differs",
            )
        source_hash = _sha256(source)
        if _sha256(destination) == source_hash:
            return MigrationItem(
                area,
                source,
                destination,
                relative,
                identity,
                "current",
                source_hash,
            )
        return MigrationItem(
            area,
            source,
            destination,
            relative,
            identity,
            "conflict",
            source_hash,
            "destination content differs",
        )
    return MigrationItem(area, source, destination, relative, identity, "pending")


def resolve_data_dir(
    project_root: Path,
    configured: str | os.PathLike[str] | None = None,
) -> Path:
    # This helper serves the retained unit-level 0.1 copy primitive. Keep its
    # destination scoped to the project under test unless the caller passes an
    # explicit override. The manifest-driven 0.2 pipeline resolves canonical
    # environment paths independently. This prevents a cutover environment
    # from redirecting a temporary fixture into the real runtime tree.
    raw_value = "var" if configured is None else configured
    data_dir = _lexical_absolute(raw_value, base=project_root)
    _reject_symlink_components(data_dir)
    return data_dir


def build_migration_plan(
    project_root: str | os.PathLike[str] = DEFAULT_PROJECT_ROOT,
    *,
    data_dir: str | os.PathLike[str] | None = None,
    areas: Sequence[str] | None = None,
) -> MigrationPlan:
    """Inspect only whitelisted legacy roots and return a deterministic plan."""

    root = _lexical_absolute(project_root)
    _reject_symlink_components(root)
    if not root.is_dir():
        raise UnsafePathError(f"project root is not a directory: {root}")
    destination_root = resolve_data_dir(root, data_dir)
    selected = tuple(dict.fromkeys(areas or AREA_NAMES))
    invalid = sorted(set(selected) - set(AREA_NAMES))
    if invalid:
        raise ValueError(f"unknown migration area(s): {', '.join(invalid)}")

    specs = _source_specs(root, destination_root, selected)
    for spec in specs:
        if _paths_overlap(spec.source_root, spec.destination_root):
            raise UnsafePathError(
                f"source and destination roots overlap: {spec.source_root} / "
                f"{spec.destination_root}"
            )

    items: list[MigrationItem] = []
    missing_sources: list[Path] = []
    destinations: set[Path] = set()
    for spec in specs:
        if not spec.source_root.exists():
            missing_sources.append(spec.source_root)
            continue
        for source, relative in _scan_source(spec):
            destination = _lexical_absolute(spec.destination_root / relative)
            if not _path_is_within(destination, spec.destination_root):
                raise UnsafePathError(f"destination escapes runtime root: {destination}")
            if destination in destinations:
                raise MigrationConflictError(f"duplicate migration destination: {destination}")
            destinations.add(destination)
            items.append(
                _classify_target(
                    area=spec.area,
                    source=source,
                    destination=destination,
                    relative=relative,
                    identity=_identity(source),
                )
            )

    items.sort(key=lambda item: (item.area, item.relative_path.as_posix()))
    return MigrationPlan(
        project_root=root,
        data_dir=destination_root,
        areas=selected,
        items=tuple(items),
        missing_sources=tuple(missing_sources),
    )


def _verify_source(item: MigrationItem) -> None:
    if item.source.is_symlink() or _identity(item.source) != item.identity:
        raise MigrationError(f"source changed after planning: {item.source}")


def _preflight_apply(plan: MigrationPlan) -> set[Path]:
    if plan.conflicts:
        paths = ", ".join(str(item.destination) for item in plan.conflicts)
        raise MigrationConflictError(f"destination conflict(s): {paths}")

    already_current: set[Path] = set()
    for item in plan.items:
        _verify_source(item)
        _reject_symlink_components(item.destination)
        if not item.destination.exists():
            if item.status == "current":
                raise MigrationError(f"current destination disappeared: {item.destination}")
            continue
        if not item.destination.is_file() or item.destination.is_symlink():
            raise MigrationConflictError(f"unsafe destination appeared: {item.destination}")
        source_hash = item.content_sha256 or _sha256(item.source)
        if item.destination.stat().st_size != item.identity.size:
            raise MigrationConflictError(f"destination changed: {item.destination}")
        if _sha256(item.destination) != source_hash:
            raise MigrationConflictError(f"destination content conflicts: {item.destination}")
        already_current.add(item.destination)
    return already_current


def _ensure_destination_parent(destination: Path, data_dir: Path) -> None:
    if not _path_is_within(destination, data_dir):
        raise UnsafePathError(f"destination escapes data directory: {destination}")
    _reject_symlink_components(destination.parent)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_components(destination.parent)


def _atomic_copy(item: MigrationItem, data_dir: Path) -> bool:
    """Copy one stable source and publish with atomic no-clobber semantics."""

    _verify_source(item)
    _ensure_destination_parent(item.destination, data_dir)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{item.destination.name}.migrate-",
        suffix=".tmp",
        dir=item.destination.parent,
    )
    temporary = Path(temporary_name)
    digest = hashlib.sha256()
    try:
        with item.source.open("rb") as source_stream, os.fdopen(descriptor, "wb") as target_stream:
            descriptor = -1
            for chunk in iter(lambda: source_stream.read(_COPY_BUFFER_BYTES), b""):
                target_stream.write(chunk)
                digest.update(chunk)
            target_stream.flush()
            os.fsync(target_stream.fileno())
        _verify_source(item)
        if temporary.stat().st_size != item.identity.size:
            raise MigrationError(f"temporary copy has wrong size: {temporary}")
        source_hash = item.content_sha256 or _sha256(item.source)
        if digest.hexdigest() != source_hash:
            raise MigrationError(f"source changed while copying: {item.source}")
        _reject_symlink_components(item.destination.parent)
        try:
            os.link(temporary, item.destination)
        except FileExistsError:
            if (
                item.destination.is_file()
                and not item.destination.is_symlink()
                and item.destination.stat().st_size == item.identity.size
                and _sha256(item.destination) == source_hash
            ):
                return False
            raise MigrationConflictError(f"destination appeared during copy: {item.destination}")
        return True
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def apply_migration(plan: MigrationPlan) -> ApplySummary:
    """Apply a plan without overwriting anything; completed files are reusable."""

    already_current = _preflight_apply(plan)
    copied = 0
    copied_bytes = 0
    for item in plan.items:
        if item.destination in already_current:
            continue
        if _atomic_copy(item, plan.data_dir):
            copied += 1
            copied_bytes += item.identity.size
    return ApplySummary(
        copied=copied,
        skipped=len(plan.items) - copied,
        copied_bytes=copied_bytes,
    )


def _format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def print_plan(plan: MigrationPlan, *, apply: bool = False) -> None:
    for item in plan.items:
        print(f"{item.status:8s} [{item.area}] " f"{item.source} -> {item.destination}")
    pending_bytes = sum(item.identity.size for item in plan.pending)
    print(
        "summary: "
        f"areas={','.join(plan.areas)} files={len(plan.items)} "
        f"pending={len(plan.pending)} current={len(plan.current)} "
        f"conflicts={len(plan.conflicts)} pending_bytes={_format_bytes(pending_bytes)} "
        f"missing_sources={len(plan.missing_sources)}"
    )
    if not apply:
        print("dry-run: no files were copied; pass --apply after reviewing this plan")


# ---------------------------------------------------------------------------
# Manifest-driven 0.2 migration pipeline
# ---------------------------------------------------------------------------


def _accept_session_backup(path: Path) -> bool:
    return bool(_SESSION_BACKUP_PATTERN.search(path.name))


def _accept_v3_scene(path: Path) -> bool:
    return bool(_SCENE_PATTERN.fullmatch(path.name))


def _accept_geometry_executable(path: Path) -> bool:
    return (
        path.suffix.casefold() == ".exe"
        and path.name.casefold() not in _GEOMETRY_EDITABLE_TEMPLATES
    )


def _accept_cfx_asset(path: Path) -> bool:
    return path.name.casefold() not in _CFX_EDITABLE_TEMPLATES


def _accept_structural_asset(path: Path) -> bool:
    return path.name.casefold() not in _STRUCTURAL_EDITABLE_TEMPLATES


def _pipeline_source_specs() -> tuple[_PipelineSourceSpec, ...]:
    runtime = PurePosixPath("var/runtime")
    geometry_runtime = runtime / "components/compressor/geometry_generate"
    assets = PurePosixPath("var/assets/compressor")
    backups = PurePosixPath("var/migration/backups")
    specs: list[_PipelineSourceSpec] = [
        _PipelineSourceSpec(
            "sessions.legacy.active",
            PurePosixPath("sessions"),
            runtime / "sessions",
            False,
            _accept_session,
            role="active_session",
            backup_root=backups / "session_originals/legacy",
        ),
        _PipelineSourceSpec(
            "sessions.legacy.archive",
            PurePosixPath("sessions"),
            backups / "session_backups/legacy",
            False,
            _accept_session_backup,
            role="session_archive",
        ),
        _PipelineSourceSpec(
            "runtime.legacy.outputs",
            PurePosixPath("outputs"),
            runtime / "outputs",
            True,
            _accept_all,
        ),
        _PipelineSourceSpec(
            "runtime.legacy.static_images",
            PurePosixPath("static/images"),
            runtime / "outputs/images",
            True,
            _accept_all,
        ),
        _PipelineSourceSpec(
            "runtime.legacy.v3_scenes",
            PurePosixPath("Web_flow _visualization_V3/static"),
            runtime / "scenes",
            True,
            _accept_v3_scene,
        ),
        _PipelineSourceSpec(
            "sessions.var01.active",
            PurePosixPath("var/sessions"),
            runtime / "sessions",
            False,
            _accept_session,
            role="active_session",
            backup_root=backups / "session_originals/var01",
        ),
        _PipelineSourceSpec(
            "sessions.var01.archive",
            PurePosixPath("var/sessions"),
            backups / "session_backups/var01",
            False,
            _accept_session_backup,
            role="session_archive",
        ),
        _PipelineSourceSpec(
            "runtime.var01.outputs",
            PurePosixPath("var/outputs"),
            runtime / "outputs",
            True,
            _accept_all,
        ),
        _PipelineSourceSpec(
            "runtime.var01.scenes",
            PurePosixPath("var/scenes"),
            runtime / "scenes",
            True,
            _accept_all,
        ),
        _PipelineSourceSpec(
            "runtime.var01.cases",
            PurePosixPath("var/cases"),
            runtime / "components/compressor/cases",
            True,
            _accept_all,
        ),
        _PipelineSourceSpec(
            "assets.models",
            PurePosixPath("all_file_path"),
            assets / "models",
            True,
            _accept_all,
            role="asset",
        ),
        _PipelineSourceSpec(
            "assets.geometry",
            PurePosixPath("geometry_generate/dependent_files"),
            assets / "geometry",
            True,
            _accept_geometry_executable,
            role="asset",
        ),
        _PipelineSourceSpec(
            "assets.cfx",
            PurePosixPath("geometry_generate/CFD_dependent_files"),
            assets / "cfx",
            True,
            _accept_cfx_asset,
            role="asset",
        ),
        _PipelineSourceSpec(
            "assets.structural",
            PurePosixPath("geometry_generate/structure_strength_depend_files"),
            assets / "structural",
            True,
            _accept_structural_asset,
            role="asset",
        ),
    ]
    for child in GEOMETRY_GENERATED_SUBDIRS:
        specs.append(
            _PipelineSourceSpec(
                f"runtime.legacy.geometry.{child}",
                PurePosixPath("geometry_generate") / child,
                geometry_runtime / child,
                True,
                _accept_all,
            )
        )
        specs.append(
            _PipelineSourceSpec(
                f"runtime.var01.geometry.{child}",
                PurePosixPath("var/geometry_generate") / child,
                geometry_runtime / child,
                True,
                _accept_all,
            )
        )
    return tuple(specs)


def _safe_project_root(value: str | os.PathLike[str]) -> Path:
    root = _lexical_absolute(value)
    _reject_symlink_components(root)
    if not root.is_dir():
        raise UnsafePathError(f"project root is not a directory: {root}")
    return root


def _safe_relative_path(value: str, *, label: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ManifestError(f"{label} must be a non-empty normalized POSIX path")
    relative = PurePosixPath(value)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ManifestError(f"unsafe {label}: {value!r}")
    return relative


def _reject_casefold_alias(path: Path, root: Path) -> None:
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise UnsafePathError(f"path escapes case-check root {root}: {path}") from exc
    current = root
    for part in relative.parts:
        if not current.exists():
            return
        if not current.is_dir() or _is_reparse_path(current):
            return
        matches = [
            entry.name for entry in os.scandir(current) if entry.name.casefold() == part.casefold()
        ]
        if not matches:
            return
        if len(matches) != 1 or matches[0] != part:
            raise MigrationConflictError(
                f"case-insensitive path collision: requested {current / part}, "
                f"existing {current / matches[0]}"
            )
        current = current / part


def _path_from_relative(root: Path, relative: str, *, label: str) -> Path:
    parsed = _safe_relative_path(relative, label=label)
    candidate = _lexical_absolute(root.joinpath(*parsed.parts))
    if not _path_is_within(candidate, root):
        raise UnsafePathError(f"{label} escapes project root: {candidate}")
    _reject_symlink_components(candidate)
    _reject_casefold_alias(candidate, root)
    return candidate


def _relative_posix(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError as exc:
        raise UnsafePathError(f"path escapes project root: {path}") from exc


def _direntry_metadata(entry: os.DirEntry[str], path: Path) -> os.stat_result:
    metadata = entry.stat(follow_symlinks=False)
    _reject_reparse_entry(path, metadata)
    return metadata


def _scan_pipeline_source(
    project_root: Path,
    spec: _PipelineSourceSpec,
) -> Iterable[tuple[Path, PurePosixPath]]:
    source_root = project_root.joinpath(*spec.source_root.parts)
    _reject_symlink_components(source_root)
    if not source_root.exists():
        return
    root_metadata = source_root.stat(follow_symlinks=False)
    _reject_reparse_entry(source_root, root_metadata)
    if not stat.S_ISDIR(root_metadata.st_mode):
        raise UnsafePathError(f"migration source root is not a directory: {source_root}")

    stack = [source_root]
    while stack:
        directory = stack.pop()
        entries = sorted(
            os.scandir(directory), key=lambda entry: (entry.name.casefold(), entry.name)
        )
        for entry in entries:
            path = Path(entry.path)
            metadata = _direntry_metadata(entry, path)
            if stat.S_ISDIR(metadata.st_mode):
                if spec.recursive:
                    stack.append(path)
                continue
            if not stat.S_ISREG(metadata.st_mode):
                raise UnsafePathError(f"non-regular migration source is not allowed: {path}")
            if not spec.accepts(path):
                continue
            relative = PurePosixPath(path.relative_to(source_root).as_posix())
            yield path, relative


def _stable_file_metadata(path: Path) -> tuple[int, int, str]:
    before = _identity(path)
    digest = _sha256(path)
    after = _identity(path)
    if before != after:
        raise MigrationError(f"source changed while planning: {path}")
    return before.size, before.mtime_ns, digest


def _selected_source_names(project_root: Path) -> set[str]:
    selected: dict[str, str] = {}
    for spec in _pipeline_source_specs():
        source_root = project_root.joinpath(*spec.source_root.parts)
        if not source_root.exists():
            continue
        for source, _relative in _scan_pipeline_source(project_root, spec):
            name = _relative_posix(source, project_root)
            key = name.casefold()
            previous = selected.get(key)
            if previous is not None:
                raise ManifestError(f"case-insensitive source collision: {previous} / {name}")
            selected[key] = name
    return set(selected.values())


def _assert_exact_source_set(
    manifest: Mapping[str, Any],
    project_root: Path,
    *,
    quarantined_sources: set[str] | None = None,
) -> set[str]:
    expected = {entry["source"] for entry in manifest["entries"]}
    current = _selected_source_names(project_root)
    quarantined = set() if quarantined_sources is None else quarantined_sources
    combined = current | quarantined
    if combined != expected:
        raise VerificationError(
            "manifest source set changed: "
            f"missing={sorted(expected - combined)} extra={sorted(combined - expected)}"
        )
    return current


def _canonical_json_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _manifest_payload(manifest: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in manifest.items() if key != "manifest_hash"}


def compute_manifest_hash(manifest: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json_bytes(_manifest_payload(manifest))).hexdigest()


def _entry_sort_key(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry["destination"]).casefold(),
        str(entry["source"]).casefold(),
        str(entry["category"]),
    )


def build_pipeline_manifest(
    project_root: str | os.PathLike[str] = DEFAULT_PROJECT_ROOT,
) -> dict[str, Any]:
    """Hash every whitelisted 0.1 source and return an immutable 0.2 manifest."""

    root = _safe_project_root(project_root)
    entries: list[dict[str, Any]] = []
    missing_sources: set[str] = set()
    destination_keys: dict[str, str] = {}
    source_keys: set[str] = set()

    for spec in _pipeline_source_specs():
        source_root = root.joinpath(*spec.source_root.parts)
        if not source_root.exists():
            missing_sources.add(spec.source_root.as_posix())
            continue
        for source, relative in _scan_pipeline_source(root, spec):
            source_name = _relative_posix(source, root)
            source_key = source_name.casefold()
            if source_key in source_keys:
                raise ManifestError(f"source selected more than once: {source_name}")
            source_keys.add(source_key)

            destination = (spec.destination_root / relative).as_posix()
            destinations = [destination]
            backup_destination: str | None = None
            if spec.backup_root is not None:
                backup_destination = (spec.backup_root / relative).as_posix()
                destinations.append(backup_destination)
            for target in destinations:
                target_key = target.casefold()
                previous = destination_keys.get(target_key)
                if previous is not None:
                    raise MigrationConflictError(
                        f"case-insensitive migration destination collision: {previous} / {target}"
                    )
                destination_keys[target_key] = target

            size, mtime_ns, digest = _stable_file_metadata(source)
            entry: dict[str, Any] = {
                "category": spec.category,
                "source": source_name,
                "destination": destination,
                "role": spec.role,
                "size": size,
                "mtime_ns": mtime_ns,
                "sha256": digest,
            }
            if backup_destination is not None:
                entry["backup_destination"] = backup_destination
            entries.append(entry)

    entries.sort(key=_entry_sort_key)
    category_totals: dict[str, dict[str, int]] = {}
    for entry in entries:
        totals = category_totals.setdefault(entry["category"], {"files": 0, "bytes": 0})
        totals["files"] += 1
        totals["bytes"] += int(entry["size"])
    manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "layout_version": "0.2",
        "project_root": ".",
        "entries": entries,
        "missing_sources": sorted(missing_sources, key=lambda value: (value.casefold(), value)),
        "totals": {
            "files": len(entries),
            "bytes": sum(int(entry["size"]) for entry in entries),
            "by_category": dict(sorted(category_totals.items())),
        },
    }
    manifest["manifest_hash"] = compute_manifest_hash(manifest)
    _validate_manifest(manifest)
    return manifest


def _spec_index() -> dict[str, _PipelineSourceSpec]:
    specs = _pipeline_source_specs()
    result = {spec.category: spec for spec in specs}
    if len(result) != len(specs):
        raise RuntimeError("pipeline source categories must be unique")
    return result


def _relative_below(path: PurePosixPath, root: PurePosixPath) -> PurePosixPath:
    try:
        return path.relative_to(root)
    except ValueError as exc:
        raise ManifestError(f"manifest source {path} is outside declared root {root}") from exc


def _validate_manifest(manifest: Mapping[str, Any]) -> None:
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise ManifestError("unsupported migration manifest schema")
    if manifest.get("layout_version") != "0.2" or manifest.get("project_root") != ".":
        raise ManifestError("manifest does not describe the strict project-local 0.2 layout")
    supplied_hash = manifest.get("manifest_hash")
    if not isinstance(supplied_hash, str) or not _SHA256_PATTERN.fullmatch(supplied_hash):
        raise ManifestError("manifest_hash must be a lowercase SHA-256 digest")
    calculated_hash = compute_manifest_hash(manifest)
    if calculated_hash != supplied_hash:
        raise ManifestError(
            f"manifest hash mismatch: expected {supplied_hash}, calculated {calculated_hash}"
        )

    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise ManifestError("manifest entries must be a list")
    specs = _spec_index()
    source_keys: set[str] = set()
    destination_keys: set[str] = set()
    calculated_categories: dict[str, dict[str, int]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ManifestError("each manifest entry must be an object")
        required = {
            "category",
            "source",
            "destination",
            "role",
            "size",
            "mtime_ns",
            "sha256",
        }
        if not required.issubset(entry):
            raise ManifestError(
                f"manifest entry is missing fields: {sorted(required - set(entry))}"
            )
        category = entry["category"]
        if not isinstance(category, str) or category not in specs:
            raise ManifestError(f"unknown manifest category: {category!r}")
        spec = specs[category]
        if entry["role"] != spec.role:
            raise ManifestError(f"role does not match category {category}")
        source = _safe_relative_path(str(entry["source"]), label="manifest source")
        destination = _safe_relative_path(str(entry["destination"]), label="manifest destination")
        relative = _relative_below(source, spec.source_root)
        expected_destination = spec.destination_root / relative
        if destination != expected_destination:
            raise ManifestError(
                f"destination does not match strict mapping for {source}: {destination}"
            )
        if not spec.accepts(Path(source.name)):
            raise ManifestError(f"source does not match category filter: {source}")

        backup_value = entry.get("backup_destination")
        if spec.backup_root is None:
            if backup_value is not None:
                raise ManifestError(f"unexpected session backup destination for {source}")
        else:
            if not isinstance(backup_value, str):
                raise ManifestError(f"active session is missing backup_destination: {source}")
            backup = _safe_relative_path(backup_value, label="session backup destination")
            if backup != spec.backup_root / relative:
                raise ManifestError(f"session backup destination is not canonical: {backup}")

        size = entry["size"]
        mtime_ns = entry["mtime_ns"]
        digest = entry["sha256"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ManifestError(f"invalid size for {source}")
        if isinstance(mtime_ns, bool) or not isinstance(mtime_ns, int) or mtime_ns < 0:
            raise ManifestError(f"invalid mtime_ns for {source}")
        if not isinstance(digest, str) or not _SHA256_PATTERN.fullmatch(digest):
            raise ManifestError(f"invalid SHA-256 for {source}")

        source_key = source.as_posix().casefold()
        if source_key in source_keys:
            raise ManifestError(f"duplicate case-insensitive source: {source}")
        source_keys.add(source_key)
        for target in (destination.as_posix(), backup_value):
            if target is None:
                continue
            target_key = str(target).casefold()
            if target_key in destination_keys:
                raise ManifestError(f"duplicate case-insensitive destination: {target}")
            destination_keys.add(target_key)

        totals = calculated_categories.setdefault(category, {"files": 0, "bytes": 0})
        totals["files"] += 1
        totals["bytes"] += size

    if entries != sorted(entries, key=_entry_sort_key):
        raise ManifestError("manifest entries are not deterministically sorted")
    totals = manifest.get("totals")
    expected_totals = {
        "files": len(entries),
        "bytes": sum(int(entry["size"]) for entry in entries),
        "by_category": dict(sorted(calculated_categories.items())),
    }
    if totals != expected_totals:
        raise ManifestError("manifest totals do not match its entries")
    missing = manifest.get("missing_sources")
    if not isinstance(missing, list) or any(not isinstance(item, str) for item in missing):
        raise ManifestError("missing_sources must be a list of paths")
    for item in missing:
        _safe_relative_path(item, label="missing source")
    if missing != sorted(set(missing), key=lambda value: (value.casefold(), value)):
        raise ManifestError("missing_sources is not deterministic")


def _pretty_json_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _ensure_safe_parent(path: Path, allowed_root: Path) -> None:
    if not _path_is_within(path, allowed_root):
        raise UnsafePathError(f"path escapes allowed root {allowed_root}: {path}")
    _reject_symlink_components(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_components(path.parent)


def _publish_bytes_no_clobber(path: Path, data: bytes, allowed_root: Path) -> bool:
    _ensure_safe_parent(path, allowed_root)
    if path.exists() or path.is_symlink():
        if path.is_file() and not _is_reparse_path(path) and path.read_bytes() == data:
            return False
        raise MigrationConflictError(f"destination already exists with different data: {path}")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.publish-", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _reject_symlink_components(path.parent)
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.is_file() and not _is_reparse_path(path) and path.read_bytes() == data:
                return False
            raise MigrationConflictError(f"destination appeared during publish: {path}")
        return True
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def default_manifest_path(project_root: Path, manifest_hash: str) -> Path:
    return project_root / "var" / "migration" / "manifests" / f"{manifest_hash}.json"


def write_pipeline_manifest(
    manifest: Mapping[str, Any],
    *,
    project_root: str | os.PathLike[str] = DEFAULT_PROJECT_ROOT,
    manifest_path: str | os.PathLike[str] | None = None,
) -> Path:
    _validate_manifest(manifest)
    root = _safe_project_root(project_root)
    manifests_root = root / "var" / "migration" / "manifests"
    destination = (
        default_manifest_path(root, str(manifest["manifest_hash"]))
        if manifest_path is None
        else _lexical_absolute(manifest_path, base=root)
    )
    if destination.parent != manifests_root:
        raise UnsafePathError(f"manifest must be written directly under {manifests_root}")
    expected_name = f"{manifest['manifest_hash']}.json"
    if destination.name != expected_name:
        raise ManifestError(f"manifest filename must be {expected_name}")
    _publish_bytes_no_clobber(destination, _pretty_json_bytes(manifest), root)
    return destination


def _infer_project_root_from_manifest(path: Path) -> Path:
    lexical = _lexical_absolute(path)
    if len(lexical.parents) < 4:
        raise ManifestError(f"cannot infer project root from manifest path: {path}")
    # <root>/var/migration/manifests/<hash>.json
    return lexical.parents[3]


def load_pipeline_manifest(
    manifest_path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    if project_root is None:
        lexical_manifest = _lexical_absolute(manifest_path)
        root = _safe_project_root(_infer_project_root_from_manifest(lexical_manifest))
    else:
        root = _safe_project_root(project_root)
        lexical_manifest = _lexical_absolute(manifest_path, base=root)
    expected_root = root / "var" / "migration" / "manifests"
    if lexical_manifest.parent != expected_root:
        raise UnsafePathError(f"manifest must be located under {expected_root}")
    _reject_symlink_components(lexical_manifest)
    if not lexical_manifest.is_file() or _is_reparse_path(lexical_manifest):
        raise ManifestError(f"manifest is missing or unsafe: {lexical_manifest}")
    try:
        manifest = json.loads(lexical_manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot read migration manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ManifestError("manifest root must be an object")
    _validate_manifest(manifest)
    if lexical_manifest.name != f"{manifest['manifest_hash']}.json":
        raise ManifestError("manifest filename does not match manifest_hash")
    return manifest, root, lexical_manifest


def _state_path(manifest_path: Path) -> Path:
    return manifest_path.with_name(f"{manifest_path.stem}.state.json")


def _load_state(manifest: Mapping[str, Any], manifest_path: Path) -> dict[str, Any]:
    path = _state_path(manifest_path)
    if not path.exists():
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "manifest_hash": manifest["manifest_hash"],
            "verified": False,
        }
    _reject_symlink_components(path)
    if not path.is_file() or _is_reparse_path(path):
        raise ManifestError(f"migration state is unsafe: {path}")
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot read migration state: {exc}") from exc
    if not isinstance(state, dict):
        raise ManifestError("migration state root must be an object")
    if (
        state.get("schema_version") != STATE_SCHEMA_VERSION
        or state.get("manifest_hash") != manifest["manifest_hash"]
    ):
        raise ManifestError("migration state does not match the manifest")
    return state


def _replace_bytes_atomically(path: Path, data: bytes, allowed_root: Path) -> None:
    _ensure_safe_parent(path, allowed_root)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.replace-", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _reject_symlink_components(path)
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _write_state(state: Mapping[str, Any], manifest_path: Path, project_root: Path) -> None:
    if state.get("schema_version") != STATE_SCHEMA_VERSION:
        raise ManifestError("refusing to write an invalid migration state")
    path = _state_path(manifest_path)
    _replace_bytes_atomically(path, _pretty_json_bytes(state), project_root)


def _session_path_mappings(project_root: Path) -> tuple[tuple[Path, Path], ...]:
    runtime = project_root / "var" / "runtime"
    geometry_runtime = runtime / "components" / "compressor" / "geometry_generate"
    assets = project_root / "var" / "assets" / "compressor"
    mappings = [
        (
            project_root / "geometry_generate" / "structure_strength_depend_files",
            assets / "structural",
        ),
        (project_root / "geometry_generate" / "CFD_dependent_files", assets / "cfx"),
        (project_root / "geometry_generate" / "dependent_files", assets / "geometry"),
        (project_root / "all_file_path", assets / "models"),
        (project_root / "static" / "images", runtime / "outputs" / "images"),
        (
            project_root / "Web_flow _visualization_V3" / "static",
            runtime / "scenes",
        ),
        (project_root / "var" / "geometry_generate", geometry_runtime),
        (project_root / "geometry_generate", geometry_runtime),
        (project_root / "var" / "sessions", runtime / "sessions"),
        (project_root / "sessions", runtime / "sessions"),
        (project_root / "var" / "outputs", runtime / "outputs"),
        (project_root / "outputs", runtime / "outputs"),
        (project_root / "var" / "scenes", runtime / "scenes"),
    ]
    return tuple(sorted(mappings, key=lambda item: len(str(item[0])), reverse=True))


def _is_browser_or_remote_url(value: str) -> bool:
    normalized = value.replace("\\", "/")
    if normalized.startswith("/static/images/") or normalized.startswith("static/images/"):
        return True
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value))


def _replace_path_prefix(value: str, old_root: Path, new_root: Path) -> str | None:
    if _is_browser_or_remote_url(value):
        return None
    # Windows absolute paths must also be understood when a manifest is
    # inspected on a non-Windows CI worker.
    if ntpath.isabs(value) and (ntpath.splitdrive(value)[0] or "\\" in value):
        candidate = ntpath.normpath(value)
        old = ntpath.normpath(str(old_root))
        candidate_folded = ntpath.normcase(candidate)
        old_folded = ntpath.normcase(old)
        if candidate_folded == old_folded:
            relative = ""
        elif candidate_folded.startswith(old_folded.rstrip("\\/") + "\\"):
            relative = candidate[len(old.rstrip("\\/")) :].lstrip("\\/")
        else:
            return None
        if not relative:
            return str(new_root)
        parts = tuple(part for part in re.split(r"[\\/]+", relative) if part)
        if any(part == ".." for part in parts):
            raise VerificationError(f"session path escapes a known legacy root: {value}")
        return str(new_root.joinpath(*parts))

    if posixpath.isabs(value):
        candidate = posixpath.normpath(value)
        old = posixpath.normpath(old_root.as_posix())
        if candidate == old:
            relative = ""
        elif candidate.startswith(old.rstrip("/") + "/"):
            relative = candidate[len(old.rstrip("/")) :].lstrip("/")
        else:
            return None
        if not relative:
            return new_root.as_posix()
        parts = PurePosixPath(relative).parts
        if ".." in parts:
            raise VerificationError(f"session path escapes a known legacy root: {value}")
        return (PurePosixPath(new_root.as_posix()).joinpath(*parts)).as_posix()
    return None


def _session_path_markers(project_root: Path) -> tuple[tuple[tuple[str, ...], Path], ...]:
    runtime = project_root / "var" / "runtime"
    geometry_runtime = runtime / "components" / "compressor" / "geometry_generate"
    assets = project_root / "var" / "assets" / "compressor"
    markers = (
        (("geometry_generate", "structure_strength_depend_files"), assets / "structural"),
        (("geometry_generate", "CFD_dependent_files"), assets / "cfx"),
        (("geometry_generate", "dependent_files"), assets / "geometry"),
        (("Web_flow _visualization_V3", "static"), runtime / "scenes"),
        (("static", "images"), runtime / "outputs" / "images"),
        (("var", "geometry_generate"), geometry_runtime),
        (("geometry_generate",), geometry_runtime),
        (("all_file_path",), assets / "models"),
        (("var", "sessions"), runtime / "sessions"),
        (("sessions",), runtime / "sessions"),
        (("var", "outputs"), runtime / "outputs"),
        (("outputs",), runtime / "outputs"),
        (("var", "scenes"), runtime / "scenes"),
    )
    return tuple(sorted(markers, key=lambda item: len(item[0]), reverse=True))


def _replace_historical_path_marker(
    value: str,
    marker: tuple[str, ...],
    new_root: Path,
) -> str | None:
    """Rewrite a known layout suffix from a checkout that moved machines/roots."""

    if _is_browser_or_remote_url(value):
        return None
    is_windows = ntpath.isabs(value) and (ntpath.splitdrive(value)[0] or "\\" in value)
    is_posix = posixpath.isabs(value)
    if not is_windows and not is_posix:
        return None

    raw_parts = tuple(part for part in re.split(r"[\\/]+", value) if part)
    if any(part == ".." for part in raw_parts):
        raise VerificationError(f"session path contains traversal: {value}")
    folded = tuple(part.casefold() for part in raw_parts)
    folded_marker = tuple(part.casefold() for part in marker)
    marker_index = None
    for index in range(len(folded) - len(folded_marker), -1, -1):
        if folded[index : index + len(folded_marker)] == folded_marker:
            marker_index = index
            break
    if marker_index is None:
        return None
    relative = raw_parts[marker_index + len(marker) :]
    destination = new_root.joinpath(*relative)
    return destination.as_posix() if is_posix and not is_windows else str(destination)


def _rewrite_session_value(value: str, project_root: Path) -> str:
    for old_root, new_root in _session_path_mappings(project_root):
        rewritten = _replace_path_prefix(value, old_root, new_root)
        if rewritten is not None:
            return rewritten
    for marker, new_root in _session_path_markers(project_root):
        rewritten = _replace_historical_path_marker(value, marker, new_root)
        if rewritten is not None:
            return rewritten
    return value


def _rewrite_known_session_paths(value: Any, project_root: Path) -> tuple[Any, int]:
    changes = 0

    def visit(current: Any, parents: tuple[str, ...]) -> Any:
        nonlocal changes
        if isinstance(current, dict):
            rewritten: dict[str, Any] = {}
            for key, child in current.items():
                key_text = str(key)
                if isinstance(child, str) and (
                    key_text in KNOWN_SESSION_PATH_FIELDS
                    or any(parent in KNOWN_SESSION_PATH_CONTAINERS for parent in parents)
                ):
                    replacement = _rewrite_session_value(child, project_root)
                    if replacement != child:
                        changes += 1
                    rewritten[key] = replacement
                else:
                    rewritten[key] = visit(child, parents + (key_text,))
            return rewritten
        if isinstance(current, list):
            return [visit(child, parents + ("[]",)) for child in current]
        if isinstance(current, str) and any(
            parent in KNOWN_SESSION_PATH_CONTAINERS for parent in parents
        ):
            replacement = _rewrite_session_value(current, project_root)
            if replacement != current:
                changes += 1
            return replacement
        return current

    return visit(value, ()), changes


def _expected_session_bytes(source_bytes: bytes, project_root: Path) -> tuple[bytes, int]:
    try:
        decoded = source_bytes.decode("utf-8")
        document = json.loads(decoded)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise VerificationError(f"active session is not valid UTF-8 JSON: {exc}") from exc
    rewritten, changes = _rewrite_known_session_paths(document, project_root)
    if changes == 0:
        return source_bytes, 0
    return (
        (json.dumps(rewritten, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        changes,
    )


def _hash_regular_file(path: Path, *, label: str) -> tuple[int, str]:
    _reject_symlink_components(path)
    if not path.is_file() or _is_reparse_path(path):
        raise VerificationError(f"{label} is missing or is not a safe regular file: {path}")
    metadata = path.stat(follow_symlinks=False)
    _reject_reparse_entry(path, metadata)
    if not stat.S_ISREG(metadata.st_mode):
        raise VerificationError(f"{label} is not a regular file: {path}")
    return metadata.st_size, _sha256(path)


def _validate_source_entry(entry: Mapping[str, Any], project_root: Path) -> Path:
    source = _path_from_relative(project_root, str(entry["source"]), label="source")
    if not source.is_file() or _is_reparse_path(source):
        raise VerificationError(f"manifest source is missing or unsafe: {source}")
    identity = _identity(source)
    if identity.size != entry["size"] or identity.mtime_ns != entry["mtime_ns"]:
        raise VerificationError(f"source changed since planning: {source}")
    if _sha256(source) != entry["sha256"]:
        raise VerificationError(f"source hash changed since planning: {source}")
    return source


def _destination_hash_status(
    entry: Mapping[str, Any],
    project_root: Path,
) -> tuple[str, str | None, int]:
    destination = _path_from_relative(project_root, str(entry["destination"]), label="destination")
    if not destination.exists() and not destination.is_symlink():
        return "missing", None, 0
    size, digest = _hash_regular_file(destination, label="destination")
    if size == entry["size"] and digest == entry["sha256"]:
        return "raw", digest, 0
    if entry["role"] == "active_session":
        source = _path_from_relative(project_root, str(entry["source"]), label="source")
        source_bytes = source.read_bytes()
        expected, changes = _expected_session_bytes(source_bytes, project_root)
        expected_hash = hashlib.sha256(expected).hexdigest()
        if size == len(expected) and digest == expected_hash:
            return "rewritten", digest, changes
    return "conflict", digest, 0


def _nearest_existing_parent(path: Path) -> Path:
    current = path
    while not current.exists():
        if current.parent == current:
            raise UnsafePathError(f"cannot find an existing parent for {path}")
        current = current.parent
    _reject_symlink_components(current)
    if not current.is_dir():
        current = current.parent
    return current


def _preflight_disk_space(
    project_root: Path,
    required_bytes: int,
    largest_temporary_bytes: int,
    *,
    disk_usage: Callable[[str | os.PathLike[str]], Any] = shutil.disk_usage,
) -> None:
    if required_bytes <= 0:
        return
    var_root = project_root / "var"
    probe = _nearest_existing_parent(var_root)
    free = int(disk_usage(probe).free)
    required_with_temporary = required_bytes + max(0, largest_temporary_bytes)
    if free < required_with_temporary:
        raise InsufficientSpaceError(
            "insufficient destination space: "
            f"required={required_with_temporary} free={free} "
            f"(payload={required_bytes}, atomic_temp={largest_temporary_bytes})"
        )


def _atomic_copy_manifest_entry(
    source: Path,
    destination: Path,
    entry: Mapping[str, Any],
    project_root: Path,
) -> bool:
    _validate_source_entry(entry, project_root)
    _ensure_safe_parent(destination, project_root / "var")
    if destination.exists() or destination.is_symlink():
        size, digest = _hash_regular_file(destination, label="destination")
        if size == entry["size"] and digest == entry["sha256"]:
            return False
        raise MigrationConflictError(
            f"destination already exists with different data: {destination}"
        )

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.migrate-", suffix=".tmp", dir=destination.parent
    )
    temporary = Path(temporary_name)
    digest = hashlib.sha256()
    before = _identity(source)
    try:
        with source.open("rb") as source_stream, os.fdopen(descriptor, "wb") as target_stream:
            descriptor = -1
            for chunk in iter(lambda: source_stream.read(_COPY_BUFFER_BYTES), b""):
                target_stream.write(chunk)
                digest.update(chunk)
            target_stream.flush()
            os.fsync(target_stream.fileno())
        after = _identity(source)
        if before != after or before.size != entry["size"] or before.mtime_ns != entry["mtime_ns"]:
            raise MigrationError(f"source changed while copying: {source}")
        if temporary.stat().st_size != entry["size"] or digest.hexdigest() != entry["sha256"]:
            raise MigrationError(f"temporary copy failed hash verification: {temporary}")
        os.utime(temporary, ns=(int(entry["mtime_ns"]), int(entry["mtime_ns"])))
        _reject_symlink_components(destination.parent)
        try:
            os.link(temporary, destination)
        except FileExistsError:
            size, existing_hash = _hash_regular_file(destination, label="destination")
            if size == entry["size"] and existing_hash == entry["sha256"]:
                return False
            raise MigrationConflictError(f"destination appeared during copy: {destination}")
        return True
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def copy_pipeline(
    manifest_path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    disk_usage: Callable[[str | os.PathLike[str]], Any] | None = None,
) -> ApplySummary:
    """Copy every manifest target using atomic, resumable no-clobber writes."""

    manifest, root, _manifest_path = load_pipeline_manifest(
        manifest_path, project_root=project_root
    )
    _assert_exact_source_set(manifest, root)
    pending: list[tuple[Mapping[str, Any], Path, Path]] = []
    pending_future_backups: list[int] = []
    skipped = 0
    for entry in manifest["entries"]:
        source = _validate_source_entry(entry, root)
        destination = _path_from_relative(root, entry["destination"], label="destination")
        status, _digest, _changes = _destination_hash_status(entry, root)
        if status == "conflict":
            raise MigrationConflictError(f"destination content conflicts: {destination}")
        if status == "missing":
            pending.append((entry, source, destination))
        else:
            skipped += 1

        backup_name = entry.get("backup_destination")
        if backup_name is not None:
            backup = _path_from_relative(root, backup_name, label="session backup")
            if backup.exists() or backup.is_symlink():
                size, digest = _hash_regular_file(backup, label="session backup")
                if size != entry["size"] or digest != entry["sha256"]:
                    raise MigrationConflictError(
                        f"session original backup conflicts with manifest: {backup}"
                    )
            else:
                pending_future_backups.append(int(entry["size"]))

    pending_sizes = [int(entry["size"]) for entry, _source, _destination in pending]
    all_pending_sizes = pending_sizes + pending_future_backups
    _preflight_disk_space(
        root,
        sum(all_pending_sizes),
        max(all_pending_sizes, default=0),
        disk_usage=shutil.disk_usage if disk_usage is None else disk_usage,
    )

    copied = 0
    copied_bytes = 0
    for entry, source, destination in pending:
        if _atomic_copy_manifest_entry(source, destination, entry, root):
            copied += 1
            copied_bytes += int(entry["size"])
        else:
            skipped += 1
    return ApplySummary(copied=copied, skipped=skipped, copied_bytes=copied_bytes)


def _copy_session_original_backup(
    entry: Mapping[str, Any],
    project_root: Path,
) -> bool:
    source = _validate_source_entry(entry, project_root)
    backup = _path_from_relative(project_root, entry["backup_destination"], label="session backup")
    if backup.exists() or backup.is_symlink():
        size, digest = _hash_regular_file(backup, label="session backup")
        if size == entry["size"] and digest == entry["sha256"]:
            return False
        raise MigrationConflictError(f"session backup conflicts with manifest: {backup}")
    return _atomic_copy_manifest_entry(source, backup, entry, project_root)


def _audit_migrated_targets(
    manifest: Mapping[str, Any],
    project_root: Path,
) -> dict[str, dict[str, Any]]:
    session_evidence: dict[str, dict[str, Any]] = {}
    for entry in manifest["entries"]:
        destination = _path_from_relative(project_root, entry["destination"], label="destination")
        size, digest = _hash_regular_file(destination, label="migrated destination")
        if entry["role"] != "active_session":
            if size != entry["size"] or digest != entry["sha256"]:
                raise VerificationError(f"destination hash mismatch: {destination}")
            continue

        backup = _path_from_relative(
            project_root, entry["backup_destination"], label="session backup"
        )
        backup_size, backup_hash = _hash_regular_file(backup, label="session original backup")
        if backup_size != entry["size"] or backup_hash != entry["sha256"]:
            raise VerificationError(f"session original backup hash mismatch: {backup}")
        expected, changes = _expected_session_bytes(backup.read_bytes(), project_root)
        expected_hash = hashlib.sha256(expected).hexdigest()
        if size != len(expected) or digest != expected_hash:
            raise VerificationError(f"rewritten session hash mismatch: {destination}")
        session_evidence[entry["source"]] = {
            "backup_destination": entry["backup_destination"],
            "changes": changes,
            "destination": entry["destination"],
            "sha256": expected_hash,
            "size": len(expected),
        }
    return dict(sorted(session_evidence.items()))


def verify_pipeline(
    manifest_path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    disk_usage: Callable[[str | os.PathLike[str]], Any] | None = None,
    now: float | None = None,
) -> VerificationSummary:
    """Verify source/target hashes, archive raw sessions, and rewrite known fields."""

    manifest, root, resolved_manifest = load_pipeline_manifest(
        manifest_path, project_root=project_root
    )
    _assert_exact_source_set(manifest, root)
    active: list[tuple[Mapping[str, Any], Path, str, bytes, int]] = []
    missing_backup_sizes: list[int] = []
    for entry in manifest["entries"]:
        source = _validate_source_entry(entry, root)
        destination = _path_from_relative(root, entry["destination"], label="destination")
        status, _digest, changes = _destination_hash_status(entry, root)
        if status in {"missing", "conflict"}:
            raise VerificationError(f"destination is not a verified copy: {destination}")
        if entry["role"] != "active_session":
            continue
        expected, expected_changes = _expected_session_bytes(source.read_bytes(), root)
        if changes and changes != expected_changes:
            raise VerificationError(f"session rewrite evidence changed unexpectedly: {source}")
        backup = _path_from_relative(root, entry["backup_destination"], label="session backup")
        if backup.exists() or backup.is_symlink():
            backup_size, backup_hash = _hash_regular_file(backup, label="session backup")
            if backup_size != entry["size"] or backup_hash != entry["sha256"]:
                raise VerificationError(f"session backup conflicts with source: {backup}")
        else:
            missing_backup_sizes.append(int(entry["size"]))
        active.append((entry, destination, status, expected, expected_changes))

    _preflight_disk_space(
        root,
        sum(missing_backup_sizes),
        max(missing_backup_sizes, default=0),
        disk_usage=shutil.disk_usage if disk_usage is None else disk_usage,
    )
    for entry, _destination, _status, _expected, _changes in active:
        _copy_session_original_backup(entry, root)

    for entry, destination, status, expected, _changes in active:
        if status == "rewritten" or hashlib.sha256(expected).hexdigest() == entry["sha256"]:
            continue
        size, digest = _hash_regular_file(destination, label="raw session destination")
        if size != entry["size"] or digest != entry["sha256"]:
            raise VerificationError(f"session destination changed before rewrite: {destination}")
        _replace_bytes_atomically(destination, expected, root / "var" / "runtime")

    # Revalidate sources after all writes, then prove the final target set.
    for entry in manifest["entries"]:
        _validate_source_entry(entry, root)
    session_evidence = _audit_migrated_targets(manifest, root)
    completed = time.time() if now is None else float(now)
    state = _load_state(manifest, resolved_manifest)
    state.update(
        {
            "verified": True,
            "verified_at": datetime.fromtimestamp(completed, timezone.utc).isoformat(),
            "verified_at_epoch": completed,
            "verified_totals": dict(manifest["totals"]),
            "session_rewrites": session_evidence,
        }
    )
    _write_state(state, resolved_manifest, root)
    return VerificationSummary(
        files=int(manifest["totals"]["files"]),
        bytes=int(manifest["totals"]["bytes"]),
        rewritten_sessions=sum(1 for evidence in session_evidence.values() if evidence["changes"]),
        original_session_backups=len(session_evidence),
    )


def _completed_time(now: float | None) -> tuple[float, str]:
    timestamp = time.time() if now is None else float(now)
    if not (timestamp >= 0 and timestamp < float("inf")):
        raise ValueError("timestamp must be finite and non-negative")
    return timestamp, datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def run_cutover(
    manifest_path: str | os.PathLike[str],
    command: Sequence[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    runner: Callable[..., Any] | None = None,
    now: float | None = None,
) -> CutoverSummary:
    """Run an explicitly injected no-fallback validation command and record evidence."""

    manifest, root, resolved_manifest = load_pipeline_manifest(
        manifest_path, project_root=project_root
    )
    state = _load_state(manifest, resolved_manifest)
    if state.get("verified") is not True:
        raise CutoverError("cutover requires a completed verify stage")
    _assert_exact_source_set(manifest, root)
    _audit_migrated_targets(manifest, root)
    selected = tuple(str(part) for part in command)
    if selected and selected[0] == "--":
        selected = selected[1:]
    if not selected or any(not part or "\0" in part for part in selected):
        raise CutoverError("cutover requires a non-empty injected command")

    environment = dict(os.environ)
    environment.update(
        {
            "ENGINE_AGENT_DATA_DIR": str(root / "var" / "runtime"),
            "ENGINE_AGENT_ASSET_DIR": str(root / "var" / "assets"),
            "ENGINE_AGENT_MODEL_DIR": str(root / "var" / "assets" / "compressor" / "models"),
            "ENGINE_AGENT_GEOMETRY_ASSET_DIR": str(
                root / "var" / "assets" / "compressor" / "geometry"
            ),
            "ENGINE_AGENT_CFX_SEED_DIR": str(root / "var" / "assets" / "compressor" / "cfx"),
            "ENGINE_AGENT_STRUCTURAL_ASSET_DIR": str(
                root / "var" / "assets" / "compressor" / "structural"
            ),
            "ENGINE_AGENT_ALLOW_LEGACY_PATHS": "0",
            "ENGINE_AGENT_DISABLE_LEGACY_FALLBACK": "1",
        }
    )
    execute = subprocess.run if runner is None else runner
    try:
        result = execute(
            list(selected),
            cwd=str(root),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise CutoverError(f"cutover validation could not start: {exc}") from exc
    stdout = (
        result.stdout.encode("utf-8")
        if isinstance(result.stdout, str)
        else bytes(result.stdout or b"")
    )
    stderr = (
        result.stderr.encode("utf-8")
        if isinstance(result.stderr, str)
        else bytes(result.stderr or b"")
    )
    completed_epoch, completed_at = _completed_time(now)
    evidence = {
        "command": list(selected),
        "completed": int(result.returncode) == 0,
        "completed_at": completed_at,
        "completed_at_epoch": completed_epoch,
        "cwd": ".",
        "environment": {
            name: environment[name]
            for name in (
                "ENGINE_AGENT_ASSET_DIR",
                "ENGINE_AGENT_CFX_SEED_DIR",
                "ENGINE_AGENT_DATA_DIR",
                "ENGINE_AGENT_DISABLE_LEGACY_FALLBACK",
                "ENGINE_AGENT_GEOMETRY_ASSET_DIR",
                "ENGINE_AGENT_MODEL_DIR",
                "ENGINE_AGENT_STRUCTURAL_ASSET_DIR",
            )
        },
        "returncode": int(result.returncode),
        "stderr_bytes": len(stderr),
        "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
        "stdout_bytes": len(stdout),
        "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
    }
    state["cutover"] = evidence
    _write_state(state, resolved_manifest, root)
    if result.returncode != 0:
        raise CutoverError(
            f"cutover validation failed with exit code {int(result.returncode)}; evidence recorded"
        )
    return CutoverSummary(
        command=selected,
        returncode=0,
        stdout_sha256=evidence["stdout_sha256"],
        stderr_sha256=evidence["stderr_sha256"],
    )


def _quarantine_entries(
    manifest: Mapping[str, Any],
    quarantine_root: PurePosixPath,
) -> list[tuple[Mapping[str, Any], str]]:
    return [
        (entry, (quarantine_root / PurePosixPath(entry["source"])).as_posix())
        for entry in manifest["entries"]
    ]


def _scan_exact_regular_files(root: Path) -> set[str]:
    if not root.exists():
        return set()
    _reject_symlink_components(root)
    if not root.is_dir() or _is_reparse_path(root):
        raise QuarantineError(f"quarantine root is not a safe directory: {root}")
    discovered: set[str] = set()
    stack = [root]
    while stack:
        directory = stack.pop()
        for entry in sorted(
            os.scandir(directory), key=lambda item: (item.name.casefold(), item.name)
        ):
            path = Path(entry.path)
            metadata = _direntry_metadata(entry, path)
            if stat.S_ISDIR(metadata.st_mode):
                stack.append(path)
            elif stat.S_ISREG(metadata.st_mode):
                discovered.add(path.relative_to(root).as_posix())
            else:
                raise QuarantineError(f"non-regular quarantine entry is not allowed: {path}")
    return discovered


def _same_file(path1: Path, path2: Path) -> bool:
    try:
        return os.path.samefile(path1, path2)
    except (FileNotFoundError, OSError):
        return False


def _move_file_no_clobber(
    source: Path,
    destination: Path,
    *,
    expected_size: int,
    expected_hash: str,
    allowed_destination_root: Path,
) -> bool:
    _ensure_safe_parent(destination, allowed_destination_root)
    source_size, source_hash = _hash_regular_file(source, label="move source")
    if source_size != expected_size or source_hash != expected_hash:
        raise QuarantineError(f"move source no longer matches manifest: {source}")
    if destination.exists() or destination.is_symlink():
        destination_size, destination_hash = _hash_regular_file(
            destination, label="move destination"
        )
        if (
            destination_size == expected_size
            and destination_hash == expected_hash
            and _same_file(source, destination)
        ):
            source.unlink()
            return True
        raise MigrationConflictError(f"move destination already exists: {destination}")
    try:
        os.link(source, destination)
    except OSError as exc:
        raise QuarantineError(
            f"atomic same-filesystem quarantine link failed for {source}: {exc}"
        ) from exc
    try:
        destination_size, destination_hash = _hash_regular_file(
            destination, label="published move destination"
        )
        if destination_size != expected_size or destination_hash != expected_hash:
            raise QuarantineError(f"published quarantine file failed verification: {destination}")
        source_size, source_hash = _hash_regular_file(source, label="move source recheck")
        if source_size != expected_size or source_hash != expected_hash:
            raise QuarantineError(f"move source changed before unlink: {source}")
        source.unlink()
        return True
    except Exception:
        # Keeping both hard links is safer than deleting an uncertain source.
        raise


def quarantine_pipeline(
    manifest_path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    timestamp: str | None = None,
    now: float | None = None,
) -> QuarantineSummary:
    """Move exactly the verified manifest sources into project-local quarantine."""

    manifest, root, resolved_manifest = load_pipeline_manifest(
        manifest_path, project_root=project_root
    )
    state = _load_state(manifest, resolved_manifest)
    if state.get("verified") is not True or state.get("cutover", {}).get("completed") is not True:
        raise QuarantineError("quarantine requires successful verify and cutover stages")
    _audit_migrated_targets(manifest, root)
    quarantine_state = state.get("quarantine")
    if isinstance(quarantine_state, Mapping) and quarantine_state.get("status") in {
        "in_progress",
        "complete",
    }:
        quarantine_relative = _safe_relative_path(
            str(quarantine_state["root"]), label="quarantine root"
        )
        if timestamp is not None and quarantine_relative.name != timestamp:
            raise QuarantineError("an existing quarantine operation uses a different timestamp")
    else:
        completed_epoch, _completed_at = _completed_time(now)
        selected_timestamp = timestamp or datetime.fromtimestamp(
            completed_epoch, timezone.utc
        ).strftime("%Y%m%dT%H%M%SZ")
        if not _TIMESTAMP_PATTERN.fullmatch(selected_timestamp):
            raise QuarantineError("quarantine timestamp must use YYYYMMDDTHHMMSSZ")
        quarantine_relative = PurePosixPath("var/migration/quarantine") / selected_timestamp

    quarantine_root = _path_from_relative(
        root, quarantine_relative.as_posix(), label="quarantine root"
    )
    mappings = _quarantine_entries(manifest, quarantine_relative)
    existing_quarantined = _scan_exact_regular_files(quarantine_root)
    _assert_exact_source_set(manifest, root, quarantined_sources=existing_quarantined)
    if isinstance(quarantine_state, Mapping) and quarantine_state.get("status") == "complete":
        expected = {entry["source"] for entry in manifest["entries"]}
        if _scan_exact_regular_files(quarantine_root) != expected:
            raise QuarantineError("completed quarantine no longer has the exact manifest set")
        for entry, quarantine_name in mappings:
            path = _path_from_relative(root, quarantine_name, label="quarantine file")
            size, digest = _hash_regular_file(path, label="quarantine file")
            if size != entry["size"] or digest != entry["sha256"]:
                raise QuarantineError(f"quarantine hash mismatch: {path}")
        return QuarantineSummary(root=quarantine_root, moved=0, reused=len(mappings))

    pending: list[tuple[Mapping[str, Any], Path, Path, str]] = []
    reused = 0
    for entry, quarantine_name in mappings:
        source = _path_from_relative(root, entry["source"], label="quarantine source")
        destination = _path_from_relative(root, quarantine_name, label="quarantine destination")
        source_exists = source.exists() or source.is_symlink()
        destination_exists = destination.exists() or destination.is_symlink()
        if source_exists:
            _validate_source_entry(entry, root)
        if destination_exists:
            size, digest = _hash_regular_file(destination, label="quarantine destination")
            if size != entry["size"] or digest != entry["sha256"]:
                raise QuarantineError(f"quarantine destination conflicts: {destination}")
        if source_exists and destination_exists:
            if not _same_file(source, destination):
                raise MigrationConflictError(
                    f"source and quarantine destination both exist: {source} / {destination}"
                )
            pending.append((entry, source, destination, "linked"))
        elif source_exists:
            pending.append((entry, source, destination, "pending"))
        elif destination_exists:
            reused += 1
        else:
            raise QuarantineError(f"manifest source disappeared before quarantine: {source}")

    started_epoch, started_at = _completed_time(now)
    state["quarantine"] = {
        "manifest_hash": manifest["manifest_hash"],
        "root": quarantine_relative.as_posix(),
        "started_at": started_at,
        "started_at_epoch": started_epoch,
        "status": "in_progress",
    }
    _write_state(state, resolved_manifest, root)

    moved = 0
    for entry, source, destination, _status in pending:
        if _move_file_no_clobber(
            source,
            destination,
            expected_size=int(entry["size"]),
            expected_hash=str(entry["sha256"]),
            allowed_destination_root=root / "var" / "migration" / "quarantine",
        ):
            moved += 1

    expected = {entry["source"] for entry in manifest["entries"]}
    actual = _scan_exact_regular_files(quarantine_root)
    if actual != expected:
        raise QuarantineError(
            f"quarantine set mismatch: missing={sorted(expected - actual)} extra={sorted(actual - expected)}"
        )
    completed_epoch, completed_at = _completed_time(now)
    state = _load_state(manifest, resolved_manifest)
    state["quarantine"] = {
        "completed_at": completed_at,
        "completed_at_epoch": completed_epoch,
        "files": len(expected),
        "manifest_hash": manifest["manifest_hash"],
        "root": quarantine_relative.as_posix(),
        "status": "complete",
    }
    _write_state(state, resolved_manifest, root)
    return QuarantineSummary(root=quarantine_root, moved=moved, reused=reused)


def _remove_empty_tree(root: Path) -> None:
    if not root.exists():
        return
    directories = sorted(
        (path for path in root.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            pass
    try:
        root.rmdir()
    except OSError:
        pass


def rollback_pipeline(
    manifest_path: str | os.PathLike[str],
    *,
    project_root: str | os.PathLike[str] | None = None,
    now: float | None = None,
) -> QuarantineSummary:
    """Restore quarantined sources with the same hash/no-clobber guarantees."""

    manifest, root, resolved_manifest = load_pipeline_manifest(
        manifest_path, project_root=project_root
    )
    state = _load_state(manifest, resolved_manifest)
    quarantine_state = state.get("quarantine")
    if not isinstance(quarantine_state, Mapping) or quarantine_state.get("status") not in {
        "in_progress",
        "complete",
    }:
        raise QuarantineError("rollback requires an active or completed quarantine")
    quarantine_relative = _safe_relative_path(
        str(quarantine_state["root"]), label="quarantine root"
    )
    quarantine_root = _path_from_relative(
        root, quarantine_relative.as_posix(), label="quarantine root"
    )
    mappings = _quarantine_entries(manifest, quarantine_relative)
    expected_quarantined = {entry["source"] for entry in manifest["entries"]}
    actual_quarantined = _scan_exact_regular_files(quarantine_root)
    _assert_exact_source_set(manifest, root, quarantined_sources=actual_quarantined)
    if not actual_quarantined.issubset(expected_quarantined):
        raise QuarantineError(
            f"rollback quarantine contains unexpected files: "
            f"{sorted(actual_quarantined - expected_quarantined)}"
        )
    if quarantine_state.get("status") == "complete" and actual_quarantined != expected_quarantined:
        raise QuarantineError("completed quarantine is missing manifest files")
    pending: list[tuple[Mapping[str, Any], Path, Path]] = []
    reused = 0
    for entry, quarantine_name in mappings:
        source = _path_from_relative(root, entry["source"], label="rollback destination")
        quarantined = _path_from_relative(root, quarantine_name, label="rollback source")
        source_exists = source.exists() or source.is_symlink()
        quarantined_exists = quarantined.exists() or quarantined.is_symlink()
        if source_exists:
            size, digest = _hash_regular_file(source, label="rollback destination")
            if size != entry["size"] or digest != entry["sha256"]:
                raise MigrationConflictError(f"rollback destination conflicts: {source}")
        if quarantined_exists:
            size, digest = _hash_regular_file(quarantined, label="rollback source")
            if size != entry["size"] or digest != entry["sha256"]:
                raise QuarantineError(f"quarantine file changed before rollback: {quarantined}")
        if source_exists and quarantined_exists:
            if not _same_file(source, quarantined):
                raise MigrationConflictError(
                    f"rollback source and destination both exist: {quarantined} / {source}"
                )
            quarantined.unlink()
            reused += 1
        elif source_exists:
            reused += 1
        elif quarantined_exists:
            pending.append((entry, quarantined, source))
        else:
            raise QuarantineError(f"both rollback copies are missing for {entry['source']}")

    moved = 0
    for entry, quarantined, source in pending:
        if _move_file_no_clobber(
            quarantined,
            source,
            expected_size=int(entry["size"]),
            expected_hash=str(entry["sha256"]),
            allowed_destination_root=root,
        ):
            moved += 1
    for entry in manifest["entries"]:
        _validate_source_entry(entry, root)
    _remove_empty_tree(quarantine_root)
    completed_epoch, completed_at = _completed_time(now)
    state = _load_state(manifest, resolved_manifest)
    state["quarantine"] = {
        **dict(quarantine_state),
        "rolled_back_at": completed_at,
        "rolled_back_at_epoch": completed_epoch,
        "status": "rolled_back",
    }
    _write_state(state, resolved_manifest, root)
    return QuarantineSummary(root=quarantine_root, moved=moved, reused=reused)


def purge_pipeline(
    manifest_path: str | os.PathLike[str],
    *,
    manifest_hash: str,
    project_root: str | os.PathLike[str] | None = None,
    retention_days: float = MIN_QUARANTINE_DAYS,
    now: float | None = None,
) -> PurgeSummary:
    """Permanently remove a mature, exact, re-hashed quarantine set."""

    manifest, root, resolved_manifest = load_pipeline_manifest(
        manifest_path, project_root=project_root
    )
    if manifest_hash != manifest["manifest_hash"]:
        raise PurgeError("explicit manifest hash does not match the selected manifest")
    if not (float(retention_days) >= MIN_QUARANTINE_DAYS and float(retention_days) < float("inf")):
        raise PurgeError(f"quarantine retention must be at least {MIN_QUARANTINE_DAYS} days")
    state = _load_state(manifest, resolved_manifest)
    quarantine_state = state.get("quarantine")
    if not isinstance(quarantine_state, Mapping) or quarantine_state.get("status") != "complete":
        raise PurgeError("purge requires a completed, non-rolled-back quarantine")
    if quarantine_state.get("manifest_hash") != manifest["manifest_hash"]:
        raise PurgeError("quarantine evidence belongs to a different manifest")
    completed_epoch = quarantine_state.get("completed_at_epoch")
    if not isinstance(completed_epoch, (int, float)):
        raise PurgeError("quarantine completion time is missing")
    current_epoch, current_at = _completed_time(now)
    minimum_age = float(retention_days) * 24 * 60 * 60
    if current_epoch - float(completed_epoch) < minimum_age:
        remaining = minimum_age - (current_epoch - float(completed_epoch))
        raise PurgeError(f"quarantine retention has not elapsed; {remaining:.0f} seconds remain")

    _audit_migrated_targets(manifest, root)
    quarantine_relative = _safe_relative_path(
        str(quarantine_state["root"]), label="quarantine root"
    )
    quarantine_root = _path_from_relative(
        root, quarantine_relative.as_posix(), label="quarantine root"
    )
    expected = {entry["source"] for entry in manifest["entries"]}
    actual = _scan_exact_regular_files(quarantine_root)
    if actual != expected:
        raise PurgeError(
            f"quarantine set mismatch: missing={sorted(expected - actual)} extra={sorted(actual - expected)}"
        )
    _assert_exact_source_set(manifest, root, quarantined_sources=actual)

    files: list[Path] = []
    for entry, quarantine_name in _quarantine_entries(manifest, quarantine_relative):
        original = _path_from_relative(root, entry["source"], label="original source")
        if original.exists() or original.is_symlink():
            raise PurgeError(
                f"original source unexpectedly exists; rollback state is ambiguous: {original}"
            )
        quarantined = _path_from_relative(root, quarantine_name, label="quarantine file")
        size, digest = _hash_regular_file(quarantined, label="quarantine file")
        if size != entry["size"] or digest != entry["sha256"]:
            raise PurgeError(f"quarantine hash mismatch: {quarantined}")
        files.append(quarantined)

    for path in files:
        path.unlink()
    _remove_empty_tree(quarantine_root)
    state = _load_state(manifest, resolved_manifest)
    state["quarantine"] = {
        **dict(quarantine_state),
        "purged_at": current_at,
        "purged_at_epoch": current_epoch,
        "status": "purged",
    }
    _write_state(state, resolved_manifest, root)
    return PurgeSummary(root=quarantine_root, deleted=len(files))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manifest-driven EngineAgent 0.2 project-local data migration"
    )
    commands = parser.add_subparsers(dest="command_name", required=True)

    plan_parser = commands.add_parser("plan", help="scan and write an immutable manifest")
    plan_parser.add_argument("--project-root", type=Path, default=DEFAULT_PROJECT_ROOT)

    def add_manifest_arguments(command: argparse.ArgumentParser) -> None:
        command.add_argument("--manifest", type=Path, required=True)
        command.add_argument("--project-root", type=Path)

    copy_parser = commands.add_parser("copy", help="copy manifest files without overwriting")
    add_manifest_arguments(copy_parser)

    verify_parser = commands.add_parser("verify", help="verify hashes and rewrite active sessions")
    add_manifest_arguments(verify_parser)

    cutover_parser = commands.add_parser(
        "cutover", help="run an injected no-fallback validation command"
    )
    add_manifest_arguments(cutover_parser)
    cutover_parser.add_argument(
        "--command",
        dest="validation_command",
        nargs=argparse.REMAINDER,
        required=True,
        help="validation executable and arguments; prefix with -- when needed",
    )

    quarantine_parser = commands.add_parser(
        "quarantine", help="move verified legacy sources into quarantine"
    )
    add_manifest_arguments(quarantine_parser)
    quarantine_parser.add_argument("--timestamp")

    rollback_parser = commands.add_parser(
        "rollback", help="restore a quarantined manifest source set"
    )
    add_manifest_arguments(rollback_parser)

    purge_parser = commands.add_parser(
        "purge", help="permanently remove a mature exact quarantine set"
    )
    add_manifest_arguments(purge_parser)
    purge_parser.add_argument("--manifest-hash", required=True)
    purge_parser.add_argument("--retention-days", type=float, default=float(MIN_QUARANTINE_DAYS))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    try:
        if arguments.command_name == "plan":
            manifest = build_pipeline_manifest(arguments.project_root)
            path = write_pipeline_manifest(manifest, project_root=arguments.project_root)
            print(
                "planned: "
                f"files={manifest['totals']['files']} "
                f"bytes={manifest['totals']['bytes']} "
                f"manifest_hash={manifest['manifest_hash']} path={path}"
            )
        elif arguments.command_name == "copy":
            summary = copy_pipeline(arguments.manifest, project_root=arguments.project_root)
            print(
                f"copied: files={summary.copied} skipped={summary.skipped} "
                f"bytes={summary.copied_bytes}"
            )
        elif arguments.command_name == "verify":
            summary = verify_pipeline(arguments.manifest, project_root=arguments.project_root)
            print(
                f"verified: files={summary.files} bytes={summary.bytes} "
                f"rewritten_sessions={summary.rewritten_sessions} "
                f"session_backups={summary.original_session_backups}"
            )
        elif arguments.command_name == "cutover":
            summary = run_cutover(
                arguments.manifest,
                arguments.validation_command,
                project_root=arguments.project_root,
            )
            print(
                f"cutover: returncode={summary.returncode} "
                f"stdout_sha256={summary.stdout_sha256}"
            )
        elif arguments.command_name == "quarantine":
            summary = quarantine_pipeline(
                arguments.manifest,
                project_root=arguments.project_root,
                timestamp=arguments.timestamp,
            )
            print(f"quarantined: moved={summary.moved} reused={summary.reused} root={summary.root}")
        elif arguments.command_name == "rollback":
            summary = rollback_pipeline(arguments.manifest, project_root=arguments.project_root)
            print(f"rolled back: moved={summary.moved} reused={summary.reused} root={summary.root}")
        elif arguments.command_name == "purge":
            summary = purge_pipeline(
                arguments.manifest,
                manifest_hash=arguments.manifest_hash,
                project_root=arguments.project_root,
                retention_days=arguments.retention_days,
            )
            print(f"purged: deleted={summary.deleted} root={summary.root}")
        else:  # pragma: no cover - argparse enforces the command set.
            parser.error(f"unknown command: {arguments.command_name}")
        return 0
    except (MigrationError, OSError, ValueError) as exc:
        print(f"migration refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
