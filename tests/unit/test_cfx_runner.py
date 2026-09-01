from pathlib import Path
import subprocess
import sys

from engine_agent.engineering.compressor.cfd.adapter import (
    CfxCommandFactory,
    CfxRunner,
    cfx_post_error_detail,
    cfx_pre_error_detail,
    cfx_solve_error_detail,
)
from engine_agent.platform import CommandResult, CommandRunner


def test_cfx_command_factory_builds_shell_free_batch_and_solve_specs(tmp_path):
    factory = CfxCommandFactory(timeout_seconds=42)
    batch = factory.batch("cfx5post", tmp_path / "case.cse", cwd=tmp_path)
    assert batch.argv == ("cfx5post", "-batch", str(tmp_path / "case.cse"))
    assert batch.timeout == 42

    pre = factory.pre("cfx5pre", tmp_path / "case.pre", cwd=tmp_path)
    assert pre.argv == (
        "cfx5pre",
        "-batch",
        str(tmp_path / "case.pre"),
    )
    assert pre.timeout == 42

    solve = factory.solve("cfx5solve", "case.def", partitions=8)
    assert solve.argv[:3] == ("cfx5solve", "-def", "case.def")
    assert solve.argv[-2:] == ("-par-dist", "8")


def test_cfx_runner_supports_dry_run_without_external_software(tmp_path):
    runner = CfxRunner(
        command_runner=CommandRunner(dry_run=True),
        timeout_seconds=10,
    )
    result = runner.run_batch("cfx5post", tmp_path / "case.cse", check=True)
    assert result.dry_run is True
    assert result.succeeded is True


def test_cfx_runner_pre_preserves_environment_and_artifact_contract(tmp_path):
    class RecordingRunner:
        def __init__(self):
            self.spec = None

        def run(self, spec):
            self.spec = spec
            return CommandResult(
                argv=tuple(spec.argv),
                returncode=0,
                stdout="",
                stderr="",
                duration_seconds=0.01,
            )

    command_runner = RecordingRunner()
    expected = tmp_path / "case.def"
    CfxRunner(command_runner=command_runner, timeout_seconds=17).run_pre(
        "cfx5pre",
        tmp_path / "case.pre",
        cwd=tmp_path,
        env={"CFX_TEST": "1"},
        expected_outputs=(expected,),
    )

    assert command_runner.spec.argv[1:] == (
        "-batch",
        str(tmp_path / "case.pre"),
    )
    assert command_runner.spec.cwd == tmp_path.resolve()
    assert command_runner.spec.env == {"CFX_TEST": "1"}
    assert command_runner.spec.expected_outputs == (expected,)


def test_cfx_pre_error_detail_detects_zero_exit_semantic_failure():
    result = CommandResult(
        argv=("cfx5pre", "-batch", "case.pre"),
        returncode=0,
        stdout=(
            'Batch run of "case.pre" failed due to the following errors:\n\n'
            "-- ERROR --\n"
            'Region "row_1" is not recognised.\n'
        ),
        stderr="",
        duration_seconds=0.1,
    )

    detail = cfx_pre_error_detail(result)

    assert "failed due to the following errors" in detail
    assert 'Region "row_1" is not recognised' in detail


def test_cfx_pre_error_detail_does_not_reject_success_banner():
    result = CommandResult(
        argv=("cfx5pre", "-batch", "case.pre"),
        returncode=0,
        stdout='Batch run of "case.pre" completed successfully.\n',
        stderr="",
        duration_seconds=0.1,
    )

    assert cfx_pre_error_detail(result) == ""


def test_cfx_post_error_detail_detects_zero_exit_semantic_failure():
    result = CommandResult(
        argv=("cfx5post", "-batch", "case.cse"),
        returncode=0,
        stdout=(
            'Batch run of "case.cse" failed due to the following errors:\n'
            "ExportExecutor::determineUnits - Variable 'Wall Distance' does not exist.\n"
        ),
        stderr="",
        duration_seconds=0.1,
    )

    detail = cfx_post_error_detail(result)

    assert "failed due to the following errors" in detail
    assert "Wall Distance" in detail


