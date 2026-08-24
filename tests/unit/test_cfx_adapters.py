from __future__ import annotations

import platform
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import h5py
import pytest

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.cfd import atomic_pre as mesh_pre
from engine_agent.engineering.compressor.cfd import atomic_solve as solve_module
from engine_agent.engineering.compressor.cfd import atomic_stop
from engine_agent.engineering.compressor.cfd import (
    shutdown as shutdown_module,
    step_batch,
    step_mesh,
    step_solve,
    step_support,
)
from engine_agent.engineering.compressor.cfd.atomic_numeca import render_autogrid_script
from engine_agent.platform import Settings


def _result(*, succeeded=True, returncode=0, **overrides):
    values = {
        "succeeded": succeeded,
        "returncode": returncode,
        "stdout": "",
        "stderr": "",
        "timed_out": False,
        "launch_error": None,
        "missing_outputs": (),
        "argv": ("cfx",),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _write_minimal_cgns(path: Path) -> None:
    with h5py.File(path, "w") as cgns:
        version = cgns.create_group("CGNSLibraryVersion")
        version.attrs["label"] = "CGNSLibraryVersion_t"


def _container(tmp_path):
    return create_application_container(
        Settings.from_env(
            {"ENGINE_AGENT_DATA_DIR": "runtime"},
            project_root=tmp_path,
            warn_legacy=False,
        ),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )


def _context(container, label: str):
    return container.execution_context(
        session_id=f"cfx-{label}",
        task_id=f"task_20260720_120000_{label}",
    )


def test_mesh_pre_adapter_uses_runner_and_expected_definition(monkeypatch, tmp_path):
    calls = []

    class FakeRunner:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        def run_pre(self, *args, **kwargs):
            calls.append((args, kwargs))
            return _result()

    monkeypatch.setattr(mesh_pre, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    pre_file = tmp_path / "case.pre"
    pre_file.write_text("COMMAND FILE", encoding="utf-8")
    expected = tmp_path / "case.def"

    with container.component_runtime("compressor").bind(_context(container, "pre")):
        assert mesh_pre.run_cfx_pre(
            pre_file,
            "cfx5pre",
            str(tmp_path / "errors.txt"),
            7,
            expected_def_file=expected,
        )
    assert calls[1][0] == ("cfx5pre", pre_file)
    assert calls[1][1]["cwd"] == tmp_path
    assert calls[1][1]["expected_outputs"] == (expected,)


def test_compatibility_cfx_pre_file_contains_final_solver_settings(tmp_path):
    template = tmp_path / "template.pre"
    output = tmp_path / "solve" / "case.pre"
    mesh = tmp_path / "mesh" / "case.cgns"
    definition = tmp_path / "solve" / "case_7250.def"
    template.write_text(
        "\n".join(
            (
                ">load filename=seed.def",
                "gtmImport filename=E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/1.cgns",
                "Relative Pressure = 6000 [Pa]",
                (
                    ">writeCaseFile filename="
                    "E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/0_4000.def"
                ),
                "",
            )
        ),
        encoding="utf-8",
    )

    mesh_pre.create_cfx_pre_file(
        template,
        output,
        mesh,
        definition,
        7250,
        max_iterations=420,
        turbulence_model="k epsilon",
    )

    rendered = output.read_text(encoding="utf-8")
    assert f"gtmImport filename={mesh.as_posix()}" in rendered
    assert "Relative Pressure = 7250 [Pa]" in rendered
    assert f">writeCaseFile filename={definition.as_posix()}" in rendered
    assert "Maximum Number of Iterations = 420" in rendered
    assert "Option = k epsilon" in rendered
    assert rendered.index("Maximum Number of Iterations = 420") < rendered.index(">writeCaseFile")
    assert rendered[: rendered.index(">writeCaseFile")].rstrip().endswith("> update")


def test_independent_solve_adapter_uses_runner_artifact_contract(monkeypatch, tmp_path):
    calls = []

    class FakeRunner:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        def run_solve_case(self, *args, **kwargs):
            calls.append((args, kwargs))
            return _result()

    monkeypatch.setattr(solve_module, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    definition = tmp_path / "case.def"
    definition.write_text("definition", encoding="utf-8")
    solver_executable = tmp_path / "cfx5solve.exe"
    solver_executable.write_bytes(b"")
    (tmp_path / "cfx5cmds.exe").write_bytes(b"")
    (tmp_path / "case.out").write_text("stale output", encoding="utf-8")
    (tmp_path / "case.res").write_bytes(b"stale result")
    stale_directory = tmp_path / "case.dir"
    stale_directory.mkdir()
    (stale_directory / "monitor").write_text("stale monitor", encoding="utf-8")
    other_result = tmp_path / "other.res"
    other_result.write_bytes(b"keep")
    monkeypatch.setattr(
        runtime.command_runner,
        "run",
        lambda _spec: pytest.fail("independent solve must not invoke cfx5cmds"),
    )

    with runtime.bind(_context(container, "solve")):
        solve_module.run_cfx5solver(
            str(definition),
            str(tmp_path),
            str(solver_executable),
            partition=6,
        )
    assert calls[1][0] == (str(solver_executable), str(definition))
    assert calls[1][1]["partitions"] == 6
    assert calls[1][1]["expected_outputs"] == [str(tmp_path / "case.res")]
    assert calls[1][1]["ccl_file"] is None
    assert not (tmp_path / "case.out").exists()
    assert not (tmp_path / "case.res").exists()
    assert not stale_directory.exists()
    assert other_result.read_bytes() == b"keep"
    assert not list(tmp_path.glob("*_solver_ready.def"))
    assert not list(tmp_path.glob("*.full.ccl"))


def test_independent_solve_rejects_missing_definition(tmp_path):
    definition = tmp_path / "missing.def"

    with pytest.raises(solve_module.CfxSolveExecutionError) as raised:
        solve_module.run_cfx5solver(
            str(definition),
            str(tmp_path),
            "cfx5solve",
        )

    assert raised.value.def_file == str(definition)
    assert raised.value.detail == "definition file not found"
    assert raised.value.missing_definition is True
    assert str(raised.value) == f"DEF file not found: {definition}"


def test_main_solve_stale_output_cleanup_is_limited_to_named_case(tmp_path):
    stale_out = tmp_path / "case.out"
    stale_res = tmp_path / "case.res"
    stale_dir = tmp_path / "case.dir"
    stale_out.write_text("old output", encoding="utf-8")
    stale_res.write_bytes(b"old result")
    stale_dir.mkdir()
    (stale_dir / "monitor").write_text("old monitor", encoding="utf-8")
    keep = tmp_path / "other.res"
    keep.write_bytes(b"keep")

    step_solve._clear_stale_solver_outputs(tmp_path, "case")

    assert not stale_out.exists()
    assert not stale_res.exists()
    assert not stale_dir.exists()
    assert keep.read_bytes() == b"keep"


def test_independent_solve_raises_runner_failure(monkeypatch, tmp_path):
    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def run_solve_case(self, *_args, **_kwargs):
            return _result(succeeded=False, returncode=7, stderr="license checkout failed")

    monkeypatch.setattr(solve_module, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    definition = tmp_path / "failed.def"
    definition.write_text("definition", encoding="utf-8")

    with container.component_runtime("compressor").bind(_context(container, "solve-failed")):
        with pytest.raises(solve_module.CfxSolveExecutionError) as raised:
            solve_module.run_cfx5solver(
                str(definition),
                str(tmp_path),
                "cfx5solve",
            )

    assert raised.value.def_file == str(definition)
    assert raised.value.detail == "license checkout failed"
    assert raised.value.missing_definition is False


def test_legacy_solve_batch_adapts_atomic_failure_and_finishes_case(tmp_path, capsys):
    step_batch.run_single_case((1, str(tmp_path), "cfx5solve", "_6000.def", 20, "local", False))

    output = capsys.readouterr().out
    assert f"DEF file not found: {tmp_path / 'folder_1' / '1' / '1_6000.def'}" in output
    assert "Case 1 finished." in output


def test_cfd_stop_adapter_does_not_mask_nonzero_exit(monkeypatch, tmp_path):
    solver_dir = tmp_path / "case.dir"
    solver_dir.mkdir()
    failed_result = _result(succeeded=False, returncode=8, stderr="failed")

    class FailedHandle:
        def wait(self):
            return failed_result

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_stop(self, *_args, **_kwargs):
            return FailedHandle()

    monkeypatch.setattr(atomic_stop, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    with container.component_runtime("compressor").bind(_context(container, "stop")):
        assert isinstance(step_solve._execute_cfx5stop(str(solver_dir)), FailedHandle)
        with pytest.raises(subprocess.CalledProcessError) as raised:
            atomic_stop.stop_cfx5_solver(str(solver_dir))

    assert raised.value.returncode == 8


def test_cfx_pre_gtm_lock_fails_without_retry(
    monkeypatch,
    tmp_path,
):
    calls = []
    definition = tmp_path / "case.def"
    engine_error = "GTMAPI::importMeshIntoModel: gtm.gmo.lck exists"
    stdout = (
        'Batch run of "case.pre" failed due to the following errors:\n'
        "-- ERROR --\n"
        "The mesh importer could not acquire gtm.gmo.lck.\n"
    )
    for kind in ("stdout", "stderr", "engine_error"):
        (tmp_path / f"cfxpre_attempt_02.{kind}.log").write_text(
            "stale retry output",
            encoding="utf-8",
        )

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def run_pre(self, *_args, **_kwargs):
            calls.append("run")
            assert not definition.exists()
            definition.write_text("partial definition", encoding="utf-8")
            (tmp_path / "cfxpre_engine_error.log").write_text(
                engine_error,
                encoding="utf-8",
            )
            return _result(
                succeeded=False,
                stdout=stdout,
                stderr="first attempt stderr",
                missing_outputs=(definition,),
            )

    monkeypatch.setattr(step_support, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    with container.component_runtime("compressor").bind(_context(container, "fail-fast")):
        result, pre_error, attempts = step_support._run_cfx_pre_with_lock_retry(
            executable="cfx5pre",
            pre_file=tmp_path / "case.pre",
            solve_dir=tmp_path,
            def_file=definition,
        )

    assert not result.succeeded
    assert engine_error in pre_error
    assert "stopped without automatic retry" in pre_error
    assert attempts == 1
    assert calls == ["run"]
    assert not definition.exists()
    assert (tmp_path / "cfxpre_attempt_01.stdout.log").read_text(encoding="utf-8") == stdout
    assert (tmp_path / "cfxpre_attempt_01.stderr.log").read_text(
        encoding="utf-8"
    ) == "first attempt stderr"
    assert (tmp_path / "cfxpre_attempt_01.engine_error.log").read_text(
        encoding="utf-8"
    ) == engine_error
    for kind in ("stdout", "stderr", "engine_error"):
        assert not (tmp_path / f"cfxpre_attempt_02.{kind}.log").exists()


def test_cfx_pre_does_not_retry_other_errors_or_stale_log(monkeypatch, tmp_path):
    calls = []
    definition = tmp_path / "case.def"
    (tmp_path / "cfxpre_engine_error.log").write_text("stale gtm.gmo.lck error", encoding="utf-8")
    for attempt in range(1, 5):
        for kind in ("stdout", "stderr", "engine_error"):
            (tmp_path / f"cfxpre_attempt_{attempt:02d}.{kind}.log").write_text(
                "stale attempt output",
                encoding="utf-8",
            )

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def run_pre(self, *_args, **_kwargs):
            calls.append("run")
            definition.write_text("partial definition", encoding="utf-8")
            return _result(
                succeeded=False,
                stdout="license attempt stdout",
                stderr="license checkout failed",
                missing_outputs=(definition,),
            )

    monkeypatch.setattr(step_support, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    with container.component_runtime("compressor").bind(_context(container, "other")):
        result, engine_error, attempts = step_support._run_cfx_pre_with_lock_retry(
            executable="cfx5pre",
            pre_file=tmp_path / "case.pre",
            solve_dir=tmp_path,
            def_file=definition,
        )

    assert not result.succeeded
    assert engine_error == ""
    assert attempts == 1
    assert calls == ["run"]
    assert step_support._cfx_pre_failure_detail(result, engine_error) == ("license checkout failed")
    assert not definition.exists()
    assert (tmp_path / "cfxpre_attempt_01.stdout.log").read_text(
        encoding="utf-8"
    ) == "license attempt stdout"
    assert (tmp_path / "cfxpre_attempt_01.stderr.log").read_text(
        encoding="utf-8"
    ) == "license checkout failed"
    assert (tmp_path / "cfxpre_attempt_01.engine_error.log").read_text(encoding="utf-8") == ""
    for attempt in range(2, 5):
        for kind in ("stdout", "stderr", "engine_error"):
            assert not (tmp_path / f"cfxpre_attempt_{attempt:02d}.{kind}.log").exists()


@pytest.mark.parametrize(
    ("result_overrides", "expected_detail"),
    [
        pytest.param(
            {"timed_out": True, "stderr": "gtm.gmo.lck remained during timeout"},
            "timeout",
            id="timeout",
        ),
        pytest.param(
            {
                "launch_error": "CreateProcess failed",
                "stderr": "gtm.gmo.lck reported by launcher",
            },
            "CreateProcess failed",
            id="launch-failure",
        ),
    ],
)
def test_cfx_pre_does_not_retry_timeout_or_launch_failure(
    monkeypatch,
    tmp_path,
    result_overrides,
    expected_detail,
):
    calls = []
    definition = tmp_path / "case.def"

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def run_pre(self, *_args, **_kwargs):
            calls.append("run")
            return _result(
                succeeded=False,
                missing_outputs=(definition,),
                **result_overrides,
            )

    monkeypatch.setattr(step_support, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    with container.component_runtime("compressor").bind(_context(container, "no-retry")):
        result, pre_error, attempts = step_support._run_cfx_pre_with_lock_retry(
            executable="cfx5pre",
            pre_file=tmp_path / "case.pre",
            solve_dir=tmp_path,
            def_file=definition,
        )

    assert not result.succeeded
    assert pre_error == ""
    assert attempts == 1
    assert calls == ["run"]
    assert step_support._cfx_pre_failure_detail(result, pre_error) == expected_detail


def test_cfx_pre_rejects_zero_exit_error_banner_and_removes_partial_def(monkeypatch, tmp_path):
    calls = []
    definition = tmp_path / "case.def"

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def run_pre(self, *_args, **_kwargs):
            calls.append("run")
            definition.write_text("partial definition", encoding="utf-8")
            return _result(
                stdout=(
                    'Batch run of "case.pre" failed due to the following errors:\n'
                    "-- ERROR --\n"
                    'Region "row_1" is not recognised.\n'
                )
            )

    monkeypatch.setattr(step_support, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    with container.component_runtime("compressor").bind(_context(container, "banner")):
        result, pre_error, attempts = step_support._run_cfx_pre_with_lock_retry(
            executable="cfx5pre",
            pre_file=tmp_path / "case.pre",
            solve_dir=tmp_path,
            def_file=definition,
        )

    assert result.succeeded
    assert 'Region "row_1" is not recognised' in pre_error
    assert attempts == 1
    assert calls == ["run"]
    assert not definition.exists()


def test_standalone_cfx_pre_rejects_semantic_failure(monkeypatch, tmp_path):
    definition = tmp_path / "case.def"
    error_log = tmp_path / "errors.log"

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def run_pre(self, *_args, **_kwargs):
            definition.write_text("partial definition", encoding="utf-8")
            return _result(stdout=("-- ERROR --\n" 'Region "row_1_OUTFLOW" is not recognised.\n'))

    monkeypatch.setattr(mesh_pre, "CfxRunner", FakeRunner)
    container = _container(tmp_path)
    with container.component_runtime("compressor").bind(_context(container, "semantic")):
        with pytest.raises(mesh_pre.CfxPreExecutionError) as raised:
            mesh_pre.run_cfx_pre(
                tmp_path / "case.pre",
                "cfx5pre",
                str(error_log),
                12,
                expected_def_file=definition,
            )
    assert raised.value.case_id == 12
    assert 'Region "row_1_OUTFLOW" is not recognised' in raised.value.detail
    assert not definition.exists()
    assert "row_1_OUTFLOW" in error_log.read_text(encoding="utf-8")


def test_numeca_validation_rejects_zero_block_mesh(tmp_path):
    output_base = tmp_path / "scheme1_v1"
    _write_minimal_cgns(output_base.with_suffix(".cgns"))
    output_base.with_suffix(".igg").write_text("NUMBER_OF_BLOCKS 0\n", encoding="utf-8")

    message = step_support._numeca_mesh_validation_error(output_base)
    assert "NUMBER_OF_BLOCKS=0" in message


def test_numeca_validation_rejects_corrupt_cgns(tmp_path):
    output_base = tmp_path / "scheme1_v1"
    output_base.with_suffix(".cgns").write_bytes(b"\x89HDF\r\n\x1a\n")
    output_base.with_suffix(".igg").write_text("NUMBER_OF_BLOCKS 9\n", encoding="utf-8")

    message = step_support._numeca_mesh_validation_error(output_base)
    assert "CGNS/HDF5文件损坏或未完整写入" in message


def test_numeca_validation_requires_version_node(tmp_path):
    output_base = tmp_path / "scheme1_v1"
    with h5py.File(output_base.with_suffix(".cgns"), "w") as cgns:
        cgns.create_group("Base")
    output_base.with_suffix(".igg").write_text("NUMBER_OF_BLOCKS 9\n", encoding="utf-8")

    message = step_support._numeca_mesh_validation_error(output_base)
    assert "CGNSLibraryVersion" in message


def test_mesh_pre_stops_on_corrupt_cgns_before_cfx(monkeypatch, tmp_path):
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "corrupt-cgns")
    task_id = "task_20260729_120000_corrupt"
    mesh_dir = Path(runtime.paths.versioned.get_versioned_cfd_mesh_dir(task_id, 1, 1))

    def fake_numeca_run(_spec):
        mesh_dir.mkdir(parents=True, exist_ok=True)
        (mesh_dir / "scheme1_v1.cgns").write_bytes(b"\x89HDF\r\n\x1a\n")
        (mesh_dir / "scheme1_v1.igg").write_text("NUMBER_OF_BLOCKS 9\n", encoding="utf-8")
        return _result()

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(runtime.command_runner, "run", fake_numeca_run)
    monkeypatch.setattr(
        step_mesh,
        "_run_cfx_pre_with_lock_retry",
        lambda **_kwargs: pytest.fail("corrupt CGNS must not reach CFX-Pre"),
    )

    result = step_mesh.run_mesh_preprocessing(
        str(tmp_path / "candidate.geomTurbo"),
        scheme_index=1,
        task_timestamp="20260729_120000",
        task_id=task_id,
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "error"
    assert "CGNS/HDF5文件损坏或未完整写入" in result["message"]


def test_numeca_script_forces_cfx_compatible_cgns_before_saving(tmp_path):
    script = render_autogrid_script(
        tmp_path / "base.trb",
        tmp_path / "candidate.geomTurbo",
        tmp_path / "mesh" / "case",
    )
    save_index = script.index("a5_save_mesh")
    for setting in (
        'set_preference("CGNS_format", 1)',
        'set_preference("CGNS_patch_info_saving", 1)',
        'set_preference("CGNS_patch_info_saving_ansys", 1)',
        'set_preference("Export_short_family_names", 0)',
        'set_preference("Blade_pressure_suction_sides_family_name", 0)',
    ):
        assert setting in script
        assert script.index(setting) < save_index


def test_numeca_validation_accepts_positive_block_mesh(tmp_path):
    output_base = tmp_path / "scheme1_v1"
    _write_minimal_cgns(output_base.with_suffix(".cgns"))
    output_base.with_suffix(".bcs").write_text("NUMBER_OF_BLOCKS 9\n", encoding="utf-8")

    assert step_support._numeca_mesh_validation_error(output_base) == ""
    assert step_support._numeca_block_count(output_base) == 9


def test_main_mesh_pre_file_contains_final_solver_settings(monkeypatch, tmp_path):
    container = create_application_container(
        Settings.from_env(
            {
                "ENGINE_AGENT_DATA_DIR": "runtime",
                "ENGINE_AGENT_CFX_MAX_ITERATIONS": "417",
                "ENGINE_AGENT_CFX_TURBULENCE_MODEL": "SST",
            },
            project_root=tmp_path,
            warn_legacy=False,
        ),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    context = _context(container, "main-pre-settings")
    task_id = "task_20260713_175010_0bb1b41a"
    mesh_dir = Path(runtime.paths.versioned.get_versioned_cfd_mesh_dir(task_id, 1, 1))
    solve_dir = Path(runtime.paths.versioned.get_versioned_cfd_solve_dir(task_id, 1, 1))
    dependent_dir = Path(runtime.paths.cfd.CFD_DEPENDENT_DIR)
    dependent_dir.mkdir(parents=True)
    (dependent_dir / "1.5_pre.txt").write_text(
        "\n".join(
            (
                (">load filename=" "E:/3stage_R0_Blade_gemoturbo_shape/folder_0/0/0_4000.def"),
                "gtmImport filename=E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/1.cgns",
                "Relative Pressure = 6000 [Pa]",
                (
                    ">writeCaseFile filename="
                    "E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/0_4000.def"
                ),
                "",
            )
        ),
        encoding="utf-8",
    )

    def fake_numeca_run(_spec):
        mesh_dir.mkdir(parents=True, exist_ok=True)
        _write_minimal_cgns(mesh_dir / "scheme1_v1.cgns")
        (mesh_dir / "scheme1_v1.igg").write_text(
            "NUMBER_OF_BLOCKS 9\n",
            encoding="utf-8",
        )
        return _result()

    captured = {}

    def fake_pre_run(*, pre_file, def_file, **_kwargs):
        captured["pre"] = Path(pre_file).read_text(encoding="utf-8")
        Path(def_file).write_bytes(b"complete definition")
        return _result(), "", 1

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(runtime.command_runner, "run", fake_numeca_run)
    monkeypatch.setattr(step_mesh, "_run_cfx_pre_with_lock_retry", fake_pre_run)

    result = step_mesh.run_mesh_preprocessing(
        str(tmp_path / "candidate.geomTurbo"),
        scheme_index=1,
        task_timestamp="20260713_175010",
        outlet_pressure=7250,
        task_id=task_id,
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert Path(result["def_path"]).parent == solve_dir
    assert "Maximum Number of Iterations = 417" in captured["pre"]
    assert "Option = SST" in captured["pre"]
    assert captured["pre"].index("Maximum Number of Iterations = 417") < captured["pre"].index(
        ">writeCaseFile"
    )
    assert captured["pre"][: captured["pre"].index(">writeCaseFile")].rstrip().endswith("> update")


def test_mesh_pre_stops_on_numeca_zero_exit_intersection(monkeypatch, tmp_path):
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "intersection")
    task_id = "task_20260713_175010_0bb1b41a"
    mesh_dir = Path(runtime.paths.versioned.get_versioned_cfd_mesh_dir(task_id, 1, 1))
    solve_dir = Path(runtime.paths.versioned.get_versioned_cfd_solve_dir(task_id, 1, 1))
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    def fake_numeca_run(*_args, **kwargs):
        assert kwargs["check"] is False
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        (mesh_dir / "scheme1_v1.cgns").write_bytes(b"invalid-mesh")
        (mesh_dir / "scheme1_v1.igg").write_text("NUMBER_OF_BLOCKS 0\n", encoding="utf-8")
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "License file format is too old\n"
                "Error: intersection problem for row 1, Main Blade at layer 21\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_numeca_run)
    result = step_mesh.run_mesh_preprocessing(
        str(tmp_path / "candidate.geomTurbo"),
        scheme_index=1,
        task_timestamp="20260713_175010",
        task_id=task_id,
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "error"
    assert "intersection problem" in result["message"]
    assert "layer 21" in result["message"]
    assert (
        (mesh_dir / "scheme1_v1_numeca.stdout.log")
        .read_text(encoding="utf-8")
        .startswith("License file format")
    )
    assert not list(solve_dir.glob("*.pre"))


class _CancellableCommand:
    def __init__(self, request_stop):
        self.request_stop = request_stop
        self.native_stop_seen = False
        self.terminate_tree_called = False
        self._first_running_check = True

    @property
    def running(self):
        if self._first_running_check:
            self._first_running_check = False
            self.request_stop()
            return True
        return not self.native_stop_seen and not self.terminate_tree_called

    @property
    def timed_out(self):
        return False

    def result(self):
        return _result(succeeded=False, returncode=1)

    def terminate_tree(self, **_kwargs):
        self.terminate_tree_called = True
        return _result(succeeded=False, returncode=-1)


class _CompletedStopCommand:
    def __init__(self, *, succeeded: bool):
        self.succeeded = succeeded

    @property
    def running(self):
        return False

    def result(self):
        return _result(
            succeeded=self.succeeded,
            returncode=0 if self.succeeded else 8,
        )


def _run_cancel_case(monkeypatch, tmp_path, *, native_stop_success, usable_result=False):
    scheme_index = 9 if native_stop_success else 10
    definition = tmp_path / f"case{scheme_index}.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, f"cancel-{scheme_index}")
    controller = runtime.simulation_controller

    def active_run_id():
        handles = [
            handle
            for handle in controller._handles.values()
            if handle.session_id == context.session_id
            and handle.scheme_index == scheme_index
            and handle.analysis_type == "cfd"
        ]
        assert len(handles) == 1
        return handles[0].run_id

    def request_stop():
        controller.request_stop_details(
            session_id=context.session_id,
            run_id=active_run_id(),
        )

    command = _CancellableCommand(request_stop)

    class DeterministicShutdownClock:
        now = 0.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds

    monkeypatch.setattr(shutdown_module, "time", DeterministicShutdownClock())
    monkeypatch.setattr(step_solve, "stop_request_started_at", lambda _event: 0.0)
    expected_result = {}

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **_kwargs):
            expected_result["path"] = _kwargs["expected_outputs"][0]
            return command

    def native_stop(_directory, **_kwargs):
        command.native_stop_seen = native_stop_success
        if native_stop_success and usable_result:
            Path(expected_result["path"]).write_bytes(b"new-cfx-result")
        return _CompletedStopCommand(succeeded=native_stop_success)

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)
    monkeypatch.setattr(step_solve, "_execute_cfx5stop", native_stop)
    monkeypatch.setattr(
        step_solve,
        "_validate_cfx_post_load",
        lambda *_args, **_kwargs: usable_result,
    )
    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=scheme_index,
        task_timestamp="20260711_130000",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )
    return result, command


def test_main_solve_prioritizes_native_stop_before_termination(monkeypatch, tmp_path):
    result, command = _run_cancel_case(monkeypatch, tmp_path, native_stop_success=True)
    assert result["status"] == "stopped"
    assert result["stop_mode"] == "graceful"
    assert command.native_stop_seen
    assert not command.terminate_tree_called


def test_main_solve_publishes_changed_loadable_graceful_result(monkeypatch, tmp_path):
    result, command = _run_cancel_case(
        monkeypatch,
        tmp_path,
        native_stop_success=True,
        usable_result=True,
    )

    assert result["status"] == "partial"
    assert result["usable"] is True
    assert result["publish_partial"] is True
    assert result["result_file_valid"] is True
    assert result["termination_reason"] == "user_requested"
    assert result["stop_mode"] == "graceful"
    assert not command.terminate_tree_called


def test_main_solve_reports_native_stop_failure_and_terminates(monkeypatch, tmp_path):
    result, command = _run_cancel_case(monkeypatch, tmp_path, native_stop_success=False)
    assert result["status"] == "stopped"
    assert result["stop_mode"] == "forced"
    assert "强制终止" in result["message"]
    assert command.terminate_tree_called


def test_main_solve_keeps_graceful_result_from_single_stop_window(
    monkeypatch,
    tmp_path,
):
    scheme_index = 12
    definition = tmp_path / "case12.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "force-graceful-race")
    controller = runtime.simulation_controller
    expected_result = {}

    def active_handle():
        handles = [
            handle
            for handle in controller._handles.values()
            if handle.session_id == context.session_id and handle.scheme_index == scheme_index
        ]
        assert len(handles) == 1
        return handles[0]

    class RaceCommand:
        checks = 0

        @property
        def running(self):
            self.checks += 1
            handle = active_handle()
            if self.checks == 1:
                controller.request_stop_details(
                    session_id=context.session_id,
                    run_id=handle.run_id,
                )
            return True

        @property
        def timed_out(self):
            return False

        def result(self):
            return _result()

    command = RaceCommand()

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **kwargs):
            expected_result["path"] = Path(kwargs["expected_outputs"][0])
            return command

    def confirm_graceful_stop(_command, _native_stop, *, on_state, **_kwargs):
        on_state("graceful_stopping", None)
        expected_result["path"].write_bytes(b"graceful-result")
        return shutdown_module.CfxShutdownResult(
            mode="graceful",
            command_result=_result(),
            native_stop_succeeded=True,
            native_stop_attempted=True,
        )

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)
    monkeypatch.setattr(step_solve, "stop_cfx_process", confirm_graceful_stop)
    monkeypatch.setattr(step_solve, "_validate_cfx_post_load", lambda *_args, **_kwargs: True)

    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=scheme_index,
        task_timestamp="20260727_120000",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "partial"
    assert result["usable"] is True
    assert result["stop_mode"] == "graceful"
    assert result["result_file_valid"] is True


def test_main_solve_records_normal_completion_when_stop_loses_race(
    monkeypatch,
    tmp_path,
):
    scheme_index = 13
    definition = tmp_path / "case13.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "normal-stop-race")
    controller = runtime.simulation_controller
    transitions = []
    controller_type = type(controller)
    original_transition = controller_type.transition

    def track_transition(self, run_id, stop_state, **detail):
        if self is controller:
            transitions.append((run_id, stop_state, dict(detail)))
        return original_transition(self, run_id, stop_state, **detail)

    monkeypatch.setattr(controller_type, "transition", track_transition)

    class NaturalCommand:
        checks = 0

        @property
        def running(self):
            self.checks += 1
            if self.checks == 1:
                handle = next(iter(controller._handles.values()))
                controller.request_stop_details(
                    session_id=context.session_id,
                    run_id=handle.run_id,
                )
                return True
            return False

        @property
        def timed_out(self):
            return False

        def result(self):
            return _result()

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **kwargs):
            Path(kwargs["expected_outputs"][0]).write_bytes(b"normal-result")
            return NaturalCommand()

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)

    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=scheme_index,
        task_timestamp="20260727_120100",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert result["termination_reason"] == "normal"
    assert any(
        stop_state == "completed"
        and detail.get("event_type") == "stop_confirmed"
        and detail.get("stop_mode") == "normal"
        for _run_id, stop_state, detail in transitions
    )


def test_main_solve_passes_runtime_timeout_to_single_stop_window(
    monkeypatch,
    tmp_path,
):
    scheme_index = 14
    definition = tmp_path / "case14.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "delayed-directory")
    controller = runtime.simulation_controller
    expected_result = {}
    native_calls = []

    class DelayedDirectoryCommand:
        stopped = False
        checks = 0

        @property
        def running(self):
            self.checks += 1
            if self.checks == 1:
                handle = next(iter(controller._handles.values()))
                controller.request_stop_details(
                    session_id=context.session_id,
                    run_id=handle.run_id,
                )
            return not self.stopped

        @property
        def timed_out(self):
            return False

        def result(self):
            return _result()

    command = DelayedDirectoryCommand()

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **kwargs):
            expected_result["path"] = Path(kwargs["expected_outputs"][0])
            return command

    captured = {}

    def confirm_after_delayed_directory(
        _command,
        start_native_stop,
        *,
        on_state,
        confirm_timeout_seconds,
        **_kwargs,
    ):
        captured["confirm_timeout_seconds"] = confirm_timeout_seconds
        start_native_stop()
        on_state("graceful_stopping", None)
        return shutdown_module.CfxShutdownResult(
            mode="graceful",
            command_result=_result(succeeded=False, returncode=1),
            native_stop_succeeded=True,
            native_stop_attempted=True,
        )

    def delayed_native_stop(_directory, **_kwargs):
        native_calls.append(_directory)
        expected_result["path"].write_bytes(b"delayed-graceful-result")
        command.stopped = True
        return _CompletedStopCommand(succeeded=True)

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)
    monkeypatch.setattr(step_solve, "stop_cfx_process", confirm_after_delayed_directory)
    monkeypatch.setattr(step_solve, "_execute_cfx5stop", delayed_native_stop)
    monkeypatch.setattr(step_solve, "_validate_cfx_post_load", lambda *_args, **_kwargs: True)

    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=scheme_index,
        task_timestamp="20260727_120200",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert len(native_calls) == 1
    assert captured["confirm_timeout_seconds"] == 60.0
    assert result["status"] == "partial"
    assert result["stop_mode"] == "graceful"
    assert result["result_file_valid"] is True


def test_main_solve_polls_a_running_command_before_success(monkeypatch, tmp_path):
    definition = tmp_path / "case11.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "poll")

    class PollingCommand:
        checks = 0

        @property
        def running(self):
            self.checks += 1
            return self.checks == 1

        @property
        def timed_out(self):
            return False

        def result(self):
            return _result(succeeded=True)

    command = PollingCommand()
    solve_arguments = {}

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **kwargs):
            solve_arguments.update(kwargs)
            return command

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)
    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=11,
        task_timestamp="20260713_203000",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert result["message"]
    assert command.checks >= 2
    assert solve_arguments["ccl_file"] is None


