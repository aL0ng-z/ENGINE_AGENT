"""真实浏览器联调暴露的工程合同回归；外部软件和预测模型使用隔离替身。"""

from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from pydantic import ValidationError

from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
from engine_agent.engineering.compressor.optimization import service as optimization
from engine_agent.engineering.compressor.optimization.config import OptimizationConfig
from engine_agent.engineering.compressor.optimization.tool import BladeOptimizationInput, build_tool_spec
from engine_agent.engineering.compressor.cfd import step_mesh
from engine_agent.engineering.compressor.cfd.stage import CfdStageSteps, execute_cfd_tasks
from engine_agent.engineering.turbine.cfd.cfx_pre import _render_pre_template
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.orchestration.presentation.overall_inputs import bind_overall_inputs
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus, ToolSpec
from engine_agent.tooling.registry import ToolRegistry
from test_native_graph import Params, ScriptedModel, call, report, state, turn_report


TARGETS = {"IsEff2": 0.7414707, "MassOut": 0.8809467696558547, "PressRatio": 4.658291816711426}
INITIAL = {"IsEff2": 0.7475138, "MassOut": 0.8436425924301147, "PressRatio": 4.67312479019165}
REFS = {"overall_run_id": "r_0123456789abcdef", "candidate_id": 41}
OVERALL = {"run_id": REFS["overall_run_id"], "candidates": [
    {"candidate_id": 41, "target_bridge": {"compressor": TARGETS}, "input_refs": REFS}
]}
FACTS = [{"component": "performance", "tool": "overall_design_tool", "data": OVERALL}]


@pytest.mark.parametrize("invalid", [
    {"target_performance": TARGETS}, {"MassOut_value": float("nan")},
    {"MassOut_tolerance": 0}, {"PressRatio_penalty_weight": -1},
])
def test_invalid_optimization_config_is_rejected_by_tool_and_service(invalid):
    with pytest.raises(ValidationError):
        BladeOptimizationInput(params_22d=list(BLADE_22D_BASELINE), optimization_config=invalid)
    with pytest.raises(ValidationError):
        optimization._parse_optimization_config(INITIAL, invalid)


def test_optimization_binding_preserves_explicit_values_and_no_source_defaults():
    explicit = OptimizationConfig(MassOut_value=0.9, PressRatio_target="maximize")
    bound, _ = bind_overall_inputs("compressor", "blade_optimization_tool",
        {"optimization_config": explicit}, REFS, FACTS)
    parsed = optimization._parse_optimization_config(INITIAL, bound["optimization_config"])
    assert parsed["MassOut_value"] == 0.9
    assert parsed["PressRatio_target"] == "maximize"
    assert parsed["IsEff2_target"] == "maximize"
    plain, _ = bind_overall_inputs("compressor", "blade_optimization_tool", {}, {}, FACTS)
    baseline = optimization._parse_optimization_config(INITIAL, plain.get("optimization_config"))
    assert baseline["MassOut_value"] == INITIAL["MassOut"]


def test_native_overall_reference_reaches_real_optimizer_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(optimization, "_unit_batch_evaluator",
        lambda *_: lambda rows: [dict(INITIAL) for _ in rows])
    monkeypatch.setattr(optimization, "_write_artifacts", lambda *args, **kwargs: {})
    scripts = {
        "chief": [call("delegate_chief_design", {"goal": "总体"}),
            call("delegate_compressor", {"goal": "按总体指标优化", "input_refs": REFS}), turn_report()],
        "chief.design": [call("overall_design_tool"), report()],
        "compressor": [call("delegate_compressor_optimization", {"goal": "PSO 10粒子5代"}), report()],
        "compressor.optimization": [call("blade_optimization_tool", {
            "params_22d": list(BLADE_22D_BASELINE), "algorithm": "pso",
            "population_size": 10, "max_generations": 5,
            "optimization_config": {"constraint_mode": "soft"},
        }), report()],
    }
    models = {name: ScriptedModel(responses=messages) for name, messages in scripts.items()}
    registry = ToolRegistry()
    registry.register(ToolSpec("overall_design_tool", "performance", "design", Params,
        lambda *_: TaskResult(TaskStatus.SUCCESS, data=OVERALL), "总体"))
    registry.register(build_tool_spec(NS(optimization_artifact_writer=None)))
    workflow = NativeAgentWorkflow(settings=None, checkpoint_path=tmp_path / "graph.sqlite3",
        model_factory=lambda identity, mode: models.get(identity, ScriptedModel(responses=[report()])))
    try:
        with bind_tool_execution(registry, ExecutionContext("s_test", "e_test", "t_test")):
            result = workflow.run_turn(state("总体方案第一名，压气机10粒子5代优化"))
        fact = next(f for f in result["tool_results"] if f["tool"] == "blade_optimization_tool")
        assert fact["status"] == "success", fact
        data = fact["data"]
        assert data["optimization_config"]["MassOut_value"] == TARGETS["MassOut"]
        assert data["optimization_config"]["PressRatio_value"] == TARGETS["PressRatio"]
        assert data["initial_performance"] == INITIAL
        assert data["algorithm_results"][0]["evaluations"] == 50
    finally:
        workflow.close()


