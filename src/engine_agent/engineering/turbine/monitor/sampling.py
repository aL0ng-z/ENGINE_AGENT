"""Background sampling for CFX performance monitor histories.

The service in this module deliberately owns exactly one worker thread.  CFX
monitor extraction is therefore serialized across all registered cases, while
solver threads only make short, non-throwing lifecycle calls.
"""

from __future__ import annotations

import copy
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import engine_agent.engineering.turbine.monitor.performance as _performance

_EMPTY_X = {"name": "", "unit": "", "values": []}


@dataclass(slots=True)
class _SamplingTask:
    case_id: str
    live_source: Path
    output_csv: Path
    output_png: Path
    enabled: bool
    not_before_ns: int | None
    status: str
    error: str | None = None
    updated_at: float | None = None
    last_source: Path | None = None
    variables: list[str] | None = None
    monitor_snapshot: Any = None
    payload: dict[str, Any] = field(default_factory=dict)
    active: bool = False
    in_flight: bool = False
    next_due: float = 0.0
    final_requested: bool = False
    final_done: bool = False
    final_source: Path | None = None
    csv_published: bool = False
    png_published: bool = False
    finished: threading.Event = field(default_factory=threading.Event)


class PerformanceSamplingService:
    """Serialize live and final CFX performance sampling in one worker.

    Parameters are intentionally injectable so tests do not depend on a CFX
    installation or wall-clock polling.  Failure to resolve or call the CFX
    utility is represented in task state and never raised from public lifecycle
    methods.
    """

    def __init__(
        self,
        tool: str | Path | None = None,
        *,
        interval_seconds: float = 3.0,
        runner: Callable[..., Any] | None = None,
        timeout_seconds: float = 30.0,
        max_dashboard_points: int = 1500,
        plot_dpi: int = 150,
        final_wait_seconds: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_seconds = max(0.01, float(interval_seconds))
        self.timeout_seconds = max(0.01, float(timeout_seconds))
        self.max_dashboard_points = int(max_dashboard_points)
        self.plot_dpi = int(plot_dpi)
        if self.max_dashboard_points < 2:
            raise ValueError("max_dashboard_points must be at least 2")
        if self.plot_dpi < 1:
            raise ValueError("plot_dpi must be positive")
        self.final_wait_seconds = (
            max(0.01, float(final_wait_seconds))
            if final_wait_seconds is not None
            else 3.0 * self.timeout_seconds + 15.0
        )
        self._runner = runner
        self._monotonic = monotonic
        self._condition = threading.Condition(threading.RLock())
        self._tasks: dict[str, _SamplingTask] = {}
        self._active_case_id: str | None = None
        self._active_case_ids: set[str] = set()
        self._active_start_order: list[str] = []
        self._stopping = False
        self._thread: threading.Thread | None = None

        self._tool: Path | None = None
        self._tool_error: str | None = None
        if tool is None:
            # Configuration is resolved by the shared Dashboard lifecycle.
            # A missing explicit tool disables sampling without probing OS
            # environment variables, package files, or PATH.
            self._tool_error = "cfx5mondata is not configured"
        else:
            try:
                self._tool = Path(_performance.resolve_cfx_mondata_path(tool))
            except Exception as exc:  # resolution must never break a solver run
                self._tool_error = str(exc) or exc.__class__.__name__

    @property
    def is_alive(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    @property
    def active_case_ids(self) -> tuple[str, ...]:
        with self._condition:
            return tuple(
                case_id
                for case_id in self._active_start_order
                if case_id in self._active_case_ids
            )

    def register(
        self,
        case_id: str,
        live_source: str | Path,
        output_csv: str | Path,
        output_png: str | Path,
        enabled: bool = True,
        not_before_ns: int | None = None,
    ) -> dict[str, Any]:
        """Register (or reset) one case without performing synchronous I/O."""

        with self._condition:
            effective_enabled = bool(enabled)
            if not effective_enabled:
                status = "disabled"
                error = None
            elif self._tool is None:
                status = "error"
                error = self._tool_error or "cfx5mondata is unavailable"
            elif self._stopping:
                status = "error"
                error = "performance sampler has already stopped"
            else:
                status = "waiting"
                error = None

            task = _SamplingTask(
                case_id=str(case_id),
                live_source=Path(live_source),
                output_csv=Path(output_csv),
                output_png=Path(output_png),
                enabled=effective_enabled,
                not_before_ns=int(not_before_ns) if not_before_ns is not None else None,
                status=status,
                error=error,
            )
            if status in {"disabled", "error"}:
                task.finished.set()
            self._tasks[task.case_id] = task
            if effective_enabled and self._tool is not None and not self._stopping:
                self._ensure_worker_locked()
            self._condition.notify_all()
            return self._snapshot_locked(task)

    def start_case(self, case_id: str) -> dict[str, Any]:
        """Activate live sampling for a registered case."""

        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return self._unknown_snapshot(case_id)
            if not task.enabled or self._tool is None or self._stopping:
                return self._snapshot_locked(task)

            self._active_case_id = case_id
            self._active_case_ids.add(case_id)
            if case_id in self._active_start_order:
                self._active_start_order.remove(case_id)
            self._active_start_order.append(case_id)
            task.active = True
            task.final_requested = False
            task.final_done = False
            task.final_source = None
            task.finished.clear()
            task.next_due = self._monotonic()
            task.status = "ready" if task.monitor_snapshot is not None else "waiting"
            task.error = None
            self._ensure_worker_locked()
            self._condition.notify_all()
            return self._snapshot_locked(task)

    def finish_case(
        self,
        case_id: str,
        final_source: str | Path | None = None,
        *,
        wait: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Request final extraction and optionally wait for a bounded duration."""

        finished_event: threading.Event | None = None
        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return self._unknown_snapshot(case_id)
            task.active = False
            self._active_case_ids.discard(case_id)
            if case_id in self._active_start_order:
                self._active_start_order.remove(case_id)
            if self._active_case_id == case_id:
                self._active_case_id = self._most_recent_active_locked()

            if not task.enabled:
                task.status = "disabled"
                task.finished.set()
                return self._snapshot_locked(task)
            if self._tool is None or self._stopping:
                task.status = "stale" if task.monitor_snapshot is not None else "error"
                task.error = self._tool_error or "performance sampler is not running"
                task.finished.set()
                return self._snapshot_locked(task)

            task.final_source = Path(final_source) if final_source is not None else None
            task.final_requested = True
            task.final_done = False
            task.status = "finalizing"
            task.finished.clear()
            finished_event = task.finished
            self._ensure_worker_locked()
            self._condition.notify_all()

        if (
            wait
            and finished_event is not None
            and threading.current_thread() is not self._thread
        ):
            wait_seconds = (
                self.final_wait_seconds if timeout is None else max(0.0, float(timeout))
            )
            finished_event.wait(wait_seconds)
        return self.snapshot(case_id)

    def snapshot(self, case_id: str) -> dict[str, Any]:
        """Return a detached, JSON-safe task snapshot for the dashboard."""

        with self._condition:
            task = self._tasks.get(case_id)
            if task is None:
                return self._unknown_snapshot(case_id)
            return self._snapshot_locked(task)

    def stop(self, timeout: float | None = None) -> bool:
        """Stop and join the worker; return whether it fully terminated."""

        with self._condition:
            self._stopping = True
            for task in self._tasks.values():
                task.active = False
                if task.final_requested and not task.final_done:
                    task.status = (
                        "stale" if task.monitor_snapshot is not None else "error"
                    )
                    task.error = (
                        "performance sampler stopped before finalization completed"
                    )
                    task.finished.set()
            self._active_case_id = None
            self._active_case_ids.clear()
            self._active_start_order.clear()
            self._condition.notify_all()
            thread = self._thread

        if thread is not None and thread is not threading.current_thread():
            join_seconds = (
                self.final_wait_seconds if timeout is None else max(0.0, float(timeout))
            )
            thread.join(join_seconds)
        return not bool(thread and thread.is_alive())

    def _ensure_worker_locked(self) -> None:
        if self._stopping or (self._thread is not None and self._thread.is_alive()):
            return
        self._thread = threading.Thread(
            target=self._worker,
            name="cfx-performance-sampler",
            daemon=True,
        )
        self._thread.start()

    def _worker(self) -> None:
        while True:
            with self._condition:
                work = self._next_work_locked()
                while work is None and not self._stopping:
                    timeout = self._next_wait_locked()
                    self._condition.wait(timeout)
                    work = self._next_work_locked()
                if self._stopping:
                    return
                assert work is not None
                task, final = work
                task.in_flight = True
                if final:
                    task.status = "finalizing"
                else:
                    task.next_due = self._monotonic() + self.interval_seconds

            if final:
                self._perform_final(task)
            else:
                self._perform_live(task)

    def _next_work_locked(self) -> tuple[_SamplingTask, bool] | None:
        for task in self._tasks.values():
            if task.final_requested and not task.final_done and not task.in_flight:
                return task, True

        now = self._monotonic()
        active_tasks = [
            task
            for case_id, task in self._tasks.items()
            if case_id in self._active_case_ids
            and task.enabled
            and task.active
            and not task.final_requested
            and not task.in_flight
        ]
        if active_tasks:
            task = min(active_tasks, key=lambda item: item.next_due)
            if task.next_due <= now:
                return task, False
        return None

    def _next_wait_locked(self) -> float | None:
        due_times = [
            task.next_due
            for case_id, task in self._tasks.items()
            if case_id in self._active_case_ids
            and task.enabled
            and task.active
            and not task.final_requested
            and not task.in_flight
        ]
        if not due_times:
            return None
        return max(0.0, min(due_times) - self._monotonic())

    def _perform_live(self, task: _SamplingTask) -> None:
        try:
            if task.monitor_snapshot is None and not self._source_is_ready(
                task.live_source, task.not_before_ns
            ):
                raise _RetryableSamplingError(
                    f"CFX run directory is not available or current yet: {task.live_source}"
                )
            with self._condition:
                if self._tasks.get(task.case_id) is task and not task.final_requested:
                    task.status = "sampling"
            snapshot, payload = self._extract(task, task.live_source)
        except Exception as exc:
            self._finish_attempt(task, error=exc, final=False)
            return
        self._finish_attempt(
            task,
            monitor_snapshot=snapshot,
            payload=payload,
            source=task.live_source,
            final=False,
        )

    def _perform_final(self, task: _SamplingTask) -> None:
        candidates: list[Path] = []
        if task.final_source is not None:
            candidates.append(task.final_source)
        if task.live_source not in candidates:
            candidates.append(task.live_source)

        last_error: Exception | None = None
        result: tuple[Any, dict[str, Any], Path] | None = None
        for source in candidates:
            try:
                live_was_sampled = (
                    source == task.live_source and task.monitor_snapshot is not None
                )
                if not live_was_sampled and not self._source_is_ready(
                    source, task.not_before_ns
                ):
                    raise _RetryableSamplingError(
                        f"final monitor source is not ready: {source}"
                    )
                snapshot, payload = self._extract(task, source)
                result = snapshot, payload, source
                break
            except Exception as exc:
                last_error = exc

        plot_snapshot = result[0] if result is not None else task.monitor_snapshot
        plot_error: Exception | None = None
        if plot_snapshot is not None:
            try:
                _performance.plot_performance_png(
                    plot_snapshot,
                    task.output_png,
                    dpi=self.plot_dpi,
                )
                with self._condition:
                    if self._tasks.get(task.case_id) is task:
                        task.png_published = True
            except Exception as exc:
                plot_error = exc

        if result is None:
            self._finish_attempt(
                task,
                error=last_error
                or _RetryableSamplingError("no final monitor data are available"),
                final=True,
            )
            return

        snapshot, payload, source = result
        self._finish_attempt(
            task,
            monitor_snapshot=snapshot,
            payload=payload,
            source=source,
            completion_error=plot_error,
            final=True,
        )

    def _extract(self, task: _SamplingTask, source: Path) -> tuple[Any, dict[str, Any]]:
        assert self._tool is not None
        if task.variables is None:
            discover_kwargs: dict[str, Any] = {"timeout_seconds": self.timeout_seconds}
            if self._runner is not None:
                discover_kwargs["runner"] = self._runner
            available = _performance.discover_available_variables(
                self._tool,
                source,
                **discover_kwargs,
            )
            task.variables = _performance.select_monitor_variables(available)

        export_kwargs: dict[str, Any] = {"timeout_seconds": self.timeout_seconds}
        if self._runner is not None:
            export_kwargs["runner"] = self._runner
        snapshot = _performance.export_monitor_snapshot(
            self._tool,
            source,
            task.variables,
            task.output_csv,
            **export_kwargs,
        )
        with self._condition:
            if self._tasks.get(task.case_id) is task:
                task.csv_published = True
        payload = _performance.snapshot_to_payload(
            snapshot,
            max_points=self.max_dashboard_points,
        )
        if not isinstance(payload, dict):
            raise TypeError("snapshot_to_payload() must return a dictionary")
        return snapshot, payload

    def _finish_attempt(
        self,
        task: _SamplingTask,
        *,
        monitor_snapshot: Any = None,
        payload: dict[str, Any] | None = None,
        source: Path | None = None,
        error: Exception | None = None,
        completion_error: Exception | None = None,
        final: bool,
    ) -> None:
        with self._condition:
            current = self._tasks.get(task.case_id)
            if current is not task:
                return
            task.in_flight = False

            if error is not None:
                message = str(error) or error.__class__.__name__
                # Preserve the old payload on every failure.  Repeated messages
                # merely retain state; the service itself never prints them.
                task.error = message
                if final:
                    task.status = (
                        "stale"
                        if task.monitor_snapshot is not None or bool(task.payload)
                        else "error"
                    )
                elif self._is_retryable_error(error):
                    task.status = (
                        "stale"
                        if task.monitor_snapshot is not None or bool(task.payload)
                        else "waiting"
                    )
                else:
                    task.status = "error"
                    task.active = False
                    self._active_case_ids.discard(task.case_id)
                    if task.case_id in self._active_start_order:
                        self._active_start_order.remove(task.case_id)
                    if self._active_case_id == task.case_id:
                        self._active_case_id = self._most_recent_active_locked()
            else:
                task.monitor_snapshot = monitor_snapshot
                task.payload = copy.deepcopy(payload or {})
                task.last_source = source
                task.updated_at = time.time()
                task.error = (
                    str(completion_error) or completion_error.__class__.__name__
                    if completion_error is not None
                    else None
                )
                task.status = (
                    "stale"
                    if completion_error is not None
                    else ("complete" if final else "ready")
                )

            if final:
                task.final_done = True
                # The final PNG has already consumed the full frame.  The
                # bounded JSON payload is sufficient for completed dashboards.
                task.monitor_snapshot = None
                task.finished.set()
            elif task.final_requested:
                task.status = "finalizing"
            self._condition.notify_all()

    def _most_recent_active_locked(self) -> str | None:
        for case_id in reversed(self._active_start_order):
            if case_id in self._active_case_ids:
                return case_id
        return None

    @staticmethod
    def _is_retryable_error(error: Exception) -> bool:
        if isinstance(
            error,
            (
                _RetryableSamplingError,
                _performance.SourceNotReadyError,
                _performance.MonitorDataError,
                _performance.PublishError,
                subprocess.TimeoutExpired,
                TimeoutError,
            ),
        ):
            return True
        if isinstance(error, _performance.VariableSelectionError):
            return False
        if isinstance(error, _performance.MonitorError):
            cause = error.__cause__
            return isinstance(cause, (subprocess.TimeoutExpired, TimeoutError)) or (
                "timed out" in str(error).casefold()
            )
        return False

    @staticmethod
    def _source_is_ready(source: Path, not_before_ns: int | None) -> bool:
        try:
            if source.suffix.lower() == ".dir":
                if not source.is_dir():
                    return False
                if not_before_ns is None:
                    return True
                for root, directory_names, file_names in os.walk(source):
                    root_path = Path(root)
                    for name in (*directory_names, *file_names):
                        try:
                            if (root_path / name).stat().st_mtime_ns >= not_before_ns:
                                return True
                        except OSError:
                            continue
                return False

            if not source.is_file():
                return False
            return not_before_ns is None or source.stat().st_mtime_ns >= not_before_ns
        except OSError:
            return False

    def _snapshot_locked(self, task: _SamplingTask) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": task.status,
            "source": str(task.last_source or task.live_source),
            "csv_path": str(task.output_csv),
            "png_path": str(task.output_png),
            "updated_at": task.updated_at,
            "row_count": 0,
            "sampled_count": 0,
            "x": copy.deepcopy(_EMPTY_X),
            "series": [],
            "error": task.error,
        }
        payload.update(copy.deepcopy(task.payload))
        payload.update(
            {
                "status": task.status,
                "source": str(task.last_source or task.live_source),
                "csv_path": str(task.output_csv),
                "png_path": str(task.output_png),
                "updated_at": task.updated_at,
                "error": task.error,
                "csv_published": task.csv_published,
                "png_published": task.png_published,
            }
        )
        if "sampled_count" not in task.payload:
            payload["sampled_count"] = payload.get("row_count", 0)
        return payload

    @staticmethod
    def _unknown_snapshot(case_id: str) -> dict[str, Any]:
        return {
            "status": "error",
            "source": None,
            "csv_path": None,
            "png_path": None,
            "updated_at": None,
            "row_count": 0,
            "sampled_count": 0,
            "x": copy.deepcopy(_EMPTY_X),
            "series": [],
            "error": f"performance case is not registered: {case_id}",
            "csv_published": False,
            "png_published": False,
        }


class _RetryableSamplingError(RuntimeError):
    """Internal marker for a source that may become available on a later poll."""
