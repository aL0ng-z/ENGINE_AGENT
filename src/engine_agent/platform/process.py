"""Safe, deterministic external command execution."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import subprocess
import threading
import time
import math
import queue
from typing import Callable, Mapping, Sequence


def _stringify_output(value: str | bytes | None, encoding: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(encoding, errors="replace")
    return value


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """A shell-free external command description."""

    argv: Sequence[str | os.PathLike[str]]
    cwd: str | os.PathLike[str] | None = None
    env: Mapping[str, str] | None = None
    timeout: float | None = None
    dry_run: bool = False
    check: bool = False
    capture_output: bool = True
    discard_output: bool = False
    input_text: str | None = None
    encoding: str = "utf-8"
    creationflags: int = 0
    expected_outputs: Sequence[str | os.PathLike[str]] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if isinstance(self.argv, (str, bytes, os.PathLike)):
            raise TypeError(
                "CommandSpec.argv must be a sequence of arguments, not a command string"
            )
        argv = tuple(os.fspath(argument) for argument in self.argv)
        if not argv or any(not argument for argument in argv):
            raise ValueError("CommandSpec.argv must contain at least one non-empty argument")
        if self.timeout is not None and self.timeout <= 0:
            raise ValueError("CommandSpec.timeout must be greater than zero")
        if self.capture_output and self.discard_output:
            raise ValueError("capture_output and discard_output cannot both be enabled")
        object.__setattr__(self, "argv", argv)
        object.__setattr__(
            self,
            "cwd",
            None if self.cwd is None else Path(self.cwd).expanduser().resolve(),
        )
        object.__setattr__(
            self,
            "env",
            None if self.env is None else dict(self.env),
        )
        object.__setattr__(
            self,
            "expected_outputs",
            tuple(Path(path) for path in self.expected_outputs),
        )


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Structured command outcome; no return code is invented for launch failures."""

    argv: tuple[str, ...]
    returncode: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False
    dry_run: bool = False
    terminated: bool = False
    launch_error: str | None = None
    missing_outputs: tuple[Path, ...] = ()

    @property
    def succeeded(self) -> bool:
        return self.dry_run or (
            not self.timed_out
            and not self.terminated
            and self.launch_error is None
            and self.returncode == 0
            and not self.missing_outputs
        )

    @property
    def failed(self) -> bool:
        return not self.succeeded

    def check_returncode(self) -> "CommandResult":
        if self.failed:
            raise CommandExecutionError(self)
        return self


class CommandExecutionError(RuntimeError):
    """Raised when ``check=True`` is used and a command does not succeed."""

    def __init__(self, result: CommandResult):
        self.result = result
        if result.timed_out:
            detail = "timed out"
        elif result.launch_error:
            detail = f"could not start: {result.launch_error}"
        elif result.missing_outputs:
            detail = "did not create expected output(s): " + ", ".join(
                str(path) for path in result.missing_outputs
            )
        else:
            detail = f"returned exit code {result.returncode}"
        super().__init__(f"Command {result.argv[0]!r} {detail}")


