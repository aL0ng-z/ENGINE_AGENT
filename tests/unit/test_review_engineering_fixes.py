"""审查问题的工程行为回归；模型、资产及求解器均使用替身。"""

from dataclasses import replace
from types import SimpleNamespace as NS
import threading

import numpy as np
import pytest

from engine_agent.engineering.turbine.optimization.problem import TurbineDesignProblem
from engine_agent.engineering.compressor.characteristic.step_windows import _source_outlet_pressure_matches
from engine_agent.engineering.compressor.evaluation import service as evaluation
from engine_agent.engineering.compressor.optimization.llm import generate_mean
from engine_agent.engineering.combustion.common import ProjectPaths, CaseSpec, ValidationError, validate_case_outputs
from engine_agent.engineering.combustion.fluent_runner import _relative_journal_path
from engine_agent.engineering.combustion.postprocess import calculate_performance
from test_compressor_cfd_reuse import stack, _context, _publish_case


@pytest.mark.parametrize("mode", ["soft", "hard"])
def test_turbine_efficiency_is_lower_bound(mode):
    problem = TurbineDesignProblem.__new__(TurbineDesignProblem)
    problem.target_mass_flow = 1.0
    problem.target_expansion_ratio = 2.0
    problem.target_efficiency = 0.85
    problem.mass_flow_tolerance = problem.expansion_ratio_tolerance = 0.02
    problem.efficiency_tolerance = 0.02
    problem.constraint_mode, problem.penalty_weight = mode, 10
    target = {"mass_flow": 1, "expansion_ratio": 2, "efficiency": 0.85}
    better = {**target, "efficiency": 0.90}
    assert problem.objective_details(better)["objective"] < problem.objective_details(target)["objective"]
    assert problem.constraint_violation(better)["feasible"]
    assert not problem.constraint_violation({**target, "efficiency": 0.70})["feasible"]


def test_fractional_source_pressure_reuses_only_rounded_point():
    source = {"outlet_pressure": 1.8010919 * 101325}
    assert _source_outlet_pressure_matches(source, 182496)
    assert not _source_outlet_pressure_matches(source, 182497)


def test_vit_load_keeps_generator_cache(monkeypatch):
    generator = object()
    cache = {("fm_cfg:cpu", "generator"): generator, ("cpu", "old"): object()}
    session = NS(model_dir="unused", device="cpu", cache=cache, cache_lock=threading.RLock(),
        model_loader=NS(signature=lambda paths: "vit", load_torch=lambda *a, **k: {}))
    monkeypatch.setattr(evaluation, "load_centrifugal_vit", lambda *a, **k: ("vit",))
    evaluation._load_resources(session)
    assert cache == {("fm_cfg:cpu", "generator"): generator, ("cpu", "vit"): ("vit",)}


@pytest.mark.parametrize("value", ["nan", "inf", "-1", "1001"])
def test_llm_rejects_invalid_vector(value):
    model = NS(invoke=lambda *a, **k: NS(content="[" + ",".join([value] * 22) + "]"))
    with pytest.raises(ValueError):
        generate_mean(model, [], np.zeros(22), [], [], 2, False)


def test_llm_small_integer_vector_still_uses_thousand_scale():
    model = NS(invoke=lambda *a, **k: NS(content="[" + ",".join(["1"] * 22) + "]"))
    result = generate_mean(model, [], np.zeros(22), [], [], 2, False)
    assert result == pytest.approx(np.full(22, .001))


def test_combustion_external_roots_and_journal_paths(tmp_path):
    paths = ProjectPaths.from_root(tmp_path / "code", asset_dir=tmp_path / "assets elsewhere", data_dir=tmp_path / "data elsewhere")
    assert paths.assets == tmp_path / "assets elsewhere" / "combustion"
    case = CaseSpec("case1", "scheme_01", .2, .0032, 183559, 700, 424, 43200000, 10, "case1")
    validate_case_outputs([case], paths)
    assert _relative_journal_path(paths.design_point_case, paths.root) == paths.design_point_case.as_posix()
    with pytest.raises(ValidationError):
        validate_case_outputs([case], replace(paths, simulation_outputs=tmp_path / "escape"))


def test_combustion_superunit_efficiency_is_invalid():
    values = {"mass_flow_air_in_kg_s": 1, "mass_flow_fuel_in_kg_s": .1,
        "mass_flow_out_kg_s": -1.1, "total_pressure_air_in_pa": 100000,
        "total_pressure_out_pa": 95000, "total_temperature_air_in_k": 300,
        "total_temperature_out_k": 1000, "sensible_heat_air_in_w": 10,
        "sensible_heat_fuel_in_w": 10, "sensible_heat_out_w": -130}
    result = calculate_performance(values, 1000)
    assert "combustion_efficiency_out_of_range" in result["invalid_reasons"]
    assert result["metrics"]["combustion_efficiency"] is None
    assert result["convergence_status"] == "not_evaluated"


