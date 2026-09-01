from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable

import pytest

from scripts.validate_external import (
    ACCEPTANCE_MODES,
    CHAINS,
    RunRequest,
    ValidationRefused,
    build_inspection,
    build_parser,
    collect_license_health,
    main,
    run_validation,
)
from engine_agent.engineering.compressor.contracts import (
    BLADE_PARAMETER_DEFAULTS,
    BLADE_PARAMETER_NAMES,
    BLADE_PARAMETER_SPECS,
)
from engine_agent.platform.process import CommandResult, CommandSpec
from engine_agent.platform.settings import Settings

pytestmark = pytest.mark.unit


class FakeRunner:
    def __init__(self, callback: Callable[[CommandSpec], CommandResult]) -> None:
        self._callback = callback
        self.specs: list[CommandSpec] = []

    def run(self, spec: CommandSpec) -> CommandResult:
        self.specs.append(spec)
        return self._callback(spec)


def _successful_result(spec: CommandSpec) -> CommandResult:
    return CommandResult(
        argv=tuple(spec.argv),
        returncode=0,
        stdout="",
        stderr="",
        duration_seconds=0.01,
    )


def _write(path: Path, content: bytes = b"fixture", *, executable: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if executable:
        path.chmod(path.stat().st_mode | 0o111)
    return path


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _configured_project(tmp_path: Path) -> tuple[Settings, dict[str, str], dict[str, Path]]:
    paths = {
        "model": _write(tmp_path / "assets/models/best_model_in_validation.pth", b"model-v1"),
        "geometry": _write(
            tmp_path / "assets/geometry/blade3d_cen.exe",
            b"geometry-v1",
            executable=True,
        ),
        "structural_blade_dtrans": _write(
            tmp_path / "assets/structural/Blade_DTrans.exe",
            b"dtrans-v1",
            executable=True,
        ),
        "structural_blade_mesh": _write(
            tmp_path / "assets/structural/Blade_mesh.exe",
            b"mesh-v1",
            executable=True,
        ),
        "structural_solve": _write(
            tmp_path / "assets/structural/Solve_3D20.exe",
            b"structural-v1",
            executable=True,
        ),
        "cfx_seed": _write(tmp_path / "assets/cfx/WP100_Comp_170W.trb", b"seed-v1"),
        "numeca": _write(tmp_path / "bin/numeca.exe", b"numeca-v1", executable=True),
        "cfx_pre": _write(tmp_path / "bin/cfx-pre.exe", b"pre-v1", executable=True),
        "cfx_solve": _write(tmp_path / "bin/cfx-solve.exe", b"solve-v1", executable=True),
        "cfx_post": _write(tmp_path / "bin/cfx-post.exe", b"post-v1", executable=True),
        "cfx_stop": _write(tmp_path / "bin/cfx-stop.exe", b"stop-v1", executable=True),
    }
    for name in (
        "best_hyperparameters.json",
        "design_parameters_results_delivery.csv",
        "fm_cfg.pth",
        "model_input_parameter_ranges.csv",
    ):
        _write(tmp_path / "assets/models" / name, f"model:{name}".encode())
    for name in (
        "WP100_Comp_base.def",
        "initial.res",
        "centrifugal_template.ccl",
        "performance.cse",
        "whole_flowpath_multispan.cse",
    ):
        _write(tmp_path / "assets/cfx" / name, f"seed:{name}".encode())
    for name in (
        "design_para2d_span.json",
        "design3d_input.json",
        "filtered_hub_casing.json",
        "flowpath_geom.json",
        "project_id.json",
        "row_basic.json",
        "WP100_comp.geomTurbo",
        "WP100_impeller_template.geomTurbo",
        "matlab_runtime/installer/MyAppInstaller_mcr.exe",
    ):
        _write(tmp_path / "assets/geometry" / name, f"geometry:{name}".encode())
    for name in (
        "Bladename.dat",
        "libiomp5md.dll",
        "MeshPar.dat",
        "strBC.dat",
        "strmat.dat",
        "TBc.dat",
        "Tmat.dat",
        "WP100_comp.geomTurbo",
    ):
        _write(tmp_path / "assets/structural" / name, f"structural:{name}".encode())
    environ = {
        "ENGINE_AGENT_ASSET_DIR": str(tmp_path / "assets"),
        "ENGINE_AGENT_MODEL_DIR": str(tmp_path / "assets/models"),
        "ENGINE_AGENT_GEOMETRY_ASSET_DIR": str(tmp_path / "assets/geometry"),
        "ENGINE_AGENT_CFX_SEED_DIR": str(tmp_path / "assets/cfx"),
        "ENGINE_AGENT_STRUCTURAL_ASSET_DIR": str(tmp_path / "assets/structural"),
        "ENGINE_AGENT_NUMECA_EXE": str(paths["numeca"]),
        "ENGINE_AGENT_CFX_PRE_EXE": str(paths["cfx_pre"]),
        "ENGINE_AGENT_CFX_SOLVE_EXE": str(paths["cfx_solve"]),
        "ENGINE_AGENT_CFX_POST_EXE": str(paths["cfx_post"]),
        "ENGINE_AGENT_CFX_STOP_EXE": str(paths["cfx_stop"]),
    }
    settings = Settings.from_env(environ, project_root=tmp_path, warn_legacy=False)
    return settings, environ, paths


def _run_inputs(
    tmp_path: Path,
    *,
    chain: str,
    executable: Path,
    commands: int = 1,
    acceptance_mode: str = "component",
) -> tuple[RunRequest, dict[str, Path]]:
    if acceptance_mode == "full-chain":
        case_document = {
            "schema_version": 1,
            "parameter_names": list(BLADE_PARAMETER_NAMES),
            "design_parameters": list(BLADE_PARAMETER_DEFAULTS),
        }
    else:
        case_document = {"case": 1}
    case = _write(
        tmp_path / "acceptance/case.json",
        json.dumps(case_document).encode(),
    )
    case_sha256 = _sha256(case.read_bytes())
    golden_document: dict[str, object] = {
        "schema_version": 2,
        "chain": chain,
        "acceptance_mode": acceptance_mode,
        "case_sha256": case_sha256,
        "artifacts": [
            {
                "command": 1,
                "path": "results/result-0.bin",
                "sha256": _sha256(b"generated-result"),
            }
        ],
        "metrics": [],
    }
    if acceptance_mode == "full-chain":
        golden_document["design_dimension"] = 22
    golden = _write(
        tmp_path / "acceptance/golden.json",
        json.dumps(golden_document).encode(),
    )
    license_evidence = _write(tmp_path / "acceptance/license.txt", b"license-ok")
    cwd = tmp_path / "work"
    cwd.mkdir(parents=True, exist_ok=True)
    command_spec = tmp_path / "acceptance/commands.json"
    command_entries = []
    for index in range(commands):
        argv = [str(executable), "--reviewed", str(index)]
        if acceptance_mode == "full-chain" and index == 0:
            argv = [str(executable), "--case-manifest", str(case.resolve()), *argv[1:]]
        command_entries.append(
            {
                "argv": argv,
                "cwd": str(cwd),
                "expected_outputs": [f"results/result-{index}.bin"],
            }
        )
    document = {
        "schema_version": 2,
        "chain": chain,
        "case_sha256": case_sha256,
        "commands": command_entries,
    }
    if acceptance_mode == "full-chain":
        document["case_binding"] = {"command": 1, "argv_index": 2}
    command_spec.write_text(json.dumps(document), encoding="utf-8")
    request = RunRequest(
        chain=chain,
        case=case,
        golden=golden,
        license_evidence=license_evidence,
        command_spec=command_spec,
        output=tmp_path / "evidence/run.json",
        timeout_seconds=12.5,
        acknowledge_commercial_software=True,
        acceptance_mode=acceptance_mode,
    )
    return request, {
        "case": case,
        "golden": golden,
        "license": license_evidence,
        "command_spec": command_spec,
    }


def test_inspect_is_deterministic_and_hashes_all_external_inputs(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)

    first = build_inspection(settings=settings, environ=environ)
    second = build_inspection(settings=settings, environ=environ)

    assert first == second
    assert first["mode"] == "inspect"
    model_inventory = first["assets"]["models"]
    model_records = {item["path"]: item for item in model_inventory["files"]}
    assert model_inventory["complete"] is True
    assert len(model_inventory["required_files"]) == 5
    assert model_records["best_model_in_validation.pth"] == {
        "path": "best_model_in_validation.pth",
        "size": len(b"model-v1"),
        "sha256": _sha256(b"model-v1"),
    }
    assert first["assets"]["cfx_seed"]["complete"] is True
    assert len(first["assets"]["cfx_seed"]["required_files"]) == 6
    assert first["assets"]["cfx_seed"]["files"][0]["sha256"] == _sha256(b"seed-v1")
    assert first["executables"]["geometry"]["sha256"] == _sha256(b"geometry-v1")
    assert first["executables"]["numeca"]["sha256"] == _sha256(b"numeca-v1")
    assert all(first["ready"].values())
    assert Path(first["paths"]["default_output"]) == (
        tmp_path / "var/releases/validation/external-inspect.json"
    )
    assert paths["model"].is_file()


def test_inspection_without_probe_has_no_license_health_section(tmp_path: Path) -> None:
    settings, environ, _ = _configured_project(tmp_path)

    document = build_inspection(settings=settings, environ=environ)

    assert "license_health" not in document


def test_inspection_embeds_injected_license_probe(tmp_path: Path) -> None:
    settings, environ, _ = _configured_project(tmp_path)

    document = build_inspection(
        settings=settings,
        environ=environ,
        license_probe=lambda: {"skipped": True, "reason": "probe disabled in test"},
    )

    assert document["license_health"] == {
        "skipped": True,
        "reason": "probe disabled in test",
    }
    assert "license_health" not in document["ready"]


def test_license_health_reports_services_port_and_hostname_mismatch(
    tmp_path: Path,
) -> None:
    lic = tmp_path / "splm6.lic"
    lic.write_text(
        "SERVER DTRC-ZXL ID=201105555 28000\nVENDOR ugslmd\n",
        encoding="utf-8",
    )
    canned = json.dumps(
        {
            "services": [
                {
                    "name": "ANSYS, Inc. License Manager CVD",
                    "found": True,
                    "service_name": "ANSYS, Inc. License Manager CVD",
                    "status": "Stopped",
                    "start_type": "Automatic",
                }
            ],
            # ConvertTo-Json 会把单元素数组折叠成对象，探测方必须兼容。
            "port_listeners": {
                "pid": 4321,
                "process": "numeca",
                "local_address": "0.0.0.0",
            },
        }
    )
    seen_scripts: list[str] = []

    def fake_powershell(script: str) -> str:
        seen_scripts.append(script)
        return canned

    report = collect_license_health(
        environ={
            "COMPUTERNAME": "DTRC-ZXL-PC",
            "ENGINE_AGENT_SIEMENS_LICENSE_FILE": str(lic),
            "SPLM_LICENSE_SERVER": "28000@dtrc-zxl",
        },
        run_powershell=fake_powershell,
        windows=True,
    )

    assert report["skipped"] is False
    assert report["services"][0]["status"] == "Stopped"
    assert report["port"]["number"] == 1055
    assert report["port"]["listeners"] == [
        {"pid": 4321, "process": "numeca", "local_address": "0.0.0.0"}
    ]
    assert report["siemens_license"]["server_hostname"] == "DTRC-ZXL"
    assert report["siemens_license"]["hostname_matches"] is False
    assert report["environment"]["SPLM_LICENSE_SERVER"] == "28000@dtrc-zxl"
    assert "1055" in seen_scripts[0]


def test_license_health_skips_off_windows() -> None:
    report = collect_license_health(environ={}, windows=False)

    assert report["skipped"] is True
    assert "reason" in report


def test_license_health_flags_empty_probe_output() -> None:
    report = collect_license_health(
        environ={"COMPUTERNAME": "HOST"},
        run_powershell=lambda script: "",
        windows=True,
    )

    assert any("无输出" in item for item in report["errors"])
    assert report["services"] == []


def test_license_health_degrades_probe_failure_to_error_entry() -> None:
    def broken_powershell(script: str) -> str:
        raise RuntimeError("powershell missing")

    report = collect_license_health(
        environ={"COMPUTERNAME": "HOST"},
        run_powershell=broken_powershell,
        windows=True,
    )

    assert report["skipped"] is False
    assert any("PowerShell" in item for item in report["errors"])
    assert report["services"] == []
    assert report["port"]["listeners"] == []


def test_cli_defaults_to_read_only_inspect_and_writes_only_with_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, environ, _ = _configured_project(tmp_path)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    output = tmp_path / "evidence/inspect.json"

    assert (
        main(
            [
                "--project-root",
                str(tmp_path),
                "--output",
                str(output),
                "--no-license-health",
            ]
        )
        == 0
    )
    stdout_only = capsys.readouterr().out

    assert json.loads(stdout_only)["mode"] == "inspect"
    assert "license_health" not in json.loads(stdout_only)
    assert not output.exists()
    assert not output.parent.exists()

    assert (
        main(
            [
                "inspect",
                "--project-root",
                str(tmp_path),
                "--output",
                str(output),
                "--write",
                "--no-license-health",
            ]
        )
        == 0
    )
    written_stdout = capsys.readouterr().out
    assert output.read_text(encoding="utf-8") == written_stdout


def test_run_refuses_without_commercial_acknowledgement(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    request = RunRequest(
        chain=request.chain,
        case=request.case,
        golden=request.golden,
        license_evidence=request.license_evidence,
        command_spec=request.command_spec,
        output=request.output,
        timeout_seconds=request.timeout_seconds,
        acknowledge_commercial_software=False,
    )
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="acknowledgement"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


@pytest.mark.parametrize("missing", ["case", "license"])
def test_run_refuses_missing_case_or_license_before_execution(
    tmp_path: Path,
    missing: str,
) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, inputs = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    inputs[missing].unlink()
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="does not exist"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


def test_run_refuses_missing_configured_software_before_execution(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="cfx-solve", executable=paths["cfx_solve"])
    paths["cfx_solve"].unlink()
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="required executable is unavailable: cfx_solve"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


def test_run_refuses_command_spec_that_does_not_invoke_selected_chain(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="cfx-pre", executable=paths["cfx_post"])
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="does not explicitly invoke.*cfx_pre"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


def test_fake_runner_captures_reviewed_command_timeout_and_hash_evidence(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, inputs = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])

    def succeed(spec: CommandSpec) -> CommandResult:
        output = Path(spec.expected_outputs[0])
        _write(output, b"generated-result")
        return CommandResult(
            argv=tuple(spec.argv),
            returncode=0,
            stdout="solver stdout",
            stderr="",
            duration_seconds=0.25,
        )

    runner = FakeRunner(succeed)
    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=runner,
    )

    assert evidence["status"] == "success"
    assert len(runner.specs) == 1
    assert runner.specs[0].timeout == 12.5
    assert runner.specs[0].argv == (
        str(paths["geometry"]),
        "--reviewed",
        "0",
    )
    assert evidence["inputs"]["case"]["sha256"] == _sha256(inputs["case"].read_bytes())
    assert evidence["inputs"]["golden"]["sha256"] == _sha256(inputs["golden"].read_bytes())
    assert evidence["inputs"]["license"]["sha256"] == _sha256(inputs["license"].read_bytes())
    command = evidence["commands"][0]
    assert command["success"] is True
    assert command["output_freshness"][0]["created"] is True
    assert command["output_freshness"][0]["fresh"] is True
    assert command["stdout_sha256"] == _sha256(b"solver stdout")
    assert command["output_evidence"][0]["sha256"] == _sha256(b"generated-result")
    assert evidence["golden_validation"] == {
        "success": True,
        "comparisons": [
            {
                "kind": "artifact_sha256",
                "command": 1,
                "path": str(tmp_path / "work/results/result-0.bin"),
                "expected_sha256": _sha256(b"generated-result"),
                "actual_sha256": _sha256(b"generated-result"),
                "success": True,
            }
        ],
    }


