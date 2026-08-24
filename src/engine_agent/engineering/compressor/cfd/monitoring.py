"""Thread-safe, Web-independent CFX multi-case monitor state."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import threading
import time
from typing import Any, Iterable, Mapping

from .convergence import (
    IncrementalCfxOutReader,
    OutputFileCursor,
    capture_output_cursor,
    create_convergence_artifacts,
    legacy_monitor_payload,
)
from .performance_sampling import PerformanceSamplingService

CASE_STATUSES = frozenset(
    {
        "pending",
        "running",
        "postprocessing",
        "success",
        "partial",
        "error",
        "stopped",
        "cancelled",
        "skipped",
        "cached",
    }
)
ACTIVE_CASE_STATUSES = frozenset({"running", "postprocessing"})


@dataclass(frozen=True, slots=True)
class MonitorGroupKey:
    session_id: str
    design_task_id: str
    scheme_index: int
    version: int

    def __post_init__(self) -> None:
        if not self.session_id:
            raise ValueError("session_id is required")
        if not self.design_task_id:
            raise ValueError("design_task_id is required")
        if isinstance(self.scheme_index, bool) or self.scheme_index < 1:
            raise ValueError("scheme_index must be a positive integer")
        if isinstance(self.version, bool) or self.version < 1:
            raise ValueError("version must be a positive integer")

    @property
    def monitor_id(self) -> str:
        value = f"{self.session_id}\0{self.design_task_id}\0" f"{self.scheme_index}\0{self.version}"
        return f"cfx-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:20]}"


def stable_case_id(
    monitor_id: str,
    *,
    stage: str,
    run_identity: str,
    speed_fraction: float | None = None,
    rpm: float | None = None,
    back_pressure: int | None = None,
) -> str:
    """Build a stable, non-path case ID with explicit attempt identity."""

    value = "\0".join(
        (
            monitor_id,
            stage,
            run_identity,
            "" if speed_fraction is None else format(float(speed_fraction), ".12g"),
            "" if rpm is None else format(float(rpm), ".12g"),
            "" if back_pressure is None else str(int(back_pressure)),
        )
    )
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:20]
    prefix = "design" if stage == "cfd" else "point"
    return f"{prefix}-{digest}"


def _public_artifact_references(
    artifacts: Mapping[str, str],
) -> dict[str, str]:
    """Never expose unpublished local artifact paths through the Dashboard."""

    public: dict[str, str] = {}
    for name, value in artifacts.items():
        text = str(value)
        if text.startswith(
            (
                "http://",
                "https://",
                "/api/artifacts/",
            )
        ):
            public[name] = text
    return public


def _publish_monitor_artifact_reference(
    execution_context: Any,
    source: str | Path,
    *,
    monitor_id: str,
    case_id: str,
    artifact_kind: str,
    record_kind: str,
    metadata_key: str,
    role: str,
) -> str:
    """Register one monitor artifact without exposing its local path."""

    source_path = Path(source)
    metadata = getattr(execution_context, "metadata", {}) or {}
    manager = metadata.get("run_manager") if isinstance(metadata, Mapping) else None
    execution = getattr(execution_context, "execution", execution_context)
    run_context = getattr(execution, "run_context", None)
    repository = getattr(manager, "repository", None)
    register_existing = getattr(manager, "register_existing", None)
    if run_context is not None and repository is not None and callable(register_existing):
        data_root = Path(manager.runtime_paths.data_dir).resolve()
        relative_path = source_path.resolve().relative_to(data_root).as_posix()
        for artifact in repository.list_artifacts(run_id=run_context.run_id):
            if (
                artifact.get("kind") == record_kind
                and artifact.get("relative_path") == relative_path
            ):
                artifact_id = artifact.get("artifact_id")
                if isinstance(artifact_id, str) and artifact_id:
                    return f"/api/artifacts/{artifact_id}"
        record = register_existing(
            source_path,
            session_id=execution_context.session_id,
            turn_id=getattr(execution, "turn_id", None),
            execution_id=execution.execution_id,
            run_context=run_context,
            role=role,
            kind=record_kind,
            retention="successful_result",
            status="ready",
            metadata={
                "monitor_id": monitor_id,
                "monitor_case_id": case_id,
                metadata_key: artifact_kind,
            },
        )
        artifact_id = (
            record.get("artifact_id")
            if isinstance(record, Mapping)
            else getattr(record, "artifact_id", None)
        )
        if not isinstance(artifact_id, str) or not artifact_id:
            raise ValueError("RunManager returned no monitor artifact ID")
        return f"/api/artifacts/{artifact_id}"

    publish_artifact = getattr(execution_context, "publish_artifact", None)
    if not callable(publish_artifact):
        raise RuntimeError("monitor artifact publisher is unavailable")
    return publish_artifact(
        source_path,
        category=record_kind,
        name=f"{case_id}_{source_path.name}",
    )


def publish_convergence_artifact_reference(
    execution_context: Any,
    source: str | Path,
    *,
    monitor_id: str,
    case_id: str,
    artifact_kind: str,
) -> str:
    return _publish_monitor_artifact_reference(
        execution_context,
        source,
        monitor_id=monitor_id,
        case_id=case_id,
        artifact_kind=artifact_kind,
        record_kind="convergence",
        metadata_key="convergence_artifact",
        role="log",
    )


def publish_performance_artifact_reference(
    execution_context: Any,
    source: str | Path,
    *,
    monitor_id: str,
    case_id: str,
    artifact_kind: str,
) -> str:
    return _publish_monitor_artifact_reference(
        execution_context,
        source,
        monitor_id=monitor_id,
        case_id=case_id,
        artifact_kind=artifact_kind,
        record_kind="performance_monitor",
        metadata_key="performance_artifact",
        role="result",
    )


@dataclass(slots=True)
class MonitorCase:
    case_id: str
    label: str
    stage: str
    status: str
    speed_fraction: float | None = None
    rpm: float | None = None
    back_pressure: int | None = None
    message: str = ""
    out_file: Path | None = None
    cursor: OutputFileCursor | None = None
    artifact_dir: Path | None = None
    reader: IncrementalCfxOutReader | None = None
    assessment: dict[str, Any] | None = None
    artifact_paths: dict[str, str] = field(default_factory=dict)
    artifact_references: dict[str, str] = field(default_factory=dict)
    performance_artifact_references: dict[str, str] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def public_metadata(self, now: float | None = None) -> dict[str, Any]:
        elapsed_seconds: float | None = None
        if self.started_at is not None:
            if self.finished_at is not None:
                elapsed_seconds = max(0.0, self.finished_at - self.started_at)
            elif self.status in ACTIVE_CASE_STATUSES:
                elapsed_seconds = max(
                    0.0,
                    (time.time() if now is None else now) - self.started_at,
                )
        return {
            "case_id": self.case_id,
            "label": self.label,
            "stage": self.stage,
            "status": self.status,
            "speed_fraction": self.speed_fraction,
            "rpm": self.rpm,
            "back_pressure": self.back_pressure,
            "message": self.message,
            "has_output": self.out_file is not None,
            "assessment": self.assessment,
            "artifacts": _public_artifact_references(self.artifact_references),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": elapsed_seconds,
        }


class CfxPipelineMonitor:
    """Aggregate design CFD and dynamically created characteristic cases."""

    def __init__(
        self,
        key: MonitorGroupKey,
        *,
        title: str | None = None,
        log_tail_chars: int = 120000,
        rms_limit: float = 1.0e-4,
        max_limit: float = 1.0e-3,
        cfx_mondata_executable: str | Path | None = None,
        cfx_solve_executable: str | Path | None = None,
        performance_environ: Mapping[str, str] | None = None,
        performance_enabled: bool = True,
        performance_interval_seconds: float = 3.0,
        performance_command_timeout_seconds: float = 30.0,
    ) -> None:
        self.key = key
        self.monitor_id = key.monitor_id
        self.title = title or f"CFX 求解监控 · 方案 {key.scheme_index} v{key.version}"
        self.log_tail_chars = max(0, int(log_tail_chars))
        self.rms_limit = float(rms_limit)
        self.max_limit = float(max_limit)
        self.performance_enabled = bool(performance_enabled)
        self._lock = threading.RLock()
        self._cases: dict[str, MonitorCase] = {}
        self._order: list[str] = []
        self._activity_order: list[str] = []
        self._last_activity = time.monotonic()
        self._performance = PerformanceSamplingService(
            mondata_executable=cfx_mondata_executable,
            solve_executable=cfx_solve_executable,
            environ=performance_environ,
            interval_seconds=performance_interval_seconds,
            command_timeout_seconds=performance_command_timeout_seconds,
        )

    @property
    def last_activity(self) -> float:
        with self._lock:
            return self._last_activity

    def touch(self) -> None:
        with self._lock:
            self._last_activity = time.monotonic()

    def register_case(
        self,
        *,
        stage: str,
        run_identity: str,
        label: str,
        out_file: str | Path | None,
        speed_fraction: float | None = None,
        rpm: float | None = None,
        back_pressure: int | None = None,
        status: str = "pending",
        message: str = "",
        cursor: OutputFileCursor | None = None,
        artifact_dir: str | Path | None = None,
        performance_source: str | Path | None = None,
        performance_csv: str | Path | None = None,
        performance_png: str | Path | None = None,
        performance_not_before_ns: int | None = None,
        performance_enabled: bool | None = None,
    ) -> str:
        if status not in CASE_STATUSES:
            raise ValueError(f"unsupported monitor case status: {status}")
        case_id = stable_case_id(
            self.monitor_id,
            stage=stage,
            run_identity=run_identity,
            speed_fraction=speed_fraction,
            rpm=rpm,
            back_pressure=back_pressure,
        )
        out_path = Path(out_file) if out_file is not None else None
        if out_path is not None and cursor is None:
            cursor = capture_output_cursor(out_path)
        reader = (
            IncrementalCfxOutReader(
                out_path,
                cursor=cursor,
                log_tail_chars=self.log_tail_chars,
            )
            if out_path is not None
            else None
        )
        now = time.time()
        with self._lock:
            current = self._cases.get(case_id)
            if current is None:
                current = MonitorCase(
                    case_id=case_id,
                    label=label,
                    stage=stage,
                    status=status,
                    speed_fraction=speed_fraction,
                    rpm=rpm,
                    back_pressure=back_pressure,
                    message=message,
                    out_file=out_path,
                    cursor=cursor,
                    artifact_dir=Path(artifact_dir) if artifact_dir is not None else None,
                    reader=reader,
                    created_at=now,
                    updated_at=now,
                )
                self._cases[case_id] = current
                self._order.append(case_id)
            else:
                current.label = label
                current.stage = stage
                current.status = status
                current.message = message or current.message
                current.speed_fraction = speed_fraction
                current.rpm = rpm
                current.back_pressure = back_pressure
                current.updated_at = now
                if out_path is not None and out_path != current.out_file:
                    current.out_file = out_path
                    current.cursor = cursor
                    current.reader = reader
                if artifact_dir is not None:
                    current.artifact_dir = Path(artifact_dir)
            self._last_activity = time.monotonic()
        if (
            performance_source is not None
            or performance_csv is not None
            or performance_enabled is False
        ):
            self.configure_performance(
                case_id,
                live_source=performance_source,
                csv_path=performance_csv,
                png_path=performance_png,
                not_before_ns=performance_not_before_ns,
                enabled=performance_enabled,
            )
        return case_id

    def register_history(
        self,
        *,
        stage: str,
        run_identity: str,
        label: str,
        out_file: str | Path,
        artifact_dir: str | Path | None = None,
        assessment: Mapping[str, Any] | None = None,
        artifact_references: Mapping[str, str] | None = None,
        performance_csv: str | Path | None = None,
        performance_artifact_references: Mapping[str, str] | None = None,
        started_at: float | None = None,
        finished_at: float | None = None,
    ) -> str:
        case_id = self.register_case(
            stage=stage,
            run_identity=run_identity,
            label=label,
            out_file=out_file,
            status="cached",
            message="从已发布运行恢复",
            cursor=None,
            artifact_dir=artifact_dir,
        )
        with self._lock:
            case = self._cases[case_id]
            # History is intentionally replayed from byte zero.
            case.cursor = None
            case.reader = IncrementalCfxOutReader(
                case.out_file,
                cursor=None,
                log_tail_chars=self.log_tail_chars,
            )
            case.assessment = dict(assessment) if assessment is not None else None
            case.artifact_references = dict(artifact_references or {})
            case.performance_artifact_references = dict(
                performance_artifact_references or {}
            )
            case.started_at = started_at
            case.finished_at = finished_at
            self._last_activity = time.monotonic()
        if performance_csv is not None:
            self._performance.register_history(
                case_id,
                csv_path=performance_csv,
                artifact_references=performance_artifact_references,
            )
        return case_id

    def configure_performance(
        self,
        case_id: str,
        *,
        live_source: str | Path | None,
        csv_path: str | Path | None,
        png_path: str | Path | None,
        not_before_ns: int | None = None,
        enabled: bool | None = None,
    ) -> None:
        if self.case(case_id) is None:
            raise KeyError(case_id)
        self._performance.register_case(
            case_id,
            live_source=live_source,
            csv_path=csv_path,
            png_path=png_path,
            not_before_ns=not_before_ns,
            enabled=self.performance_enabled if enabled is None else bool(enabled),
        )

    def start_case(
        self,
        case_id: str,
        message: str = "求解中",
        *,
        started_ns: int | None = None,
    ) -> None:
        now = time.time()
        with self._lock:
            case = self._cases[case_id]
            case.status = "running"
            case.message = message
            case.started_at = now
            case.updated_at = now
            self._activity_order = [value for value in self._activity_order if value != case_id]
            self._activity_order.append(case_id)
            self._last_activity = time.monotonic()
        self._performance.start_case(
            case_id,
            not_before_ns=started_ns,
        )

    def update_case(
        self,
        case_id: str,
        *,
        status: str | None = None,
        message: str | None = None,
    ) -> None:
        if status is not None and status not in CASE_STATUSES:
            raise ValueError(f"unsupported monitor case status: {status}")
        with self._lock:
            case = self._cases[case_id]
            if status is not None:
                case.status = status
            if message is not None:
                case.message = message
            case.updated_at = time.time()
            self._last_activity = time.monotonic()

    def finalize_case(
        self,
        case_id: str,
        *,
        status: str,
        message: str = "",
        artifact_dir: str | Path | None = None,
        performance_final_source: str | Path | None = None,
        extract_final_performance: bool = True,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Finalize one case; artifact errors become an ``unknown`` diagnosis."""

        if status not in CASE_STATUSES:
            raise ValueError(f"unsupported monitor case status: {status}")
        with self._lock:
            case = self._cases[case_id]
            case.status = "postprocessing"
            case.message = "生成收敛诊断制品"
            case.updated_at = time.time()
            reader = case.reader
            output_dir = Path(artifact_dir) if artifact_dir is not None else case.artifact_dir

        records = reader.records(finalize=True) if reader is not None else []
        parse_errors = list(reader.parser.parse_errors) if reader is not None else []
        assessment: dict[str, Any]
        artifacts: dict[str, str] = {}
        try:
            if output_dir is None:
                raise OSError("未配置收敛制品目录")
            assessment, artifacts = create_convergence_artifacts(
                records,
                output_dir,
                rms_limit=self.rms_limit,
                max_limit=self.max_limit,
                parse_errors=parse_errors,
            )
        except Exception as exc:
            assessment = {
                "status": "unknown",
                "converged": None,
                "record_count": len(records),
                "final_iteration": None,
                "equations": [],
                "expected_equations": [],
                "missing_equations": [],
                "worst_rms": None,
                "worst_max": None,
                "latest_residuals": {},
                "thresholds": {
                    "rms_limit": self.rms_limit,
                    "max_limit": self.max_limit,
                },
                "reasons": [f"收敛制品生成失败：{type(exc).__name__}"],
                "basis": "highest_complete_cfx_iteration",
            }

        now = time.time()
        with self._lock:
            case = self._cases[case_id]
            case.status = status
            case.message = message or status
            case.assessment = assessment
            case.artifact_paths = dict(artifacts)
            case.finished_at = now
            case.updated_at = now
            self._last_activity = time.monotonic()
        final_sources = (
            (performance_final_source,)
            if performance_final_source is not None
            else ()
        )
        self._performance.finish_case(
            case_id,
            final_sources=final_sources,
            extract_final=extract_final_performance,
            wait=True,
        )
        return assessment, artifacts

    def set_artifact_references(
        self,
        case_id: str,
        references: Mapping[str, str],
    ) -> None:
        with self._lock:
            case = self._cases[case_id]
            case.artifact_references = dict(references)
            case.updated_at = time.time()
            self._last_activity = time.monotonic()

    def set_performance_artifact_references(
        self,
        case_id: str,
        references: Mapping[str, str],
    ) -> None:
        with self._lock:
            case = self._cases[case_id]
            case.performance_artifact_references = dict(references)
            case.updated_at = time.time()
            self._last_activity = time.monotonic()
        self._performance.set_artifact_references(case_id, references)

    def performance_artifact_paths(self, case_id: str) -> dict[str, str]:
        return self._performance.artifact_paths(case_id)

    def set_artifact_dir(self, case_id: str, directory: str | Path) -> None:
        with self._lock:
            case = self._cases[case_id]
            case.artifact_dir = Path(directory)
            case.updated_at = time.time()
            self._last_activity = time.monotonic()

    def case(self, case_id: str) -> MonitorCase | None:
        with self._lock:
            return self._cases.get(case_id)

    def cases(self) -> list[MonitorCase]:
        with self._lock:
            return [self._cases[case_id] for case_id in self._order]

    def _active_case_id(self) -> str | None:
        for case_id in reversed(self._activity_order):
            case = self._cases.get(case_id)
            if case is not None and case.status in ACTIVE_CASE_STATUSES:
                return case_id
        return None

    def snapshot(self, selected_case_id: str | None = None) -> dict[str, Any]:
        """Return a path-free public snapshot, refreshing only the selected case."""

        with self._lock:
            now = time.time()
            cases = [self._cases[case_id] for case_id in self._order]
            active_case_id = self._active_case_id()
            if selected_case_id not in self._cases:
                selected_case_id = active_case_id
            if selected_case_id is None and cases:
                selected_case_id = cases[-1].case_id
            selected = self._cases.get(selected_case_id) if selected_case_id else None
            case_payloads = []
            for case in cases:
                metadata = case.public_metadata(now)
                metadata["performance_status"] = self._performance.status(case.case_id)
                metadata["performance_artifacts"] = _public_artifact_references(
                    case.performance_artifact_references
                )
                case_payloads.append(metadata)
            selected_payload: dict[str, Any] | None = None
            if selected is not None:
                selected_payload = selected.public_metadata(now)
                stream = (
                    selected.reader.snapshot()
                    if selected.reader is not None
                    else {
                        "exists": False,
                        "size": 0,
                        "mtime": None,
                        "records": [],
                        "log_tail": "",
                        "error": None,
                        "current_iteration": 0,
                        "pending_iteration": None,
                        "parse_errors": [],
                        "bytes_read": 0,
                    }
                )
                selected_payload.update(
                    {key: value for key, value in stream.items() if key != "log_tail"}
                )
                selected_payload["performance"] = self._performance.snapshot(
                    selected.case_id
                )
                # Errors can contain paths from OSError.  The public API only
                # exposes a stable category.
                if selected_payload.get("error"):
                    selected_payload["error"] = "CFX 输出暂不可读取"

            counts = Counter(str(case["status"]) for case in case_payloads)
            summary = {"total": len(case_payloads)}
            summary.update({status: counts.get(status, 0) for status in sorted(CASE_STATUSES)})
            self._last_activity = time.monotonic()
            return {
                "monitor_id": self.monitor_id,
                "analysis_type": "cfx",
                "title": self.title,
                "scheme_index": self.key.scheme_index,
                "version": self.key.version,
                "active_case_id": active_case_id,
                "selected_case_id": selected_case_id,
                "cases": case_payloads,
                "summary": summary,
                "selected_case": selected_payload,
            }

    def legacy_case_payload(self, case_id: str) -> dict[str, Any] | None:
        with self._lock:
            case = self._cases.get(case_id)
        if case is None:
            return None
        if case.reader is None:
            return legacy_monitor_payload([], case_name=case.label)
        records = case.reader.records()
        return legacy_monitor_payload(
            records,
            case_name=case.label,
        )

    def convergence_cases(
        self,
        *,
        include_replay_sources: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            cases: list[dict[str, Any]] = []
            for case in (self._cases[value] for value in self._order):
                payload = {
                    "case_id": case.case_id,
                    "stage": case.stage,
                    "speed_fraction": case.speed_fraction,
                    "rpm": case.rpm,
                    "back_pressure": case.back_pressure,
                    "status": case.status,
                    "convergence_assessment": case.assessment,
                    "convergence_artifacts": _public_artifact_references(case.artifact_references),
                    "performance": self._performance.snapshot(case.case_id),
                    "performance_artifacts": _public_artifact_references(
                        case.performance_artifact_references
                    ),
                }
                if include_replay_sources and case.out_file is not None:
                    payload["out_file"] = str(case.out_file)
                cases.append(payload)
            return cases

    def close(self) -> None:
        self._performance.close()


__all__ = [
    "ACTIVE_CASE_STATUSES",
    "CASE_STATUSES",
    "CfxPipelineMonitor",
    "MonitorCase",
    "MonitorGroupKey",
    "publish_convergence_artifact_reference",
    "publish_performance_artifact_reference",
    "stable_case_id",
]
