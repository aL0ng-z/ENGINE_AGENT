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
from engine_agent.engineering.turbine.pipeline.mesh_stage import (
    _archive_flat_failure_attempt,
    _intersection_failure_row_from_text,
    _retry_case_manifest_path,
)
from engine_agent.engineering.turbine.cfd.mesh_stage_contracts import (
    MeshAttemptRecordV3,
    MeshCaseManifestV3,
    load_mesh_case_manifest,
)
from engine_agent.engineering.turbine.cfd.cfx_pre import (
    CFXOperatingConditionOverrides,
    prepare_cfx_condition_ccl,
)
from engine_agent.engineering.turbomachinery_postprocess import (
    UnsupportedB2BVariableError,
    build_b2b_session,
    crop_cfx_hardcopy,
    parse_b2b_request,
)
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


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "AUTOGRID_STAGE mesh_3d (0, 'cannot compute intersection on all layers\\n"
            "Error: intersection problem for stator, Main Blade')",
            "stator",
        ),
        (
            "AUTOGRID_STAGE mesh_3d (0, 'B2B generation failed for stator.\\n"
            "Error: intersection problem between blade : stator, stator_blade "
            "and flow path index 0.')",
            "stator",
        ),
        (
            "AUTOGRID_STAGE mesh_3d (0, 'B2B generation failed for rotor.\\n"
            "Error: intersection problem between blade : rotor, rotor_blade "
            "and flow path index 0.')",
            "rotor",
        ),
    ],
)
def test_turbine_mesh_retry_recognizes_supported_intersection_messages(
    message: str, expected: str
) -> None:
    assert _intersection_failure_row_from_text(message) == expected


def test_turbine_mesh_retry_resolves_single_case_flat_manifest(tmp_path: Path) -> None:
    mesh_root = tmp_path / "cfd" / "mesh"
    mesh_root.mkdir(parents=True)
    flat = mesh_root / "mesh_case_manifest.json"
    flat.write_text("{}", encoding="utf-8")

    assert _retry_case_manifest_path(mesh_root, "T100_bundle_S000001") == flat


def test_turbine_mesh_retry_archives_flat_failure_before_replacement(
    tmp_path: Path,
) -> None:
    mesh_root = tmp_path / "cfd" / "mesh"
    mesh_root.mkdir(parents=True)
    for name in ("failure_manifest.json", "autogrid.stdout.log"):
        (mesh_root / name).write_text("failure", encoding="utf-8")
    manifest = MeshCaseManifestV3(
        case_id="T100_bundle_S000001",
        status="failed",
        source_geomturbo_path="geometry/design.geomTurbo",
        attempts=(
            MeshAttemptRecordV3(
                attempt_id="A0001",
                status="failed",
                attempt_path="cfd/mesh",
                manifest_path="cfd/mesh/failure_manifest.json",
                reused=False,
                error="failed",
            ),
        ),
        updated_at_utc="2026-09-01T00:00:00+00:00",
    )
    manifest_path = mesh_root / "mesh_case_manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    archived = _archive_flat_failure_attempt(tmp_path, manifest_path, manifest)

    assert archived.attempt_path.endswith("attempt_0001")
    assert (tmp_path / archived.manifest_path).is_file()
    assert load_mesh_case_manifest(manifest_path).attempts[0] == archived


def test_turbine_cfx_ccl_uses_600_to_605_iteration_window(tmp_path: Path) -> None:
    template = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "engine_agent"
        / "engineering"
        / "turbine"
        / "resources"
        / "templates"
        / "cfd"
        / "wp100"
        / "C002"
        / "WP100_turb.ccl"
    )
    destination = tmp_path / "turbine_design.ccl"

    details = prepare_cfx_condition_ccl(
        template,
        destination,
        CFXOperatingConditionOverrides(
            minimum_iterations=600,
            maximum_iterations=605,
        ),
    )

    rendered = destination.read_text(encoding="utf-8")
    assert "Minimum Number of Iterations = 600" in rendered
    assert "Maximum Number of Iterations = 605" in rendered
    assert details["minimum_iterations"]["final_value"] == 600
    assert details["maximum_iterations"]["final_value"] == 605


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
    assert f'gtmImport filename="{mesh.as_posix()}"' in rendered
    assert "Relative Pressure" not in rendered
    assert f'>writeCaseFile filename="{definition.as_posix()}"' in rendered
    assert "Maximum Number of Iterations" not in rendered
    assert "Option = k epsilon" not in rendered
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
    ccl = definition.with_suffix(".ccl")
    ccl.write_text("complete private CCL", encoding="utf-8")
    initial = Path(runtime.paths.cfx_seed_dir) / "initial.res"
    initial.parent.mkdir(parents=True, exist_ok=True)
    initial.write_bytes(b"initial")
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
    assert calls[1][1]["ccl_file"] == ccl
    assert calls[1][1]["initial_file"] == initial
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
    definition.with_suffix(".ccl").write_text("complete private CCL", encoding="utf-8")
    runtime = container.component_runtime("compressor")
    initial = Path(runtime.paths.cfx_seed_dir) / "initial.res"
    initial.parent.mkdir(parents=True, exist_ok=True)
    initial.write_bytes(b"initial")

    with runtime.bind(_context(container, "solve-failed")):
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