class RunningCommand:
    """A shell-free process handle with deterministic result collection.

    The handle deliberately exposes only lifecycle operations needed by
    cancellable engineering adapters. Callers cannot mutate the underlying
    ``Popen`` object or bypass timeout/artifact validation.
    """

    def __init__(
        self,
        *,
        spec: CommandSpec,
        process: subprocess.Popen[str] | None,
        started_at: float,
        missing_outputs: Callable[[CommandSpec], tuple[Path, ...]],
        dry_run: bool = False,
        launch_error: str | None = None,
    ) -> None:
        self.spec = spec
        self._process = process
        self._started_at = started_at
        self._missing_outputs = missing_outputs
        self._dry_run = dry_run
        self._launch_error = launch_error
        self._result: CommandResult | None = None
        self._stdout = ""
        self._stderr = ""
        self._communicated = False
        self._input_sent = False
        self._lock = threading.RLock()

    @property
    def elapsed_seconds(self) -> float:
        return max(0.0, time.perf_counter() - self._started_at)

    @property
    def running(self) -> bool:
        return (
            self._result is None
            and not self._dry_run
            and self._launch_error is None
            and self._process is not None
            and self._process.poll() is None
        )

    @property
    def timed_out(self) -> bool:
        return (
            self.running
            and self.spec.timeout is not None
            and self.elapsed_seconds >= self.spec.timeout
        )

    @property
    def returncode(self) -> int | None:
        if self._result is not None:
            return self._result.returncode
        if self._dry_run:
            return None
        if self._process is None:
            return None
        return self._process.poll()

    def poll(self) -> int | None:
        """Return the current exit code, or ``None`` while still running."""

        if self._dry_run:
            return 0
        return self.returncode

    def _checked(self, result: CommandResult) -> CommandResult:
        return result.check_returncode() if self.spec.check else result

    def _collect_output(self) -> tuple[str, str]:
        if self._process is None:
            return "", ""
        if self._communicated:
            return self._stdout, self._stderr
        if not self.spec.capture_output and self.spec.input_text is None:
            return "", ""
        input_text = None if self._input_sent else self.spec.input_text
        self._input_sent = self._input_sent or input_text is not None
        stdout, stderr = self._process.communicate(input=input_text)
        self._stdout = stdout or ""
        self._stderr = stderr or ""
        self._communicated = True
        return self._stdout, self._stderr

    def _complete(
        self,
        *,
        timed_out: bool = False,
        terminated: bool = False,
        returncode: int | None = None,
    ) -> CommandResult:
        with self._lock:
            if self._result is not None:
                return self._checked(self._result)
            if self._dry_run:
                self._result = CommandResult(
                    argv=tuple(self.spec.argv),
                    returncode=None,
                    stdout="",
                    stderr="",
                    duration_seconds=0.0,
                    dry_run=True,
                )
                return self._checked(self._result)
            if self._launch_error is not None:
                self._result = CommandResult(
                    argv=tuple(self.spec.argv),
                    returncode=None,
                    stdout="",
                    stderr="",
                    duration_seconds=self.elapsed_seconds,
                    launch_error=self._launch_error,
                )
                return self._checked(self._result)
            if self._process is None or self._process.poll() is None:
                raise RuntimeError("Command is still running")

            stdout, stderr = self._collect_output()
            self._result = CommandResult(
                argv=tuple(self.spec.argv),
                returncode=(
                    None
                    if timed_out
                    else self._process.returncode if returncode is None else returncode
                ),
                stdout=stdout,
                stderr=stderr,
                duration_seconds=self.elapsed_seconds,
                timed_out=timed_out,
                terminated=terminated,
                missing_outputs=(
                    () if timed_out or terminated else self._missing_outputs(self.spec)
                ),
            )
            return self._checked(self._result)

    def result(self) -> CommandResult:
        """Collect a completed command or raise if it is still running."""

        return self._complete()

    def wait(self, timeout: float | None = None) -> CommandResult:
        """Wait for completion, terminating safely if the deadline expires."""

        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        if self._result is not None or self._dry_run or self._launch_error is not None:
            return self._complete()
        if self._process is None:
            return self._complete()

        effective_timeout = timeout
        if effective_timeout is None and self.spec.timeout is not None:
            effective_timeout = max(0.0, self.spec.timeout - self.elapsed_seconds)
        try:
            if self.spec.capture_output or self.spec.input_text is not None:
                input_text = None if self._input_sent else self.spec.input_text
                self._input_sent = self._input_sent or input_text is not None
                stdout, stderr = self._process.communicate(
                    input=input_text,
                    timeout=effective_timeout,
                )
                self._stdout = stdout or ""
                self._stderr = stderr or ""
                self._communicated = True
            else:
                self._process.wait(timeout=effective_timeout)
        except subprocess.TimeoutExpired:
            self._terminate_process(grace_seconds=5.0)
            self._collect_output()
            return self._complete(timed_out=True, terminated=True, returncode=None)
        return self._complete()

    def _terminate_process(self, *, grace_seconds: float) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        self._process.terminate()
        try:
            self._process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()

    def terminate(self, *, grace_seconds: float = 5.0) -> CommandResult:
        """Terminate, escalate to kill after *grace_seconds*, and collect."""

        if grace_seconds <= 0:
            raise ValueError("grace_seconds must be greater than zero")
        if self._result is not None or self._dry_run or self._launch_error is not None:
            return self._complete()
        was_running = self.running
        self._terminate_process(grace_seconds=grace_seconds)
        return self._complete(terminated=was_running)

    def terminate_tree(
        self, *, timeout_seconds: float = 10.0, timed_out: bool = False
    ) -> CommandResult:
        """Terminate the complete process tree and collect the launcher result.

        On Windows this deliberately invokes ``taskkill.exe /PID <pid> /T /F``
        without a shell. The existing :meth:`terminate` behavior remains
        unchanged for callers that only intend to stop the launcher process.
        ``timed_out`` preserves the timeout outcome when a polling caller has
        already observed its deadline before requesting tree termination.
        """

        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        if self._result is not None or self._dry_run or self._launch_error is not None:
            return self._complete()
        if self._process is None:
            return self._complete()

        with self._lock:
            was_running = self.running
            if not was_running:
                return self._complete()

            if os.name != "nt":
                self._terminate_process(grace_seconds=timeout_seconds)
                return self._complete(terminated=True, timed_out=timed_out)

            try:
                completed = subprocess.run(
                    [
                        "taskkill.exe",
                        "/PID",
                        str(self._process.pid),
                        "/T",
                        "/F",
                    ],
                    check=False,
                    shell=False,
                    capture_output=True,
                    text=True,
                    encoding=self.spec.encoding,
                    errors="replace",
                    timeout=timeout_seconds,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError(f"could not terminate process tree: {exc}") from exc

            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "").strip()
                raise RuntimeError(
                    "could not terminate process tree"
                    + (f": {detail}" if detail else f" (taskkill exit {completed.returncode})")
                )

            try:
                self._process.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("process tree termination was not confirmed") from exc
            return self._complete(terminated=True, timed_out=timed_out)

    def cancel(self, *, grace_seconds: float = 5.0) -> CommandResult:
        """Alias for ``terminate`` used by cancellation-aware adapters."""

        return self.terminate(grace_seconds=grace_seconds)


