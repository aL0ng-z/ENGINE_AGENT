from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel

from engine_agent.agents.session import ConversationMemory
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.component import _runtime_bound_spec
from engine_agent.engineering.compressor.structural.step import (
    run_structural_strength_analysis,
)
from engine_agent.platform import Settings
from engine_agent.platform.process import CommandResult
from engine_agent.tooling import TaskResult, TaskStatus, ToolSpec


class _Input(BaseModel):
    value: int = 1
    rotation_speed: float | None = None


class _StructuralRunner:
    def __init__(
        self,
        *,
        create_results: bool = True,
        fail_name: str | None = None,
    ) -> None:
        self.create_results = create_results
        self.fail_name = fail_name
        self.calls = []

    def run(self, spec):
        self.calls.append(spec)
        name = Path(spec.argv[0]).name
        failed = name == self.fail_name
        work = Path(spec.cwd)
        if name == "Blade_DTrans.exe" and not failed:
            for product in ("data.dat", "PSdata.dat", "para.dat"):
                (work / product).write_text(product, encoding="utf-8")
        if name == "Blade_mesh.exe" and not failed:
            for product in ("FEM_3D20.dat", "Bnode.dat", "Belem.dat", "bdsurface.dat"):
                (work / product).write_text(product, encoding="utf-8")
        if name == "Solve_3D20.exe" and self.create_results and not failed:
            (work / "tecplot.plt").write_bytes(b"non-empty structural plot")
            (work / "node8_xy_uxy_sxy.rst").write_bytes(b"non-empty structural result")
            (Path(spec.cwd) / "应力计算结果.dat").write_text(
                "7 10.0 1.0\n",
                encoding="utf-8",
            )
        return CommandResult(
            argv=tuple(spec.argv),
            returncode=7 if failed else 0,
            stdout=f"{name} stdout",
            stderr=f"{name} failed" if failed else "",
            duration_seconds=0.25,
        )


def _structural_geomturbo_bytes() -> bytes:
    def surface(name: str, offset: float) -> str:
        return f"""{name}
SECTIONAL
2
# section 1
XYZ
2
0 {offset} 0
1 {offset} 0
# section 2
XYZ
2
0 {offset} 1
1 {offset} 1
"""

    text = "NI_BEGIN nirow\nNAME impeller\n"
    text += surface("suction", 0.0)
    text += surface("pressure", 0.1)
    text += surface("suction", 0.2)
    text += surface("pressure", 0.3)
    text += "NI_END nibladegeometry\n"
    return text.encode("utf-8")


def _container(tmp_path, runner: _StructuralRunner):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    runtime = container.component_runtime("compressor")
    runtime.command_runner = runner
    assets = runtime.paths.structural_asset_dir
    assets.mkdir(parents=True)
    for name in ("Blade_DTrans.exe", "Blade_mesh.exe", "Solve_3D20.exe"):
        (assets / name).write_bytes(b"fake executable")
    (assets / "strBC.dat").write_text("1 0\n33 1000\n99 0\n", encoding="utf-8")
    (assets / "strmat.dat").write_text(
        "1 2 3 2e11 0.3\n1 2 4 2e11 0.3\n1 4 7800\n",
        encoding="utf-8",
    )
    geometry = (
        container.runtime_paths.designs_dir
        / "d_0000000000000001"
        / "scheme_0001"
        / "v0002"
        / "scheme1_v2_scaled.geomTurbo"
    )
    geometry.parent.mkdir(parents=True)
    geometry.write_bytes(_structural_geomturbo_bytes())
    return container, geometry


def _invoke(tmp_path, runner: _StructuralRunner):
    container, geometry = _container(tmp_path, runner)
    session_id = "session-structural-layout"
    turn_id = "turn-structural-layout"
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session_id, ConversationMemory(), expected_revision=0)
        uow.begin_turn(session_id, turn_id, status="running")
    context = container.execution_context(
        session_id=session_id,
        execution_id="exec-structural-layout",
        turn_id=turn_id,
        metadata={
            "design_task_id": "task_20260724_120000_layout",
            "scheme_index": 1,
            "design_version": 2,
        },
    )

    def handler(_payload, _managed):
        raw = run_structural_strength_analysis(
            str(geometry),
            1,
            "20260724_120000",
            task_id="task_20260724_120000_layout",
            version=2,
            rotation_speed=22080,
            density=7850,
            youngs_modulus=2.1e11,
            poisson_ratio=0.3,
        )
        status = TaskStatus.SUCCESS if raw["status"] == "success" else TaskStatus.ERROR
        return TaskResult(status, message=raw["message"], data=raw)

    spec = ToolSpec(
        name="structural_simulation_tool",
        component="compressor",
        capability="simulation",
        input_model=_Input,
        handler=handler,
    )
    result = _runtime_bound_spec(
        spec,
        container.component_runtime("compressor"),
    ).invoke({"value": 1}, context)
    run = container.session_repository.list_runs(session_id=session_id)[0]
    return container, result, run