def test_cfx_solve_error_detail_extracts_inner_failure_without_local_path(tmp_path):
    output = tmp_path / "case.out"
    output.write_text(
        "Cannot restore STDOUT\n"
        "forrtl: severe (47): write to READONLY file, unit 99, "
        "file E:\\private\\case.out\n"
        "The ANSYS CFX partitioner exited with return code 47.\n"
        "The ANSYS CFX partitioner exited with return code 47.\n",
        encoding="utf-8",
    )

    detail = cfx_solve_error_detail(output)

    assert detail == (
        "forrtl: severe (47): write to READONLY file; "
        "The ANSYS CFX partitioner exited with return code 47."
    )
    assert "private" not in detail


def test_cfx_solve_rejects_invalid_partition_count():
    factory = CfxCommandFactory()
    for invalid in (0, -1, True):
        try:
            factory.solve("cfx5solve", Path("case.def"), partitions=invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected invalid partitions to fail: {invalid!r}")


def test_cfx_case_solve_matches_local_batch_contract(tmp_path):
    spec = CfxCommandFactory(timeout_seconds=15).solve_case(
        "cfx5solve",
        tmp_path / "case.def",
        partitions=12,
        output_directory=tmp_path,
        fullname="case",
        expected_outputs=[tmp_path / "case.res"],
        capture_output=False,
    )
    assert spec.argv == (
        "cfx5solve",
        "-def",
        str(tmp_path / "case.def"),
        "-single",
        "-batch",
        "-start-method",
        "Intel MPI Local Parallel",
        "-partition",
        "12",
        "-chdir",
        str(tmp_path),
        "-fullname",
        "case",
    )
    assert spec.cwd == tmp_path.resolve()
    assert spec.capture_output is False
    assert spec.discard_output is True
    assert spec.expected_outputs == (tmp_path / "case.res",)


def test_cfx_characteristic_case_supports_ccl_and_initial_field(tmp_path):
    spec = CfxCommandFactory().solve_case(
        "cfx5solve",
        "case.def",
        partitions=16,
        output_directory=tmp_path,
        fullname="case_7000",
        batch=False,
        ccl_file="7000.ccl",
        initial_file="case_6000.res",
    )
    assert spec.argv == (
        "cfx5solve",
        "-def",
        "case.def",
        "-single",
        "-ccl",
        "7000.ccl",
        "-start-method",
        "Intel MPI Local Parallel",
        "-partition",
        "16",
        "-chdir",
        str(tmp_path),
        "-initial-file",
        "case_6000.res",
        "-fullname",
        "case_7000",
    )


def test_cfx_start_solve_delegates_controlled_spec(tmp_path):
    sentinel = object()

    class RecordingRunner:
        def __init__(self):
            self.spec = None

        def start(self, spec):
            self.spec = spec
            return sentinel

    command_runner = RecordingRunner()
    result = CfxRunner(command_runner=command_runner).start_solve_case(
        "cfx5solve",
        "case.def",
        partitions=4,
        output_directory=tmp_path,
        fullname="case",
        expected_outputs=["case.res"],
    )
    assert result is sentinel
    assert command_runner.spec.argv[0] == "cfx5solve"
    assert command_runner.spec.cwd == tmp_path.resolve()
    assert command_runner.spec.expected_outputs == (Path("case.res"),)


def test_cfx_stop_uses_new_console_without_output_pipes():
    spec = CfxCommandFactory(timeout_seconds=60).stop(
        "cfx5stop",
        "case.dir",
    )

    assert spec.argv == ("cfx5stop", "-directory", "case.dir")
    assert spec.capture_output is False
    assert spec.creationflags == (
        subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
    )


def test_nonzero_cfx_stop_is_a_real_failure():
    failed = CommandResult(
        argv=("cfx5stop", "-directory", "case.dir"),
        returncode=9,
        stdout="",
        stderr="stop failed",
        duration_seconds=0.01,
    )

    class FailedHandle:
        def wait(self):
            return failed

    class FailedRunner:
        def start(self, _spec):
            return FailedHandle()

    result = CfxRunner(command_runner=FailedRunner()).stop("cfx5stop", "case.dir")
    assert result.returncode == 9
    assert result.failed