class CommandRunner:
    """Run commands without a shell and report timeout/exit/artifact state."""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        base_env: Mapping[str, str] | None = None,
    ) -> None:
        self.dry_run = dry_run
        # Preserve platform-critical variables (notably SystemRoot on Windows),
        # then apply caller defaults and per-command overrides deterministically.
        self.base_env = dict(os.environ)
        if base_env:
            self.base_env.update(base_env)

    def _missing_outputs(self, spec: CommandSpec) -> tuple[Path, ...]:
        base = Path.cwd() if spec.cwd is None else Path(spec.cwd)
        resolved = (path if path.is_absolute() else base / path for path in spec.expected_outputs)
        return tuple(path.resolve() for path in resolved if not path.exists())

    def run(self, spec: CommandSpec) -> CommandResult:
        effective_dry_run = self.dry_run or spec.dry_run
        argv = tuple(spec.argv)
        if effective_dry_run:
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

        started = time.perf_counter()
        try:
            completed = subprocess.run(
                argv,
                cwd=None if spec.cwd is None else os.fspath(spec.cwd),
                env=environment,
                timeout=spec.timeout,
                check=False,
                shell=False,
                capture_output=spec.capture_output,
                stdout=subprocess.DEVNULL if spec.discard_output else None,
                stderr=subprocess.DEVNULL if spec.discard_output else None,
                input=spec.input_text,
                text=True,
                encoding=spec.encoding,
                errors="replace",
                creationflags=spec.creationflags,
            )
            result = CommandResult(
                argv=argv,
                returncode=completed.returncode,
                stdout=completed.stdout or "",
                stderr=completed.stderr or "",
                duration_seconds=time.perf_counter() - started,
                missing_outputs=self._missing_outputs(spec),
            )
        except subprocess.TimeoutExpired as exc:
            result = CommandResult(
                argv=argv,
                returncode=None,
                stdout=_stringify_output(exc.stdout, spec.encoding),
                stderr=_stringify_output(exc.stderr, spec.encoding),
                duration_seconds=time.perf_counter() - started,
                timed_out=True,
            )
        except OSError as exc:
            result = CommandResult(
                argv=argv,
                returncode=None,
                stdout="",
                stderr="",
                duration_seconds=time.perf_counter() - started,
                launch_error=str(exc),
            )

        return result.check_returncode() if spec.check else result

    def start(self, spec: CommandSpec) -> RunningCommand:
        """Start a controlled shell-free command for polling/cancellation."""

        effective_dry_run = self.dry_run or spec.dry_run
        started = time.perf_counter()
        if effective_dry_run:
            return RunningCommand(
                spec=spec,
                process=None,
                started_at=started,
                missing_outputs=self._missing_outputs,
                dry_run=True,
            )

        environment = dict(self.base_env)
        if spec.env:
            environment.update(spec.env)
        try:
            process = subprocess.Popen(
                tuple(spec.argv),
                cwd=None if spec.cwd is None else os.fspath(spec.cwd),
                env=environment,
                shell=False,
                stdin=subprocess.PIPE if spec.input_text is not None else None,
                stdout=(
                    subprocess.PIPE
                    if spec.capture_output
                    else subprocess.DEVNULL if spec.discard_output else None
                ),
                stderr=(
                    subprocess.PIPE
                    if spec.capture_output
                    else subprocess.DEVNULL if spec.discard_output else None
                ),
                text=True,
                encoding=spec.encoding,
                errors="replace",
                creationflags=spec.creationflags,
            )
            return RunningCommand(
                spec=spec,
                process=process,
                started_at=started,
                missing_outputs=self._missing_outputs,
            )
        except OSError as exc:
            return RunningCommand(
                spec=spec,
                process=None,
                started_at=started,
                missing_outputs=self._missing_outputs,
                launch_error=str(exc),
            )