def test_turbine_gtm_mesh_path_is_not_quoted_like_load(tmp_path):
    template = tmp_path / "build.pre"
    template.write_text('CFX Pre Version = 21.2\n>gtmImport filename="{{CGNS_PATH}}", type=CGNS\n'
        '>load filename={{CASE_PATH}}, mode=def\n', encoding="utf-8")
    mesh = (tmp_path / "mesh with spaces.cgns").as_posix()
    base = (tmp_path / "base with spaces.def").as_posix()
    rendered = _render_pre_template(template, {"CGNS_PATH": mesh, "CASE_PATH": base})
    assert f'gtmImport filename={mesh}, type=CGNS' in rendered
    assert f'load filename="{base}", mode=def' in rendered


@pytest.mark.parametrize("failed_stage", ["numeca_mesh", "cfx_pre"])
def test_mesh_failure_preserves_stage_facts_and_never_calls_solver(tmp_path, monkeypatch, failed_stage):
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    for name in ("WP100_Comp_170W.trb", "WP100_Comp_base.def", "centrifugal_template.ccl", "initial.res"):
        (seeds / name).write_text("fixture", encoding="utf-8")
    geometry = tmp_path / "case.geomTurbo"
    geometry.write_text("fixture", encoding="utf-8")
    mesh_dir, solve_dir = tmp_path / "mesh", tmp_path / "solve"
    mesh_dir.mkdir()
    solve_dir.mkdir()
    calls = []

    def command(spec):
        calls.append(spec.argv[0])
        mesh_ok = failed_stage != "numeca_mesh"
        if mesh_ok:
            Path(spec.expected_outputs[0]).write_bytes(b"mesh fixture")
        return NS(succeeded=mesh_ok, stderr="", launch_error="NUMECA failed")

    runtime = NS(settings=NS(cfd_dry_run=False, cfx_min_iterations=100, cfx_max_iterations=100,
        compressor_rotation_speed_rpm=61000, cfx_inlet_total_pressure_atm=0.4,
        cfx_inlet_total_temperature_k=251, cfx_turbulence_model="SST",
        numeca_executable="numeca", cfx_pre_executable="cfxpre", geometry_timeout_seconds=10),
        paths=NS(cfx_seed_dir=seeds), command_runner=NS(run=command))
    monkeypatch.setattr(step_mesh, "current_compressor_runtime", lambda: runtime)
    monkeypatch.setattr(step_mesh, "_case_directories", lambda *_: (mesh_dir, solve_dir))
    monkeypatch.setattr(step_mesh, "is_geomturbo_based_on_cfx_seed", lambda *_: True)
    monkeypatch.setattr(step_mesh.platform, "system", lambda: "Windows")
    monkeypatch.setattr(step_mesh, "render_centrifugal_ccl", lambda *args, **kwargs: "fixture")
    monkeypatch.setattr(step_mesh, "apply_cfx_solver_settings", lambda text, **kwargs: text)
    monkeypatch.setattr(step_mesh, "read_centrifugal_ccl_config", lambda *_: {})
    monkeypatch.setattr(step_mesh, "_report_progress", lambda *args: None)

    def pre(*args, **kwargs):
        calls.append("cfxpre")
        return NS(succeeded=False, stdout='-- ERROR --\nMesh import failed', stderr="")

    monkeypatch.setattr(step_mesh.CfxRunner, "run_pre", pre)

    def forbidden(*args, **kwargs):
        pytest.fail("后续求解阶段不应执行")

    steps = CfdStageSteps(forbidden, step_mesh._run_mesh_preprocessing, forbidden, forbidden, forbidden)
    result = execute_cfd_tasks(("mesh_pre", "solve"), csv_path="", scheme_index=1,
        task_timestamp="20261115_120000", task_id="task_browser", version=2,
        initial_state={"geomturbo_path": str(geometry)}, steps=steps)
    assert result["status"] == "error"
    assert result["failed_stage"] == failed_stage
    assert result["mesh_generated"] is (failed_stage == "cfx_pre")
    assert not result["definition_generated"]
    assert result["results"]["mesh_pre"]["failed_stage"] == failed_stage
    assert calls == (["numeca", "cfxpre"] if failed_stage == "cfx_pre" else ["numeca"])
    if failed_stage == "cfx_pre":
        assert "网格已生成，CFX-Pre" in result["message"]
