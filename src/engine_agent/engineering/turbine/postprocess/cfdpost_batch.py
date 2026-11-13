"""Isolated, resumable CFD-Post extraction for local Solver results."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import time
from typing import Mapping

from engine_agent.engineering.turbine.runner import ExternalProcessError, run_external_process

from .contracts import (
    PostprocessCaseManifest,
    PostprocessInput,
    validate_relative_posix_path,
)

_NUMBER_WITH_UNIT = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)" r"\s*(?:\[([^\]]+)\])?\s*$"
)


@dataclass(frozen=True)
class PostprocessBatchRequest:
    run_root: Path
    output_root: Path
    state_file: Path
    cfdpost_executable: Path
    table_name: str = "Table 1"
    worker_count: int = 1
    timeout_seconds: float = 300.0
    expected_metric_count: int = 26
    expected_metric_names: tuple[str, ...] = ()
    required_metric_names: tuple[str, ...] = ()
    retry_failed: bool = False
    pair_output_dirs: Mapping[tuple[str, str], str] = field(default_factory=dict)


@dataclass(frozen=True)
class PostprocessBatchResult:
    output_root: Path
    case_manifests: tuple[PostprocessCaseManifest, ...]
    metric_names: tuple[str, ...]
    units: dict[str, str | None]


ProgressCallback = Callable[[int, int, PostprocessCaseManifest], None]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    _atomic_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def parse_exported_table(
    path: str | Path,
    *,
    expected_metric_count: int = 26,
) -> tuple[dict[str, float], dict[str, str | None]]:
    """Parse one two-row CFD-Post CSV into finite numeric metrics and units."""

    table_path = Path(path).expanduser().resolve()
    with table_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = [row for row in csv.reader(handle) if any(cell.strip() for cell in row)]
    if len(rows) != 2:
        raise ValueError(f"CFD-Post table must contain two nonempty rows: {table_path}")
    headers = tuple(cell.strip() for cell in rows[0])
    values = rows[1]
    if len(headers) != expected_metric_count or len(values) != len(headers):
        raise ValueError(
            f"CFD-Post table has {len(headers)} headers and {len(values)} values; "
            f"expected {expected_metric_count}"
        )
    if any(not header for header in headers) or len(set(headers)) != len(headers):
        raise ValueError("CFD-Post table headers must be nonempty and unique")
    metrics: dict[str, float] = {}
    units: dict[str, str | None] = {}
    for header, raw in zip(headers, values, strict=True):
        match = _NUMBER_WITH_UNIT.fullmatch(raw)
        if match is None:
            raise ValueError(f"invalid CFD-Post value for {header}: {raw!r}")
        value = float(match.group(1))
        if not math.isfinite(value):
            raise ValueError(f"non-finite CFD-Post value for {header}")
        metrics[header] = value
        units[header] = match.group(2).strip() if match.group(2) else None
    return metrics, units


def render_table_session(state_file: Path, output_csv: Path, table_name: str) -> str:
    """Render the generic session for the configured CFD-Post 21.2 batch mode."""

    for label, path in (("state", state_file), ("output", output_csv)):
        if any(character in path.as_posix() for character in ("\n", "\r", ",")):
            raise ValueError(
                f"{label} path cannot be represented safely in CCL: {path}"
            )
    if not table_name.strip() or any(
        character in table_name for character in ("\n", "\r", ",")
    ):
        raise ValueError("CFD-Post table name is invalid")
    return (
        "COMMAND FILE:\n"
        "  CFX Post Version = 21.2\n"
        "END\n\n"
        f'>readstate filename="{state_file.as_posix()}", mode=append, load=false, '
        "keepexpressions=true\n"
        "> update\n\n"
        f"TABLE:{table_name}\n"
        "  Export Table Only = True\n"
        "  Table Export Lines = All\n"
        "  Table Export Trailing Separators = True\n"
        "  Table Export Separator = Comma\n"
        "END\n"
        f'>table save="{output_csv.as_posix()}", name={table_name}\n\n'
        ">quit\n"
    )


def _atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def _freeze_state(request: PostprocessBatchRequest) -> Path:
    source = request.state_file.expanduser().resolve()
    if not source.is_file() or source.stat().st_size == 0:
        raise FileNotFoundError(f"CFD-Post state file is missing or empty: {source}")
    frozen = request.output_root / "input" / "table_template.cst"
    frozen.parent.mkdir(parents=True, exist_ok=True)
    if frozen.is_file():
        if frozen.read_bytes() != source.read_bytes():
            raise FileExistsError(
                "frozen CFD-Post state differs from the configured state"
            )
        return frozen
    temporary = frozen.with_name(f".{frozen.name}.tmp")
    shutil.copy2(source, temporary)
    os.replace(temporary, frozen)
    return frozen


def _case_root(request: PostprocessBatchRequest, record: PostprocessInput) -> Path:
    direct = request.pair_output_dirs.get(record.pair_id)
    if direct is not None:
        relative = validate_relative_posix_path(direct)
        return request.run_root.joinpath(*Path(relative).parts)
    attempt_number = int(record.attempt_id[1:])
    return (
        request.output_root
        / record.case_id
        / record.condition_id
        / f"attempt_{attempt_number:04d}"
    )


def _case_manifest_path(
    request: PostprocessBatchRequest, record: PostprocessInput
) -> Path:
    return _case_root(request, record) / "postprocess_case_manifest.json"


def _relative(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _load_reusable(
    request: PostprocessBatchRequest,
    record: PostprocessInput,
) -> PostprocessCaseManifest | None:
    path = _case_manifest_path(request, record)
    if not path.is_file():
        return None
    manifest = PostprocessCaseManifest.model_validate_json(
        path.read_text(encoding="utf-8-sig")
    )
    if (
        manifest.case_id != record.case_id
        or manifest.condition_id != record.condition_id
        or manifest.attempt_id != record.attempt_id
        or manifest.source_result_path != record.result_path
        or manifest.source_result_size_bytes != record.result_size_bytes
    ):
        raise ValueError(
            "existing postprocess identity differs: "
            f"{record.case_id}/{record.condition_id}"
        )
    if manifest.status == "failed":
        return None if request.retry_failed else manifest
    if manifest.raw_table_path is None:
        raise ValueError(
            f"successful postprocess manifest has no table: {record.case_id}"
        )
    metrics, units = parse_exported_table(
        request.run_root / manifest.raw_table_path,
        expected_metric_count=request.expected_metric_count,
    )
    metrics, units = _ordered_metrics(request, metrics, units)
    saved_metrics, saved_units = _ordered_metrics(
        request, manifest.metrics, manifest.units
    )
    if metrics != saved_metrics or units != saved_units:
        raise ValueError(
            f"saved postprocess table differs from its manifest: {record.case_id}"
        )
    return manifest.model_copy(update={"metrics": metrics, "units": units})


def _write_case_manifest(
    request: PostprocessBatchRequest,
    record: PostprocessInput,
    manifest: PostprocessCaseManifest,
) -> PostprocessCaseManifest:
    _atomic_json(
        _case_manifest_path(request, record),
        manifest.model_dump(mode="json"),
    )
    return manifest


def _run_case(
    request: PostprocessBatchRequest,
    frozen_state: Path,
    record: PostprocessInput,
) -> PostprocessCaseManifest:
    reusable = _load_reusable(request, record)
    if reusable is not None:
        return reusable
    started = time.monotonic()
    case_root = _case_root(request, record)
    case_root.mkdir(parents=True, exist_ok=True)
    session_path = case_root / "postprocess.cse"
    table_path = case_root / "table.csv"
    stdout_path = case_root / "stdout.log"
    stderr_path = case_root / "stderr.log"
    for stale in (table_path, case_root / "cfdpost_error.log"):
        if stale.is_file():
            stale.unlink()
    _atomic_text(
        session_path,
        render_table_session(frozen_state, table_path, request.table_name),
    )
    source_result = record.result_file(request.run_root)
    try:
        result = run_external_process(
            request.cfdpost_executable,
            ("-batch", str(session_path), str(source_result)),
            working_directory=case_root,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            timeout_seconds=request.timeout_seconds,
            environment={"LANG": "C", "LC_ALL": "C"},
        )
        metrics, units = parse_exported_table(
            table_path,
            expected_metric_count=request.expected_metric_count,
        )
        metrics, units = _ordered_metrics(request, metrics, units)
        error_log = case_root / "cfdpost_error.log"
        warning = (
            error_log.read_text(encoding="utf-8", errors="replace").strip()
            if error_log.is_file()
            else ""
        )
        manifest = PostprocessCaseManifest(
            case_id=record.case_id,
            condition_id=record.condition_id,
            attempt_id=record.attempt_id,
            status="success",
            source_result_path=record.result_path,
            source_result_size_bytes=record.result_size_bytes,
            raw_table_path=_relative(table_path, request.run_root),
            elapsed_seconds=result.elapsed_seconds,
            metrics=metrics,
            units=units,
            warning=warning,
        )
        _remove_empty_logs(stdout_path, stderr_path)
    except Exception as error:
        stdout_path.touch(exist_ok=True)
        stderr_path.touch(exist_ok=True)
        elapsed = (
            error.result.elapsed_seconds
            if isinstance(error, ExternalProcessError)
            else time.monotonic() - started
        )
        manifest = PostprocessCaseManifest(
            case_id=record.case_id,
            condition_id=record.condition_id,
            attempt_id=record.attempt_id,
            status="failed",
            source_result_path=record.result_path,
            source_result_size_bytes=record.result_size_bytes,
            elapsed_seconds=elapsed,
            error=str(error) or error.__class__.__name__,
        )
    return _write_case_manifest(request, record, manifest)


def _remove_empty_logs(*paths: Path) -> None:
    for path in paths:
        if path.is_file() and path.stat().st_size == 0:
            path.unlink()


def _enforce_common_schema(
    request: PostprocessBatchRequest,
    records: tuple[PostprocessInput, ...],
    manifests: list[PostprocessCaseManifest],
) -> tuple[tuple[str, ...], dict[str, str | None]]:
    for index, manifest in enumerate(manifests):
        if manifest.status != "success":
            continue
        metrics, units = _ordered_metrics(request, manifest.metrics, manifest.units)
        manifests[index] = manifest.model_copy(
            update={"metrics": metrics, "units": units}
        )
    successful = [manifest for manifest in manifests if manifest.status == "success"]
    if not successful:
        names = request.expected_metric_names
        return names, {name: None for name in names}
    names = tuple(successful[0].metrics)
    units = successful[0].units
    by_id = {record.pair_id: record for record in records}
    for index, manifest in enumerate(manifests):
        if manifest.status != "success":
            continue
        if tuple(manifest.metrics) == names and manifest.units == units:
            continue
        failed = manifest.model_copy(
            update={
                "status": "failed",
                "raw_table_path": None,
                "metrics": {},
                "units": {},
                "error": "CFD-Post metric names or units differ from the batch schema",
            }
        )
        manifests[index] = _write_case_manifest(
            request,
            by_id[manifest.pair_id],
            failed,
        )
    return names, units


def _ordered_metrics(
    request: PostprocessBatchRequest,
    metrics: Mapping[str, float],
    units: Mapping[str, str | None],
) -> tuple[dict[str, float], dict[str, str | None]]:
    names = request.expected_metric_names or tuple(metrics)
    if set(metrics) != set(names) or set(units) != set(names):
        raise ValueError("CFD-Post metric names differ from the expected template")
    return (
        {name: float(metrics[name]) for name in names},
        {name: units[name] for name in names},
    )


def _write_csv(
    path: Path, fieldnames: tuple[str, ...], rows: list[dict[str, object]]
) -> None:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    _atomic_text(path, stream.getvalue())


def _publish_batch_tables(
    request: PostprocessBatchRequest,
    manifests: tuple[PostprocessCaseManifest, ...],
    names: tuple[str, ...],
    units: dict[str, str | None],
) -> None:
    case_rows = [
        {
            "case_id": manifest.case_id,
            "condition_id": manifest.condition_id,
            "attempt_id": manifest.attempt_id,
            "status": manifest.status,
            "source_result_path": manifest.source_result_path,
            "raw_table_path": manifest.raw_table_path or "",
            "elapsed_seconds": f"{manifest.elapsed_seconds:.6f}",
            "warning": manifest.warning,
            "error": manifest.error,
        }
        for manifest in manifests
    ]
    _write_csv(
        request.output_root / "postprocess_cases.csv",
        (
            "case_id",
            "condition_id",
            "attempt_id",
            "status",
            "source_result_path",
            "raw_table_path",
            "elapsed_seconds",
            "warning",
            "error",
        ),
        case_rows,
    )
    result_rows = [
        {
            "case_id": manifest.case_id,
            "condition_id": manifest.condition_id,
            "attempt_id": manifest.attempt_id,
            **{f"result__{name}": manifest.metrics[name] for name in names},
        }
        for manifest in manifests
        if manifest.status == "success"
    ]
    _write_csv(
        request.output_root / "postprocess_results.csv",
        (
            "case_id",
            "condition_id",
            "attempt_id",
            *(f"result__{name}" for name in names),
        ),
        result_rows,
    )
    _atomic_json(
        request.output_root / "postprocess_metric_units.json",
        {f"result__{name}": units[name] for name in names},
    )
    success_count = sum(manifest.status == "success" for manifest in manifests)
    _atomic_json(
        request.output_root / "postprocess_stage_manifest.json",
        {
            "schema_version": "engine_agent.engineering.turbine_postprocess_stage.v3",
            "status": (
                "completed"
                if success_count == len(manifests)
                else "completed_with_failures"
            ),
            "created_at": _utc_now(),
            "worker_count": request.worker_count,
            "case_count": len(manifests),
            "success_count": success_count,
            "failed_count": len(manifests) - success_count,
            "metric_names": list(names),
            "state_file": _relative(
                request.output_root / "input" / "table_template.cst",
                request.run_root,
            ),
        },
    )


def run_postprocess_batch(
    request: PostprocessBatchRequest,
    records: tuple[PostprocessInput, ...],
    *,
    on_progress: ProgressCallback | None = None,
) -> PostprocessBatchResult:
    """Run or reuse one isolated CFD-Post process per completed Solver case."""

    if not records:
        raise ValueError(
            "postprocess batch requires at least one completed Solver case"
        )
    pair_ids = tuple(record.pair_id for record in records)
    if len(set(pair_ids)) != len(pair_ids):
        raise ValueError("postprocess inputs contain duplicate pair IDs")
    if request.worker_count < 1:
        raise ValueError("postprocess worker_count must be positive")
    if request.expected_metric_names:
        if len(request.expected_metric_names) != request.expected_metric_count:
            raise ValueError(
                "expected CFD-Post metric names must match expected_metric_count"
            )
        if any(not name for name in request.expected_metric_names) or len(
            set(request.expected_metric_names)
        ) != len(request.expected_metric_names):
            raise ValueError(
                "expected CFD-Post metric names must be nonempty and unique"
            )
    if request.timeout_seconds <= 0:
        raise ValueError("postprocess timeout_seconds must be positive")
    request.output_root.mkdir(parents=True, exist_ok=True)
    frozen_state = _freeze_state(request)
    manifests: list[PostprocessCaseManifest] = []
    total = len(records)
    executor = (
        ThreadPoolExecutor(
            max_workers=request.worker_count,
            thread_name_prefix="cfdpost-case",
        )
        if request.worker_count > 1
        else None
    )
    try:
        pending: list[tuple[PostprocessInput, Future[PostprocessCaseManifest]]] = []
        if executor is not None:
            pending = [
                (record, executor.submit(_run_case, request, frozen_state, record))
                for record in records
            ]
            for _record, future in pending:
                manifest = future.result()
                manifests.append(manifest)
                if on_progress is not None:
                    on_progress(len(manifests), total, manifest)
        else:
            for record in records:
                manifest = _run_case(request, frozen_state, record)
                manifests.append(manifest)
                if on_progress is not None:
                    on_progress(len(manifests), total, manifest)
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)

    names, units = _enforce_common_schema(request, records, manifests)
    if request.required_metric_names:
        missing = [name for name in request.required_metric_names if name not in names]
        if missing:
            raise ValueError(
                "CFD-Post table cannot publish the required simple metrics: "
                + ", ".join(missing)
            )
    ordered = tuple(manifests)
    _publish_batch_tables(request, ordered, names, units)
    return PostprocessBatchResult(
        output_root=request.output_root,
        case_manifests=ordered,
        metric_names=names,
        units=units,
    )