def iter_process_output(process, *, timeout_seconds, check_cancelled, terminate):
    """有界消费 stdout，并在同一 deadline 内等待进程结束。

    管道读取在单独线程进行；控制线程持续检查取消和超时，队列容量固定。
    调用方因日志写失败关闭迭代器时，也必须先结束进程再释放读取线程。
    """
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be finite and positive")
    events = queue.Queue(maxsize=128)
    stop = threading.Event()
    deadline = time.monotonic() + timeout_seconds

    def put(kind, value=None):
        while not stop.is_set():
            try:
                events.put((kind, value), timeout=0.05)
                return
            except queue.Full:
                pass

    def read():
        try:
            for line in process.stdout:
                if stop.is_set():
                    return
                put("line", line)
        except BaseException as exc:
            put("error", exc)
        finally:
            put("eof")

    def check():
        if check_cancelled is not None:
            check_cancelled()
        if time.monotonic() >= deadline:
            raise TimeoutError("process output/wait timeout")

    reader = threading.Thread(target=read, name="engine-agent-process-output", daemon=True)
    reader.start()
    completed = False
    try:
        while True:
            check()
            try:
                kind, value = events.get(timeout=min(0.05, max(0.001, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if kind == "eof":
                break
            if kind == "error":
                raise value
            yield value
        while process.poll() is None:
            check()
            stop.wait(0.02)
        check()
        process.wait(timeout=max(0.001, deadline - time.monotonic()))
        completed = True
    finally:
        try:
            if not completed and process.poll() is None:
                terminate(process)
        finally:
            stop.set()
            reader.join(timeout=1)


__all__ = [
    "iter_process_output",
    "CommandExecutionError",
    "CommandResult",
    "CommandRunner",
    "CommandSpec",
    "RunningCommand",
]
