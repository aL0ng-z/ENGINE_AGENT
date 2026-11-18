from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
from engine_agent.engineering.compressor.optimization import pymoo_runner, service
from engine_agent.engineering.compressor.optimization.artifacts import (
    FilesystemOptimizationArtifactWriter,
    plot_optimization_history,
    save_optimization_history,
)
from engine_agent.engineering.compressor.optimization.objective import ObjectivePolicy
from engine_agent.engineering.compressor.optimization.pymoo_runner import (
    PYMOO_ALGORITHMS,
    run_pymoo,
)
from engine_agent.engineering.compressor.optimization.tool import BladeOptimizationInput
from engine_agent.engineering.compressor.run_lifecycle import infer_run_identity
from engine_agent.tooling import ExecutionContext


def _performance(flow: float, efficiency: float, pressure_ratio: float = 1.5) -> dict[str, float]:
    return {
        "MassOut": flow,
        "IsEff2": efficiency,
        "PressRatio": pressure_ratio,
    }


def test_tool_contract_keeps_scalar_all_but_rejects_all_in_algorithm_list() -> None:
    base = {
        "params_22d": list(BLADE_22D_BASELINE),
        "initial_performance": _performance(15.0, 0.85),
    }
    assert BladeOptimizationInput(**base, algorithm="all").algorithm == "all"
    with pytest.raises(ValidationError):
        BladeOptimizationInput(**base, algorithms=["ga", "all"])
    with pytest.raises(ValidationError):
        BladeOptimizationInput(**base, algorithms=["unknown"])


def test_optimization_run_identity_uses_design_reference_not_output_filename() -> None:
    payload = BladeOptimizationInput(
        params_22d=list(BLADE_22D_BASELINE),
        initial_performance=_performance(15.0, 0.85),
        design_task_id="task_20260721_190000",
        scheme_index=2,
        design_version=3,
        task_id="20260721_190100_scheme2",
    )
    context = ExecutionContext(
        session_id="session-identity",
        execution_id="execution-identity",
        turn_id="turn-identity",
    )

    identity = infer_run_identity(
        "blade_optimization_tool",
        payload,
        context,
        "optimization",
    )

    assert identity.design_task_id == "task_20260721_190000"
    assert identity.scheme_index == 2
    assert identity.design_version == 3


def test_soft_and_hard_constraint_math_uses_configured_tolerances() -> None:
    objectives = ({"metric": "IsEff2", "type": "maximize", "weight": 1.0},)
    constraints = (
        {
            "metric": "MassOut",
            "value": 15.0,
            "tolerance": 0.02,
            "penalty_weight": 0.01,
        },
        {
            "metric": "PressRatio",
            "value": 1.5,
            "tolerance": 0.02,
            "penalty_weight": 0.01,
        },
    )
    candidate = _performance(15.3, 0.86, 1.5315)

    soft = ObjectivePolicy(objectives, constraints, "soft")
    hard = ObjectivePolicy(objectives, constraints, "hard")

    assert soft.objective_value(candidate) == pytest.approx(-0.838975)
    assert hard.objective_value(candidate) == pytest.approx(-0.86)
    assert hard.constraint_values(candidate).tolist() == pytest.approx([0.0, 0.001])
    assert hard.feasibility(candidate)["feasible"] is False
    report = hard.feasibility(candidate)
    assert report["total_violation"] == pytest.approx(0.001)
    assert report["constraints"][0]["absolute_error"] == pytest.approx(0.3)
    assert report["constraints"][0]["relative_error"] == pytest.approx(0.02)


def test_relative_constraint_rejects_zero_target() -> None:
    with pytest.raises(ValueError, match="目标值必须是大于 0"):
        ObjectivePolicy(
            ({"metric": "IsEff2", "type": "maximize", "weight": 1.0},),
            ({"metric": "MassOut", "value": 0.0, "tolerance": 0.02},),
            "hard",
        )


def test_optimization_config_defaults_and_overrides_are_compatible() -> None:
    initial = _performance(15.0, 0.86, 1.5)
    defaults = service._parse_optimization_config(initial, None)
    assert defaults["constraint_mode"] == "soft"
    assert defaults["MassOut_tolerance"] == 0.02
    assert defaults["IsEff2_tolerance"] == 0.02
    assert defaults["PressRatio_tolerance"] == 0.02

    overridden = service._parse_optimization_config(
        initial,
        {
            "primary_objective": "IsEff2",
            "constraint_mode": "hard",
            "MassOut_tolerance": 0.01,
            "PressRatio_penalty_weight": 0.2,
        },
    )
    assert overridden["constraint_mode"] == "hard"
    assert overridden["MassOut_tolerance"] == 0.01
    assert overridden["PressRatio_penalty_weight"] == 0.2


