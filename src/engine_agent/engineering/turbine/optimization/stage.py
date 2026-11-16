"""Public 66D turbine surrogate-optimization APIs and stage artifacts."""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np

from engine_agent.engineering.turbine.config import (
    TurbineOptimizationSettings,
    _UNSET,
    _UnsetType,
    load_optimization_settings,
    normalize_optimization_algorithm,
)
from engine_agent.engineering.turbine.design.contracts import TurbineDesignResult
from engine_agent.engineering.turbine.design.parameter_space import coerce_parameter_matrix
from engine_agent.engineering.turbine.design.predictor import PerformancePredictor
from engine_agent.engineering.turbine.design.stage import prediction_warnings

from .problem import TurbineDesignProblem

HARD_CONSTRAINT_UNSUPPORTED_ALGORITHMS = {
    "cmaes",
    "nelder_mead",
    "pattern_search",
}
POPULATION_ALGORITHMS = {
    "pso",
    "ga",
    "de",
    "es",
    "g3pcx",
    "sres",
    "isres",
}


@dataclass(slots=True)
class TurbineOptimizationResult:
    """Typed outputs of the turbine surrogate Optimization stage."""

    status: Literal["pending", "success", "error"]
    message: str = ""
    optimization_result_json: Path | None = None
    optimization_history_csv: Path | None = None
    optimization_convergence_png: Path | None = None
    selected_params_66d: list[float] = field(default_factory=list)
    predicted_performance: dict[str, float] | None = None
    population: list[dict[str, Any]] = field(default_factory=list)
    history: list[dict[str, float | int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.status == "success"


def _require_pymoo():
    try:
        from pymoo.algorithms.soo.nonconvex.cmaes import CMAES
        from pymoo.algorithms.soo.nonconvex.de import DE
        from pymoo.algorithms.soo.nonconvex.es import ES
        from pymoo.algorithms.soo.nonconvex.g3pcx import G3PCX
        from pymoo.algorithms.soo.nonconvex.ga import GA
        from pymoo.algorithms.soo.nonconvex.isres import ISRES
        from pymoo.algorithms.soo.nonconvex.nelder import NelderMead
        from pymoo.algorithms.soo.nonconvex.pattern import PatternSearch
        from pymoo.algorithms.soo.nonconvex.pso import PSO
        from pymoo.algorithms.soo.nonconvex.sres import SRES
        from pymoo.optimize import minimize
    except ImportError as exc:  # pragma: no cover - environment dependency
        raise ImportError("turbine optimization requires pymoo") from exc
    return (
        {
            "pso": PSO,
            "ga": GA,
            "de": DE,
            "cmaes": CMAES,
            "es": ES,
            "g3pcx": G3PCX,
            "nelder_mead": NelderMead,
            "pattern_search": PatternSearch,
            "sres": SRES,
            "isres": ISRES,
        },
        minimize,
    )


def _validate_initial(initial_params_66d: Sequence[float]) -> list[float]:
    matrix, _ = coerce_parameter_matrix(initial_params_66d)
    if len(matrix) != 1:
        raise ValueError("initial_params_66d must contain exactly one 66D design")
    return [float(value) for value in matrix[0]]


def _build_algorithm(
    name: str,
    problem: TurbineDesignProblem,
    *,
    initial_params_66d: Sequence[float],
    population_size: int,
    seed: int | None,
):
    canonical = normalize_optimization_algorithm(name)
    algorithm_classes, minimize = _require_pymoo()
    initial = np.asarray(_validate_initial(initial_params_66d), dtype=float)
    if canonical in POPULATION_ALGORITHMS:
        rng = np.random.default_rng(seed)
        sampling = rng.uniform(
            problem.xl,
            problem.xu,
            size=(population_size, len(problem.xl)),
        )
        sampling[0] = initial
        kwargs: dict[str, Any] = {
            "pop_size": population_size,
            "sampling": sampling,
        }
        if canonical == "ga":
            kwargs["eliminate_duplicates"] = True
        algorithm = algorithm_classes[canonical](**kwargs)
    elif canonical == "cmaes":
        algorithm = algorithm_classes[canonical](
            x0=initial,
            pop_size=population_size,
        )
    else:
        algorithm = algorithm_classes[canonical](x0=initial)
    return canonical, algorithm, minimize


def _make_progress_callback(fn: Callable[..., None], generations: int):
    from pymoo.core.callback import Callback

    class _GenerationProgress(Callback):
        def notify(self, algorithm) -> None:
            try:
                objective = np.asarray(algorithm.opt.get("F"), dtype=float)
                fn(
                    generation=int(algorithm.n_gen),
                    n_generations=int(generations),
                    best_objective=float(np.min(objective)),
                )
            except Exception:
                pass

    return _GenerationProgress()


def _population_vector(
    population,
    key: str,
    size: int,
    default: float = 0.0,
) -> np.ndarray:
    values = population.get(key)
    if values is None:
        return np.full(size, default, dtype=float)
    return np.asarray(values, dtype=float).reshape(-1)


def _rank_population_order(
    problem: TurbineDesignProblem,
    population,
) -> np.ndarray:
    objective = np.asarray(population.get("F"), dtype=float).reshape(-1)
    if problem.constraint_mode == "hard":
        violation = _population_vector(population, "CV", len(objective))
        return np.lexsort((objective, violation))
    return np.argsort(objective, kind="stable")


def _history_from_result(
    problem: TurbineDesignProblem,
    result,
) -> list[dict[str, float | int]]:
    history: list[dict[str, float | int]] = []
    for generation, algorithm in enumerate(
        getattr(result, "history", []) or [],
        start=1,
    ):
        population = algorithm.pop
        objective = np.asarray(population.get("F"), dtype=float).reshape(-1)
        best_index = int(_rank_population_order(problem, population)[0])
        efficiency = _population_vector(
            population,
            "EFFICIENCY",
            len(objective),
            default=-float(objective[best_index]),
        )
        penalty = _population_vector(population, "PENALTY", len(objective))
        report_cv = _population_vector(population, "REPORT_CV", len(objective))
        mass_flow_error = _population_vector(
            population,
            "MASS_FLOW_RELATIVE_ERROR",
            len(objective),
        )
        expansion_error = _population_vector(
            population,
            "EXPANSION_RATIO_RELATIVE_ERROR",
            len(objective),
        )
        history.append(
            {
                "generation": generation,
                "best_objective": float(objective[best_index]),
                "best_efficiency": float(efficiency[best_index]),
                "best_penalty": float(penalty[best_index]),
                "best_constraint_violation": float(report_cv[best_index]),
                "best_mass_flow_relative_error": float(
                    mass_flow_error[best_index]
                ),
                "best_expansion_ratio_relative_error": float(
                    expansion_error[best_index]
                ),
            }
        )
    return history


def _select_best_from_population(
    problem: TurbineDesignProblem,
    result,
) -> np.ndarray:
    if result.X is not None:
        return np.asarray(result.X, dtype=float).reshape(-1)
    population = result.pop
    params = np.asarray(population.get("X"), dtype=float)
    best_index = int(_rank_population_order(problem, population)[0])
    return params[best_index].reshape(-1)


def _population_rows(
    problem: TurbineDesignProblem,
    result,
) -> list[dict[str, Any]]:
    population = result.pop
    params = np.asarray(population.get("X"), dtype=float)
    objective = np.asarray(population.get("F"), dtype=float).reshape(-1)
    order = _rank_population_order(problem, population)
    evaluated = problem.evaluate_batch(params[order].tolist())
    rows: list[dict[str, Any]] = []
    for rank, index, row in zip(
        range(1, len(order) + 1),
        order,
        evaluated,
        strict=True,
    ):
        performance = row["predicted_performance"]
        rows.append(
            {
                "rank": rank,
                "params_66d": row["params_66d"],
                "predicted_performance": performance,
                "mass_flow": float(performance["mass_flow"]),
                "expansion_ratio": float(performance["expansion_ratio"]),
                "efficiency": float(performance["efficiency"]),
                "constraint_violation": row["constraint_violation"],
                "objective_details": row["objective_details"],
                "objective": float(objective[index]),
            }
        )
    return rows


def optimize_geometry_for_performance(
    *,
    target_mass_flow: float,
    target_expansion_ratio: float,
    target_efficiency: float | None = None,
    initial_params_66d: Sequence[float],
    settings: TurbineOptimizationSettings | None = None,
    env_file: str | Path | None = None,
    mass_flow_tolerance: float | _UnsetType = _UNSET,
    expansion_ratio_tolerance: float | _UnsetType = _UNSET,
    efficiency_tolerance: float | None = None,
    constraint_mode: str | _UnsetType = _UNSET,
    penalty_weight: float | _UnsetType = _UNSET,
    algorithm: str | _UnsetType = _UNSET,
    population_size: int | _UnsetType = _UNSET,
    generations: int | _UnsetType = _UNSET,
    seed: int | None | _UnsetType = _UNSET,
    device: str | None | _UnsetType = _UNSET,
    model_dir: str | Path | _UnsetType = _UNSET,
    predictor: Any | None = None,
    verbose: bool = False,
    progress_callback: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Optimize one 66D engineering design using only the ViT surrogate."""

    initial = _validate_initial(initial_params_66d)
    resolved = load_optimization_settings(
        settings,
        env_file=env_file,
        algorithm=algorithm,
        population_size=population_size,
        generations=generations,
        mass_flow_tolerance=mass_flow_tolerance,
        expansion_ratio_tolerance=expansion_ratio_tolerance,
        constraint_mode=constraint_mode,
        penalty_weight=penalty_weight,
        seed=seed,
        device=device,
        model_dir=model_dir,
    )
    if (
        resolved.constraint_mode == "hard"
        and resolved.algorithm in HARD_CONSTRAINT_UNSUPPORTED_ALGORITHMS
    ):
        raise ValueError(
            f"{resolved.algorithm} does not support this problem's hard inequality "
            "constraints; use constraint_mode='soft' or choose pso, ga, de, es, "
            "g3pcx, sres, or isres"
        )
    active_predictor = predictor or PerformancePredictor(
        model_dir=resolved.model_dir,
        device=resolved.device,
    )
    problem = TurbineDesignProblem(
        target_mass_flow=target_mass_flow,
        target_expansion_ratio=target_expansion_ratio,
        target_efficiency=target_efficiency,
        efficiency_tolerance=efficiency_tolerance,
        settings=resolved,
        predictor=active_predictor,
    )
    algorithm_name, optimizer, minimize = _build_algorithm(
        resolved.algorithm,
        problem,
        initial_params_66d=initial,
        population_size=resolved.population_size,
        seed=resolved.seed,
    )
    minimize_kwargs: dict[str, Any] = {
        "seed": resolved.seed,
        "save_history": True,
        "verbose": verbose,
    }
    if progress_callback is not None:
        minimize_kwargs["callback"] = _make_progress_callback(
            progress_callback,
            resolved.generations,
        )
    result = minimize(
        problem.pymoo_problem,
        optimizer,
        ("n_gen", resolved.generations),
        **minimize_kwargs,
    )
    best_params = _select_best_from_population(problem, result)
    best_row = problem.evaluate_batch([best_params.tolist()])[0]
    best_performance = best_row["predicted_performance"]
    history = _history_from_result(problem, result)
    population = _population_rows(problem, result)
    success = problem.constraint_mode != "hard" or best_row["constraint_violation"]["feasible"]
    return {
        "success": success,
        **(
            {"message": "硬约束优化未找到可行解；候选仅供诊断，不能继续工程流水线。"}
            if not success else {}
        ),
        "params_66d": best_row["params_66d"],
        "predicted_performance": best_performance,
        "mass_flow": float(best_performance["mass_flow"]),
        "expansion_ratio": float(best_performance["expansion_ratio"]),
        "efficiency": float(best_performance["efficiency"]),
        "constraint_violation": best_row["constraint_violation"],
        "objective_details": best_row["objective_details"],
        "population": population,
        "history": history,
        "algorithm": algorithm_name,
        "constraint_mode": problem.constraint_mode,
        "penalty_weight": problem.penalty_weight,
        "initial_params_66d": initial,
        "population_size": int(resolved.population_size),
        "generations": int(resolved.generations),
    }


def _write_optimization_json(path: Path, value: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            default=lambda item: item.tolist()
            if hasattr(item, "tolist")
            else item.item(),
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_optimization_history(
    path: Path,
    rows: list[dict[str, Any]],
) -> Path:
    fields = [
        "generation",
        "best_objective",
        "best_efficiency",
        "best_penalty",
        "best_constraint_violation",
        "best_mass_flow_relative_error",
        "best_expansion_ratio_relative_error",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows({field: row.get(field) for field in fields} for row in rows)
    return path


def _plot_optimization_convergence(
    path: Path,
    rows: list[dict[str, Any]],
    algorithm: str,
) -> Path | None:
    if not rows:
        return None
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None

    generation = np.asarray([row["generation"] for row in rows], dtype=int)

    def values(field: str) -> np.ndarray:
        return np.asarray([row.get(field, np.nan) for row in rows], dtype=float)

    figure, axes = plt.subplots(
        3,
        1,
        figsize=(10, 9),
        sharex=True,
        constrained_layout=True,
    )
    axes[0].plot(generation, values("best_objective"), linewidth=1.8)
    axes[0].set_ylabel("Best objective")
    axes[1].plot(generation, values("best_efficiency"), linewidth=1.8)
    axes[1].set_ylabel("Best efficiency")
    for label, field in (
        ("Penalty", "best_penalty"),
        ("Constraint violation", "best_constraint_violation"),
        ("Mass-flow relative error", "best_mass_flow_relative_error"),
        ("Expansion-ratio relative error", "best_expansion_ratio_relative_error"),
    ):
        axes[2].plot(generation, values(field), label=label, linewidth=1.5)
    axes[2].set_yscale("symlog", linthresh=1e-8)
    axes[2].set_ylabel("Penalty / error")
    axes[2].set_xlabel("Generation")
    axes[2].legend(loc="best", fontsize=8)
    for axis in axes:
        axis.grid(True, alpha=0.3)
    figure.suptitle(
        f"{normalize_optimization_algorithm(algorithm).upper()} optimization convergence"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=160)
    plt.close(figure)
    return path


def run_turbine_optimization_stage(
    *,
    design_result: TurbineDesignResult,
    target: Mapping[str, float],
    output_dir: str | Path,
    settings: TurbineOptimizationSettings | None = None,
    env_file: str | Path | None = None,
    algorithm: str | _UnsetType = _UNSET,
    population_size: int | _UnsetType = _UNSET,
    generations: int | _UnsetType = _UNSET,
    mass_flow_tolerance: float | _UnsetType = _UNSET,
    expansion_ratio_tolerance: float | _UnsetType = _UNSET,
    efficiency_tolerance: float | None = None,
    constraint_mode: str | _UnsetType = _UNSET,
    penalty_weight: float | _UnsetType = _UNSET,
    seed: int | None | _UnsetType = _UNSET,
    device: str | None | _UnsetType = _UNSET,
    model_dir: str | Path | _UnsetType = _UNSET,
    predictor: Any | None = None,
    verbose: bool = False,
    progress_callback: Callable[..., None] | None = None,
) -> TurbineOptimizationResult:
    """Optimize from Design rank one and persist JSON, history CSV, and PNG."""

    root = Path(output_dir).expanduser().resolve()
    result_json = root / "optimization_result.json"
    history_csv = root / "optimization_history.csv"
    convergence_png = root / "optimization_convergence.png"
    stage = TurbineOptimizationResult(
        status="pending",
        message="turbine optimization pending",
        optimization_result_json=result_json,
        optimization_history_csv=history_csv,
        optimization_convergence_png=convergence_png,
    )
    try:
        if not design_result.success or not design_result.selected_params_66d:
            raise ValueError("optimization requires a successful turbine Design result")
        resolved = load_optimization_settings(
            settings,
            env_file=env_file,
            algorithm=algorithm,
            population_size=population_size,
            generations=generations,
            mass_flow_tolerance=mass_flow_tolerance,
            expansion_ratio_tolerance=expansion_ratio_tolerance,
            constraint_mode=constraint_mode,
            penalty_weight=penalty_weight,
            seed=seed,
            device=device,
            model_dir=model_dir,
        )
        raw = optimize_geometry_for_performance(
            target_mass_flow=float(target["mass_flow"]),
            target_expansion_ratio=float(target["expansion_ratio"]),
            target_efficiency=float(target["efficiency"]),
            initial_params_66d=design_result.selected_params_66d,
            settings=resolved,
            efficiency_tolerance=efficiency_tolerance,
            predictor=predictor,
            verbose=verbose,
            progress_callback=progress_callback,
        )
        if not raw.get("success", False):
            raise RuntimeError(str(raw.get("message") or "optimization failed"))
        matrix, _ = coerce_parameter_matrix(raw["params_66d"])
        stage.selected_params_66d = [float(value) for value in matrix[0]]
        stage.predicted_performance = dict(raw["predicted_performance"])
        stage.population = list(raw.get("population") or [])
        stage.history = list(raw.get("history") or [])
        stage.warnings = prediction_warnings(
            stage.predicted_performance,
            target,
            resolved,
        )
        root.mkdir(parents=True, exist_ok=True)
        _write_optimization_json(
            result_json,
            {
                "target": {
                    "mass_flow": float(target["mass_flow"]),
                    "expansion_ratio": float(target["expansion_ratio"]),
                    "efficiency": float(target["efficiency"]),
                },
                **raw,
                "warnings": stage.warnings,
            },
        )
        _write_optimization_history(history_csv, stage.history)
        stage.optimization_convergence_png = _plot_optimization_convergence(
            convergence_png,
            stage.history,
            raw["algorithm"],
        )
        stage.status = "success"
        stage.message = f"{raw['algorithm'].upper()} turbine optimization completed"
    except Exception as exc:
        stage.status = "error"
        stage.message = str(exc) or exc.__class__.__name__
    return stage


__all__ = [
    "HARD_CONSTRAINT_UNSUPPORTED_ALGORITHMS",
    "POPULATION_ALGORITHMS",
    "TurbineOptimizationResult",
    "optimize_geometry_for_performance",
    "run_turbine_optimization_stage",
]
