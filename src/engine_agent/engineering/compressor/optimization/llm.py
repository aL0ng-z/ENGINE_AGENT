"""LLM-guided compressor optimization with explicit runtime dependencies."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import re
import time
from typing import Any

import numpy as np
from scipy.stats import qmc

from .objective import DEFAULT_TOLERANCE, NUM_PARAMS, Performance


def _invoke_and_report_tokens(
    llm: Any,
    prompt: str,
    *,
    token_reporter: Callable[[int, int, str, str], None] | None,
    task_label: str = "llm_optimization",
) -> Any:
    response = llm.invoke(prompt)
    if token_reporter is None:
        return response
    try:
        usage = getattr(response, "usage_metadata", None)
        if usage:
            input_tokens = usage.get("input_tokens", 0)
            output_tokens = usage.get("output_tokens", 0)
        else:
            metadata = getattr(response, "response_metadata", {}) or {}
            token_usage = metadata.get("token_usage", {})
            input_tokens = token_usage.get("prompt_tokens", 0)
            output_tokens = token_usage.get("completion_tokens", 0)
        if input_tokens or output_tokens:
            token_reporter(
                input_tokens,
                output_tokens,
                "optimization_expert",
                task_label,
            )
    except Exception as exc:
        print(f"[Token] 优化LLM记录失败: {exc}")
    return response


def generate_mean(
    llm: Any,
    history: list[dict[str, Any]],
    current_mean: np.ndarray,
    objectives: Sequence[dict[str, Any]],
    constraints: Sequence[dict[str, Any]],
    population_size: int,
    verbose: bool,
    *,
    token_reporter: Callable[[int, int, str, str], None] | None = None,
    constraint_mode: str = "soft",
) -> np.ndarray:
    objective_descriptions = []
    for objective in objectives:
        metric = objective["metric"]
        objective_type = objective.get("type", "maximize")
        weight = objective.get("weight", 1.0)
        if objective_type in {"maximize", "minimize"}:
            objective_descriptions.append(f"{objective_type} {metric} (weight={weight})")
        elif objective_type == "equal":
            objective_descriptions.append(
                f"{metric} = {objective.get('target_value', '?')} (weight={weight})"
            )
    objective_description = ", ".join(objective_descriptions)

    constraint_descriptions = []
    for constraint in constraints:
        metric = constraint["metric"]
        constraint_type = constraint.get("type", "min")
        value = constraint.get("value", 0)
        if constraint_type == "min":
            constraint_descriptions.append(f"- {metric} ≥ {value}")
        elif constraint_type == "max":
            constraint_descriptions.append(f"- {metric} ≤ {value}")
        elif constraint_type == "equal":
            tolerance = constraint.get("tolerance", DEFAULT_TOLERANCE)
            constraint_descriptions.append(
                f"- {metric} ≈ {value}（相对容差 ±{float(tolerance) * 100:.2f}%）"
            )
        elif constraint_type == "range":
            constraint_descriptions.append(
                f"- {value} ≤ {metric} ≤ {constraint.get('value2', value)}"
            )
    constraint_description = (
        "\n".join(constraint_descriptions) if constraint_descriptions else "无约束"
    )

    unique_history = []
    seen_parameters: set[tuple[float, ...]] = set()
    for item in sorted(
        history,
        key=lambda value: tuple(value.get("selection_key", (-value["reward"],))),
    ):
        key = tuple(round(float(value), 6) for value in item["params"])
        if key not in seen_parameters:
            seen_parameters.add(key)
            unique_history.append(item)
            if len(unique_history) >= 5:
                break
    best_lines = []
    for item in unique_history:
        performance = item["performance"]
        parameters = [int(value * 1000) for value in item["params"]]
        best_lines.append(
            f"{item['reward']:.6f},{performance['IsEff2']:.6f},"
            f"{performance['MassOut']:.6f},{performance['PressRatio']:.6f}:{parameters}"
        )

    recent = history[-3 * population_size :]
    recent_lines = []
    for generation in range(len(recent) // population_size):
        start = generation * population_size
        best = min(
            recent[start : start + population_size],
            key=lambda value: tuple(value.get("selection_key", (-value["reward"],))),
        )
        performance = best["performance"]
        parameters = [int(value * 1000) for value in best["params"]]
        recent_lines.append(
            f"{best['reward']:.6f},{performance['IsEff2']:.6f},"
            f"{performance['MassOut']:.6f},{performance['PressRatio']:.6f}:{parameters}"
        )

    mean = [int(value * 1000) for value in current_mean]
    prompt = f"""### 任务描述
你是一个智能优化器，擅长基于历史解的模式识别和协作搜索，持续改进参数向量以接近全局最优。
目标：{objective_description}

### 约束条件
模式: {constraint_mode}
{constraint_description}

### 参数范围
F 依赖于 22 个整数决策变量 [x1, x2, ..., x22]，范围：x1-x22 ∈ [0, 1000]

### 优化策略
1. 从历史最优解中学习变量耦合关系、搜索趋势和高效区域
2. 平衡全局探索和局部利用（特征交叉 + 变异）
3. 自适应更新均值向量作为下一代的采样中心
4. 确保每代更新支持向全局最优的迭代改进

### 上下文信息
当前均值向量: {mean}

历史最优记录（按 F 值降序排列，格式: reward,IsEff2,MassOut,PressRatio:params）:
{chr(10).join(best_lines) if best_lines else "无历史记录"}