@pytest.mark.parametrize(
    "failure",
    ["timeout", "nonzero", "missing-output", "lying-success", "dry-run"],
)
def test_failed_fake_command_is_never_reported_as_success(
    tmp_path: Path,
    failure: str,
) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(
        tmp_path,
        chain="geometry",
        executable=paths["geometry"],
        commands=2,
    )

    def fail(spec: CommandSpec) -> CommandResult:
        common = {
            "argv": tuple(spec.argv),
            "stdout": "partial",
            "stderr": "failed",
            "duration_seconds": 12.5,
        }
        if failure == "timeout":
            return CommandResult(returncode=None, timed_out=True, terminated=True, **common)
        if failure == "nonzero":
            return CommandResult(returncode=9, **common)
        if failure == "missing-output":
            return CommandResult(
                returncode=0,
                missing_outputs=(Path(spec.expected_outputs[0]),),
                **common,
            )
        if failure == "dry-run":
            return CommandResult(returncode=None, dry_run=True, **common)
        return CommandResult(returncode=0, **common)

    runner = FakeRunner(fail)
    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=runner,
    )

    assert evidence["status"] == "failed"
    assert evidence["commands"][0]["success"] is False
    assert len(evidence["commands"]) == 1
    assert len(runner.specs) == 1


def test_parser_exposes_windows_component_and_full_chain_modes() -> None:
    parser = build_parser()

    for chain in CHAINS:
        arguments = parser.parse_args(
            [
                "run",
                "--chain",
                chain,
                "--acknowledge-commercial-software",
                "--case",
                "case",
                "--golden",
                "golden",
                "--license-evidence",
                "license",
                "--command-spec",
                "commands.json",
                "--output",
                "evidence.json",
                "--timeout",
                "10",
            ]
        )
        assert arguments.chain == chain
        assert arguments.acceptance_mode == "component"

    assert set(CHAINS) == {
        "geometry",
        "numeca",
        "cfx-pre",
        "cfx-solve",
        "cfx-post",
        "cfx-stop",
        "structural",
        "full-chain",
    }
    assert set(ACCEPTANCE_MODES) == {"component", "full-chain"}

    full_chain = parser.parse_args(
        [
            "run",
            "--chain",
            "full-chain",
            "--acceptance-mode",
            "full-chain",
            "--acknowledge-commercial-software",
            "--case",
            "case",
            "--golden",
            "golden",
            "--license-evidence",
            "license",
            "--command-spec",
            "commands.json",
            "--output",
            "evidence.json",
            "--timeout",
            "10",
        ]
    )
    assert full_chain.acceptance_mode == "full-chain"