@pytest.mark.parametrize("change", [None, "pressure", "rpm", "temperature", "iterations"])
def test_default_cfd_flow_reruns_changed_conditions(stack, monkeypatch, change):
    from engine_agent.engineering.compressor.cfd import stage
    from engine_agent.engineering.compressor.cfd.solver_settings import resolve_iteration_limits

    container, runtime = stack
    settings = runtime.settings
    minimum, maximum = resolve_iteration_limits(settings, None)
    config = {"outlet_pressure": settings.cfx_outlet_pressure_atm,
        "rotation_speed_rpm": settings.compressor_rotation_speed_rpm,
        "inlet_total_pressure_atm": settings.cfx_inlet_total_pressure_atm,
        "inlet_total_temperature_k": settings.cfx_inlet_total_temperature_k,
        "min_iterations": minimum, "max_iterations": maximum,
        "turbulence_model": settings.cfx_turbulence_model}
    key = {"pressure": "outlet_pressure", "rpm": "rotation_speed_rpm",
        "temperature": "inlet_total_temperature_k", "iterations": "max_iterations"}.get(change)
    if key:
        config[key] *= .9
    monkeypatch.setattr(stage, "_legacy_state", lambda *args: {"has_res": True,
        "has_def": True, "has_flowfield": True, "config": config})
    calls = []
    monkeypatch.setattr(stage, "execute_cfd_tasks", lambda tasks, **kwargs:
        calls.append(tasks) or {"status": "success", "completed_steps": list(tasks)})
    result = stage.run_full_simulation("unused.csv", 1, runtime=runtime,
        context=_context(container, "flow"), outlet_pressure=settings.cfx_outlet_pressure_atm)
    assert result["status"] == "success"
    assert ("solve" in calls[0]) is (change is not None)
    assert "geometry" not in calls[0] and "mesh_pre" not in calls[0]


@pytest.mark.parametrize("component", ["compressor", "turbine"])
def test_flow_sampling_has_local_reproducible_rng(component):
    import torch
    if component == "compressor":
        from engine_agent.engineering.compressor.models.flow_matching import ConditionalFlowMatching
    else:
        from engine_agent.engineering.turbine.design.networks.flow_matching import ConditionalFlowMatching
    model = ConditionalFlowMatching(2, 3, hidden_dim=8, n_blocks=0).eval()
    global_state = torch.random.get_rng_state().clone()
    first = model.sample_tensor(np.zeros(3), n_samples=2, steps=1, generator=torch.Generator().manual_seed(41))
    second = model.sample_tensor(np.zeros(3), n_samples=2, steps=1, generator=torch.Generator().manual_seed(41))
    assert torch.equal(first, second)
    assert torch.equal(global_state, torch.random.get_rng_state())


@pytest.mark.parametrize("override", [None, 62000])
def test_turbine_structure_inherits_cfd_rpm(isolated_container, monkeypatch, override):
    from test_turbine_review_regressions import source_run, context
    from engine_agent.tooling.contracts import TaskStatus

    container = isolated_container
    source = source_run(container, rotation_speed=57000)
    observed = []
    def structural(root, bundle, rpm, **kwargs):
        observed.append(rpm)
        raise RuntimeError("captured boundary")
    monkeypatch.setattr(container.component_runtime("turbine").engineering_io, "structural", structural)
    payload = {"run_id": source.run_id}
    if override is not None:
        payload["rotation_speed_rpm"] = override
    result = container.invoke_registered_tool("turbine", "turbine_structural_simulation_tool",
        payload, context=context(container, execution="rpm"))
    assert result.status is TaskStatus.ERROR
    assert observed == [override or 57000]


def test_cfx_commands_keep_distinct_path_syntax_with_spaces(tmp_path):
    from engine_agent.engineering.compressor.cfd.centrifugal import render_cfx_pre_session
    from engine_agent.engineering.turbine.cfd.cfx_pre import _render_pre_template
    from engine_agent.engineering.turbine.postprocess.cfdpost_batch import render_table_session

    source, mesh, target = (tmp_path / name for name in ("old case.def", "mesh data.cgns", "new case.def"))
    session = render_cfx_pre_session(source, mesh, target)
    assert f'gtmImport filename={mesh.as_posix()},' in session
    assert f'load filename="{source.as_posix()}"' in session
    template = tmp_path / "template.pre"
    template.write_text("CFX Pre Version = 24.2\n> load filename={{CASE_PATH}}\n", encoding="utf-8")
    assert f'filename="{source.as_posix()}"' in _render_pre_template(template, {"CASE_PATH": source.as_posix()})
    table = render_table_session(tmp_path / "state file.cst", tmp_path / "result table.csv", "Performance")
    assert f'filename="{(tmp_path / "state file.cst").as_posix()}"' in table
    assert f'save="{(tmp_path / "result table.csv").as_posix()}"' in table