最近几代采样结果:
{chr(10).join(recent_lines) if recent_lines else "无最近记录"}

### 输出要求
基于以上信息，输出新的均值向量。
只输出格式：[x1, x2, ..., x22]
不要包含任何解释或额外文本。
"""
    if verbose:
        print("    [LLM] Requesting new mean vector...")
    response = _invoke_and_report_tokens(
        llm,
        prompt,
        token_reporter=token_reporter,
    )
    content = response.content if hasattr(response, "content") else str(response)
    match = re.search(r"\[([^\]]+)\]", content)
    if not match:
        raise ValueError(
            "LLM response format error: cannot find parameter vector in response: " + content[:200]
        )
    try:
        values = [float(value.strip()) for value in match.group(1).split(",")]
    except ValueError as exc:
        raise ValueError(
            "LLM response parsing error: cannot parse values from response: " + match.group(1)[:100]
        ) from exc
    if len(values) != NUM_PARAMS:
        raise ValueError(
            f"LLM response dimension error: expected {NUM_PARAMS} parameters, got {len(values)}"
        )
    if not all(np.isfinite(value) and 0 <= value <= 1000 for value in values):
        raise ValueError("LLM parameter vector must contain finite values in [0, 1000]")
    values = [value / 1000.0 for value in values]
    if verbose:
        print("    [LLM] Successfully obtained new mean vector")
    return np.clip(values, 0, 1)


def run_llm(
    objective_fn: Callable[[np.ndarray], float],
    evaluate_fn: Callable[[np.ndarray], Performance],
    reward_fn: Callable[[Performance], float],
    init_params: np.ndarray,
    objectives: Sequence[dict[str, Any]],
    constraints: Sequence[dict[str, Any]],
    max_gen: int,
    pop_size: int,
    llm_model: str,
    llm_temperature: float,
    verbose: bool,
    seed: int | None = None,
    *,
    llm_factory: Callable[..., Any],
    batch_evaluator: Callable[[list[np.ndarray]], list[Performance]],
    reporter: Callable[..., None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
    token_reporter: Callable[[int, int, str, str], None] | None = None,
    selection_key_fn: Callable[[Performance], tuple[float, ...]] | None = None,
    constraint_mode: str = "soft",
) -> tuple[np.ndarray, float, int, list[dict[str, Any]]]:
    del objective_fn, evaluate_fn
    if verbose:
        print(f"  [LLM] LLM-Driven Optimization, Generations={max_gen}, Population={pop_size}")
    llm = llm_factory(model=llm_model, temperature=llm_temperature, max_retries=3)
    current_mean = init_params.copy()
    best_params = init_params.copy()
    best_reward = -float("inf")
    best_selection_key: tuple[float, ...] | None = None
    best_performance: Performance | None = None
    evaluation_count = 0
    history: list[dict[str, Any]] = []
    reward_history: list[dict[str, Any]] = []
    if seed is None:
        seed = int(time.time()) % 10000
    rng = np.random.default_rng(seed)

    for generation in range(1, max_gen + 1):
        if check_cancelled is not None:
            check_cancelled()
        progress = generation / max_gen * 100
        if reporter is not None:
            reporter(
                "optimization",
                progress,
                f"LLM优化迭代: {generation}/{max_gen} ({progress:.0f}%)",
            )
        if generation == 1:
            sampler = qmc.LatinHypercube(d=NUM_PARAMS, seed=seed)
            samples = [init_params.copy()] + list(sampler.random(n=pop_size - 1))
        else:
            current_mean = generate_mean(
                llm,
                history,
                current_mean,
                objectives,
                constraints,
                pop_size,
                verbose,
                token_reporter=token_reporter,
                constraint_mode=constraint_mode,
            )
            samples = [best_params.copy()]
            samples.extend(
                np.clip(rng.normal(current_mean, 0.05), 0, 1) for _ in range(pop_size - 1)
            )
        sample_arrays = [np.array(sample) for sample in samples]
        performances = batch_evaluator(sample_arrays)
        evaluation_count += len(samples)
        generation_best: Performance | None = None
        generation_best_key: tuple[float, ...] | None = None
        for sample, performance in zip(sample_arrays, performances):
            reward = reward_fn(performance)
            selection_key = (
                tuple(selection_key_fn(performance)) if selection_key_fn is not None else (-reward,)
            )
            history.append(
                {
                    "reward": reward,
                    "performance": performance,
                    "params": sample,
                    "selection_key": selection_key,
                }
            )
            if generation_best_key is None or selection_key < generation_best_key:
                generation_best = performance
                generation_best_key = selection_key
            if best_selection_key is None or selection_key < best_selection_key:
                best_selection_key = selection_key
                best_reward = reward
                best_params = sample.copy()
                best_performance = performance.copy()
        assert best_performance is not None or generation_best is not None
        reward_history.append(
            {
                "generation": generation,
                "best_reward": best_reward,
                "best_performance": (
                    best_performance.copy()
                    if best_performance is not None
                    else generation_best.copy()
                ),
                "best_params": best_params.tolist(),
                "selection_key": best_selection_key,
            }
        )
        if verbose:
            print(f"    [Gen {generation}] best_reward={best_reward:.2f}")
    return best_params, best_reward, evaluation_count, reward_history


_llm_generate_mean = generate_mean
_run_llm = run_llm

__all__ = ["generate_mean", "run_llm"]
