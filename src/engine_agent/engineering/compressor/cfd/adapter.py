"""One shell-free execution policy for CFX batch tools."""

from __future__ import annotations

from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterable, Sequence

from engine_agent.platform import (
    CommandResult,
    CommandRunner,
    CommandSpec,
    RunningCommand,
)

_CFX_BATCH_FAILURE_MARKERS = (
    re.compile(r"failed due to the following errors:", re.IGNORECASE),
    re.compile(r"^\s*--\s*ERROR\s*--\s*$", re.IGNORECASE | re.MULTILINE),
)

_CFX_SOLVE_FATAL_PATTERNS = (
    re.compile(
        r"forrtl:\s*severe\s*\(\d+\):\s*[^,\r\n]+",
        re.IGNORECASE,
    ),
    re.compile(
        r"The ANSYS CFX [^\r\n|]+? exited with return code \d+\.",
        re.IGNORECASE,
    ),
)


def _cfx_batch_error_detail(result: CommandResult, *, limit: int = 8000) -> str:
    """Return a CFX batch semantic error even when the process exits with code zero."""

    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    starts = [
        match.start()
        for marker in _CFX_BATCH_FAILURE_MARKERS
        if (match := marker.search(output)) is not None
    ]
    if not starts:
        return ""
    detail = output[min(starts) :].strip()
    if len(detail) <= limit:
        return detail
    return detail[:limit].rstrip() + "\n... [CFX batch error output truncated]"


def cfx_pre_error_detail(result: CommandResult, *, limit: int = 8000) -> str:
    """Return a CFX-Pre semantic error even when the process exits with code zero."""

    return _cfx_batch_error_detail(result, limit=limit)


def cfx_post_error_detail(result: CommandResult, *, limit: int = 8000) -> str:
    """Return a CFX-Post semantic error even when the process exits with code zero."""

    return _cfx_batch_error_detail(result, limit=limit)


def cfx_solve_error_detail(
    output_file: str | os.PathLike[str],
    *,
    tail_bytes: int = 128 * 1024,
) -> str:
    """Extract a bounded, path-free fatal diagnostic from a CFX ``.out`` file."""

    if tail_bytes < 1:
        raise ValueError("tail_bytes must be positive")
    path = Path(output_file)
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            length = stream.tell()
            stream.seek(max(0, length - tail_bytes))
            text = stream.read(tail_bytes).decode("utf-8", errors="replace")
    except OSError:
        return ""

    matches: list[tuple[int, str]] = []
    for pattern in _CFX_SOLVE_FATAL_PATTERNS:
        for match in pattern.finditer(text):
            detail = " ".join(match.group(0).split())
            matches.append((match.start(), detail))

    details: list[str] = []
    for _, detail in sorted(matches):
        if detail not in details:
            details.append(detail)
    return "; ".join(details)