def test_isres_stochastic_ranking_uses_platform_c_long_indices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class FakeProblem:
        n_obj = 1

        @staticmethod
        def has_constraints() -> bool:
            return True

    class FakePopulation:
        @staticmethod
        def get(name: str) -> np.ndarray:
            assert name == "F"
            return np.asarray([[2.0], [1.0]])

        def __getitem__(self, _item):
            return self

    def fake_load_function(name: str):
        assert name == "stochastic_ranking"

        def rank(_f, _phi, _pr, indices, *, random_state):
            captured["dtype"] = indices.dtype
            captured["random_state"] = random_state
            return indices

        return rank

    monkeypatch.setattr(pymoo_runner, "calc_cv", lambda _pop: np.asarray([0.2, 0.0]))
    monkeypatch.setattr(pymoo_runner, "load_function", fake_load_function)
    random_state = np.random.default_rng(7)
    population = FakePopulation()
    algorithm = pymoo_runner.build_algorithm("isres", np.full(22, 0.5), 5, seed=7)

    result = pymoo_runner._CCompatibleStochasticRankingSurvival(0.45)._do(
        FakeProblem(),
        population,
        n_survive=1,
        random_state=random_state,
    )

    assert result is population
    assert isinstance(algorithm.survival, pymoo_runner._CCompatibleStochasticRankingSurvival)
    assert captured["dtype"] == np.dtype("l")
    assert captured["random_state"] is random_state


@pytest.mark.parametrize("algorithm", PYMOO_ALGORITHMS)
def test_each_pymoo_algorithm_runs_vectorized_and_keeps_initial_seed(algorithm: str) -> None:
    policy = ObjectivePolicy(
        ({"metric": "IsEff2", "type": "maximize", "weight": 1.0},),
        ({"metric": "MassOut", "value": 0.5, "tolerance": 0.2, "penalty_weight": 0.01},),
        "hard",
    )
    batches: list[np.ndarray] = []

    def evaluate(rows: list[np.ndarray]) -> list[dict[str, float]]:
        batch = np.asarray(rows)
        batches.append(batch.copy())
        return [
            _performance(
                float(row[0]),
                float(1.0 - np.square(row - 0.25).mean()),
            )
            for row in batch
        ]

    initial = np.full(22, 0.5)
    result = run_pymoo(
        algorithm,
        initial,
        policy,
        evaluate,
        max_generations=2,
        population_size=5,
        seed=7,
        verbose=False,
    )

    assert any(np.array_equal(row, initial) for row in batches[0])
    assert len(result["history"]) == 2
    assert result["params"].shape == (22,)
    assert np.all((0.0 <= result["params"]) & (result["params"] <= 1.0))
    assert result["evaluations"] == sum(len(batch) for batch in batches)


def test_all_runs_five_pymoo_algorithms_and_llm_separately(monkeypatch: pytest.MonkeyPatch) -> None:
    numerical_calls: list[str] = []
    llm_calls: list[bool] = []

    monkeypatch.setattr(
        service,
        "_unit_batch_evaluator",
        lambda runtime, context: lambda rows: [_performance(15.0, 0.85) for _ in rows],
    )

    def fake_pymoo(name, initial, policy, evaluator, max_gen, pop_size, **kwargs):
        numerical_calls.append(name)
        performance = _performance(15.0, 0.86)
        feasibility = policy.feasibility(performance)
        return {
            "algorithm": name,
            "params": initial.copy(),
            "performance": performance,
            "reward": policy.reward(performance),
            "objective": policy.objective_value(performance),
            "evaluations": pop_size * max_gen,
            "history": [{"best_params": initial.copy(), "reward": np.float64(0.5)}],
            "feasible": feasibility["feasible"],
            "constraint_violation": feasibility["total_violation"],
            "constraint_details": feasibility["constraints"],
        }

    def fake_llm(*args, **kwargs):
        llm_calls.append(True)
        return np.full(22, 0.5), 0.85, 5, []

    monkeypatch.setattr(service, "run_pymoo", fake_pymoo)
    monkeypatch.setattr(service, "run_llm", fake_llm)
    monkeypatch.setattr(
        service,
        "_write_artifacts",
        lambda *args, **kwargs: {"history": "history.json"},
    )
    runtime = SimpleNamespace(
        optimization_llm_factory=lambda **kwargs: object(),
        optimization_artifact_writer=object(),
    )

    result = service.optimize_blade_simple(
        service.params_to_actual(np.full(22, 0.5)),
        algorithm="all",
        max_generations=1,
        population_size=5,
        runtime=runtime,
        verbose=False,
        seed=3,
    )

    assert result["success"] is True
    assert numerical_calls == list(PYMOO_ALGORITHMS)
    assert llm_calls == [True]
    assert len(result["all_results"]) == 6
    assert {item["constraint_mode"] for item in result["all_results"]} == {"soft"}
    json.dumps(result, allow_nan=False)


