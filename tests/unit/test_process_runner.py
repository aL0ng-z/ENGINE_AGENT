from pathlib import Path
import subprocess
import sys
import time

import pytest

from engine_agent.platform.process import (
    CommandExecutionError,
    CommandRunner,
    CommandSpec,
)


def test_runner_captures_stdout_stderr_and_return_code():
    result = CommandRunner().run(
        CommandSpec(
            [
                sys.executable,
                "-c",
                "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)",
            ]
        )
    )

    assert result.returncode == 3
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"
    assert result.failed
    assert not result.timed_out


def test_runner_reports_timeout_without_inventing_return_code():
    result = CommandRunner().run(
        CommandSpec(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            timeout=0.05,
        )
    )

    assert result.timed_out
    assert result.returncode is None
    assert result.failed
    assert result.duration_seconds < 2


def test_dry_run_never_launches_command_or_requires_expected_outputs(tmp_path):
    result = CommandRunner(dry_run=True).run(
        CommandSpec(
            [str(tmp_path / "does-not-exist")],
            expected_outputs=[tmp_path / "also-missing"],
        )
    )

    assert result.dry_run
    assert result.succeeded
    assert result.returncode is None
    assert result.missing_outputs == ()


def test_runner_merges_environment_and_uses_working_directory(tmp_path):
    result = CommandRunner(base_env={}).run(
        CommandSpec(
            [
                sys.executable,
                "-c",
                "import os; print(os.environ['RUNNER_VALUE']); print(os.getcwd())",
            ],
            cwd=tmp_path,
            env={"RUNNER_VALUE": "configured"},
        )
    )

    lines = result.stdout.strip().splitlines()
    assert result.succeeded
    assert lines[0] == "configured"
    assert Path(lines[1]).resolve() == tmp_path.resolve()


def test_missing_expected_output_marks_successful_process_as_failed(tmp_path):
    result = CommandRunner().run(
        CommandSpec(
            [sys.executable, "-c", "pass"],
            cwd=tmp_path,
            expected_outputs=["expected.res"],
        )
    )

    assert result.returncode == 0
    assert result.missing_outputs == ((tmp_path / "expected.res").resolve(),)
    assert result.failed


def test_check_raises_structured_execution_error():
    with pytest.raises(CommandExecutionError) as captured:
        CommandRunner().run(CommandSpec([sys.executable, "-c", "raise SystemExit(7)"], check=True))

    assert captured.value.result.returncode == 7


def test_launch_error_is_structured(tmp_path):
    result = CommandRunner().run(CommandSpec([tmp_path / "missing-executable"]))
    assert result.returncode is None
    assert result.launch_error
    assert result.failed


@pytest.mark.parametrize("timeout", [0, -1])
def test_command_spec_rejects_non_positive_timeout(timeout):
    with pytest.raises(ValueError, match="timeout"):
        CommandSpec([sys.executable], timeout=timeout)


def test_command_spec_rejects_shell_style_command_string():
    with pytest.raises(TypeError, match="sequence of arguments"):
        CommandSpec("python -c pass")


def test_command_spec_rejects_capture_and_discard_together():
    with pytest.raises(ValueError, match="cannot both be enabled"):
        CommandSpec([sys.executable], capture_output=True, discard_output=True)


def test_start_can_use_writable_devnull_handles_without_capturing_output():
    command = CommandRunner().start(
        CommandSpec(
            [
                sys.executable,
                "-c",
                "import sys; print('out'); print('err', file=sys.stderr)",
            ],
            capture_output=False,
            discard_output=True,
        )
    )

    result = command.wait()
    assert result.succeeded
    assert result.stdout == ""
    assert result.stderr == ""


def test_start_wait_preserves_env_cwd_and_validates_artifact(tmp_path):
    result_file = tmp_path / "created.res"
    command = CommandRunner(base_env={}).start(
        CommandSpec(
            [
                sys.executable,
                "-c",
                (
                    "import os, pathlib; "
                    "pathlib.Path('created.res').write_text(os.environ['VALUE']); "
                    "print(os.getcwd())"
                ),
            ],
            cwd=tmp_path,
            env={"VALUE": "runner"},
            expected_outputs=[result_file],
        )
    )

    result = command.wait()
    assert result.succeeded
    assert result_file.read_text(encoding="utf-8") == "runner"
    assert Path(result.stdout.strip()).resolve() == tmp_path.resolve()


def test_start_wait_timeout_terminates_without_inventing_returncode():
    command = CommandRunner().start(
        CommandSpec(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            timeout=0.05,
        )
    )

    result = command.wait()
    assert result.timed_out
    assert result.terminated
    assert result.returncode is None
    assert result.failed
    assert not command.running


def test_running_command_can_be_cancelled_explicitly():
    command = CommandRunner().start(
        CommandSpec([sys.executable, "-c", "import time; time.sleep(10)"])
    )
    assert command.running

    result = command.cancel(grace_seconds=0.2)
    assert result.terminated
    assert result.failed
    assert not command.running


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process-tree contract")
@pytest.mark.parametrize("timed_out", [False, True])
def test_running_command_terminate_tree_kills_parent_and_child_python(tmp_path, timed_out):
    child_pid_file = tmp_path / "child.pid"
    parent_script = (
        "import pathlib, subprocess, sys, time; "
        "child = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(300)']); "
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid), encoding='utf-8'); "
        "time.sleep(300)"
    )
    command = CommandRunner().start(
        CommandSpec([sys.executable, "-c", parent_script, str(child_pid_file)])
    )
    child_pid = None
    try:
        deadline = time.monotonic() + 10.0
        while not child_pid_file.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert child_pid_file.is_file()
        child_pid = int(child_pid_file.read_text(encoding="utf-8"))

        result = command.terminate_tree(timeout_seconds=10.0, timed_out=timed_out)

        assert result.terminated
        assert result.timed_out is timed_out
        if timed_out:
            assert result.returncode is None
        assert not command.running
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, child_pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
        assert not handle, f"child process {child_pid} survived tree termination"
    finally:
        if command.running:
            command.terminate_tree(timeout_seconds=10.0)
        if child_pid is not None:
            subprocess.run(
                ["taskkill.exe", "/PID", str(child_pid), "/T", "/F"],
                check=False,
                shell=False,
                capture_output=True,
            )


def test_start_dry_run_is_immediately_collectable_without_artifact(tmp_path):
    command = CommandRunner(dry_run=True).start(
        CommandSpec(
            [tmp_path / "missing.exe"],
            expected_outputs=[tmp_path / "missing.res"],
        )
    )
    assert command.poll() == 0
    result = command.result()
    assert result.dry_run
    assert result.succeeded
