"""Single-worker sampling service for CFX performance monitor variables."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import os
from pathlib import Path
import threading
import time
from typing import Any, Mapping, Sequence

import pandas as pd

from engine_agent.platform.process import CommandRunner

from .performance_monitor import (
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    DEFAULT_MAX_PAYLOAD_POINTS,
    MondataCommandRunner,
    PerformanceMonitorError,
    PerformanceSourceNotReady,
    discover_available_variables,
    empty_performance_payload,
    export_monitor_snapshot,
    generate_performance_png,
    load_monitor_snapshot,
    resolve_cfx_mondata_path,
    select_monitor_variables,
    snapshot_to_payload,
    source_is_fresh,
)

PERFORMANCE_STATUSES = frozenset(
    {
        "disabled",
        "waiting",
        "sampling",
        "ready",
        "finalizing",
        "complete",
        "stale",
        "error",
    }
)


@dataclass(slots=True)
class PerformanceSamplingTask:
    case_id: str
    live_source: Path | None
    csv_path: Path | None
    png_path: Path | None
    not_before_ns: int | None
    enabled: bool
    status: str
    error: str | None = None
    variables: list[str] | None = None
    frame: pd.DataFrame | None = None
    payload: dict[str, Any] = field(default_factory=empty_performance_payload)
    artifact_references: dict[str, str] = field(default_factory=dict)
    next_due: float = float("inf")
    in_progress: bool = False
    realtime_stopped: bool = False
    final_sources: tuple[Path, ...] = ()
    final_requested: bool = False
    final_done: bool = False
    final_event: threading.Event = field(default_factory=threading.Event)


def _safe_error(exc: BaseException) -> str:
    if isinstance(exc, PerformanceMonitorError):
        return str(exc)
    return f"性能采样失败：{type(exc).__name__}"


class PerformanceSamplingService:
    """Serialize all ``cfx5mondata`` calls for one pipeline monitor."""

    def __init__(
        self,
        *,
        mondata_executable: str | os.PathLike[str] | None = None,
        solve_executable: str | os.PathLike[str] | None = None,
        environ: Mapping[str, str] | None = None,
        interval_seconds: float = 3.0,
        command_timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        max_payload_points: int = DEFAULT_MAX_PAYLOAD_POINTS,
        command_runner: CommandRunner | MondataCommandRunner | None = None,
    ) -> None:
        self._environ = dict(os.environ if environ is None else environ)
        self._mondata_executable = resolve_cfx_mondata_path(
            mondata_executable,
            solve_executable=solve_executable,
            environ=self._environ,
        )
        self.interval_seconds = max(0.05, float(interval_seconds))
        self.command_timeout_seconds = max(0.05, float(command_timeout_seconds))
        self.max_payload_points = max(2, int(max_payload_points))
        self._command_runner = command_runner or MondataCommandRunner(base_env=self._environ)
        self._condition = threading.Condition(threading.RLock())
        self._tasks: dict[str, PerformanceSamplingTask] = {}
        self._order: list[str] = []
        self._active_case_id: str | None = None
        self._closed = False
        self._thread: threading.Thread | None = None

    def _ensure_thread(self) -> None:
        if self._thread is not None or self._closed:
            return
        self._thread = threading.Thread(
            target=self._worker,
            name="CFXPerformanceSampling",
            daemon=True,
        )
        self._thread.start()

    def register_case(
        self,
        case_id: str,
        *,
        live_source: str | os.PathLike[str] | None,
        csv_path: str | os.PathLike[str] | None,
        png_path: str | os.PathLike[str] | None,
        not_before_ns: int | None = None,
        enabled: bool = True,
    ) -> None:
        with self._condition:
            if not enabled:
                status = "disabled"
                error = None
            elif self._mondata_executable is None:
                status = "error"
                error = "cfx5mondata 不可用，请配置 ENGINE_AGENT_CFX_MONDATA_EXE"
            elif live_source is None or csv_path is None:
                status = "disabled"
                error = None
            else:
                status = "waiting"
                error = None
            task = PerformanceSamplingTask(
                case_id=case_id,
                live_source=Path(live_source) if live_source is not None else None,
                csv_path=Path(csv_path) if csv_path is not None else None,
                png_path=Path(png_path) if png_path is not None else None,
                not_before_ns=not_before_ns,
                enabled=bool(enabled),
                status=status,
                error=error,
                payload=empty_performance_payload(status, error=error),
            )
            previous = self._tasks.get(case_id)
            if previous is not None:
                # Unblock a waiter attached to the superseded run. A worker
                # already holding the old task can finish safely: its updates
                # no longer target the task stored in ``self._tasks``.
                previous.final_event.set()
            self._tasks[case_id] = task
            if previous is None:
                self._order.append(case_id)
            if status == "waiting":
                self._ensure_thread()
            self._condition.notify_all()

    def register_history(
        self,
        case_id: str,
        *,
        csv_path: str | os.PathLike[str],
        artifact_references: Mapping[str, str] | None = None,
    ) -> None:
        frame = load_monitor_snapshot(csv_path)
        references = dict(artifact_references or {})
        payload = snapshot_to_payload(
            frame,
            status="complete",
            updated_at=Path(csv_path).stat().st_mtime,
            max_points=self.max_payload_points,
            csv_published=True,
            png_published="png" in references,
            artifacts=references,
        )
        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                task = PerformanceSamplingTask(
                    case_id=case_id,
                    live_source=None,
                    csv_path=Path(csv_path),
                    png_path=None,
                    not_before_ns=None,
                    enabled=False,
                    status="complete",
                )
                self._tasks[case_id] = task
                self._order.append(case_id)
            task.status = "complete"
            task.payload = payload
            task.artifact_references = references
            task.final_done = True
            task.final_event.set()

    def start_case(self, case_id: str, *, not_before_ns: int | None = None) -> None:
        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return
            if not_before_ns is not None:
                task.not_before_ns = int(not_before_ns)
            self._active_case_id = case_id
            if task.status not in {"disabled", "error", "complete"}:
                task.status = "waiting"
                task.error = None
                task.next_due = time.monotonic()
                task.payload["status"] = "waiting"
                task.payload["error"] = None
                self._ensure_thread()
            self._condition.notify_all()

    def finish_case(
        self,
        case_id: str,
        *,
        final_sources: Sequence[str | os.PathLike[str]] = (),
        extract_final: bool = True,
        wait: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return empty_performance_payload("disabled")
            if task.final_done:
                return deepcopy(task.payload)
            if not extract_final:
                task.realtime_stopped = True
                task.final_done = True
                task.status = "stale" if task.frame is not None else "disabled"
                task.payload["status"] = task.status
                task.final_event.set()
                self._condition.notify_all()
                return deepcopy(task.payload)
            cannot_extract = (
                task.status == "disabled"
                or self._mondata_executable is None
                or task.csv_path is None
            )
            if cannot_extract and task.frame is None:
                task.final_done = True
                task.final_event.set()
                return deepcopy(task.payload)
            task.final_sources = tuple(Path(value) for value in final_sources)
            task.final_requested = True
            task.realtime_stopped = True
            task.status = "finalizing"
            task.payload["status"] = "finalizing"
            task.final_event.clear()
            self._ensure_thread()
            self._condition.notify_all()
            event = task.final_event
        if wait:
            wait_timeout = (
                3 * self.command_timeout_seconds + 15.0
                if timeout is None
                else max(0.0, float(timeout))
            )
            event.wait(wait_timeout)
        return self.snapshot(case_id)

    def set_artifact_references(
        self,
        case_id: str,
        references: Mapping[str, str],
    ) -> None:
        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return
            task.artifact_references = dict(references)
            task.payload["artifacts"] = dict(references)
            task.payload["csv_published"] = "csv" in references
            task.payload["png_published"] = "png" in references

    def artifact_paths(self, case_id: str) -> dict[str, str]:
        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return {}
            paths: dict[str, str] = {}
            if (
                task.payload.get("csv_published") is True
                and task.csv_path is not None
                and task.csv_path.is_file()
            ):
                paths["csv"] = str(task.csv_path)
            if (
                task.payload.get("png_published") is True
                and task.png_path is not None
                and task.png_path.is_file()
            ):
                paths["png"] = str(task.png_path)
            return paths

    def snapshot(self, case_id: str) -> dict[str, Any]:
        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return empty_performance_payload("disabled")
            return deepcopy(task.payload)

    def status(self, case_id: str) -> str:
        with self._condition:
            task = self._tasks.get(case_id)
            return task.status if task is not None else "disabled"

    def _worker(self) -> None:
        while True:
            with self._condition:
                action: tuple[str, PerformanceSamplingTask] | None = None
                while action is None and not self._closed:
                    for case_id in self._order:
                        task = self._tasks[case_id]
                        if task.final_requested and not task.final_done and not task.in_progress:
                            task.in_progress = True
                            task.status = "finalizing"
                            task.payload["status"] = "finalizing"
                            action = ("final", task)
                            break
                    if action is not None:
                        break
                    task = (
                        self._tasks.get(self._active_case_id)
                        if self._active_case_id is not None
                        else None
                    )
                    now = time.monotonic()
                    if (
                        task is not None
                        and not task.realtime_stopped
                        and not task.in_progress
                        and task.status not in {"disabled", "error", "complete"}
                        and task.next_due <= now
                    ):
                        task.in_progress = True
                        task.status = "sampling"
                        task.error = None
                        task.payload["status"] = "sampling"
                        task.payload["error"] = None
                        action = ("realtime", task)
                        break
                    wait_for = None
                    if (
                        task is not None
                        and not task.realtime_stopped
                        and math_is_finite(task.next_due)
                    ):
                        wait_for = max(0.01, task.next_due - now)
                    self._condition.wait(timeout=wait_for)
                if self._closed:
                    return

            mode, task = action
            if mode == "final":
                self._run_final(task)
            else:
                self._run_realtime(task)

    def _extract(
        self,
        task: PerformanceSamplingTask,
        source: Path,
    ) -> pd.DataFrame:
        if self._mondata_executable is None:
            raise PerformanceMonitorError("cfx5mondata 不可用")
        if task.csv_path is None:
            raise PerformanceMonitorError("未配置性能历史 CSV")
        if not source_is_fresh(source, not_before_ns=task.not_before_ns):
            raise PerformanceSourceNotReady("CFX 性能数据源尚未准备好")
        if task.variables is None:
            available = discover_available_variables(
                self._mondata_executable,
                source,
                timeout_seconds=self.command_timeout_seconds,
                environ=self._environ,
                command_runner=self._command_runner,
            )
            task.variables = select_monitor_variables(available)
        return export_monitor_snapshot(
            self._mondata_executable,
            source,
            task.variables,
            task.csv_path,
            timeout_seconds=self.command_timeout_seconds,
            environ=self._environ,
            command_runner=self._command_runner,
        )

    def _run_realtime(self, task: PerformanceSamplingTask) -> None:
        with self._condition:
            source = task.live_source
        try:
            if source is None:
                raise PerformanceMonitorError("未配置实时性能数据源")
            frame = self._extract(task, source)
            updated_at = time.time()
            payload = snapshot_to_payload(
                frame,
                status="ready",
                updated_at=updated_at,
                max_points=self.max_payload_points,
                csv_published=True,
                artifacts=task.artifact_references,
            )
            with self._condition:
                task.frame = frame
                task.payload = payload
                task.status = "ready"
                task.error = None
                task.next_due = time.monotonic() + self.interval_seconds
        except Exception as exc:
            error = _safe_error(exc)
            with self._condition:
                task.error = error
                task.status = "stale" if task.frame is not None else "waiting"
                task.payload["status"] = task.status
                task.payload["error"] = error
                task.next_due = time.monotonic() + self.interval_seconds
                if isinstance(exc, PerformanceMonitorError) and not exc.retryable:
                    task.realtime_stopped = True
                    task.status = "stale" if task.frame is not None else "error"
                    task.payload["status"] = task.status
        finally:
            with self._condition:
                task.in_progress = False
                self._condition.notify_all()

    def _run_final(self, task: PerformanceSamplingTask) -> None:
        with self._condition:
            sources = [*task.final_sources]
            if task.live_source is not None and task.live_source not in sources:
                sources.append(task.live_source)
            frame = task.frame
        errors: list[str] = []
        sampled_final = False
        for source in sources:
            try:
                frame = self._extract(task, source)
                sampled_final = True
                break
            except Exception as exc:
                errors.append(_safe_error(exc))

        png_published = False
        if frame is not None and task.png_path is not None:
            try:
                generate_performance_png(frame, task.png_path)
                png_published = True
            except Exception as exc:
                errors.append(_safe_error(exc))
        csv_published = bool(task.csv_path is not None and task.csv_path.is_file())
        if frame is not None:
            status = "complete" if sampled_final and png_published else "stale"
            error = "；".join(dict.fromkeys(errors)) if errors else None
            payload = snapshot_to_payload(
                frame,
                status=status,
                updated_at=time.time(),
                error=error,
                max_points=self.max_payload_points,
                csv_published=csv_published,
                png_published=png_published,
                artifacts=task.artifact_references,
            )
        else:
            status = "error"
            error = "；".join(dict.fromkeys(errors)) or "未获得有效性能历史"
            payload = empty_performance_payload(status, error=error)

        with self._condition:
            task.status = status
            task.error = error
            task.payload = payload
            task.frame = None
            task.in_progress = False
            task.final_done = True
            task.final_event.set()
            self._condition.notify_all()

    def close(self, *, timeout: float = 3.0) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            for task in self._tasks.values():
                task.final_event.set()
            self._condition.notify_all()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, float(timeout)))


def math_is_finite(value: float) -> bool:
    return value != float("inf") and value == value


__all__ = [
    "PERFORMANCE_STATUSES",
    "PerformanceSamplingService",
    "PerformanceSamplingTask",
]