def test_managed_structural_solver_uses_scratch_and_publishes_only_clean_results(
    tmp_path,
):
    container, result, run = _invoke(tmp_path, _StructuralRunner())

    assert result.status is TaskStatus.SUCCESS
    assert result.data["stress"] == {
        "components": {"Seq": {"maximum": 10.0, "minimum": 1.0}},
        "max_equivalent": 10.0,
        "min_equivalent": 1.0,
        "unit": "solver_raw",
        "verdict": "not_evaluated",
    }
    assert result.data["conditions"] == {
        "material_mode": "override",
        "rotation_speed_rpm": 22080.0,
        "rotation_speed_rad_s": 22080 * 2 * 3.141592653589793 / 60,
        "density_kg_m3": 7850,
        "youngs_modulus_pa": 2.1e11,
        "poisson_ratio": 0.3,
    }
    run_root = container.runtime_paths.run_dir(run["run_id"])
    scratch = run_root / "work" / "scratch" / "structural" / "scheme1_v2"
    assert {
        "Blade_DTrans.exe",
        "Blade_mesh.exe",
        "Solve_3D20.exe",
        "scheme1_scaled.geomTurbo",
        "strBC.dat",
        "strmat.dat",
        "tecplot.plt",
        "node8_xy_uxy_sxy.rst",
        "data.dat",
        "PSdata.dat",
        "para.dat",
        "FEM_3D20.dat",
        "Bnode.dat",
        "Belem.dat",
        "bdsurface.dat",
        "应力计算结果.dat",
    }.issubset({path.name for path in scratch.iterdir()})

    published = (
        run_root
        / "result"
        / "structural"
        / "engineering"
        / "structural_results"
        / "task_20260724_120000_layout"
        / "scheme1_v2"
    )
    assert {path.name for path in published.iterdir()} == {
        "tecplot.plt",
        "应力计算结果.dat",
        "structural-result.json",
    }
    assert not any(path.suffix.lower() == ".exe" for path in published.iterdir())
    assert not (run_root / "work" / "publication").exists()
    assert not (run_root / "input" / "presentation").exists()

    input_manifest = json.loads(
        (run_root / "input" / "manifest.json").read_text(encoding="utf-8")
    )
    assert input_manifest["schema"] == "engine-agent-run-input"
    assert input_manifest["design"] == {
        "design_task_id": "task_20260724_120000_layout",
        "scheme_index": 1,
        "design_version": 2,
    }
    assert input_manifest["geometry"]["name"] == "scheme1_v2_scaled.geomTurbo"
    geometry_bytes = _structural_geomturbo_bytes()
    assert input_manifest["geometry"]["size_bytes"] == len(geometry_bytes)
    assert input_manifest["geometry"]["sha256"] == hashlib.sha256(
        geometry_bytes
    ).hexdigest()
    assert input_manifest["conditions"] == {
        "material_mode": "override",
        "rotation_speed_rpm": 22080.0,
        "rotation_speed_rad_s": 22080 * 2 * 3.141592653589793 / 60,
        "density_kg_m3": 7850,
        "youngs_modulus_pa": 2.1e11,
        "poisson_ratio": 0.3,
    }
    assert str(tmp_path) not in json.dumps(input_manifest, ensure_ascii=False)
    structural_result = json.loads(
        (published / "structural-result.json").read_text(encoding="utf-8")
    )
    output_by_name = {
        item["name"]: item for item in structural_result["outputs"]
    }
    assert output_by_name["tecplot.plt"] == {
        "name": "tecplot.plt",
        "size_bytes": len(b"non-empty structural plot"),
        "sha256": hashlib.sha256(b"non-empty structural plot").hexdigest(),
    }

    logs = run_root / "logs" / "structural"
    assert (logs / "01-Blade_DTrans.stdout.log").is_file()
    assert (logs / "03-Solve_3D20.stderr.log").is_file()
    commands = json.loads((logs / "commands.json").read_text(encoding="utf-8"))
    assert [item["status"] for item in commands["commands"]] == [
        "succeeded",
        "succeeded",
        "succeeded",
    ]
    artifacts = container.session_repository.list_artifacts(run_id=run["run_id"])
    input_artifact = next(
        item for item in artifacts if item["kind"] == "structural_input_manifest"
    )
    log_artifact = next(item for item in artifacts if item["kind"] == "structural_logs")
    assert input_artifact["status"] == log_artifact["status"] == "ready"
    assert input_artifact["role"] == "input"
    assert log_artifact["role"] == "log"


def test_structural_solver_without_plt_fails_and_keeps_diagnostics(tmp_path):
    container, result, run = _invoke(
        tmp_path,
        _StructuralRunner(create_results=False),
    )

    assert result.status is TaskStatus.ERROR
    assert "Solve_3D20" in result.message
    assert "tecplot.plt" in result.message
    assert result.data["output_dir"] == ""
    run_root = container.runtime_paths.run_dir(run["run_id"])
    assert run["status"] == "failed"
    assert (run_root / "work" / "scratch" / "structural" / "scheme1_v2").is_dir()
    assert (run_root / "logs" / "structural" / "commands.json").is_file()
    assert list((run_root / "result").iterdir()) == []


def test_structural_solver_failure_flushes_stdout_stderr_and_command_status(tmp_path):
    container, result, run = _invoke(
        tmp_path,
        _StructuralRunner(fail_name="Blade_mesh.exe"),
    )

    assert result.status is TaskStatus.ERROR
    assert "退出代码: 7" in result.message
    logs = container.runtime_paths.run_dir(run["run_id"], "logs", "structural")
    assert "Blade_mesh.exe stdout" in (
        logs / "02-Blade_mesh.stdout.log"
    ).read_text(encoding="utf-8")
    assert "Blade_mesh.exe failed" in (
        logs / "02-Blade_mesh.stderr.log"
    ).read_text(encoding="utf-8")
    commands = json.loads((logs / "commands.json").read_text(encoding="utf-8"))
    assert [item["status"] for item in commands["commands"]] == [
        "succeeded",
        "failed",
    ]