def test_all_keeps_all_results_when_only_one_algorithm_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        service,
        "_unit_batch_evaluator",
        lambda runtime, context: lambda rows: [_performance(15.0, 0.85) for _ in rows],
    )

    def mostly_failing_pymoo(name, initial, policy, evaluator, max_gen, pop_size, **kwargs):
        if name != "ga":
            raise RuntimeError("synthetic algorithm failure")
        performance = _performance(15.0, 0.86)
        feasibility = policy.feasibility(performance)
        return {
            "algorithm": name,
            "params": initial.copy(),
            "performance": performance,
            "reward": policy.reward(performance),
            "objective": policy.objective_value(performance),
            "evaluations": pop_size * max_gen,
            "history": [],
            "feasible": feasibility["feasible"],
            "constraint_violation": feasibility["total_violation"],
            "constraint_details": feasibility["constraints"],
        }

    monkeypatch.setattr(service, "run_pymoo", mostly_failing_pymoo)
    monkeypatch.setattr(
        service, "run_llm", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError())
    )
    monkeypatch.setattr(
        service,
        "_write_artifacts",
        lambda *args, **kwargs: {"history": "history.json"},
    )
    runtime = SimpleNamespace(
        optimization_llm_factory=lambda **kwargs: object(),
        optimization_artifact_writer=object(),
    )

    result = service.optimize_blade_simple(
        service.params_to_actual(np.full(22, 0.5)),
        algorithm="all",
        max_generations=1,
        population_size=5,
        runtime=runtime,
        verbose=False,
        seed=3,
    )

    assert result["success"] is True
    assert [item["algorithm"] for item in result["all_results"]] == [
        "ga",
        "de",
        "pso",
        "es",
        "isres",
        "llm",
    ]
    assert [item["status"] for item in result["all_results"]] == [
        "success",
        "error",
        "error",
        "error",
        "error",
        "error",
    ]
    assert {item["constraint_mode"] for item in result["all_results"]} == {"soft"}


@pytest.mark.parametrize("constraint_mode", ["soft", "hard"])
@pytest.mark.parametrize("finite_sibling", [False, True])
def test_nonfinite_populations_fail_without_selecting_or_publishing_them(
    monkeypatch, constraint_mode, finite_sibling
):
    batch_count = 0
    publications = []

    def evaluate(rows):
        nonlocal batch_count
        batch_count += 1
        efficiency = 0.85 if batch_count == 1 else float("nan")
        flow = 15.0
        if finite_sibling and batch_count > 2:
            efficiency = 0.9
            flow = 15.4 if constraint_mode == "soft" else 15.0
        return [_performance(flow, efficiency) for _ in rows]

    def write_artifacts(*args, **kwargs):
        publications.append(kwargs["selected"]["algorithm"])
        return {}

    monkeypatch.setattr(service, "_unit_batch_evaluator", lambda *_: evaluate)
    monkeypatch.setattr(service, "_write_artifacts", write_artifacts)
    result = service.optimize_blade_simple(
        service.params_to_actual(np.full(22, 0.5)),
        algorithms=["ga", "pso"] if finite_sibling else ["ga"],
        optimization_config={"constraint_mode": constraint_mode},
        max_generations=1,
        population_size=4,
        runtime=object(),
        verbose=False,
        seed=1,
    )

    assert result["status"] == ("partial" if finite_sibling else "error")
    assert result["algorithm_results"][0]["algorithm"] == "ga"
    assert result["algorithm_results"][0]["success"] is False
    assert result["selected_algorithm"] == ("pso" if finite_sibling else None)
    assert publications == (["pso"] if finite_sibling else [])
    if finite_sibling:
        assert result["optimized_performance"]["IsEff2"] == 0.9
        assert result["feasible"] is (constraint_mode == "hard")
    json.dumps(result, allow_nan=False)