def test_inspect_requires_complete_default_assets_or_explicit_complete_sets(
    tmp_path: Path,
) -> None:
    settings, environ, _ = _configured_project(tmp_path)
    (tmp_path / "assets/models/fm_cfg.pth").unlink()
    (tmp_path / "assets/cfx/initial.res").unlink()

    incomplete = build_inspection(settings=settings, environ=environ)

    assert incomplete["ready"]["models"] is False
    assert incomplete["assets"]["models"]["missing_required_files"] == ["fm_cfg.pth"]
    assert incomplete["ready"]["cfx_seed"] is False
    assert incomplete["assets"]["cfx_seed"]["missing_required_files"] == ["initial.res"]

    explicit = dict(environ)
    explicit["ENGINE_AGENT_REQUIRED_MODEL_ASSETS"] = json.dumps(
        ["best_model_in_validation.pth"]
    )
    explicit["ENGINE_AGENT_REQUIRED_CFX_SEED_ASSETS"] = json.dumps(
        ["WP100_Comp_170W.trb"]
    )
    configured = build_inspection(settings=settings, environ=explicit)

    assert configured["ready"]["models"] is True
    assert configured["ready"]["cfx_seed"] is True
    assert configured["assets"]["models"]["required_files"] == [
        "best_model_in_validation.pth"
    ]
    assert configured["assets"]["cfx_seed"]["required_files"] == [
        "WP100_Comp_170W.trb"
    ]