def test_main_solve_assesses_convergence_even_when_dashboard_is_disabled(
    monkeypatch,
    tmp_path,
):
    definition = tmp_path / "gate.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    container = create_application_container(
        Settings.from_env(
            {
                "ENGINE_AGENT_DATA_DIR": "runtime",
                "ENGINE_AGENT_CFX_CONVERGENCE_GATE": "true",
            },
            project_root=tmp_path,
            warn_legacy=False,
        ),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    context = _context(container, "gate")

    class CompletedCommand:
        running = False
        timed_out = False

        def result(self):
            return _result(succeeded=True)

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **kwargs):
            output = Path(kwargs["output_directory"])
            stem = kwargs["fullname"]
            (output / f"{stem}.out").write_text(
                "OUTER LOOP ITERATION = 1 CPU SECONDS = 1.0\n"
                "| Equation | Rate | RMS Res | Max Res |\n"
                "| U-Mom | 0 | 1e-2 | 1e-1 |\n"
                "+--------------------------------------+\n",
                encoding="utf-8",
            )
            (output / f"{stem}.res").write_text("result", encoding="utf-8")
            return CompletedCommand()

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)

    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=1,
        task_timestamp="20260726_120000",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert result["convergence_assessment"]["status"] == "not_converged"
    assert result["convergence_gate_blocked"] is True
    assert result["monitor_id"].startswith("cfx-")
    assert result["web_monitor_url"] is None
    assert result["convergence_artifacts"] == {}
    artifact_root = Path(result["out_path"]).parent / "convergence"
    assert list(artifact_root.rglob("convergence.csv"))
    assert list(artifact_root.rglob("convergence.json"))
    assert list(artifact_root.rglob("convergence.png"))


def test_main_solve_terminates_launcher_when_polling_raises(monkeypatch, tmp_path):
    definition = tmp_path / "case12.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        time,
        "sleep",
        lambda _seconds: (_ for _ in ()).throw(RuntimeError("poll failed")),
    )
    monkeypatch.setattr(
        step_solve,
        "_execute_cfx5stop",
        lambda _directory, **_kwargs: False,
    )
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "poll-error")

    class FailingPollingCommand:
        tree_terminated = False

        @property
        def running(self):
            return not self.tree_terminated

        @property
        def timed_out(self):
            return False

        def terminate_tree(self, **_kwargs):
            self.tree_terminated = True
            return _result(succeeded=False, returncode=-1)

    command = FailingPollingCommand()

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **_kwargs):
            return command

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)
    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=12,
        task_timestamp="20260713_203100",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "error"
    assert "poll failed" in result["message"]
    assert command.tree_terminated