def test_algorithm_subset_keeps_order_diagnostics_and_selects_nonfinal_best(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, int, np.ndarray]] = []
    monkeypatch.setattr(
        service,
        "_unit_batch_evaluator",
        lambda runtime, context: lambda rows: [_performance(15.0, 0.85) for _ in rows],
    )

    efficiencies = {"ga": 0.91, "de": 0.88}

    def fake_pymoo(name, initial, policy, evaluator, max_gen, pop_size, **kwargs):
        calls.append((name, kwargs["seed"], initial.copy()))
        if name == "pso":
            raise RuntimeError("synthetic PSO failure")
        performance = _performance(15.0, efficiencies[name])
        feasibility = policy.feasibility(performance)
        return {
            "algorithm": name,
            "params": initial.copy(),
            "performance": performance,
            "reward": policy.reward(performance),
            "objective": policy.objective_value(performance),
            "evaluations": pop_size * max_gen,
            "history": [],
            "feasible": feasibility["feasible"],
            "constraint_violation": feasibility["total_violation"],
            "constraint_details": feasibility["constraints"],
        }

    monkeypatch.setattr(service, "run_pymoo", fake_pymoo)
    monkeypatch.setattr(
        service,
        "_write_artifacts",
        lambda *args, **kwargs: {"history": "history.json"},
    )
    runtime = SimpleNamespace(
        optimization_llm_factory=lambda **kwargs: object(),
        optimization_artifact_writer=object(),
    )

    result = service.optimize_blade_simple(
        service.params_to_actual(np.full(22, 0.5)),
        algorithms=["ga", "pso", "ga", "de"],
        algorithm="pso",
        max_generations=1,
        population_size=5,
        runtime=runtime,
        verbose=False,
        seed=17,
    )

    assert result["success"] is True
    assert result["status"] == "partial"
    assert [item["algorithm"] for item in result["algorithm_results"]] == [
        "ga",
        "pso",
        "de",
    ]
    assert [item["status"] for item in result["algorithm_results"]] == [
        "success",
        "error",
        "success",
    ]
    assert "synthetic PSO failure" in result["algorithm_results"][1]["error"]
    assert result["selected_algorithm"] == "ga"
    assert result["selected_output"]["algorithm"] == "ga"
    assert result["algorithm"] == "ga"
    assert [name for name, _seed, _initial in calls] == ["ga", "pso", "de"]
    assert {seed for _name, seed, _initial in calls} == {17}
    assert all(np.array_equal(initial, calls[0][2]) for _name, _seed, initial in calls)


def test_hard_mode_excludes_infeasible_results_and_returns_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        service,
        "_unit_batch_evaluator",
        lambda runtime, context: lambda rows: [_performance(15.0, 0.85) for _ in rows],
    )

    def infeasible_pymoo(name, initial, policy, evaluator, max_gen, pop_size, **kwargs):
        performance = _performance(15.4, 0.95)
        feasibility = policy.feasibility(performance)
        return {
            "algorithm": name,
            "params": initial.copy(),
            "performance": performance,
            "reward": policy.reward(performance),
            "objective": policy.objective_value(performance),
            "evaluations": pop_size * max_gen,
            "history": [],
            "feasible": feasibility["feasible"],
            "constraint_violation": feasibility["total_violation"],
            "constraint_details": feasibility["constraints"],
        }

    monkeypatch.setattr(service, "run_pymoo", infeasible_pymoo)
    monkeypatch.setattr(
        service,
        "_write_artifacts",
        lambda *args, **kwargs: {"history": "history.json"},
    )
    runtime = SimpleNamespace(
        optimization_llm_factory=lambda **kwargs: object(),
        optimization_artifact_writer=object(),
    )

    result = service.optimize_blade_simple(
        service.params_to_actual(np.full(22, 0.5)),
        algorithms=["ga", "de"],
        max_generations=1,
        population_size=5,
        runtime=runtime,
        verbose=False,
        seed=3,
        optimization_config={
            "constraint_mode": "hard",
            "MassOut_target": "equal",
            "MassOut_value": 15.0,
        },
    )

    assert result["success"] is False
    assert result["status"] == "infeasible"
    assert result["selected_algorithm"] is None
    assert result["selected_output"] is None
    assert [item["status"] for item in result["algorithm_results"]] == [
        "infeasible",
        "infeasible",
    ]


