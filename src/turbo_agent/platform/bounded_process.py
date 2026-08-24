"""Bounded shell-free process execution without anonymous output pipes."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import Mapping

from .process import CommandResult, CommandSpec


class ProcessTreeCleanupError(RuntimeError):
    """Raised when a timed-out process tree cannot be confirmed stopped."""


class ProcessTreeLockTimeout(RuntimeError):
    """Raised when a shared process deadline expires before launch."""


def _bounded_diagnostic(path: Path, limit_bytes: int) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            length = stream.tell()
            stream.seek(max(0, length - limit_bytes))
            payload = stream.read(limit_bytes)
    except OSError:
        return ""
    return payload.decode("utf-8", errors="replace")


def _missing_outputs(spec: CommandSpec) -> tuple[Path, ...]:
    base = Path.cwd() if spec.cwd is None else Path(spec.cwd)
    resolved = (path if path.is_absolute() else base / path for path in spec.expected_outputs)
    return tuple(path.resolve() for path in resolved if not path.exists())


class BoundedProcessTreeRunner:
    """Run one command under a shared deadline and terminate its tree on timeout."""

    def __init__(
        self,
        *,
        base_env: Mapping[str, str] | None = None,
        shared_lock: threading.Lock,
        diagnostic_prefix: str,
        diagnostic_limit_bytes: int = 16 * 1024,
        tree_kill_timeout_seconds: float = 10.0,
    ) -> None:
        if diagnostic_limit_bytes < 1:
            raise ValueError("diagnostic_limit_bytes must be positive")
        if tree_kill_timeout_seconds <= 0:
            raise ValueError("tree_kill_timeout_seconds must be positive")
        self.base_env = dict(os.environ)
        if base_env:
            self.base_env.update(base_env)
        self.shared_lock = shared_lock
        self.diagnostic_prefix = str(diagnostic_prefix)
        self.diagnostic_limit_bytes = int(diagnostic_limit_bytes)
        self.tree_kill_timeout_seconds = float(tree_kill_timeout_seconds)

    def _terminate_process_tree(self, process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            raise ProcessTreeCleanupError(
                "launcher exited before its process tree could be terminated"
            )
        if os.name == "nt":
            try:
                completed = subprocess.run(
                    [
                        "taskkill.exe",
                        "/PID",
                        str(process.pid),
                        "/T",
                        "/F",
                    ],
                    check=False,
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=self.tree_kill_timeout_seconds,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ProcessTreeCleanupError("could not terminate timed-out process tree") from exc
            if completed.returncode != 0:
                raise ProcessTreeCleanupError(
                    "timed-out process tree termination was not confirmed"
                )
            try:
                process.wait(timeout=self.tree_kill_timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                raise ProcessTreeCleanupError(
                    "launcher remained alive after process tree termination"
                ) from exc
            return

        process.terminate()
        try:
            process.wait(timeout=self.tree_kill_timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=self.tree_kill_timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                raise ProcessTreeCleanupError("process could not be terminated") from exc

    def run(self, spec: CommandSpec) -> CommandResult:
        if spec.capture_output:
            raise ValueError("BoundedProcessTreeRunner requires capture_output=False")
        if spec.input_text is not None:
            raise ValueError("BoundedProcessTreeRunner does not accept input_text")

        argv = tuple(spec.argv)
        if spec.dry_run:
            result = CommandResult(
                argv=argv,
                returncode=None,
                stdout="",
                stderr="",
                duration_seconds=0.0,
                dry_run=True,
            )
            return result.check_returncode() if spec.check else result

        environment = dict(self.base_env)
        if spec.env:
            environment.update(spec.env)

        started_at = time.perf_counter()
        deadline = None if spec.timeout is None else time.monotonic() + float(spec.timeout)
        if deadline is None:
            acquired = self.shared_lock.acquire()
        else:
            acquired = self.shared_lock.acquire(timeout=max(0.0, deadline - time.monotonic()))
        if not acquired:
            raise ProcessTreeLockTimeout

        try:
            with tempfile.TemporaryDirectory(
                prefix=self.diagnostic_prefix,
                ignore_cleanup_errors=True,
            ) as diagnostic_directory:
                stdout_path = Path(diagnostic_directory) / "stdout.log"
                stderr_path = Path(diagnostic_directory) / "stderr.log"
                timed_out = False
                terminated = False
                returncode: int | None = None
                launch_error: str | None = None
                creationflags = int(spec.creationflags)
                if os.name == "nt":
                    creationflags |= int(getattr(subprocess, "CREATE_NO_WINDOW", 0))

                try:
                    with (
                        stdout_path.open("wb") as stdout_stream,
                        stderr_path.open("wb") as stderr_stream,
                    ):
                        process = subprocess.Popen(
                            argv,
                            cwd=None if spec.cwd is None else os.fspath(spec.cwd),
                            env=environment,
                            shell=False,
                            stdin=subprocess.DEVNULL,
                            stdout=stdout_stream,
                            stderr=stderr_stream,
                            creationflags=creationflags,
                        )
                        remaining = (
                            None if deadline is None else max(0.001, deadline - time.monotonic())
                        )
                        try:
                            returncode = process.wait(timeout=remaining)
                        except subprocess.TimeoutExpired:
                            timed_out = True
                            self._terminate_process_tree(process)
                            terminated = True
                except OSError as exc:
                    launch_error = str(exc)

                stdout = _bounded_diagnostic(
                    stdout_path,
                    self.diagnostic_limit_bytes,
                )
                stderr = _bounded_diagnostic(
                    stderr_path,
                    self.diagnostic_limit_bytes,
                )
                result = CommandResult(
                    argv=argv,
                    returncode=None if timed_out else returncode,
                    stdout=stdout,
                    stderr=stderr,
                    duration_seconds=time.perf_counter() - started_at,
                    timed_out=timed_out,
                    terminated=terminated,
                    launch_error=launch_error,
                    missing_outputs=(
                        ()
                        if timed_out or terminated or launch_error is not None
                        else _missing_outputs(spec)
                    ),
                )
                return result.check_returncode() if spec.check else result
        finally:
            self.shared_lock.release()


__all__ = [
    "BoundedProcessTreeRunner",
    "ProcessTreeCleanupError",
    "ProcessTreeLockTimeout",
]
