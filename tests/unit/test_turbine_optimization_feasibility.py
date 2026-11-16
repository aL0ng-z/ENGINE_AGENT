"""真实小规模优化器验证硬约束失败及工程流水线短路。"""

from functools import partial

import pytest

from engine_agent.engineering.turbine.config import (
    PipelineSettings,
    TurbineDesignSettings,
    TurbineOptimizationSettings,
)
from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space
from engine_agent.engineering.turbine.optimization import stage


TARGET = {"mass_flow": 0.88, "expansion_ratio": 2.1, "efficiency": 0.87}
INFEASIBLE = {"mass_flow": 2.0, "expansion_ratio": 4.0, "efficiency": 0.8}


def _initial():
    space = load_parameter_space()
    return [(low + high) / 2 for low, high in zip(space.lower, space.upper, strict=True)]


def _settings(mode):
    return TurbineOptimizationSettings(
        _read_env=False, algorithm="ga", population_size=4, generations=1,
        constraint_mode=mode, seed=42,
    )


def _predict(performance, batch):
    return [dict(performance) for _ in batch]


@pytest.mark.parametrize("mode,performance,success", [
    ("hard", INFEASIBLE, False),
    ("hard", TARGET, True),
    ("soft", INFEASIBLE, True),
])
def test_optimization_success_requires_hard_feasibility(mode, performance, success):
    result = stage.optimize_geometry_for_performance(
        target_mass_flow=TARGET["mass_flow"],
        target_expansion_ratio=TARGET["expansion_ratio"],
        target_efficiency=TARGET["efficiency"],
        initial_params_66d=_initial(),
        settings=_settings(mode),
        predictor=partial(_predict, performance),
    )
    assert result["success"] is success
    assert result["constraint_violation"]["feasible"] is (performance == TARGET)
    assert result["history"] and len(result["population"]) == 4
    assert len(result["params_66d"]) == 66
    if not success:
        assert "未找到可行解" in result["message"]
        assert result["constraint_violation"]["mass_flow_relative_error"] > 1


def test_infeasible_stage_stops_pipeline_before_geometry_or_cfd(tmp_path, monkeypatch):
    from engine_agent.engineering.turbine import full_pipeline as pipeline

    monkeypatch.setattr(pipeline, "predict_performance_from_params", lambda *a, **k: TARGET)
    monkeypatch.setattr(
        pipeline, "run_turbine_optimization_stage",
        partial(stage.run_turbine_optimization_stage, predictor=partial(_predict, INFEASIBLE)),
    )
    for name in ("run_geometry_stage", "_prepare_cfx_pairs", "_solve_condition"):
        monkeypatch.setattr(
            pipeline, name, lambda *a, **k: pytest.fail("硬约束失败不得进入几何或CFD阶段")
        )
    result = pipeline.run_turbine_pipeline(
        case_id="infeasible", target_mass_flow=TARGET["mass_flow"],
        target_expansion_ratio=TARGET["expansion_ratio"], target_efficiency=TARGET["efficiency"],
        initial_params_66d=_initial(),
        pipeline_settings=PipelineSettings(_environment={}, runs_root=tmp_path / "runs"),
        design_settings=TurbineDesignSettings(_read_env=False),
        optimization_settings=_settings("hard"),
    )
    assert result.status == "error" and "未找到可行解" in result.message
    assert result.optimization.status == "error"
    assert result.optimization.selected_params_66d == []
    assert result.selected_params_66d == []