def test_invalid_explicit_asset_set_is_refused(tmp_path: Path) -> None:
    settings, environ, _ = _configured_project(tmp_path)
    environ["ENGINE_AGENT_REQUIRED_MODEL_ASSETS"] = '["../outside.pth"]'

    with pytest.raises(ValidationRefused, match="relative paths"):
        build_inspection(settings=settings, environ=environ)


def test_malformed_golden_is_refused_before_execution(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    request.golden.write_text('{"answer": 2}', encoding="utf-8")
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="unknown fields"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


@pytest.mark.parametrize("document_name", ["command_spec", "golden"])
def test_case_sha256_must_bind_both_reviewed_documents(
    tmp_path: Path,
    document_name: str,
) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, inputs = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    document_path = inputs[document_name]
    document = json.loads(document_path.read_text(encoding="utf-8"))
    document["case_sha256"] = "0" * 64
    document_path.write_text(json.dumps(document), encoding="utf-8")
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="case_sha256 does not match"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


@pytest.mark.parametrize("document_name", ["command_spec", "golden"])
def test_legacy_acceptance_schema_is_explicitly_refused(
    tmp_path: Path,
    document_name: str,
) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, inputs = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    document_path = inputs[document_name]
    document = json.loads(document_path.read_text(encoding="utf-8"))
    document.pop("schema_version")
    document_path.write_text(json.dumps(document), encoding="utf-8")
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="schema_version"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


def test_expected_outputs_must_be_globally_unique_before_execution(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(
        tmp_path,
        chain="geometry",
        executable=paths["geometry"],
        commands=2,
    )
    command_spec = json.loads(request.command_spec.read_text(encoding="utf-8"))
    command_spec["commands"][1]["expected_outputs"] = ["results/result-0.bin"]
    request.command_spec.write_text(json.dumps(command_spec), encoding="utf-8")
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="globally unique"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


def test_golden_artifact_hash_mismatch_fails_acceptance(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    golden = json.loads(request.golden.read_text(encoding="utf-8"))
    golden["artifacts"][0]["sha256"] = "0" * 64
    request.golden.write_text(json.dumps(golden), encoding="utf-8")

    def succeed(spec: CommandSpec) -> CommandResult:
        _write(Path(spec.expected_outputs[0]), b"generated-result")
        return _successful_result(spec)

    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=FakeRunner(succeed),
    )

    assert evidence["commands"][0]["success"] is True
    assert evidence["golden_validation"]["success"] is False
    assert evidence["golden_validation"]["comparisons"][0]["actual_sha256"] == _sha256(
        b"generated-result"
    )
    assert evidence["status"] == "failed"


@pytest.mark.parametrize(
    "mutated_input",
    ["case", "golden", "license", "command_spec"],
)
def test_input_toctou_is_detected_after_fake_command(
    tmp_path: Path,
    mutated_input: str,
) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, inputs = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])

    def mutate_input(spec: CommandSpec) -> CommandResult:
        _write(Path(spec.expected_outputs[0]), b"generated-result")
        target = inputs[mutated_input]
        target.write_bytes(target.read_bytes() + b"\nchanged-during-command")
        return _successful_result(spec)

    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=FakeRunner(mutate_input),
    )

    assert evidence["accepted"] is False
    assert evidence["status"] == "failed"
    assert evidence["commands"][0]["success"] is False
    assert evidence["commands"][0]["input_integrity_success"] is False
    assert evidence["input_integrity"]["success"] is False
    after_command = next(
        check
        for check in evidence["input_integrity"]["checks"]
        if check["stage"] == "after_command_1"
    )
    assert after_command["inputs"][mutated_input]["unchanged"] is False
    assert evidence["input_integrity"]["checks"][-1]["stage"] == "final"


