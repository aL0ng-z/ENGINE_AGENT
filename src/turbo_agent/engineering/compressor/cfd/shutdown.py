"""Shared bounded shutdown policy for active CFX commands."""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import time
from typing import Any, Callable, Literal

STOP_CONFIRM_TIMEOUT_SECONDS = 60.0
_POLL_INTERVAL_SECONDS = 0.1
SolverDirectoryFingerprint = tuple[
    int,
    tuple[tuple[str, bool, int, int], ...],
]


@dataclass(frozen=True, slots=True)
class CfxShutdownResult:
    """Confirmed graceful, automatic forced, natural, or failed shutdown."""

    mode: Literal["normal", "graceful", "forced", "error"]
    command_result: Any | None = None
    native_stop_result: Any | None = None
    native_stop_succeeded: bool = False
    native_stop_attempted: bool = False
    error: str | None = None

    @property
    def stopped(self) -> bool:
        return self.mode in {"graceful", "forced"}


def capture_solver_directory_fingerprint(
    directory: str | os.PathLike[str],
) -> SolverDirectoryFingerprint | None:
    """Capture metadata that distinguishes a stale ``.dir`` from this run."""

    root = Path(directory)
    try:
        if not root.is_dir():
            return None
        root_mtime_ns = root.stat().st_mtime_ns
    except OSError:
        return None

    entries: list[tuple[str, bool, int, int]] = []
    try:
        for current_root, directory_names, file_names in os.walk(root):
            directory_names.sort()
            file_names.sort()
            current = Path(current_root)
            directory_name_set = set(directory_names)
            for name in [*directory_names, *file_names]:
                candidate = current / name
                is_directory = name in directory_name_set
                try:
                    stat = candidate.stat()
                except OSError:
                    continue
                entries.append(
                    (
                        candidate.relative_to(root).as_posix(),
                        is_directory,
                        int(stat.st_size),
                        int(stat.st_mtime_ns),
                    )
                )
    except OSError:
        return None
    return root_mtime_ns, tuple(entries)


def solver_directory_is_ready_for_run(
    directory: str | os.PathLike[str],
    *,
    before: SolverDirectoryFingerprint | None,
) -> bool:
    """Require a pre-existing solver directory to change after process start."""

    current = capture_solver_directory_fingerprint(directory)
    return current is not None and (before is None or current != before)


def _command_running(running_command: Any) -> tuple[bool | None, str | None]:
    try:
        return bool(running_command.running), None
    except Exception as exc:
        return None, f"无法确认求解器运行状态: {exc}"


def _native_stop_failure(result: Any) -> str:
    if bool(getattr(result, "timed_out", False)):
        return "cfx5stop 超时"
    launch_error = getattr(result, "launch_error", None)
    if launch_error:
        return f"cfx5stop 启动失败: {launch_error}"
    returncode = getattr(result, "returncode", None)
    return f"cfx5stop 返回非零状态: {returncode}"


def _cleanup_native_stop(native_command: Any | None) -> str | None:
    if native_command is None:
        return None
    running, error = _command_running(native_command)
    if error is not None:
        return f"无法确认 cfx5stop 运行状态: {error}"
    if not running:
        return None
    try:
        native_command.terminate_tree()
    except Exception as exc:
        running, _ = _command_running(native_command)
        if running is False:
            return None
        return f"清理 cfx5stop 进程树失败: {exc}"
    return None


def force_cfx_process(
    running_command: Any,
    *,
    native_stop_succeeded: bool = False,
) -> CfxShutdownResult:
    """Terminate the complete CFX process tree after the confirmation deadline."""

    running, error = _command_running(running_command)
    if error is not None:
        return CfxShutdownResult(
            mode="error",
            native_stop_succeeded=native_stop_succeeded,
            error=error,
        )
    if not running:
        return CfxShutdownResult(
            mode="graceful" if native_stop_succeeded else "normal",
            command_result=running_command.result(),
            native_stop_succeeded=native_stop_succeeded,
        )
    try:
        command_result = running_command.terminate_tree()
    except Exception as exc:
        running, _state_error = _command_running(running_command)
        if running is False:
            return CfxShutdownResult(
                mode="graceful" if native_stop_succeeded else "normal",
                command_result=running_command.result(),
                native_stop_succeeded=native_stop_succeeded,
            )
        return CfxShutdownResult(
            mode="error",
            native_stop_succeeded=native_stop_succeeded,
            error=f"强制终止完整进程树失败: {exc}",
        )

    running, error = _command_running(running_command)
    if error is not None:
        return CfxShutdownResult(
            mode="error",
            command_result=command_result,
            native_stop_succeeded=native_stop_succeeded,
            error=f"强制终止后{error}",
        )
    if running:
        return CfxShutdownResult(
            mode="error",
            command_result=command_result,
            native_stop_succeeded=native_stop_succeeded,
            error="强制终止后仍无法确认求解器退出",
        )
    if getattr(command_result, "terminated", None) is False:
        return CfxShutdownResult(
            mode="graceful" if native_stop_succeeded else "normal",
            command_result=command_result,
            native_stop_succeeded=native_stop_succeeded,
        )
    return CfxShutdownResult(
        mode="forced",
        command_result=command_result,
        native_stop_succeeded=native_stop_succeeded,
    )


