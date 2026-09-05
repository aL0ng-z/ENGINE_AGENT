"""pymoo-backed numerical optimization for compressor blade parameters."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
from pymoo.algorithms.soo.nonconvex.de import DE
from pymoo.algorithms.soo.nonconvex.es import ES
from pymoo.algorithms.soo.nonconvex.ga import GA
from pymoo.algorithms.soo.nonconvex.isres import ISRES
from pymoo.algorithms.soo.nonconvex.pso import PSO
from pymoo.algorithms.soo.nonconvex.sres import StochasticRankingSurvival
from pymoo.core.callback import Callback
from pymoo.core.population import calc_cv
from pymoo.core.problem import Problem
from pymoo.functions import load_function
from pymoo.optimize import minimize

from .objective import NUM_PARAMS, ObjectivePolicy, Performance

PYMOO_ALGORITHMS = ("ga", "de", "pso", "es", "isres")
BatchEvaluator = Callable[[Sequence[np.ndarray]], list[Performance]]
ProgressReporter = Callable[[str, float, str], None]


class _CCompatibleStochasticRankingSurvival(StochasticRankingSurvival):
    """Use a pointer-sized integer buffer for pymoo's Cython ranking function.

    pymoo wheels do not use one consistent C integer spelling across platforms:
    current Windows wheels expect a 64-bit ``long long`` buffer while Unix
    wheels expose the same index type as C ``long``.  ``np.intp`` follows the
    extension's pointer-sized index ABI on both.  Keeping this adapter local to
    each ISRES instance avoids global monkeypatches or disabling compiled code.
    """

    def _do(
        self,
        problem: Any,
        pop: Any,
        *args: Any,
        n_survive: int | None = None,
        tcv: Any = None,
        random_state: Any = None,
        **kwargs: Any,
    ) -> Any:
        del args, tcv, kwargs
        if problem.n_obj != 1:
            raise AssertionError(
                "This stochastic ranking implementation only works for "
                "single-objective problems."
            )

        objective_values = pop.get("F")[:, 0]
        if not problem.has_constraints():
            ranking = objective_values.argsort()
        else:
            constraint_violation = calc_cv(pop)
            ranking = np.arange(len(constraint_violation), dtype=np.intp)
            ranking = load_function("stochastic_ranking")(
                objective_values,
                constraint_violation,
                self.PR,
                ranking,
                random_state=random_state,
            )
        return pop[ranking][:n_survive]


def _row_key(row: np.ndarray) -> bytes:
    return np.ascontiguousarray(row, dtype=np.float64).tobytes()


class CompressorPymooProblem(Problem):
    """22D vectorized problem; each infill triggers one surrogate batch."""

    def __init__(
        self,
        policy: ObjectivePolicy,
        batch_evaluator: BatchEvaluator,
        *,
        check_cancelled: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            n_var=NUM_PARAMS,
            n_obj=1,
            n_ieq_constr=len(policy.constraints) if policy.constraint_mode == "hard" else 0,
            xl=np.zeros(NUM_PARAMS),
            xu=np.ones(NUM_PARAMS),
        )
        self.policy = policy
        self.batch_evaluator = batch_evaluator
        self.check_cancelled = check_cancelled
        self.evaluation_count = 0
        self.performance_by_x: dict[bytes, Performance] = {}
        self.best_x: np.ndarray | None = None
        self.best_performance: Performance | None = None

    def _evaluate(self, x: np.ndarray, out: dict[str, Any], *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        if self.check_cancelled is not None:
            self.check_cancelled()
        rows = np.atleast_2d(np.asarray(x, dtype=float))
        performances = self.batch_evaluator([row.copy() for row in rows])
        if len(performances) != len(rows):
            raise RuntimeError(
                f"批量性能评估数量不一致：输入 {len(rows)}，输出 {len(performances)}"
            )
        self.evaluation_count += len(rows)
        objectives = []
        constraints = []
        for row, performance in zip(rows, performances, strict=True):
            snapshot = dict(performance)
            self.performance_by_x[_row_key(row)] = snapshot
            objectives.append(self.policy.objective_value(snapshot))
            if self.policy.constraint_mode == "hard":
                constraints.append(self.policy.constraint_values(snapshot))
            if self.best_performance is None or self.policy.selection_key(
                snapshot
            ) < self.policy.selection_key(self.best_performance):
                self.best_x = row.copy()
                self.best_performance = snapshot
        out["F"] = np.asarray(objectives, dtype=float).reshape(-1, 1)
        if self.policy.constraint_mode == "hard":
            out["G"] = np.asarray(constraints, dtype=float)

    def performance_for(self, x: np.ndarray) -> Performance:
        performance = self.performance_by_x.get(_row_key(np.asarray(x, dtype=float)))
        if performance is None:
            raise RuntimeError("pymoo 回调无法找到已评估候选的性能记录")
        return performance


class OptimizationHistoryCallback(Callback):
    def __init__(
        self,
        problem: CompressorPymooProblem,
        algorithm_name: str,
        max_generations: int,
        *,
        reporter: ProgressReporter | None = None,
        check_cancelled: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.problem = problem
        self.algorithm_name = algorithm_name
        self.max_generations = max_generations
        self.reporter = reporter
        self.check_cancelled = check_cancelled
        self.history: list[dict[str, Any]] = []

    def notify(self, algorithm: Any) -> None:
        if self.check_cancelled is not None:
            self.check_cancelled()
        generation = min(int(algorithm.n_gen), self.max_generations)
        if self.problem.best_x is None or self.problem.best_performance is None:
            return
        performance = dict(self.problem.best_performance)
        feasibility = self.problem.policy.feasibility(performance)
        self.history.append(
            {
                "generation": generation,
                "best_reward": self.problem.policy.reward(performance),
                "best_objective": self.problem.policy.objective_value(performance),
                "best_params": self.problem.best_x.copy(),
                "best_performance": performance,
                "feasible": feasibility["feasible"],
                "constraint_violation": feasibility["total_violation"],
            }
        )
        if self.reporter is not None:
            progress = generation / self.max_generations * 100
            self.reporter(
                "optimization",
                progress,
                f"{self.algorithm_name.upper()}优化迭代: "
                f"{generation}/{self.max_generations} ({progress:.0f}%)",
            )


def _initial_sampling(
    initial: np.ndarray,
    size: int,
    *,
    seed: int,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    sampling = rng.random((size, NUM_PARAMS))
    sampling[0] = np.asarray(initial, dtype=float).clip(0.0, 1.0)
    return sampling


def build_algorithm(
    name: str,
    initial: np.ndarray,
    population_size: int,
    *,
    seed: int,
) -> Any:
    """创建算法；ES/ISRES 将公开种群大小解释为每代 offspring 数。"""

    normalized = name.lower()
    if normalized not in PYMOO_ALGORITHMS:
        raise ValueError(f"不支持的 pymoo 算法: {name}")
    if normalized in {"es", "isres"}:
        survivor_count = max(2, min(population_size // 2, math.ceil(population_size / 7)))
        sampling = _initial_sampling(initial, survivor_count, seed=seed)
        kwargs = {
            "n_offsprings": population_size,
            "pop_size": survivor_count,
            "sampling": sampling,
        }
        if normalized == "es":
            return ES(**kwargs)
        algorithm = ISRES(**kwargs)
        algorithm.survival = _CCompatibleStochasticRankingSurvival(algorithm.PF)
        return algorithm

    sampling = _initial_sampling(initial, population_size, seed=seed)
    if normalized == "ga":
        return GA(pop_size=population_size, sampling=sampling, eliminate_duplicates=True)
    if normalized == "de":
        return DE(pop_size=population_size, sampling=sampling)
    return PSO(pop_size=population_size, sampling=sampling)


def run_pymoo(
    algorithm_name: str,
    initial: np.ndarray,
    policy: ObjectivePolicy,
    batch_evaluator: BatchEvaluator,
    max_generations: int,
    population_size: int,
    *,
    seed: int,
    verbose: bool = True,
    reporter: ProgressReporter | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> dict[str, Any]:
    problem = CompressorPymooProblem(
        policy,
        batch_evaluator,
        check_cancelled=check_cancelled,
    )
    algorithm = build_algorithm(
        algorithm_name,
        initial,
        population_size,
        seed=seed,
    )
    callback = OptimizationHistoryCallback(
        problem,
        algorithm_name,
        max_generations,
        reporter=reporter,
        check_cancelled=check_cancelled,
    )
    minimize(
        problem,
        algorithm,
        termination=("n_gen", max_generations),
        seed=seed,
        callback=callback,
        verbose=False,
        save_history=False,
        return_least_infeasible=True,
        copy_algorithm=False,
    )
    if problem.best_x is None or problem.best_performance is None:
        raise RuntimeError(f"{algorithm_name.upper()} 未产生可用候选")
    performance = dict(problem.best_performance)
    feasibility = policy.feasibility(performance)
    if verbose:
        print(
            f"    [{algorithm_name.upper()}] reward={policy.reward(performance):.6f}, "
            f"feasible={feasibility['feasible']}, evaluations={problem.evaluation_count}"
        )
    return {
        "algorithm": algorithm_name.lower(),
        "params": problem.best_x.copy(),
        "performance": performance,
        "reward": policy.reward(performance),
        "objective": policy.objective_value(performance),
        "evaluations": problem.evaluation_count,
        "history": callback.history,
        "feasible": feasibility["feasible"],
        "constraint_violation": feasibility["total_violation"],
        "constraint_details": feasibility["constraints"],
    }


class _ScalarProblem(Problem):
    def __init__(self, objective: Callable[[np.ndarray], float]) -> None:
        super().__init__(n_var=NUM_PARAMS, n_obj=1, xl=np.zeros(NUM_PARAMS), xu=np.ones(NUM_PARAMS))
        self.objective = objective
        self.evaluations = 0

    def _evaluate(self, x: np.ndarray, out: dict[str, Any], *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        rows = np.atleast_2d(np.asarray(x, dtype=float))
        out["F"] = np.asarray([self.objective(row) for row in rows], dtype=float).reshape(-1, 1)
        self.evaluations += len(rows)


def run_scalar_pymoo(
    algorithm_name: str,
    objective: Callable[[np.ndarray], float],
    initial: np.ndarray,
    max_generations: int,
    population_size: int,
    *,
    seed: int | None = None,
    verbose: bool = False,
) -> tuple[np.ndarray, float, int, list[dict[str, Any]]]:
    """保留既有私有测试入口的形状，但由 pymoo 实际执行。"""

    resolved_seed = 1 if seed is None else int(seed)
    problem = _ScalarProblem(objective)
    algorithm = build_algorithm(
        algorithm_name,
        initial,
        population_size,
        seed=resolved_seed,
    )
    result = minimize(
        problem,
        algorithm,
        termination=("n_gen", max_generations),
        seed=resolved_seed,
        verbose=False,
        save_history=True,
        copy_algorithm=False,
    )
    best = np.asarray(result.X, dtype=float)
    history = []
    for generation, snapshot in enumerate(result.history, start=1):
        population = snapshot.pop
        index = int(np.argmin(population.get("F").reshape(-1)))
        params = np.asarray(population.get("X")[index], dtype=float)
        value = float(population.get("F")[index, 0])
        history.append(
            {
                "generation": generation,
                "best_params": params,
                "best_reward": -value,
                "best_performance": {},
            }
        )
    if verbose:
        print(f"    [{algorithm_name.upper()}] best_reward={-float(result.F[0]):.6f}")
    return best, -float(result.F[0]), problem.evaluations, history


__all__ = [
    "CompressorPymooProblem",
    "PYMOO_ALGORITHMS",
    "build_algorithm",
    "run_pymoo",
    "run_scalar_pymoo",
]