def test_final_input_rehash_can_revoke_otherwise_successful_acceptance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import scripts.validate_external as harness

    settings, environ, paths = _configured_project(tmp_path)
    request, inputs = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    original_evaluate = harness._evaluate_golden

    def evaluate_then_mutate(contract):
        result = original_evaluate(contract)
        inputs["license"].write_bytes(b"changed-after-golden")
        return result

    monkeypatch.setattr(harness, "_evaluate_golden", evaluate_then_mutate)

    def succeed(spec: CommandSpec) -> CommandResult:
        _write(Path(spec.expected_outputs[0]), b"generated-result")
        return _successful_result(spec)

    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=FakeRunner(succeed),
    )

    assert evidence["commands"][0]["success"] is True
    assert evidence["golden_validation"]["success"] is True
    assert evidence["accepted"] is False
    assert evidence["status"] == "failed"
    final = evidence["input_integrity"]["checks"][-1]
    assert final["stage"] == "final"
    assert final["inputs"]["license"]["unchanged"] is False


@pytest.mark.parametrize(
    ("actual", "expected", "absolute_tolerance", "accepted"),
    [
        (0.8605, 0.86, 0.001, True),
        (0.865, 0.86, 0.001, False),
    ],
)
def test_numeric_golden_metrics_use_explicit_tolerance(
    tmp_path: Path,
    actual: float,
    expected: float,
    absolute_tolerance: float,
    accepted: bool,
) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    golden = json.loads(request.golden.read_text(encoding="utf-8"))
    golden["artifacts"] = []
    golden["metrics"] = [
        {
            "command": 1,
            "path": "results/result-0.bin",
            "json_path": ["performance", "efficiency"],
            "expected": expected,
            "absolute_tolerance": absolute_tolerance,
            "relative_tolerance": 0.0,
        }
    ]
    request.golden.write_text(json.dumps(golden), encoding="utf-8")

    def succeed(spec: CommandSpec) -> CommandResult:
        _write(
            Path(spec.expected_outputs[0]),
            json.dumps({"performance": {"efficiency": actual}}).encode(),
        )
        return _successful_result(spec)

    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=FakeRunner(succeed),
    )

    comparison = evidence["golden_validation"]["comparisons"][0]
    assert comparison["actual"] == actual
    assert comparison["absolute_tolerance"] == absolute_tolerance
    assert comparison["success"] is accepted
    assert (evidence["status"] == "success") is accepted


