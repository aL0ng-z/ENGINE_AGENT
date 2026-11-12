"""Shared external-process execution with durable logs and explicit timeouts."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
import time
from typing import Callable, Mapping, Sequence
from contextlib import nullcontext

TimeoutHandler = Callable[[subprocess.Popen[bytes]], None]


@dataclass(frozen=True)
class ExternalProcessResult:
    command: tuple[str, ...]
    returncode: int
    elapsed_seconds: float
    stdout_path: Path
    stderr_path: Path
    timed_out: bool


class ExternalProcessError(RuntimeError):
    def __init__(self, message: str, result: ExternalProcessResult):
        super().__init__(message)
        self.result = result


def run_external_process(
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
    on_poll: Callable[[], None] | None = None,
    start_lock=None,
    check_start: Callable[[], None] | None = None,
) -> ExternalProcessResult:
    """Run one executable without a shell and capture stdout/stderr to files."""

    program = Path(executable).expanduser().resolve()
    if not program.is_file():
        raise FileNotFoundError(f"external executable does not exist: {program}")
    if timeout_seconds <= 0.0:
        raise ValueError("timeout_seconds must be positive")
    if termination_grace_seconds < 0.0:
        raise ValueError("termination_grace_seconds must be nonnegative")
    cwd = Path(working_directory).expanduser().resolve()
    cwd.mkdir(parents=True, exist_ok=True)
    stdout = Path(stdout_path).expanduser().resolve()
    stderr = Path(stderr_path).expanduser().resolve()
    stdout.parent.mkdir(parents=True, exist_ok=True)
    stderr.parent.mkdir(parents=True, exist_ok=True)
    command = (str(program), *(str(argument) for argument in arguments))
    process_environment = os.environ.copy()
    if environment is not None:
        process_environment.update(environment)

    start = time.monotonic()
    timed_out = False
    with stdout.open("wb") as stdout_handle, stderr.open("wb") as stderr_handle:
        with start_lock if start_lock is not None else nullcontext():
            if check_start is not None:
                check_start()
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=process_environment,
                stdin=subprocess.DEVNULL,
                stdout=stdout_handle,
                stderr=stderr_handle,
                shell=False,
                creationflags=(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
                ),
                start_new_session=os.name != "nt",
            )
        try:
            if on_poll is None:
                returncode = process.wait(timeout=timeout_seconds)
            else:
                deadline = time.monotonic() + timeout_seconds
                while True:
                    on_poll()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout_seconds)
                    try:
                        returncode = process.wait(timeout=min(0.2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
        except subprocess.TimeoutExpired:
            timed_out = True
            handler_invoked = False
            if timeout_handler is not None:
                try:
                    timeout_handler(process)
                    handler_invoked = True
                except Exception:
                    # Timeout cleanup is best effort. The process is still terminated
                    # below, and the original timeout remains the authoritative error.
                    pass
            if handler_invoked and process.poll() is None and termination_grace_seconds > 0.0:
                try:
                    returncode = process.wait(timeout=termination_grace_seconds)
                except subprocess.TimeoutExpired:
                    pass
            if process.poll() is None:
                returncode = _terminate_process_tree(
                    process,
                    grace_seconds=termination_grace_seconds,
                    cleanup_log=stderr_handle,
                )
            else:
                returncode = int(process.returncode)
    result = ExternalProcessResult(
        command=command,
        returncode=returncode,
        elapsed_seconds=time.monotonic() - start,
        stdout_path=stdout,
        stderr_path=stderr,
        timed_out=timed_out,
    )
    if timed_out:
        raise ExternalProcessError(
            f"external process timed out after {timeout_seconds:g} s: {program.name}",
            result,
        )
    if returncode != 0:
        raise ExternalProcessError(
            f"external process exited with code {returncode}: {program.name}",
            result,
        )
    return result


def _terminate_process_tree(
    process: subprocess.Popen[bytes],
    *,
    grace_seconds: float,
    cleanup_log,
) -> int:
    """Terminate a timed-out process and every descendant without a shell."""

    if os.name == "nt":
        try:
            subprocess.run(
                ("taskkill.exe", "/PID", str(process.pid), "/T", "/F"),
                stdin=subprocess.DEVNULL,
                stdout=cleanup_log,
                stderr=cleanup_log,
                shell=False,
                timeout=max(grace_seconds, 5.0),
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        if process.poll() is None and grace_seconds > 0.0:
            try:
                return process.wait(timeout=grace_seconds)
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    if process.poll() is None:
        try:
            process.terminate()
            return process.wait(timeout=max(grace_seconds, 1.0))
        except subprocess.TimeoutExpired:
            process.kill()
    return process.wait()


def resolve_configured_executable(
    variable_name: str,
    *,
    explicit_path: str | Path | None = None,
    env_file: str | Path | None = None,
) -> Path:
    """Resolve an executable from an explicit path or one designated .env file."""

    raw = str(explicit_path) if explicit_path is not None else None
    if not raw and env_file is not None:
        env_path = Path(env_file).expanduser().resolve()
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8-sig").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                name, value = stripped.split("=", 1)
                if name.strip() == variable_name:
                    raw = value.strip().strip('"').strip("'")
                    break
    if not raw:
        raise ValueError(
            f"{variable_name} is not configured; pass an explicit path or define it in the designated .env file"
        )
    executable = Path(raw).expanduser().resolve()
    if not executable.is_file():
        raise FileNotFoundError(f"{variable_name} executable does not exist: {executable}")
    return executable
