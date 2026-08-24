"""Differential-evolution implementation used by compressor optimization."""

from __future__ import annotations

from collections.abc import Callable
import time
from typing import Any

import numpy as np
from scipy.stats import qmc

from .objective import NUM_PARAMS, Performance


def run_ga(
    objective_fn: Callable[[np.ndarray], float],
    init_params: np.ndarray,
    max_gen: int,
    pop_size: int,
    verbose: bool,
    reward_fn: Callable[[Performance], float] | None = None,
    seed: int | None = None,
    *,
    evaluator: Callable[[np.ndarray], Performance],
    batch_evaluator: Callable[[list[np.ndarray]], list[Performance]] | None = None,
    reporter: Callable[..., None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[np.ndarray, float, int, list[dict[str, Any]]]:
    """Run the historical seeded differential-evolution search."""

    if verbose:
        print(f"  [GA] Differential Evolution, Generations={max_gen}, Population={pop_size}")
    evaluation_count = 0
    mutation_factor = 0.5
    crossover_probability = 0.7
    if seed is None:
        seed = int(time.time()) % 10000
    np.random.seed(seed)

    sampler = qmc.LatinHypercube(d=NUM_PARAMS, seed=seed)
    population = np.array([init_params.copy()] + list(sampler.random(n=pop_size - 1)))

    if reward_fn is not None:
        if batch_evaluator is None:
            raise TypeError("reward-based GA requires a batch evaluator")
        performances = batch_evaluator([population[index] for index in range(pop_size)])
        fitness = np.array([-reward_fn(performance) for performance in performances])
    else:
        fitness = np.array([objective_fn(parameters) for parameters in population])
    evaluation_count += pop_size

    best_index = int(np.argmin(fitness))
    best_params = population[best_index].copy()
    best_fitness = fitness[best_index]
    best_performance = performances[best_index] if reward_fn is not None else evaluator(best_params)
    history: list[dict[str, Any]] = [
        {
            "generation": 0,
            "best_reward": -best_fitness,
            "best_performance": best_performance.copy(),
            "best_params": best_params.tolist(),
        }
    ]

    for generation in range(max_gen):
        if check_cancelled is not None:
            check_cancelled()
        progress = (generation + 1) / max_gen * 100
        if reporter is not None:
            reporter(
                "optimization",
                progress,
                f"GA优化迭代: {generation + 1}/{max_gen} ({progress:.0f}%)",
            )

        trials: list[np.ndarray] = []
        for index in range(pop_size):
            candidates = [candidate for candidate in range(pop_size) if candidate != index]
            a, b, c = np.random.choice(candidates, 3, replace=False)
            mutant = population[a] + mutation_factor * (population[b] - population[c])
            mutant = np.clip(mutant, 0, 1)
            trial = population[index].copy()
            cross_points = np.random.rand(NUM_PARAMS) < crossover_probability
            if not np.any(cross_points):
                cross_points[np.random.randint(NUM_PARAMS)] = True
            trial[cross_points] = mutant[cross_points]
            trials.append(trial)

        if reward_fn is not None:
            assert batch_evaluator is not None
            performances = batch_evaluator(trials)
            trial_fitness = np.array([-reward_fn(performance) for performance in performances])
        else:
            performances = [evaluator(trial) for trial in trials]
            trial_fitness = np.array([objective_fn(trial) for trial in trials])
        evaluation_count += pop_size

        new_population = population.copy()
        new_fitness = fitness.copy()
        for index in range(pop_size):
            if trial_fitness[index] < fitness[index]:
                new_population[index] = trials[index]
                new_fitness[index] = trial_fitness[index]
                if trial_fitness[index] < best_fitness:
                    best_fitness = trial_fitness[index]
                    best_params = trials[index].copy()
                    best_performance = performances[index]
        population = new_population
        fitness = new_fitness

        history.append(
            {
                "generation": generation + 1,
                "best_reward": -best_fitness,
                "best_performance": best_performance.copy(),
                "best_params": best_params.tolist(),
            }
        )
        if verbose and (generation + 1) % 5 == 0:
            print(f"    [Gen {generation + 1}] best_reward={-best_fitness:.2f}")

    return best_params, -best_fitness, evaluation_count, history


_run_ga = run_ga

__all__ = ["run_ga"]
