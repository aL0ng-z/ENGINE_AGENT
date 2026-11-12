"""Rerunnable 22D centrifugal geometry generation within EngineAgent storage."""

from __future__ import annotations

import csv
import datetime
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
from contextlib import contextmanager, nullcontext
from functools import wraps
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..context import current_compressor_runtime, current_engineering_context
from ..contracts import BLADE_22D_PARAM_NAMES, params_to_csv_row, validate_params_22d
from ..paths import DesignVersionConflictError
from ..paths import current_versioned_paths as VersionedPaths
from engine_agent.platform.process import CommandSpec
from .atomic import GeometryExecutableError, get_csv_scheme_count

_COPY_CHUNK_SIZE = 1024 * 1024
_COLUMN_PATTERN = re.compile(r"^span=(\d+)\.(.+)$")
_DIRECT_VARIABLES = {"angle_in_metal", "angle_out_metal", "stack_offset_y"}
_THICKNESS_VARIABLES = {"max_thickness", "max_thick_pos", "rcir_LE", "rcir_TE"}
_CAMBER_PATTERN = re.compile(r"^camber\.coefficient\[([1-4])\]$")
_REQUIRED_COMPONENTS = ("imp_main", "imp_spl", "diff_rad", "diff_ax")


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(_COPY_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _publish_immutable_bytes(content: bytes, destination: str) -> str:
    parent = os.path.dirname(destination)
    os.makedirs(parent, exist_ok=True)
    digest = hashlib.sha256(content).hexdigest()
    if os.path.exists(destination):
        if os.path.isfile(destination) and _sha256_file(destination) == digest:
            return destination
        raise DesignVersionConflictError(f"immutable design artifact already exists: {destination}")
    descriptor, temporary = tempfile.mkstemp(prefix=".design-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if not os.path.isfile(destination) or _sha256_file(destination) != digest:
                raise DesignVersionConflictError(
                    f"immutable design artifact already exists: {destination}"
                )
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return destination


def publish_immutable_design_file(source: str, destination: str) -> str:
    if not os.path.isfile(source):
        raise FileNotFoundError(source)
    digest = _sha256_file(source)
    if os.path.exists(destination):
        if os.path.isfile(destination) and _sha256_file(destination) == digest:
            return destination
        raise DesignVersionConflictError(f"immutable design artifact already exists: {destination}")
    parent = os.path.dirname(destination)
    os.makedirs(parent, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".design-", suffix=".tmp", dir=parent)
    os.close(descriptor)
    try:
        shutil.copyfile(source, temporary)
        with open(temporary, "r+b") as handle:
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if not os.path.isfile(destination) or _sha256_file(destination) != digest:
                raise DesignVersionConflictError(
                    f"immutable design artifact already exists: {destination}"
                )
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return destination


def _canonical_json_bytes(value: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _publish_design_identity(task_id: str) -> None:
    payload = {
        "schema_version": 2,
        "parameter_contract": "centrifugal-22d-v1",
        "design_storage_id": VersionedPaths.get_design_storage_id(task_id),
        "design_task_id": task_id,
    }
    _publish_immutable_bytes(
        _canonical_json_bytes(payload), VersionedPaths.get_design_task_manifest_path(task_id)
    )


def _publish_design_version_manifest(task_id: str, scheme_idx: int, version: int) -> str:
    identity = VersionedPaths.describe_design_version(task_id, scheme_idx, version)
    version_dir = VersionedPaths.get_design_version_dir(task_id, scheme_idx, version)
    artifacts = []
    for name in sorted(os.listdir(version_dir)):
        path = os.path.join(version_dir, name)
        if not os.path.isfile(path) or name == "manifest.json":
            continue
        artifacts.append(
            {"name": name, "size_bytes": os.path.getsize(path), "sha256": _sha256_file(path)}
        )
    payload = {
        "schema_version": 2,
        "parameter_contract": "centrifugal-22d-v1",
        **identity,
        "status": "succeeded",
        "artifacts": artifacts,
    }
    return _publish_immutable_bytes(
        _canonical_json_bytes(payload),
        VersionedPaths.get_design_version_manifest_path(task_id, scheme_idx, version),
    )


@contextmanager
def _scope(runtime=None, context=None):
    if runtime is None and context is None:
        scope = nullcontext(current_engineering_context(required=False))
    elif runtime is None or context is None:
        raise ValueError("runtime and context must be supplied together")
    else:
        scope = runtime.bind(context)
    with scope as execution:
        if execution is not None:
            execution.check_cancelled()
        yield execution
        if execution is not None:
            execution.check_cancelled()


def _scoped(function):
    @wraps(function)
    def wrapped(*args, runtime=None, context=None, **kwargs):
        with _scope(runtime, context):
            return function(*args, **kwargs)

    return wrapped


def _column_paths(column_name: str) -> tuple[tuple[Any, ...], tuple[tuple[Any, ...], ...]]:
    match = _COLUMN_PATTERN.fullmatch(column_name)
    if match is None:
        raise ValueError(f"unrecognized centrifugal parameter column: {column_name}")
    span = int(match.group(1))
    variable = match.group(2)
    if variable in _DIRECT_VARIABLES:
        path = (span, variable)
        linked = (
            ((span, "camber", variable),)
            if variable in {"angle_in_metal", "angle_out_metal"}
            else ()
        )
        return path, linked
    if variable.startswith("thickness."):
        field = variable.removeprefix("thickness.")
        if field in _THICKNESS_VARIABLES:
            return (span, "thickness", field), ()
    camber = _CAMBER_PATTERN.fullmatch(variable)
    if camber is not None:
        return (span, "camber", "coefficient", int(camber.group(1))), ()
    raise ValueError(f"unsupported centrifugal parameter column: {column_name}")


def _set_path(data: Any, path: Sequence[Any], value: float) -> None:
    target = data
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value


def _parameterized_template(template: Any, values: Mapping[str, float]) -> Any:
    result = json.loads(json.dumps(template, ensure_ascii=False))
    for name, value in values.items():
        path, linked = _column_paths(name)
        _set_path(result, path, value)
        for item in linked:
            _set_path(result, item, value)
    return result


def _read_parameter_rows(csv_path: str) -> list[list[float]]:
    path = Path(csv_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        first_line = handle.readline()
        handle.seek(0)
        delimiter = "\t" if "\t" in first_line else ","
        reader = csv.DictReader(handle, delimiter=delimiter)
        if not reader.fieldnames:
            raise ValueError("design parameter file has no header")
        missing = [name for name in BLADE_22D_PARAM_NAMES if name not in reader.fieldnames]
        if missing:
            raise ValueError(f"design parameter file is not centrifugal-22D; missing={missing}")
        rows = [validate_params_22d([row[name] for name in BLADE_22D_PARAM_NAMES]) for row in reader]
    if not rows:
        raise ValueError("design parameter file has no rows")
    return rows


def _write_parameter_bundle(directory: Path, values: Sequence[float]) -> tuple[Path, Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    row = params_to_csv_row(values)
    csv_path = directory / "params_22d.csv"
    json_path = directory / "params_22d.json"
    sampling_path = directory / "sampling_results_final.txt"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(BLADE_22D_PARAM_NAMES))
        writer.writeheader()
        writer.writerow(row)
    json_path.write_text(json.dumps(row, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with sampling_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["Index", *BLADE_22D_PARAM_NAMES])
        writer.writerow([1, *validate_params_22d(values)])
    return csv_path, json_path, sampling_path


def _geometry_environment(matlab_runtime_dir: Path | None) -> dict[str, str]:
    environment = os.environ.copy()
    if matlab_runtime_dir is None:
        return environment
    runtime_dll = matlab_runtime_dir / "runtime" / "win64"
    if not runtime_dll.is_dir() or not list(runtime_dll.glob("mclmcrrt*.dll")):
        raise FileNotFoundError(f"invalid MATLAB Runtime v912 directory: {matlab_runtime_dir}")
    candidates = [
        runtime_dll,
        matlab_runtime_dir / "bin" / "win64",
        matlab_runtime_dir / "extern" / "bin" / "win64",
    ]
    environment["PATH"] = os.pathsep.join(
        [*(str(path) for path in candidates if path.is_dir()), environment.get("PATH", "")]
    )
    return environment


def _validate_complete_geomturbo(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise GeometryExecutableError(f"complete centrifugal geomTurbo is missing: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    missing = [name for name in (*_REQUIRED_COMPONENTS, "NAME hub", "NAME shroud") if name not in text]
    if missing:
        raise GeometryExecutableError(f"geomTurbo is missing centrifugal components: {missing}")


def _generate_one(values: Sequence[float], output_dir: Path) -> dict[str, str]:
    runtime = current_compressor_runtime()
    settings = runtime.settings
    assets = Path(runtime.paths.geometry_asset_dir)
    executable = assets / "blade3d_cen.exe"
    base_json = assets / "design_para2d_span.json"
    dry_template = assets / "WP100_comp.geomTurbo"
    output_dir.mkdir(parents=True, exist_ok=True)
    _, params_json, sampling = _write_parameter_bundle(output_dir, values)
    target = output_dir / "centrifugal_compressor.geomTurbo"
    if settings.geometry_dry_run:
        if not dry_template.is_file():
            raise FileNotFoundError(f"dry-run complete geometry template is missing: {dry_template}")
        shutil.copy2(dry_template, target)
        _validate_complete_geomturbo(target)
        return {"geomturbo": str(target), "params_json": str(params_json), "sampling": str(sampling)}
    if not executable.is_file():
        raise FileNotFoundError(f"blade3d_cen.exe does not exist: {executable}")
    if not base_json.is_file():
        raise FileNotFoundError(f"geometry base JSON does not exist: {base_json}")
    template = json.loads(base_json.read_text(encoding="utf-8"))
    parameterized = _parameterized_template(template, params_to_csv_row(values))
    work_root = Path(tempfile.mkdtemp(prefix="centrifugal-geometry-", dir=output_dir))
    try:
        runtime_dir = work_root / "runtime"
        case_dir = work_root / "case"
        runtime_dir.mkdir()
        case_dir.mkdir()
        for source in assets.iterdir():
            if source.is_file() and (
                source.name == executable.name or source.suffix.lower() in {".json", ".geomturbo"}
            ):
                shutil.copy2(source, runtime_dir / source.name)
        parameter_text = json.dumps(parameterized, ensure_ascii=False, indent=2) + "\n"
        (runtime_dir / "design_para2d_span.json").write_text(parameter_text, encoding="utf-8")
        (case_dir / "design_para2d_span.json").write_text(parameter_text, encoding="utf-8")
        (runtime_dir / "project_id.json").write_text(
            json.dumps(
                {"case_num": 1, "work_path": Path(os.path.relpath(case_dir, runtime_dir)).as_posix()},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        completed = runtime.command_runner.run(
            CommandSpec(
                [str(runtime_dir / executable.name)],
                cwd=runtime_dir,
                env=_geometry_environment(settings.matlab_runtime_dir),
                timeout=settings.geometry_timeout_seconds,
                capture_output=True,
                input_text="",
                encoding="utf-8",
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        )
        generated = sorted(case_dir.glob("WP100_impeller_*.geomTurbo"))
        if completed.failed or len(generated) != 1:
            if completed.timed_out:
                raise GeometryExecutableError(
                    f"blade3d_cen.exe exceeded {settings.geometry_timeout_seconds} seconds"
                )
            raise GeometryExecutableError(
                f"blade3d_cen.exe failed with code {completed.returncode}; "
                f"stdout={completed.stdout[-2000:]}; stderr={completed.stderr[-2000:]}"
            )
        shutil.copy2(generated[0], target)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
    _validate_complete_geomturbo(target)
    return {"geomturbo": str(target), "params_json": str(params_json), "sampling": str(sampling)}


@_scoped
def save_versioned_scheme_csv(
    task_id: str, scheme_idx: int, version: int, params_22d: list[float]
) -> str:
    values = validate_params_22d(params_22d)
    content = (
        "Index\t"
        + "\t".join(BLADE_22D_PARAM_NAMES)
        + "\n1\t"
        + "\t".join(f"{value:.12g}" for value in values)
        + "\n"
    ).encode("utf-8")
    path = VersionedPaths.get_versioned_csv_path(task_id, scheme_idx, version)
    _publish_design_identity(task_id)
    return _publish_immutable_bytes(content, path)


def _parameter_row_index(
    scheme_index: int,
    *,
    row_count: int,
    versioned_input: bool,
) -> int:
    """Resolve one design row without silently substituting another scheme."""

    normalized_scheme_index = int(scheme_index)
    if normalized_scheme_index < 1:
        raise ValueError("scheme index must be a positive integer")
    if row_count < 1:
        raise ValueError("parameter CSV does not contain any design rows")
    if versioned_input:
        if row_count != 1:
            raise ValueError("a versioned design CSV must contain exactly one parameter row")
        return 0
    if normalized_scheme_index > row_count:
        raise ValueError(
            f"scheme index {normalized_scheme_index} exceeds CSV row count {row_count}"
        )
    return normalized_scheme_index - 1


@_scoped
def generate_geometry_for_schemes(
    csv_path: str,
    scheme_indices: Sequence[int],
    task_timestamp: str | None = None,
    *,
    task_id: str | None = None,
    version: int | None = None,
) -> dict[str, Any]:
    rows = _read_parameter_rows(csv_path)
    versioned_input = task_id is not None or version is not None
    if (task_id is None) != (version is None):
        raise ValueError("task_id and version must be supplied together")
    if versioned_input and len(rows) != 1:
        raise ValueError("a versioned design CSV must contain exactly one parameter row")
    timestamp = task_timestamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    runtime = current_compressor_runtime()
    result: dict[str, Any] = {
        "status": "success",
        "dat_files": {},
        "geomturbo_files": {},
        "parameter_files": {},
        "warnings": [],
        "errors": [],
        "message": "",
    }
    for scheme_index in (int(value) for value in scheme_indices):
        try:
            row_index = _parameter_row_index(
                scheme_index,
                row_count=len(rows),
                versioned_input=versioned_input,
            )
            values = rows[row_index]
            if task_id is not None and version is not None:
                destination = Path(VersionedPaths.get_design_version_dir(task_id, scheme_index, version))
            else:
                destination = (
                    Path(runtime.paths.geometry_dir)
                    / "geomturbo_files"
                    / timestamp
                    / f"scheme_{scheme_index}"
                )
            generated = _generate_one(values, destination)
            geomturbo = generated["geomturbo"]
            if task_id is not None and version is not None:
                canonical_csv = VersionedPaths.get_versioned_csv_path(task_id, scheme_index, version)
                _publish_design_identity(task_id)
                publish_immutable_design_file(csv_path, canonical_csv)
                canonical_geom = VersionedPaths.get_versioned_geomturbo_path(
                    task_id, scheme_index, version
                )
                if os.path.abspath(geomturbo) != os.path.abspath(canonical_geom):
                    publish_immutable_design_file(geomturbo, canonical_geom)
                geomturbo = canonical_geom
                _publish_design_version_manifest(task_id, scheme_index, version)
            result["geomturbo_files"][scheme_index] = geomturbo
            result["dat_files"][scheme_index] = generated["sampling"]
            result["parameter_files"][scheme_index] = generated["params_json"]
        except Exception as exc:
            result["errors"].append(f"scheme {scheme_index}: {exc}")
    if result["errors"]:
        result["status"] = "error" if not result["geomturbo_files"] else "partial"
        result["message"] = "; ".join(result["errors"])
    else:
        result["message"] = f"generated {len(result['geomturbo_files'])} complete centrifugal geometries"
    return result


@_scoped
def generate_geometry_from_params(
    params_22d: list[float], scheme_name: str = "custom"
) -> dict[str, Any]:
    values = validate_params_22d(params_22d)
    runtime = current_compressor_runtime()
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    output = Path(runtime.paths.geometry_dir) / "geomturbo_files" / timestamp / scheme_name
    try:
        generated = _generate_one(values, output)
        return {
            "status": "success",
            "message": "complete centrifugal geometry generated",
            "geomturbo_file": generated["geomturbo"],
            "dat_file": generated["sampling"],
            "params_json": generated["params_json"],
            "warnings": [],
        }
    except Exception as exc:
        return {"status": "error", "message": str(exc), "warnings": [], "errors": [str(exc)]}


@_scoped
def generate_versioned_geometry(
    task_id: str,
    scheme_idx: int,
    version: int,
    csv_path: str | None = None,
    params_22d: list[float] | None = None,
) -> dict[str, Any]:
    if params_22d is not None:
        csv_path = save_versioned_scheme_csv(task_id, scheme_idx, version, params_22d)
    if not csv_path:
        return {"status": "error", "message": "csv_path or params_22d is required"}
    generated = generate_geometry_for_schemes(
        csv_path,
        [scheme_idx],
        task_id=task_id,
        version=version,
    )
    return {
        "status": generated["status"],
        "geomturbo_path": generated["geomturbo_files"].get(scheme_idx),
        "dat_path": generated["dat_files"].get(scheme_idx),
        "csv_path": csv_path,
        "message": generated["message"],
    }


@_scoped
def preprocess_geometry(design_csv_path: str, output_folder: str = "") -> dict[str, Any]:
    del output_folder
    execution = current_engineering_context(required=False)
    if execution is not None and execution.metadata.get("resolved_design_csv"):
        identity = execution.execution.run_context
        return generate_geometry_for_schemes(
            design_csv_path,
            [identity.scheme_index],
            task_id=identity.design_task_id,
            version=identity.design_version,
        )
    count = get_csv_scheme_count(design_csv_path)
    result = generate_geometry_for_schemes(
        design_csv_path,
        list(range(1, count + 1)),
    )
    result["output_files"] = list(result.get("geomturbo_files", {}).values())
    return result


__all__ = [
    "_publish_design_version_manifest",
    "generate_geometry_for_schemes",
    "generate_geometry_from_params",
    "generate_versioned_geometry",
    "preprocess_geometry",
    "publish_immutable_design_file",
    "save_versioned_scheme_csv",
]