def stop_cfx_process(
    running_command: Any,
    start_native_stop: Callable[[], Any | None],
    *,
    requested_at: float | None = None,
    confirm_timeout_seconds: float = STOP_CONFIRM_TIMEOUT_SECONDS,
    on_state: Callable[[str, str | None], None] | None = None,
) -> CfxShutdownResult:
    """Try native CFX shutdown, then force once the single deadline expires.

    ``start_native_stop`` returns ``None`` while the solver ``.dir`` is not
    ready. Once it returns a process handle, the native stop command is never
    started again. The confirmation deadline is anchored to the first user
    request and includes directory readiness, native command execution, and
    solver result flushing.
    """

    timeout = float(confirm_timeout_seconds)
    if not math.isfinite(timeout) or timeout < 1.0:
        raise ValueError("confirm_timeout_seconds must be finite and at least 1 second")

    started_at = time.monotonic() if requested_at is None else float(requested_at)
    deadline = started_at + timeout
    native_command: Any | None = None
    native_stop_result: Any | None = None
    native_stop_succeeded = False
    native_stop_attempted = False
    native_result_collected = False
    native_signal_reported = False
    native_error: str | None = None
    if on_state is not None:
        on_state("graceful_signal_pending", None)

    while True:
        native_running: bool | None = None
        if native_command is not None and not native_result_collected:
            native_running, native_state_error = _command_running(native_command)
            if native_state_error is not None:
                native_result_collected = True
                native_error = native_state_error
                if on_state is not None:
                    on_state("graceful_stopping", native_error)
        if (
            native_command is not None
            and not native_result_collected
            and native_running is False
        ):
            native_result_collected = True
            try:
                native_stop_result = native_command.result()
            except Exception as exc:
                native_error = f"cfx5stop 结果读取失败: {exc}"
            else:
                native_stop_succeeded = bool(
                    getattr(native_stop_result, "succeeded", False)
                )
                if not native_stop_succeeded:
                    native_error = _native_stop_failure(native_stop_result)
            if on_state is not None:
                if native_stop_succeeded and not native_signal_reported:
                    on_state("graceful_stopping", None)
                    native_signal_reported = True
                elif not native_stop_succeeded:
                    on_state("graceful_stopping", native_error)

        running, state_error = _command_running(running_command)
        if state_error is not None:
            cleanup_error = _cleanup_native_stop(native_command)
            return CfxShutdownResult(
                mode="error",
                native_stop_result=native_stop_result,
                native_stop_succeeded=native_stop_succeeded,
                native_stop_attempted=native_stop_attempted,
                error=cleanup_error or state_error,
            )
        if not running:
            cleanup_error = _cleanup_native_stop(native_command)
            return CfxShutdownResult(
                mode="graceful" if native_stop_succeeded else "normal",
                command_result=running_command.result(),
                native_stop_result=native_stop_result,
                native_stop_succeeded=native_stop_succeeded,
                native_stop_attempted=native_stop_attempted,
                error=cleanup_error or native_error,
            )

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            forced = force_cfx_process(
                running_command,
                native_stop_succeeded=native_stop_succeeded,
            )
            cleanup_error = _cleanup_native_stop(native_command)
            return CfxShutdownResult(
                mode=forced.mode,
                command_result=forced.command_result,
                native_stop_result=native_stop_result,
                native_stop_succeeded=native_stop_succeeded,
                native_stop_attempted=native_stop_attempted,
                error=forced.error or cleanup_error or native_error,
            )

        if not native_stop_attempted:
            try:
                candidate = start_native_stop()
            except Exception as exc:
                native_stop_attempted = True
                native_error = f"cfx5stop 异常: {exc}"
                if on_state is not None:
                    on_state("graceful_stopping", native_error)
            else:
                if candidate is not None:
                    native_command = candidate
                    native_stop_attempted = True
                    candidate_running, _candidate_error = _command_running(candidate)
                    if candidate_running and on_state is not None:
                        on_state("graceful_stopping", None)
                        native_signal_reported = True

        time.sleep(min(_POLL_INTERVAL_SECONDS, max(0.0, remaining)))


__all__ = [
    "CfxShutdownResult",
    "SolverDirectoryFingerprint",
    "STOP_CONFIRM_TIMEOUT_SECONDS",
    "capture_solver_directory_fingerprint",
    "force_cfx_process",
    "solver_directory_is_ready_for_run",
    "stop_cfx_process",
]