def test_preexisting_unchanged_output_cannot_impersonate_current_run(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    output = _write(tmp_path / "work/results/result-0.bin", b"generated-result")
    runner = FakeRunner(_successful_result)

    with pytest.raises(ValidationRefused, match="clean output directory"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=runner,
        )

    assert output.is_file()
    assert runner.specs == []


def test_preexisting_output_cannot_be_rescued_by_touching_mtime(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    output = _write(tmp_path / "work/results/result-0.bin", b"generated-result")
    runner = FakeRunner(lambda spec: pytest.fail("touch callback must never run"))

    with pytest.raises(ValidationRefused, match="must not exist before the run"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=runner,
        )

    assert output.is_file()
    assert runner.specs == []


def test_expected_output_must_remain_inside_explicit_cwd(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(tmp_path, chain="geometry", executable=paths["geometry"])
    command_spec = json.loads(request.command_spec.read_text(encoding="utf-8"))
    command_spec["commands"][0]["expected_outputs"] = ["../escape.bin"]
    request.command_spec.write_text(json.dumps(command_spec), encoding="utf-8")
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    with pytest.raises(ValidationRefused, match="escapes cwd"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


def test_structural_chain_is_ordered_and_consumes_each_previous_output(
    tmp_path: Path,
) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(
        tmp_path,
        chain="structural",
        executable=paths["structural_blade_dtrans"],
    )
    cwd = tmp_path / "work"
    executables = [
        paths["structural_blade_dtrans"],
        paths["structural_blade_mesh"],
        paths["structural_solve"],
    ]
    outputs = ["results/transformed.bin", "results/mesh.bin", "results/solve.bin"]
    commands = []
    for index, (executable, output) in enumerate(zip(executables, outputs, strict=True)):
        argv = [str(executable), "--reviewed", str(index)]
        command: dict[str, object] = {
            "argv": argv,
            "cwd": str(cwd),
            "expected_outputs": [output],
        }
        if index:
            source_output = outputs[index - 1]
            command["argv"] = [
                str(executable),
                "--input-artifact",
                str((cwd / source_output).resolve()),
                "--reviewed",
                str(index),
            ]
            command["input_bindings"] = [
                {
                    "source_command": index,
                    "source_output": source_output,
                    "argv_index": 2,
                }
            ]
        commands.append(command)
    command_spec = json.loads(request.command_spec.read_text(encoding="utf-8"))
    command_spec["commands"] = commands
    request.command_spec.write_text(json.dumps(command_spec), encoding="utf-8")
    golden = json.loads(request.golden.read_text(encoding="utf-8"))
    golden["artifacts"] = [
        {
            "command": 3,
            "path": outputs[2],
            "sha256": _sha256(b"structural-2"),
        }
    ]
    request.golden.write_text(json.dumps(golden), encoding="utf-8")

    def succeed(spec: CommandSpec) -> CommandResult:
        index = int(spec.argv[-1])
        _write(Path(spec.expected_outputs[0]), f"structural-{index}".encode())
        return _successful_result(spec)

    runner = FakeRunner(succeed)
    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=runner,
    )

    assert evidence["status"] == "success"
    assert [Path(spec.argv[0]) for spec in runner.specs] == executables
    assert evidence["input_integrity"]["success"] is True
    assert [check["stage"] for check in evidence["input_integrity"]["checks"]] == [
        "baseline",
        "after_preflight",
        "before_command_1",
        "after_command_1",
        "before_command_2",
        "after_command_2",
        "before_command_3",
        "after_command_3",
        "final",
    ]

    wrong_order = json.loads(json.dumps(command_spec))
    wrong_order["commands"][0]["argv"][0], wrong_order["commands"][1]["argv"][0] = (
        wrong_order["commands"][1]["argv"][0],
        wrong_order["commands"][0]["argv"][0],
    )
    request.command_spec.write_text(json.dumps(wrong_order), encoding="utf-8")
    refusing_runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))
    with pytest.raises(ValidationRefused, match="structural command order"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=refusing_runner,
        )

    missing_dependency = json.loads(json.dumps(command_spec))
    missing_dependency["commands"][1].pop("input_bindings")
    request.command_spec.write_text(json.dumps(missing_dependency), encoding="utf-8")
    with pytest.raises(ValidationRefused, match="structural command 2 requires"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=refusing_runner,
        )
    assert refusing_runner.specs == []


def test_full_chain_case_locks_parameter_order_and_domain_bounds(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(
        tmp_path,
        chain="full-chain",
        executable=paths["geometry"],
        acceptance_mode="full-chain",
    )
    original = json.loads(request.case.read_text(encoding="utf-8"))
    runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))

    wrong_order = json.loads(json.dumps(original))
    wrong_order["parameter_names"][0], wrong_order["parameter_names"][1] = (
        wrong_order["parameter_names"][1],
        wrong_order["parameter_names"][0],
    )
    request.case.write_text(json.dumps(wrong_order), encoding="utf-8")
    with pytest.raises(ValidationRefused, match="BLADE_PARAMETER_SPECS order"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    out_of_bounds = json.loads(json.dumps(original))
    out_of_bounds["design_parameters"][0] = BLADE_PARAMETER_SPECS[0].minimum - 1
    request.case.write_text(json.dumps(out_of_bounds), encoding="utf-8")
    with pytest.raises(ValidationRefused, match="outside"):
        run_validation(request, settings=settings, environ=environ, runner=runner)

    assert runner.specs == []


def test_full_chain_mode_requires_all_tools_and_records_22d_evidence(tmp_path: Path) -> None:
    settings, environ, paths = _configured_project(tmp_path)
    request, _ = _run_inputs(
        tmp_path,
        chain="full-chain",
        executable=paths["geometry"],
        acceptance_mode="full-chain",
    )
    executables = [
        paths["geometry"],
        paths["numeca"],
        paths["cfx_pre"],
        paths["cfx_solve"],
        paths["cfx_post"],
        paths["structural_blade_dtrans"],
        paths["structural_blade_mesh"],
        paths["structural_solve"],
    ]
    cwd = tmp_path / "work"
    case_sha256 = _sha256(request.case.read_bytes())
    command_entries = [
        {
            "argv": [str(executable), "--reviewed", str(index)],
            "cwd": str(cwd),
            "expected_outputs": [
                "results/engineering.json" if index == 7 else f"results/full-{index}.bin"
            ],
        }
        for index, executable in enumerate(executables)
    ]
    command_entries[0]["argv"] = [
        str(executables[0]),
        "--case-manifest",
        str(request.case.resolve()),
        "--reviewed",
        "0",
    ]
    for index in range(1, 8):
        source_output = f"results/full-{index - 1}.bin"
        command_entries[index]["argv"] = [
            str(executables[index]),
            "--input-artifact",
            str((cwd / source_output).resolve()),
            "--reviewed",
            str(index),
        ]
        command_entries[index]["input_bindings"] = [
            {
                "source_command": index,
                "source_output": source_output,
                "argv_index": 2,
            }
        ]
    command_spec = {
        "schema_version": 2,
        "chain": "full-chain",
        "case_sha256": case_sha256,
        "case_binding": {"command": 1, "argv_index": 2},
        "commands": command_entries,
    }
    request.command_spec.write_text(json.dumps(command_spec), encoding="utf-8")
    golden = json.loads(request.golden.read_text(encoding="utf-8"))
    golden["artifacts"] = [
        {
            "command": index + 1,
            "path": f"results/full-{index}.bin",
            "sha256": _sha256(f"full-{index}".encode()),
        }
        for index in range(7)
    ]
    golden["metrics"] = [
        {
            "command": 8,
            "path": "results/engineering.json",
            "json_path": ["engineering", "IsEff2"],
            "expected": 0.76,
            "absolute_tolerance": 0.001,
            "relative_tolerance": 0.0,
        }
    ]
    request.golden.write_text(json.dumps(golden), encoding="utf-8")

    def succeed(spec: CommandSpec) -> CommandResult:
        index = int(spec.argv[-1])
        content = (
            json.dumps({"engineering": {"IsEff2": 0.76}}).encode()
            if index == 7
            else f"full-{index}".encode()
        )
        _write(Path(spec.expected_outputs[0]), content)
        return _successful_result(spec)

    runner = FakeRunner(succeed)
    evidence = run_validation(
        request,
        settings=settings,
        environ=environ,
        runner=runner,
    )

    assert evidence["status"] == "success"
    assert evidence["acceptance_mode"] == "full-chain"
    assert evidence["acceptance_contract"]["design_dimension"] == 22
    assert len(evidence["commands"]) == len(executables)
    assert len(evidence["golden_validation"]["comparisons"]) == 8
    assert [Path(spec.argv[0]) for spec in runner.specs] == executables

    command_spec["commands"][0]["argv"][0], command_spec["commands"][1]["argv"][0] = (
        command_spec["commands"][1]["argv"][0],
        command_spec["commands"][0]["argv"][0],
    )
    request.command_spec.write_text(json.dumps(command_spec), encoding="utf-8")
    refusing_runner = FakeRunner(lambda spec: pytest.fail(f"unexpected execution: {spec.argv}"))
    with pytest.raises(ValidationRefused, match="full-chain command order"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=refusing_runner,
        )
    assert refusing_runner.specs == []

    command_spec["commands"][0]["argv"][0], command_spec["commands"][1]["argv"][0] = (
        command_spec["commands"][1]["argv"][0],
        command_spec["commands"][0]["argv"][0],
    )
    command_spec["case_binding"]["argv_index"] = 1
    request.command_spec.write_text(json.dumps(command_spec), encoding="utf-8")
    with pytest.raises(ValidationRefused, match="case_binding.*absolute argv"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=refusing_runner,
        )

    command_spec["case_binding"]["argv_index"] = 2
    request.command_spec.write_text(json.dumps(command_spec), encoding="utf-8")
    incomplete_golden = json.loads(json.dumps(golden))
    incomplete_golden["artifacts"] = incomplete_golden["artifacts"][:-1]
    request.golden.write_text(json.dumps(incomplete_golden), encoding="utf-8")
    with pytest.raises(ValidationRefused, match="commands 1 through 8"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=refusing_runner,
        )

    artifact_only_golden = json.loads(json.dumps(golden))
    engineering_content = json.dumps({"engineering": {"efficiency": 0.86}}).encode()
    artifact_only_golden["artifacts"].append(
        {
            "command": 8,
            "path": "results/engineering.json",
            "sha256": _sha256(engineering_content),
        }
    )
    artifact_only_golden["metrics"] = []
    request.golden.write_text(json.dumps(artifact_only_golden), encoding="utf-8")
    with pytest.raises(ValidationRefused, match="engineering JSON numeric metric"):
        run_validation(
            request,
            settings=settings,
            environ=environ,
            runner=refusing_runner,
        )
    assert refusing_runner.specs == []

    valid_dependency_spec = json.loads(json.dumps(command_spec))
    dependency_variants = []

    missing_binding = json.loads(json.dumps(valid_dependency_spec))
    missing_binding["commands"][1].pop("input_bindings")
    dependency_variants.append((missing_binding, "requires non-empty input_bindings"))

    future_binding = json.loads(json.dumps(valid_dependency_spec))
    future_binding["commands"][1]["input_bindings"][0]["source_command"] = 2
    dependency_variants.append((future_binding, "must reference an earlier command"))

    undeclared_binding = json.loads(json.dumps(valid_dependency_spec))
    undeclared_binding["commands"][1]["input_bindings"][0][
        "source_output"
    ] = "results/not-declared.bin"
    dependency_variants.append((undeclared_binding, "is not declared by source_command"))

    duplicate_binding = json.loads(json.dumps(valid_dependency_spec))
    duplicate_binding["commands"][1]["input_bindings"].append(
        json.loads(json.dumps(duplicate_binding["commands"][1]["input_bindings"][0]))
    )
    dependency_variants.append((duplicate_binding, "duplicates a source output"))

    wrong_argv_binding = json.loads(json.dumps(valid_dependency_spec))
    wrong_argv_binding["commands"][1]["argv"][2] = str((cwd / "results/wrong.bin").resolve())
    dependency_variants.append((wrong_argv_binding, "argv path does not equal"))

    for invalid_spec, message in dependency_variants:
        request.command_spec.write_text(json.dumps(invalid_spec), encoding="utf-8")
        with pytest.raises(ValidationRefused, match=message):
            run_validation(
                request,
                settings=settings,
                environ=environ,
                runner=refusing_runner,
            )
    assert refusing_runner.specs == []
