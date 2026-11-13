"""Particle-swarm implementation used by compressor optimization."""

from __future__ import annotations

from collections.abc import Callable
import time
from typing import Any

import numpy as np
from scipy.stats import qmc

from .objective import NUM_PARAMS, Performance


def run_pso(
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
    """Run the historical seeded PSO search with batch surrogate evaluation."""

    if verbose:
        print(f"  [PSO] Particle Swarm Optimization, Generations={max_gen}, Particles={pop_size}")
    particle_count = pop_size
    c1, c2 = 2.05, 2.05
    phi = c1 + c2
    chi = 2.0 / abs(2.0 - phi - np.sqrt(phi * phi - 4.0 * phi))
    inertia_start, inertia_end = 0.9, 0.4
    maximum_velocity = 0.5
    evaluation_count = 0

    if seed is None:
        seed = int(time.time()) % 10000
    rng = np.random.default_rng(seed)
    sampler = qmc.LatinHypercube(d=NUM_PARAMS, seed=seed)
    positions = np.array([init_params.copy()] + list(sampler.random(n=pop_size - 1)))
    velocities = rng.standard_normal((particle_count, NUM_PARAMS)) * 0.15

    if reward_fn is not None:
        if batch_evaluator is None:
            raise TypeError("reward-based PSO requires a batch evaluator")
        performances = batch_evaluator([positions[index] for index in range(particle_count)])
        personal_best_scores = np.array([-reward_fn(performance) for performance in performances])
    else:
        personal_best_scores = np.array([objective_fn(parameters) for parameters in positions])
    evaluation_count += particle_count

    personal_best_positions = positions.copy()
    global_best_index = int(np.argmin(personal_best_scores))
    global_best_position = personal_best_positions[global_best_index].copy()
    global_best_score = personal_best_scores[global_best_index]
    best_performance = (
        performances[global_best_index]
        if reward_fn is not None
        else evaluator(global_best_position)
    )
    history: list[dict[str, Any]] = [
        {
            "generation": 0,
            "best_reward": -global_best_score,
            "best_performance": best_performance.copy(),
            "best_params": global_best_position.tolist(),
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
                f"PSO优化迭代: {generation + 1}/{max_gen} ({progress:.0f}%)",
            )
        inertia = inertia_start - (inertia_start - inertia_end) * generation / max(max_gen - 1, 1)

        for index in range(particle_count):
            r1 = rng.random(NUM_PARAMS)
            r2 = rng.random(NUM_PARAMS)
            velocities[index] = chi * (
                inertia * velocities[index]
                + c1 * r1 * (personal_best_positions[index] - positions[index])
                + c2 * r2 * (global_best_position - positions[index])
            )
            velocities[index] = np.clip(velocities[index], -maximum_velocity, maximum_velocity)
            positions[index] = np.clip(positions[index] + velocities[index], 0, 1)

        if reward_fn is not None:
            assert batch_evaluator is not None
            performances = batch_evaluator([positions[index] for index in range(particle_count)])
            scores = np.array([-reward_fn(performance) for performance in performances])
        else:
            performances = [evaluator(positions[index]) for index in range(particle_count)]
            scores = np.array([objective_fn(parameters) for parameters in positions])
        evaluation_count += particle_count

        for index in range(particle_count):
            if scores[index] < personal_best_scores[index]:
                personal_best_scores[index] = scores[index]
                personal_best_positions[index] = positions[index].copy()
                if scores[index] < global_best_score:
                    global_best_score = scores[index]
                    global_best_position = positions[index].copy()
                    best_performance = performances[index]

        history.append(
            {
                "generation": generation + 1,
                "best_reward": -global_best_score,
                "best_performance": best_performance.copy(),
                "best_params": global_best_position.tolist(),
            }
        )
        if verbose and (generation + 1) % 5 == 0:
            print(f"    [Gen {generation + 1}] best_reward={-global_best_score:.2f}")

    return global_best_position, -global_best_score, evaluation_count, history


_run_pso = run_pso

__all__ = ["run_pso"]