@dataclass(frozen=True, slots=True)
class CfxCommandFactory:
    """Build command specifications without starting external software."""

    timeout_seconds: float | None = 300.0

    def pre(
        self,
        executable: str | os.PathLike[str],
        script: str | os.PathLike[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
    ) -> CommandSpec:
        """Build the CFX-Pre 21.2 batch-session invocation."""

        return CommandSpec(
            [executable, "-batch", script],
            cwd=cwd,
            env=env,
            timeout=self.timeout_seconds,
            expected_outputs=expected_outputs,
        )

    def batch(
        self,
        executable: str | os.PathLike[str],
        script: str | os.PathLike[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
    ) -> CommandSpec:
        return CommandSpec(
            [executable, "-batch", script],
            cwd=cwd,
            env=env,
            timeout=self.timeout_seconds,
            expected_outputs=expected_outputs,
        )

    def stop(
        self,
        executable: str | os.PathLike[str],
        solver_directory: str | os.PathLike[str],
        *,
        env: dict[str, str] | None = None,
    ) -> CommandSpec:
        creationflags = subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
        return CommandSpec(
            [executable, "-directory", solver_directory],
            timeout=self.timeout_seconds,
            creationflags=creationflags,
            env=env,
            capture_output=False,
        )

    def solve(
        self,
        executable: str | os.PathLike[str],
        definition_file: str | os.PathLike[str],
        *,
        partitions: int,
        start_method: str = "Intel MPI Local Parallel",
        extra_arguments: Iterable[str] = (),
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
    ) -> CommandSpec:
        if isinstance(partitions, bool) or partitions < 1:
            raise ValueError("partitions must be a positive integer")
        return CommandSpec(
            [
                executable,
                "-def",
                definition_file,
                "-start-method",
                start_method,
                "-par-dist",
                str(partitions),
                *extra_arguments,
            ],
            cwd=cwd,
            env=env,
            timeout=self.timeout_seconds,
            expected_outputs=expected_outputs,
        )

    def solve_case(
        self,
        executable: str | os.PathLike[str],
        definition_file: str | os.PathLike[str],
        *,
        partitions: int,
        output_directory: str | os.PathLike[str],
        fullname: str,
        start_method: str = "Intel MPI Local Parallel",
        batch: bool = True,
        ccl_file: str | os.PathLike[str] | None = None,
        initial_file: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
        capture_output: bool = True,
    ) -> CommandSpec:
        """Build the Windows batch invocation used by local engineering cases."""

        if isinstance(partitions, bool) or partitions < 1:
            raise ValueError("partitions must be a positive integer")
        if not fullname or Path(fullname).name != fullname:
            raise ValueError("fullname must be a non-empty base name")
        argv: list[str | os.PathLike[str]] = [
            executable,
            "-def",
            definition_file,
            "-single",
        ]
        if batch:
            argv.append("-batch")
        if ccl_file is not None:
            argv.extend(("-ccl", ccl_file))
        argv.extend(
            (
                "-start-method",
                start_method,
                "-partition",
                str(partitions),
                "-chdir",
                output_directory,
            )
        )
        if initial_file is not None:
            argv.extend(("-initial-file", initial_file))
        argv.extend(("-fullname", fullname))
        return CommandSpec(
            argv,
            cwd=output_directory,
            env=env,
            timeout=self.timeout_seconds,
            capture_output=capture_output,
            # The web server may run without inheritable console handles.
            # CFX still writes its full solver transcript to ``<fullname>.out``;
            # writable NUL handles keep its internal stdout/stderr duplication
            # valid without introducing PIPE back-pressure during long solves.
            discard_output=not capture_output,
            expected_outputs=expected_outputs,
        )


class CfxRunner:
    """Execute CFX command specs with consistent timeout and artifact checks."""

    def __init__(
        self,
        *,
        command_runner: CommandRunner | None = None,
        timeout_seconds: float | None = 300.0,
    ) -> None:
        self.command_runner = command_runner or CommandRunner()
        self.commands = CfxCommandFactory(timeout_seconds=timeout_seconds)

    @staticmethod
    def _with_check(spec: CommandSpec, check: bool) -> CommandSpec:
        return replace(spec, check=check) if check else spec

    def run_batch(
        self,
        executable: str | os.PathLike[str],
        script: str | os.PathLike[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
        check: bool = False,
    ) -> CommandResult:
        spec = self.commands.batch(
            executable,
            script,
            cwd=cwd,
            env=env,
            expected_outputs=expected_outputs,
        )
        return self.command_runner.run(self._with_check(spec, check))

    def run_pre(
        self,
        executable: str | os.PathLike[str],
        script: str | os.PathLike[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
        check: bool = False,
    ) -> CommandResult:
        spec = self.commands.pre(
            executable,
            script,
            cwd=cwd,
            env=env,
            expected_outputs=expected_outputs,
        )
        return self.command_runner.run(self._with_check(spec, check))

    def run_solve(
        self,
        executable: str | os.PathLike[str],
        definition_file: str | os.PathLike[str],
        *,
        partitions: int,
        start_method: str = "Intel MPI Local Parallel",
        extra_arguments: Iterable[str] = (),
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
        check: bool = False,
    ) -> CommandResult:
        spec = self.commands.solve(
            executable,
            definition_file,
            partitions=partitions,
            start_method=start_method,
            extra_arguments=extra_arguments,
            cwd=cwd,
            env=env,
            expected_outputs=expected_outputs,
        )
        return self.command_runner.run(self._with_check(spec, check))

    def run_solve_case(
        self,
        executable: str | os.PathLike[str],
        definition_file: str | os.PathLike[str],
        *,
        partitions: int,
        output_directory: str | os.PathLike[str],
        fullname: str,
        start_method: str = "Intel MPI Local Parallel",
        batch: bool = True,
        ccl_file: str | os.PathLike[str] | None = None,
        initial_file: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
        capture_output: bool = True,
        check: bool = False,
    ) -> CommandResult:
        spec = self.commands.solve_case(
            executable,
            definition_file,
            partitions=partitions,
            output_directory=output_directory,
            fullname=fullname,
            start_method=start_method,
            batch=batch,
            ccl_file=ccl_file,
            initial_file=initial_file,
            env=env,
            expected_outputs=expected_outputs,
            capture_output=capture_output,
        )
        return self.command_runner.run(self._with_check(spec, check))

    def start_solve_case(
        self,
        executable: str | os.PathLike[str],
        definition_file: str | os.PathLike[str],
        *,
        partitions: int,
        output_directory: str | os.PathLike[str],
        fullname: str,
        start_method: str = "Intel MPI Local Parallel",
        batch: bool = True,
        ccl_file: str | os.PathLike[str] | None = None,
        initial_file: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        expected_outputs: Sequence[str | os.PathLike[str]] = (),
        capture_output: bool = False,
        check: bool = False,
    ) -> RunningCommand:
        spec = self.commands.solve_case(
            executable,
            definition_file,
            partitions=partitions,
            output_directory=output_directory,
            fullname=fullname,
            start_method=start_method,
            batch=batch,
            ccl_file=ccl_file,
            initial_file=initial_file,
            env=env,
            expected_outputs=expected_outputs,
            capture_output=capture_output,
        )
        return self.command_runner.start(self._with_check(spec, check))

    def start_stop(
        self,
        executable: str | os.PathLike[str],
        solver_directory: str | os.PathLike[str],
        *,
        env: dict[str, str] | None = None,
        check: bool = False,
    ) -> RunningCommand:
        spec = self.commands.stop(executable, solver_directory, env=env)
        return self.command_runner.start(self._with_check(spec, check))

    def stop(
        self,
        executable: str | os.PathLike[str],
        solver_directory: str | os.PathLike[str],
        *,
        env: dict[str, str] | None = None,
        check: bool = False,
    ) -> CommandResult:
        return self.start_stop(
            executable,
            solver_directory,
            env=env,
            check=check,
        ).wait()
