"""Resumable local CFX Solver stage driven by a CFX-Pre stage manifest."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
from typing import Protocol

from engine_agent.engineering.turbine.runner import (
    ExternalProcessError,
    ExternalProcessResult,
    TimeoutHandler,
    run_external_process,
)

from .cfx_stage_contracts import load_cfx_stage_manifest
from .solver_contracts import (
    SolverAttemptRecordV1,
    SolverCaseManifestV1,
    SolverCaseSummaryV1,
    SolverCaseUpdate,
    SolverConvergence,
    SolverInitialField,
    SolverPairRef,
    SolverPairRequest,
    SolverQuality,
    SolverStageManifestV1,
    SolverStageRequest,
    SolverStageResult,
    load_solver_case_manifest,
    load_solver_stage_manifest,
)

_FINISHED_PATTERN = re.compile(
    r"This\s+run\s+of\s+the\s+ANSYS\s+CFX(?:\s*-\s*|\s+)" r"Solver\s+has\s+finished\.?",
    re.IGNORECASE,
)
_INFRASTRUCTURE_PATTERNS = (
    "license manager error",
    "could not check out a license",
    "license checkout failed",
    "no space left on device",
    "permission denied",
    "cannot execute",
    "command not found",
    "not found or is not executable",
)


@dataclass(frozen=True)
class SolverOutcome:
    status: str
    convergence: SolverConvergence
    quality: SolverQuality
    message: str


@dataclass(frozen=True)
class _SolverSource:
    case_id: str
    condition_id: str
    definition_path: Path
    relative_path: str
    size_bytes: int
    sha256: str
    condition_manifest_path: str | None

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.case_id, self.condition_id


@dataclass(frozen=True)
class _ResolvedInitialField:
    path: Path
    relative_path: str
    size_bytes: int
    sha256: str
    source_case_id: str
    source_condition_id: str
    source_attempt_id: str
    acceptance_evidence_path: str | None


class ProcessRunner(Protocol):
    def __call__(
        self,
        executable: str | Path,
        arguments: Sequence[str],
        *,
        working_directory: str | Path,
        stdout_path: str | Path,
        stderr_path: str | Path,
        timeout_seconds: float,
        environment: Mapping[str, str] | None = None,
        timeout_handler: TimeoutHandler | None = None,
        termination_grace_seconds: float = 5.0,
    ) -> ExternalProcessResult: ...


UpdateCallback = Callable[[SolverCaseUpdate], None]
StopCallback = Callable[[], bool]


def build_solver_arguments(
    definition_path: str | Path,
    *,
    partition_count: int = 1,
    initial_result_path: str | Path | None = None,
) -> tuple[str, ...]:
    """Build the exact local CFX Solver argument vector without a shell."""

    if type(partition_count) is not int or partition_count < 1:
        raise ValueError("Solver partition_count must be a positive integer")
    definition = Path(definition_path).expanduser().resolve()
    arguments = ("-def", str(definition))
    if initial_result_path is not None:
        initial = Path(initial_result_path).expanduser().resolve()
        arguments += ("-initial-file", str(initial))
    arguments += ("-single", "-batch")
    if partition_count > 1:
        arguments += ("-par-local", "-part", str(partition_count))
    return arguments


def build_solver_command(
    executable: str | Path,
    definition_path: str | Path,
    *,
    partition_count: int = 1,
    initial_result_path: str | Path | None = None,
) -> tuple[str, ...]:
    """Build a complete command vector for manifests and smoke tests."""

    program = Path(executable).expanduser().resolve()
    return (
        str(program),
        *build_solver_arguments(
            definition_path,
            partition_count=partition_count,
            initial_result_path=initial_result_path,
        ),
    )


def classify_solver_output(
    exit_code: int | None,
    result_size_bytes: int,
    output_text: str,
    *,
    timed_out: bool = False,
) -> SolverOutcome:
    """Classify durable CFX result/output evidence without running CFX."""

    if timed_out:
        return SolverOutcome("failed", "unknown", "error", "solver timed out")
    lowered = output_text.lower()
    infrastructure = next(
        (marker for marker in _INFRASTRUCTURE_PATTERNS if marker in lowered),
        None,
    )
    if infrastructure is not None:
        return SolverOutcome(
            "failed",
            "unknown",
            "error",
            f"infrastructure failure marker: {infrastructure}",
        )
    finished = _FINISHED_PATTERN.search(output_text) is not None
    failures: list[str] = []
    if exit_code is None:
        failures.append("solver process did not start")
    elif exit_code != 0:
        failures.append(f"exit code {exit_code}")
    if result_size_bytes <= 0:
        failures.append("missing or empty result")
    if not output_text:
        failures.append("missing or empty solver output")
    elif not finished:
        failures.append("missing final solver completion marker")
    if failures:
        return SolverOutcome("failed", "unknown", "error", "; ".join(failures))
    if "(maximum number of outer iterations)" in lowered:
        convergence: SolverConvergence = "maximum_iterations"
        quality: SolverQuality = "low_risk"
    elif "convergence criteria satisfied" in lowered:
        convergence = "residual_target"
        quality = "normal"
    else:
        convergence = "unknown"
        quality = "low_risk"
    return SolverOutcome(
        "completed",
        convergence,
        quality,
        "solver finished with complete result evidence",
    )


def run_solver_stage(
    request: SolverStageRequest,
    *,
    on_case: UpdateCallback | None = None,
    should_stop: StopCallback | None = None,
    process_runner: ProcessRunner = run_external_process,
) -> SolverStageResult:
    """Run or resume selected local Solver cases from one CFX stage manifest."""

    root = Path(request.run_root).expanduser().resolve()
    executable = _require_executable(request.executable, "CFX Solver executable")
    stop_executable = (
        _require_executable(request.cfx_stop_executable, "cfx5stop executable")
        if request.cfx_stop_executable is not None
        else None
    )
    source_manifest = (
        Path(request.source_manifest).expanduser().resolve()
        if request.source_manifest is not None
        else root / "cfd" / "pre" / "cfx_stage_manifest.json"
    )
    source_manifest_relative = _relative(source_manifest, root)
    sources, available_pairs = _discover_sources(root, source_manifest)
    selected_requests = _select_pairs(
        available_pairs,
        request.pairs,
        request.case_ids,
    )
    selected_pairs = tuple(item.pair_id for item in selected_requests)
    selected_by_pair = {item.pair_id: item for item in selected_requests}
    available_case_ids = tuple(
        dict.fromkeys(item.case_id for item in available_pairs)
    )
    selected_case_ids = tuple(
        dict.fromkeys(item.case_id for item in selected_requests)
    )
    stage_root = root / "cfd" / "solve"
    stage_root.mkdir(parents=True, exist_ok=True)
    previous = _load_previous_stage(
        stage_root,
        source_manifest_relative=source_manifest_relative,
        available_pairs=available_pairs,
    )
    started_at = previous.started_at_utc if previous is not None else _utc_now()
    summaries: dict[tuple[str, str], SolverCaseSummaryV1] = {}
    stopped_pairs: set[tuple[str, str]] = set()
    executor = (
        ThreadPoolExecutor(
            max_workers=request.worker_count,
            thread_name_prefix="cfx-solver-case",
        )
        if request.worker_count > 1
        else None
    )
    try:
        for start in range(0, len(selected_requests), request.worker_count):
            pair_requests = selected_requests[start : start + request.worker_count]
            scheduled: list[
                tuple[
                    tuple[str, str],
                    Future[SolverCaseSummaryV1] | SolverCaseSummaryV1,
                ]
            ] = []
            for pair_request in pair_requests:
                pair_id = pair_request.pair_id
                source = sources[pair_id]
                if should_stop is not None and should_stop():
                    stopped_pairs.add(pair_id)
                    summary = SolverCaseSummaryV1(
                        case_id=source.case_id,
                        condition_id=source.condition_id,
                        status="stopped",
                    )
                    summaries[pair_id] = summary
                    if on_case is not None:
                        on_case(
                            SolverCaseUpdate(
                                case_id=source.case_id,
                                condition_id=source.condition_id,
                                status="stopped",
                                message="stopped before next Solver attempt",
                            )
                        )
                    continue
                arguments = (
                    request,
                    root,
                    stage_root,
                    executable,
                    stop_executable,
                    source,
                    pair_request,
                    on_case,
                    process_runner,
                )
                result = (
                    executor.submit(_run_or_reuse_case, *arguments)
                    if executor is not None
                    else _run_or_reuse_case(*arguments)
                )
                scheduled.append((pair_id, result))
            for pair_id, result in scheduled:
                summaries[pair_id] = (
                    result.result() if isinstance(result, Future) else result
                )
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)

    previous_by_pair = (
        {item.pair_id: item for item in previous.cases}
        if previous is not None
        else {}
    )
    ordered: list[SolverCaseSummaryV1] = []
    for pair in available_pairs:
        pair_id = pair.pair_id
        source = sources[pair_id]
        if pair_id in summaries:
            ordered.append(summaries[pair_id])
            continue
        existing = _existing_summary(
            root,
            stage_root,
            source,
            selected_by_pair.get(pair_id),
        )
        if existing is not None:
            ordered.append(existing)
            continue
        old = previous_by_pair.get(pair_id)
        ordered.append(
            old.model_copy(update={"reused": False})
            if old is not None
            else SolverCaseSummaryV1(
                case_id=source.case_id,
                condition_id=source.condition_id,
                status="pending",
            )
        )
    selected_statuses = {
        item.status for item in ordered if item.pair_id in selected_pairs
    }
    if stopped_pairs or "stopped" in selected_statuses:
        status = "stopped"
    elif "failed" in selected_statuses:
        status = "partial"
    else:
        status = "completed"
    manifest = SolverStageManifestV1(
        status=status,
        source_cfx_manifest=source_manifest_relative,
        available_case_ids=available_case_ids,
        last_selected_case_ids=selected_case_ids,
        available_pairs=available_pairs,
        last_selected_pairs=tuple(
            SolverPairRef(case_id=item.case_id, condition_id=item.condition_id)
            for item in selected_requests
        ),
        worker_count=request.worker_count,
        partition_count=request.partition_count,
        timeout_seconds=float(request.timeout_seconds),
        cases=tuple(ordered),
        started_at_utc=started_at,
        updated_at_utc=_utc_now(),
    )
    manifest_path = stage_root / "solver_stage_manifest.json"
    _atomic_write_json(manifest_path, manifest.model_dump(mode="json"))
    return SolverStageResult(
        run_root=root,
        stage_root=stage_root,
        manifest_path=manifest_path,
        manifest=manifest,
    )


def attach_solver_evidence(
    result: SolverStageResult,
    *,
    case_id: str,
    condition_id: str,
    evidence: object,
) -> SolverStageResult:
    """Atomically attach locally published terminal evidence to both manifests."""

    pair_id = (case_id, condition_id)
    summaries = list(result.manifest.cases)
    summary_index = next(
        (index for index, item in enumerate(summaries) if item.pair_id == pair_id),
        None,
    )
    if summary_index is None:
        raise ValueError(f"Solver evidence pair is unavailable: {pair_id}")
    summary = summaries[summary_index]
    if summary.attempt_id is None or summary.case_manifest_path is None:
        return result

    root = result.run_root.resolve()
    case_manifest_path = _resolve_relative(root, summary.case_manifest_path)
    case_manifest = load_solver_case_manifest(case_manifest_path)
    attempts = list(case_manifest.attempts)
    attempt_index = next(
        (
            index
            for index, item in enumerate(attempts)
            if item.attempt_id == summary.attempt_id
        ),
        None,
    )
    if attempt_index is None:
        raise ValueError(f"Solver evidence attempt is unavailable: {summary.attempt_id}")

    update = _evidence_manifest_fields(evidence, root)
    attempts[attempt_index] = attempts[attempt_index].model_copy(update=update)
    case_manifest = case_manifest.model_copy(
        update={"attempts": tuple(attempts), "updated_at_utc": _utc_now()}
    )
    _atomic_write_json(
        case_manifest_path,
        case_manifest.model_dump(mode="json"),
    )
    summaries[summary_index] = summary.model_copy(update=update)
    stage_manifest = result.manifest.model_copy(
        update={"cases": tuple(summaries), "updated_at_utc": _utc_now()}
    )
    _atomic_write_json(
        result.manifest_path,
        stage_manifest.model_dump(mode="json"),
    )
    return SolverStageResult(
        run_root=result.run_root,
        stage_root=result.stage_root,
        manifest_path=result.manifest_path,
        manifest=stage_manifest,
    )


def _evidence_manifest_fields(evidence: object, root: Path) -> dict[str, object]:
    def relative(name: str) -> str | None:
        value = getattr(evidence, name, None)
        return _relative(Path(value), root) if value is not None else None

    warnings = tuple(str(item) for item in getattr(evidence, "warnings", ()))
    return {
        "convergence_csv_path": relative("convergence_csv"),
        "convergence_png_path": relative("convergence_png"),
        "performance_history_csv_path": relative("performance_history_csv"),
        "performance_history_png_path": relative("performance_history_png"),
        "final_max_rms": getattr(evidence, "final_max_rms", None),
        "mass_imbalance_rel": getattr(evidence, "mass_imbalance_rel", None),
        "performance_stability_status": getattr(evidence, "stability", None),
        "evidence_warning": "; ".join(warnings),
    }


def _discover_sources(
    root: Path,
    source_manifest: Path,
) -> tuple[
    dict[tuple[str, str], _SolverSource],
    tuple[SolverPairRef, ...],
]:
    _require_nonempty(source_manifest, "CFX stage manifest")
    stage = load_cfx_stage_manifest(source_manifest)
    completed: dict[tuple[str, str], tuple[str, str | None]] = {}
    for item in stage.conditions:
        if item.status != "completed":
            continue
        pair_id = (item.case_id, item.condition_id)
        if pair_id in completed:
            raise ValueError(
                "duplicate completed CFX pair: "
                f"{item.case_id}/{item.condition_id}"
            )
        if item.definition_path is None:
            raise ValueError(
                "completed CFX pair has no definition: "
                f"{item.case_id}/{item.condition_id}"
            )
        completed[pair_id] = (
            item.definition_path,
            item.condition_manifest_path,
        )
    ordered_pair_ids = tuple(
        (item.case_id, item.condition_id)
        for item in stage.conditions
        if (item.case_id, item.condition_id) in completed
    )
    if not ordered_pair_ids:
        raise ValueError("Solver stage has no completed CFX pair DEF cases")
    sources: dict[tuple[str, str], _SolverSource] = {}
    for case_id, condition_id in ordered_pair_ids:
        definition_path, condition_manifest_path = completed[(case_id, condition_id)]
        relative = PurePosixPath(definition_path).as_posix()
        definition = _resolve_relative(root, relative)
        _require_nonempty(
            definition,
            f"CFX definition for {case_id}/{condition_id}",
        )
        if definition.suffix.lower() != ".def":
            raise ValueError(f"CFX Solver input must be a .def file: {definition}")
        sources[(case_id, condition_id)] = _SolverSource(
            case_id=case_id,
            condition_id=condition_id,
            definition_path=definition,
            relative_path=relative,
            size_bytes=definition.stat().st_size,
            sha256=_file_sha256(definition),
            condition_manifest_path=condition_manifest_path,
        )
    return sources, tuple(
        SolverPairRef(case_id=case_id, condition_id=condition_id)
        for case_id, condition_id in ordered_pair_ids
    )


def _run_or_reuse_case(
    request: SolverStageRequest,
    root: Path,
    stage_root: Path,
    executable: Path,
    stop_executable: Path | None,
    source: _SolverSource,
    pair_request: SolverPairRequest,
    on_case: UpdateCallback | None,
    process_runner: ProcessRunner,
) -> SolverCaseSummaryV1:
    existing = _load_case_manifest(root, stage_root, source, pair_request)
    if existing is not None and existing.status == "completed":
        summary = _validated_completed_summary(
            root,
            stage_root,
            source,
            existing,
            pair_request,
        )
        summary = summary.model_copy(update={"reused": True})
        if on_case is not None:
            on_case(
                SolverCaseUpdate(
                    case_id=source.case_id,
                    condition_id=source.condition_id,
                    status="completed",
                    attempt_id=summary.attempt_id,
                    reused=True,
                    message="validated and reused completed Solver result",
                )
            )
        return summary
    if (
        existing is not None
        and existing.status == "failed"
        and not request.retry_failed
    ):
        summary = _summary(root, stage_root, existing, pair_request, reused=False)
        if on_case is not None:
            on_case(
                SolverCaseUpdate(
                    case_id=source.case_id,
                    condition_id=source.condition_id,
                    status="failed",
                    attempt_id=summary.attempt_id,
                    message="previous Solver attempt failed; enable retry_failed to rerun",
                )
            )
        return summary

    attempts = existing.attempts if existing is not None else ()
    initial_field = _resolve_initial_field(root, pair_request.initial_field)
    attempt_number = len(attempts) + 1
    attempt_id = f"A{attempt_number:04d}"
    pair_root = _pair_output_root(
        root,
        stage_root,
        source.case_id,
        source.condition_id,
        pair_request,
    )
    flat_output = pair_request.output_dir is not None
    attempt_root = (
        pair_root if flat_output else pair_root / f"attempt_{attempt_number:04d}"
    )
    if not flat_output and attempt_root.exists():
        raise FileExistsError(
            f"untracked Solver attempt directory exists: {attempt_root}"
        )
    attempt_root.mkdir(parents=True, exist_ok=flat_output)
    stdout_path = attempt_root / "solver.stdout.log"
    stderr_path = attempt_root / "solver.stderr.log"
    expected_result = attempt_root / f"{source.definition_path.stem}_001.res"
    expected_output = attempt_root / f"{source.definition_path.stem}_001.out"
    arguments = build_solver_arguments(
        source.definition_path,
        partition_count=request.partition_count,
        initial_result_path=(initial_field.path if initial_field is not None else None),
    )
    expected_command = (str(executable), *arguments)
    stop_evidence: dict[str, object] = {
        "command": (),
        "exit_code": None,
        "error": "",
    }
    timeout_handler = _timeout_handler(
        stop_executable,
        attempt_root,
        source.definition_path.stem,
        stop_evidence,
    )
    if on_case is not None:
        on_case(
            SolverCaseUpdate(
                case_id=source.case_id,
                condition_id=source.condition_id,
                status="running",
                attempt_id=attempt_id,
                message="Solver running",
            )
        )

    started = time.monotonic()
    process: ExternalProcessResult | None = None
    process_error = ""
    try:
        process = process_runner(
            executable,
            arguments,
            working_directory=attempt_root,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            timeout_seconds=request.timeout_seconds,
            environment=request.environment,
            timeout_handler=timeout_handler,
            termination_grace_seconds=request.termination_grace_seconds,
        )
    except ExternalProcessError as error:
        process = error.result
        process_error = str(error)
    except Exception as error:
        process_error = f"{type(error).__name__}: {error}"
    stdout_path.touch(exist_ok=True)
    stderr_path.touch(exist_ok=True)
    result_size = _nonempty_size(expected_result)
    output_size = _nonempty_size(expected_output)
    output_text = (
        expected_output.read_text(encoding="utf-8", errors="replace")
        if output_size > 0
        else ""
    )
    outcome = classify_solver_output(
        process.returncode if process is not None else None,
        result_size,
        output_text,
        timed_out=bool(process and process.timed_out),
    )
    stdout_relative = _retained_log_path(
        stdout_path, root, successful=outcome.status == "completed"
    )
    stderr_relative = _retained_log_path(
        stderr_path, root, successful=outcome.status == "completed"
    )
    if process_error and outcome.status == "failed":
        message = f"{outcome.message}; {process_error}"
    else:
        message = outcome.message
    attempt_relative = _relative(attempt_root, root)
    record = SolverAttemptRecordV1(
        attempt_id=attempt_id,
        condition_id=source.condition_id,
        status=outcome.status,
        attempt_path=attempt_relative,
        source_definition_path=source.relative_path,
        source_definition_size_bytes=source.size_bytes,
        source_definition_sha256=source.sha256,
        source_cfx_condition_manifest=source.condition_manifest_path,
        initial_result_path=(
            initial_field.relative_path if initial_field is not None else None
        ),
        initial_result_size_bytes=(
            initial_field.size_bytes if initial_field is not None else None
        ),
        initial_result_sha256=(
            initial_field.sha256 if initial_field is not None else None
        ),
        initial_source_case_id=(
            initial_field.source_case_id if initial_field is not None else None
        ),
        initial_source_condition_id=(
            initial_field.source_condition_id if initial_field is not None else None
        ),
        initial_source_attempt_id=(
            initial_field.source_attempt_id if initial_field is not None else None
        ),
        initial_acceptance_evidence_path=(
            initial_field.acceptance_evidence_path
            if initial_field is not None
            else None
        ),
        command=(process.command if process is not None else expected_command),
        partition_count=request.partition_count,
        exit_code=(process.returncode if process is not None else None),
        timed_out=bool(process and process.timed_out),
        elapsed_seconds=(
            process.elapsed_seconds
            if process is not None
            else time.monotonic() - started
        ),
        stdout_path=stdout_relative,
        stderr_path=stderr_relative,
        result_path=(_relative(expected_result, root) if result_size > 0 else None),
        result_size_bytes=(result_size if result_size > 0 else None),
        output_path=(_relative(expected_output, root) if output_size > 0 else None),
        output_size_bytes=(output_size if output_size > 0 else None),
        convergence=outcome.convergence,
        quality=outcome.quality,
        stop_command=tuple(stop_evidence["command"]),
        stop_exit_code=stop_evidence["exit_code"],
        stop_error=str(stop_evidence["error"]),
        error=("" if outcome.status == "completed" else message),
    )
    manifest = SolverCaseManifestV1(
        case_id=source.case_id,
        condition_id=source.condition_id,
        status=outcome.status,
        source_definition_path=source.relative_path,
        source_definition_size_bytes=source.size_bytes,
        source_definition_sha256=source.sha256,
        source_cfx_condition_manifest=source.condition_manifest_path,
        attempts=(*attempts, record),
        successful_attempt_id=(attempt_id if outcome.status == "completed" else None),
        updated_at_utc=_utc_now(),
    )
    case_manifest_path = _case_manifest_path(
        root,
        stage_root,
        source.case_id,
        source.condition_id,
        pair_request,
    )
    _atomic_write_json(case_manifest_path, manifest.model_dump(mode="json"))
    summary = _summary(root, stage_root, manifest, pair_request, reused=False)
    if on_case is not None:
        on_case(
            SolverCaseUpdate(
                case_id=source.case_id,
                condition_id=source.condition_id,
                status=outcome.status,
                attempt_id=attempt_id,
                message=message,
            )
        )
    return summary


def _timeout_handler(
    stop_executable: Path | None,
    attempt_root: Path,
    definition_stem: str,
    evidence: dict[str, object],
) -> TimeoutHandler | None:
    if stop_executable is None:
        return None

    def stop_solver(_process: subprocess.Popen[bytes]) -> None:
        run_directory = attempt_root / f"{definition_stem}_001.dir"
        command = (str(stop_executable), "-directory", str(run_directory))
        evidence["command"] = command
        if not run_directory.is_dir():
            evidence["error"] = (
                f"CFX run directory is unavailable: {run_directory.name}"
            )
            return
        try:
            with (
                (attempt_root / "cfx5stop.stdout.log").open("wb") as stdout,
                (attempt_root / "cfx5stop.stderr.log").open("wb") as stderr,
            ):
                completed = subprocess.run(
                    command,
                    cwd=attempt_root,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout,
                    stderr=stderr,
                    shell=False,
                    timeout=30.0,
                    check=False,
                )
            evidence["exit_code"] = completed.returncode
            if completed.returncode != 0:
                evidence["error"] = f"cfx5stop exited with code {completed.returncode}"
        except Exception as error:
            evidence["error"] = f"{type(error).__name__}: {error}"

    return stop_solver


def _validated_completed_summary(
    root: Path,
    stage_root: Path,
    source: _SolverSource,
    manifest: SolverCaseManifestV1,
    pair_request: SolverPairRequest | None,
) -> SolverCaseSummaryV1:
    attempt = next(
        item
        for item in manifest.attempts
        if item.attempt_id == manifest.successful_attempt_id
    )
    result = _resolve_relative(root, str(attempt.result_path))
    output = _resolve_relative(root, str(attempt.output_path))
    result_size = _nonempty_size(result)
    output_size = _nonempty_size(output)
    if (
        result_size != attempt.result_size_bytes
        or output_size != attempt.output_size_bytes
    ):
        raise ValueError(f"completed Solver evidence size differs: {source.case_id}")
    output_text = output.read_text(encoding="utf-8", errors="replace")
    outcome = classify_solver_output(
        attempt.exit_code,
        result_size,
        output_text,
        timed_out=attempt.timed_out,
    )
    if (
        outcome.status != "completed"
        or outcome.convergence != attempt.convergence
        or outcome.quality != attempt.quality
    ):
        raise ValueError(
            f"completed Solver evidence is no longer valid: {source.case_id}"
        )
    return _summary(
        root,
        stage_root,
        manifest,
        pair_request,
        reused=True,
    )


def _existing_summary(
    root: Path,
    stage_root: Path,
    source: _SolverSource,
    pair_request: SolverPairRequest | None,
) -> SolverCaseSummaryV1 | None:
    manifest = _load_case_manifest(root, stage_root, source, pair_request)
    if manifest is None:
        return None
    if manifest.status == "completed":
        return _validated_completed_summary(
            root,
            stage_root,
            source,
            manifest,
            pair_request,
        ).model_copy(update={"reused": False})
    return _summary(
        root,
        stage_root,
        manifest,
        pair_request,
        reused=False,
    )


def _summary(
    root: Path,
    stage_root: Path,
    manifest: SolverCaseManifestV1,
    pair_request: SolverPairRequest | None,
    *,
    reused: bool,
) -> SolverCaseSummaryV1:
    attempt = (
        next(
            item
            for item in manifest.attempts
            if item.attempt_id == manifest.successful_attempt_id
        )
        if manifest.successful_attempt_id is not None
        else manifest.attempts[-1]
    )
    return SolverCaseSummaryV1(
        case_id=manifest.case_id,
        condition_id=manifest.condition_id,
        status=manifest.status,
        attempt_id=attempt.attempt_id,
        exit_code=attempt.exit_code,
        convergence=attempt.convergence,
        quality=attempt.quality,
        result_path=(attempt.result_path if manifest.status == "completed" else None),
        output_path=(attempt.output_path if manifest.status == "completed" else None),
        convergence_csv_path=attempt.convergence_csv_path,
        convergence_png_path=attempt.convergence_png_path,
        performance_history_csv_path=attempt.performance_history_csv_path,
        performance_history_png_path=attempt.performance_history_png_path,
        final_max_rms=attempt.final_max_rms,
        mass_imbalance_rel=attempt.mass_imbalance_rel,
        performance_stability_status=attempt.performance_stability_status,
        evidence_warning=attempt.evidence_warning,
        error=(attempt.error if manifest.status == "failed" else ""),
        reused=reused,
        case_manifest_path=_case_manifest_path(
            root,
            stage_root,
            manifest.case_id,
            manifest.condition_id,
            pair_request,
        )
        .relative_to(root)
        .as_posix(),
    )


def _load_case_manifest(
    root: Path,
    stage_root: Path,
    source: _SolverSource,
    pair_request: SolverPairRequest | None,
) -> SolverCaseManifestV1 | None:
    path = _case_manifest_path(
        root,
        stage_root,
        source.case_id,
        source.condition_id,
        pair_request,
    )
    if not path.is_file():
        return None
    manifest = load_solver_case_manifest(path)
    expected = (
        source.case_id,
        source.condition_id,
        source.relative_path,
        source.size_bytes,
        source.sha256,
        source.condition_manifest_path,
    )
    actual = (
        manifest.case_id,
        manifest.condition_id,
        manifest.source_definition_path,
        manifest.source_definition_size_bytes,
        manifest.source_definition_sha256,
        manifest.source_cfx_condition_manifest,
    )
    if actual != expected:
        raise ValueError(
            f"existing Solver case belongs to different DEF input: {source.case_id}"
        )
    for attempt in manifest.attempts:
        if (
            attempt.source_definition_path != source.relative_path
            or attempt.source_definition_size_bytes != source.size_bytes
            or attempt.source_definition_sha256 != source.sha256
            or attempt.condition_id != source.condition_id
            or attempt.source_cfx_condition_manifest
            != source.condition_manifest_path
        ):
            raise ValueError(f"Solver attempt DEF identity differs: {source.case_id}")
    return manifest


def _load_previous_stage(
    stage_root: Path,
    *,
    source_manifest_relative: str,
    available_pairs: tuple[SolverPairRef, ...],
) -> SolverStageManifestV1 | None:
    path = stage_root / "solver_stage_manifest.json"
    if not path.is_file():
        return None
    manifest = load_solver_stage_manifest(path)
    previous_pairs = (
        {item.pair_id for item in manifest.available_pairs}
        if manifest.available_pairs
        else {(item.case_id, item.condition_id) for item in manifest.cases}
    )
    if (
        manifest.source_cfx_manifest != source_manifest_relative
        or not previous_pairs.issubset({item.pair_id for item in available_pairs})
    ):
        raise ValueError("existing Solver stage belongs to different CFX inputs")
    return manifest


def _select_pairs(
    available: tuple[SolverPairRef, ...],
    selected_pairs: tuple[SolverPairRequest, ...],
    selected_case_ids: tuple[str, ...],
) -> tuple[SolverPairRequest, ...]:
    available_ids = {item.pair_id for item in available}
    if selected_pairs:
        if selected_case_ids:
            selected_cases = tuple(
                dict.fromkeys(item.case_id for item in selected_pairs)
            )
            if tuple(selected_case_ids) != selected_cases:
                raise ValueError("Solver case_ids differ from selected pairs")
        missing = [item.pair_id for item in selected_pairs if item.pair_id not in available_ids]
        if missing:
            raise ValueError(f"Solver pairs are unavailable: {missing}")
        return tuple(selected_pairs)

    if len(set(selected_case_ids)) != len(selected_case_ids):
        raise ValueError("Solver case selection contains duplicates")
    missing_cases = [
        case_id
        for case_id in selected_case_ids
        if case_id not in {item.case_id for item in available}
    ]
    if missing_cases:
        raise ValueError(
            "Solver cases are unavailable: " + ", ".join(missing_cases)
        )
    selected_case_set = set(selected_case_ids)
    return tuple(
        SolverPairRequest(case_id=item.case_id, condition_id=item.condition_id)
        for item in available
        if not selected_case_set or item.case_id in selected_case_set
    )


def _resolve_initial_field(
    root: Path,
    initial: SolverInitialField | None,
) -> _ResolvedInitialField | None:
    if initial is None:
        return None
    path = _resolve_relative(root, initial.result_path)
    _require_nonempty(path, "accepted Solver initial result")
    if path.suffix.lower() != ".res":
        raise ValueError("Solver initial field must use a .res file")
    if initial.acceptance_evidence_path is not None:
        evidence = _resolve_relative(root, initial.acceptance_evidence_path)
        _require_nonempty(evidence, "initial-field acceptance evidence")
    return _ResolvedInitialField(
        path=path,
        relative_path=_relative(path, root),
        size_bytes=path.stat().st_size,
        sha256=_file_sha256(path),
        source_case_id=initial.source_case_id,
        source_condition_id=initial.source_condition_id,
        source_attempt_id=initial.source_attempt_id,
        acceptance_evidence_path=initial.acceptance_evidence_path,
    )


def _case_manifest_path(
    root: Path,
    stage_root: Path,
    case_id: str,
    condition_id: str = "design",
    pair_request: SolverPairRequest | None = None,
) -> Path:
    return _pair_output_root(
        root,
        stage_root,
        case_id,
        condition_id,
        pair_request,
    ) / "solver_case_manifest.json"


def _pair_output_root(
    root: Path,
    stage_root: Path,
    case_id: str,
    condition_id: str,
    pair_request: SolverPairRequest | None,
) -> Path:
    if pair_request is not None and pair_request.output_dir is not None:
        return root.joinpath(*PurePosixPath(pair_request.output_dir).parts)
    return stage_root / case_id / condition_id


def _resolve_relative(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if not relative or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe run-relative path: {relative!r}")
    target = root.joinpath(*path.parts).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"run-relative path escapes root: {relative!r}")
    return target


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as error:
        raise ValueError(f"Solver artifact escapes the run root: {path}") from error


def _require_executable(value: str | Path, label: str) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_file() or path.stat().st_size <= 0:
        raise FileNotFoundError(f"{label} does not exist or is empty: {path}")
    return path


def _require_nonempty(path: Path, label: str) -> None:
    if not path.is_file() or path.stat().st_size <= 0:
        raise FileNotFoundError(f"{label} does not exist or is empty: {path}")


def _nonempty_size(path: Path) -> int:
    return path.stat().st_size if path.is_file() and path.stat().st_size > 0 else 0


def _retained_log_path(path: Path, root: Path, *, successful: bool) -> str | None:
    if successful and path.is_file() and path.stat().st_size == 0:
        path.unlink()
        return None
    return _relative(path, root) if path.is_file() else None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