def test_numeca_script_forces_cfx_compatible_cgns_before_saving(tmp_path):
    project = tmp_path / "case.trb"
    geometry = tmp_path / "case.geomTurbo"
    script = render_autogrid_script(
        project,
        geometry,
        tmp_path / "mesh" / "case",
    )
    assert f'a5_open_project("{project.resolve().as_posix()}")' in script
    assert "select_all_rows()" in script
    assert "a5_generate_b2b()" in script
    assert "a5_start_3d_generation()" in script
    assert f'a5_save_mesh("{(tmp_path / "mesh" / "case").resolve().as_posix()}")' in script


def test_numeca_validation_accepts_positive_block_mesh(tmp_path):
    output_base = tmp_path / "scheme1_v1"
    _write_minimal_cgns(output_base.with_suffix(".cgns"))
    output_base.with_suffix(".bcs").write_text("NUMBER_OF_BLOCKS 9\n", encoding="utf-8")

    assert step_support._numeca_mesh_validation_error(output_base) == ""
    assert step_support._numeca_block_count(output_base) == 9


@pytest.mark.external_assets
def test_main_mesh_pre_builds_private_three_domain_case_in_dry_run(tmp_path):
    assets = Path(__file__).resolve().parents[2] / "var" / "assets"
    complete_geometry = assets / "compressor" / "geometry" / "WP100_comp.geomTurbo"
    if not complete_geometry.is_file():
        pytest.skip("local centrifugal acceptance assets are not installed")
    container = create_application_container(
        Settings.from_env(
            {
                "ENGINE_AGENT_DATA_DIR": "runtime",
                "ENGINE_AGENT_ASSET_DIR": str(assets),
                "ENGINE_AGENT_CFD_DRY_RUN": "true",
                "ENGINE_AGENT_CFX_MIN_ITERATIONS": "410",
                "ENGINE_AGENT_CFX_MAX_ITERATIONS": "417",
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
    solve_dir = Path(runtime.paths.versioned.get_versioned_cfd_solve_dir(task_id, 1, 1))

    result = step_mesh.run_mesh_preprocessing(
        str(complete_geometry),
        scheme_index=1,
        task_timestamp="20260713_175010",
        outlet_pressure=1.91,
        task_id=task_id,
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert Path(result["def_path"]).parent == solve_dir
    assert result["domains"] == ["impeller", "diff_rad", "diff_ax"]
    ccl = Path(result["ccl_path"]).read_text(encoding="utf-8")
    assert all(f"DOMAIN: {domain}" in ccl for domain in result["domains"])
    assert "BCPsOut = 1.91 [atm]" in ccl
    assert "Minimum Number of Iterations = 410" in ccl
    assert "Maximum Number of Iterations = 417" in ccl


@pytest.mark.external_assets
def test_main_mesh_pre_clamps_minimum_to_per_run_iteration_override(tmp_path):
    assets = Path(__file__).resolve().parents[2] / "var" / "assets"
    complete_geometry = assets / "compressor" / "geometry" / "WP100_comp.geomTurbo"
    if not complete_geometry.is_file():
        pytest.skip("local centrifugal acceptance assets are not installed")
    container = create_application_container(
        Settings.from_env(
            {
                "ENGINE_AGENT_DATA_DIR": "runtime",
                "ENGINE_AGENT_ASSET_DIR": str(assets),
                "ENGINE_AGENT_CFD_DRY_RUN": "true",
                "ENGINE_AGENT_CFX_MIN_ITERATIONS": "600",
                "ENGINE_AGENT_CFX_MAX_ITERATIONS": "605",
            },
            project_root=tmp_path,
            warn_legacy=False,
        ),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    context = _context(container, "per-run-iterations")

    result = step_mesh.run_mesh_preprocessing(
        str(complete_geometry),
        scheme_index=1,
        task_timestamp="20260831_120000",
        outlet_pressure=1.91,
        task_id="task_20260831_120000_iterations",
        version=1,
        max_iterations=10,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "success"
    assert result["minimum_iterations"] == 10
    assert result["maximum_iterations"] == 10
    ccl = Path(result["ccl_path"]).read_text(encoding="utf-8")
    assert "Minimum Number of Iterations = 10" in ccl
    assert "Maximum Number of Iterations = 10" in ccl


@pytest.mark.external_assets
def test_mesh_pre_stops_on_numeca_zero_exit_intersection(monkeypatch, tmp_path):
    assets = Path(__file__).resolve().parents[2] / "var" / "assets"
    geometry = assets / "compressor" / "geometry" / "WP100_comp.geomTurbo"
    if not geometry.is_file():
        pytest.skip("local centrifugal acceptance assets are not installed")
    container = create_application_container(
        Settings.from_env(
            {
                "ENGINE_AGENT_DATA_DIR": "runtime",
                "ENGINE_AGENT_ASSET_DIR": str(assets),
                "ENGINE_AGENT_NUMECA_EXE": "iggx86_64.exe",
            },
            project_root=tmp_path,
            warn_legacy=False,
        ),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    context = _context(container, "intersection")
    task_id = "task_20260713_175010_0bb1b41a"
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    def fake_numeca_run(spec):
        assert spec.argv[0] == "iggx86_64.exe"
        return _result(
            succeeded=False,
            returncode=7,
            stdout=(
                "License file format is too old\n"
                "Error: intersection problem for row 1, Main Blade at layer 21\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(runtime.command_runner, "run", fake_numeca_run)
    result = step_mesh.run_mesh_preprocessing(
        str(geometry),
        scheme_index=1,
        task_timestamp="20260713_175010",
        task_id=task_id,
        version=1,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "error"
    assert "NUMECA failed" in result["message"]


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
    ccl = definition.with_suffix(".ccl")
    ccl.write_text("complete private CCL", encoding="utf-8")
    initial = Path(runtime.paths.cfx_seed_dir) / "initial.res"
    initial.parent.mkdir(parents=True, exist_ok=True)
    initial.write_bytes(b"initial")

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
    assert solve_arguments["ccl_file"] != ccl
    assert solve_arguments["ccl_file"].read_bytes() == ccl.read_bytes()
    assert solve_arguments["ccl_file"].parent == Path(result["res_path"]).parent
    assert solve_arguments["initial_file"] == initial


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
                "ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT": "1e-4",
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


def test_main_solve_surfaces_inner_cfx_out_failure(monkeypatch, tmp_path):
    definition = tmp_path / "failed_case.def"
    definition.write_text("definition", encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    container = _container(tmp_path)
    runtime = container.component_runtime("compressor")
    context = _context(container, "inner-failure")

    class FailedCommand:
        running = False
        timed_out = False

        def result(self):
            return _result(succeeded=False, returncode=2)

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def start_solve_case(self, *_args, **kwargs):
            output = Path(kwargs["output_directory"])
            stem = kwargs["fullname"]
            (output / f"{stem}.out").write_text(
                "forrtl: severe (47): write to READONLY file, unit 99, "
                "file E:\\private\\failed_case.out\n"
                "The ANSYS CFX partitioner exited with return code 47.\n",
                encoding="utf-8",
            )
            return FailedCommand()

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)

    result = step_solve.run_cfd_solve(
        str(definition),
        scheme_index=2,
        task_timestamp="20260826_120000",
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "error"
    assert "write to READONLY file" in result["message"]
    assert "partitioner exited with return code 47" in result["message"]
    assert "cfx5solve exit code 2" in result["message"]
    assert "private" not in result["message"]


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


@pytest.mark.parametrize(
    ("text", "variables", "spans"),
    [
        ("提取压气机50%叶高马赫数云图", ["mach"], (0.5,)),
        ("画涡轮90%叶高绝对马赫数等值线", ["mach_stn"], (0.9,)),
        ("我想看涡轮温度场云图", ["static_temperature"], (0.5,)),
        (
            "输出10%、50%、90%叶高的总压和静熵云图",
            ["total_pressure_stn", "static_entropy"],
            (0.1, 0.5, 0.9),
        ),
        (
            "帮我看一下压气机10/50/90%叶高的静压分布",
            ["static_pressure"],
            (0.1, 0.5, 0.9),
        ),
    ],
)
def test_b2b_natural_language_contract(text, variables, spans):
    request = parse_b2b_request(text)

    assert request is not None
    assert [item.key for item in request.variables] == variables
    assert request.spans == spans


def test_b2b_scalar_question_is_not_an_execution_request():
    assert parse_b2b_request("这个方案效率是多少？") is None
    assert parse_b2b_request("不要画云图，只告诉我效率") is None
    with pytest.raises(UnsupportedB2BVariableError, match="整体性能指标"):
        parse_b2b_request("画50%叶高pressure ratio contour")


def test_b2b_session_uses_official_turbo_view_and_hides_axes(tmp_path):
    request = parse_b2b_request("提取50%叶高马赫数云图")
    assert request is not None

    session = build_b2b_session("compressor", request, tmp_path)

    assert "PlotToolsExt::CreateBladetoBladeContourView" in session
    assert "new TurboSystemExt" in session
    assert "'Mach Number'" in session
    assert "Axis Visibility = false" in session
    assert "Border Visibility = false" in session
    assert "Ruler Visibility = false" in session
    assert ", 0.5, 24" in session


def test_b2b_crop_removes_ansys_corner_and_keeps_plot(tmp_path):
    from PIL import Image, ImageDraw

    source = tmp_path / "raw.png"
    output = tmp_path / "cropped.png"
    image = Image.new("RGB", (1600, 900), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((180, 150, 1380, 760), outline="black", width=4)
    draw.line((200, 500, 1360, 330), fill="blue", width=8)
    draw.rectangle((1390, 20, 1570, 100), fill="black")
    image.save(source)

    metadata = crop_cfx_hardcopy(source, output)

    assert output.is_file()
    assert metadata["raw_dimensions"] == [1600, 900]
    assert metadata["cropped_dimensions"][0] >= 1200
    assert metadata["cropped_dimensions"][1] >= 600
    assert metadata["crop_box"][2] < 1570