@pytest.mark.parametrize(
    "algorithms",
    [["all"], ["ga", "unknown"], ["ga", "de", "pso", "es", "isres", "llm", "ga"]],
)
def test_invalid_structured_algorithm_contract_is_rejected(algorithms: list[str]) -> None:
    runtime = SimpleNamespace(
        optimization_llm_factory=lambda **kwargs: object(),
        optimization_artifact_writer=object(),
    )
    with pytest.raises(ValueError):
        service.optimize_blade_simple(
            service.params_to_actual(np.full(22, 0.5)),
            algorithms=algorithms,
            runtime=runtime,
            verbose=False,
        )


def test_comprehensive_history_keeps_algorithm_errors_in_request_order() -> None:
    captured: dict = {}

    class Writer:
        def write_history(self, payload, *, task_id):
            captured.update(payload)
            return f"{task_id}.json"

    result = save_optimization_history(
        [
            {
                "algorithm": "ga",
                "status": "success",
                "optimized_design": [0.1] * 22,
                "optimized_performance": _performance(15.0, 0.9),
                "history": [],
            },
            {
                "algorithm": "pso",
                "status": "error",
                "error": "synthetic failure",
            },
        ],
        _performance(15.0, 0.85),
        [{"metric": "IsEff2", "type": "maximize"}],
        [],
        2,
        5,
        "ga,pso",
        task_id="history-order",
        writer=Writer(),
        evaluator=lambda _params: _performance(15.0, 0.85),
        params_to_actual=lambda params: list(params),
        verbose=False,
    )

    assert result == "history-order.json"
    assert [item["name"] for item in captured["algorithms"]] == ["ga", "pso"]
    assert captured["algorithms"][1] == {
        "name": "pso",
        "status": "error",
        "error": "synthetic failure",
        "history": [],
    }


@pytest.mark.parametrize(
    "algorithms",
    [
        ["ga"],
        ["ga", "pso"],
        ["ga", "de", "pso", "es", "isres", "llm"],
    ],
)
def test_comparison_plot_uses_full_width_with_separate_legend_and_summary_bands(
    tmp_path,
    algorithms,
) -> None:
    observed: dict[str, float | bool | int] = {}

    class InspectingWriter:
        def write_plot(self, figure, *, task_id):
            axes = figure.axes[0]
            legend_axes = figure.axes[1]
            summary_axes = figure.axes[2]
            figure.canvas.draw()
            renderer = figure.canvas.get_renderer()
            legend = legend_axes.get_legend()
            summary_text = summary_axes.texts[0]
            observed["axes_right"] = axes.get_position().x1
            observed["legend_entries"] = len(legend.get_texts())
            observed["legend_above_axes"] = (
                legend.get_window_extent(renderer).y0
                >= axes.get_window_extent(renderer).y1
            )
            observed["summary_below_axes"] = (
                summary_text.get_window_extent(renderer).y1
                <= axes.get_window_extent(renderer).y0
            )
            return str(tmp_path / f"{task_id}.png")

    path = plot_optimization_history(
        [
            {
                "algorithm": algorithm,
                "history": [
                    {
                        "generation": 1,
                        "best_reward": 0.9 - index * 0.01,
                        "best_performance": _performance(15.0, 0.9 - index * 0.01),
                    }
                ],
            }
            for index, algorithm in enumerate(algorithms)
        ],
        1,
        _performance(15.0, 0.9),
        task_id="comparison",
        writer=InspectingWriter(),
        evaluator=lambda _params: _performance(15.0, 0.85),
        verbose=False,
    )

    assert path == str(tmp_path / "comparison.png")
    assert observed["axes_right"] > 0.95
    assert observed["legend_entries"] == len(algorithms)
    assert bool(observed["legend_above_axes"])
    assert bool(observed["summary_below_axes"])


def test_filesystem_writer_emits_png_pdf_and_eps_with_one_figure(tmp_path) -> None:
    import matplotlib.pyplot as plt

    writer = FilesystemOptimizationArtifactWriter(tmp_path)
    figure, axes = plt.subplots()
    axes.plot([0, 1], [0, 1])
    png = writer.write_plot(figure, task_id="formats")
    plt.close(figure)

    assert (tmp_path / "optimization" / "opt_formats_curve.png").is_file()
    assert (tmp_path / "optimization" / "opt_formats_curve.pdf").is_file()
    assert (tmp_path / "optimization" / "opt_formats_curve.eps").is_file()
    assert png.endswith("opt_formats_curve.png")
