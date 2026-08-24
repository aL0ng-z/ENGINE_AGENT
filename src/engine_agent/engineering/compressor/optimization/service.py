"""Unified compressor optimization service with invocation-scoped dependencies."""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping, Sequence
from datetime import datetime
import math
from pathlib import Path
import threading
import time
from typing import Any, Protocol

import numpy as np

from engine_agent.tooling.contracts import ExecutionCancelled

from ..evaluation.service import (
    blade_performance_evaluation,
    predict_performance_batch_raw,
    resolve_evaluation_session,
)
from .artifacts import (
    OptimizationArtifactWriter,
    plot_optimization_history,
    save_optimization_history,
)
from .llm import run_llm
from .objective import (
    DEFAULT_PENALTY_WEIGHT,
    DEFAULT_TOLERANCE,
    NUM_PARAMS,
    ObjectivePolicy,
    Performance,
    calculate_reward,
    evaluate,
    evaluate_batch,
    normalize_metric,
    params_to_actual,
    params_to_unit,
)
from .pymoo_runner import PYMOO_ALGORITHMS, run_pymoo, run_scalar_pymoo


class RuntimeProtocol(Protocol):
    config: Any
    model_loader: Any
    evaluation_cache: MutableMapping[Any, tuple]
    evaluation_lock: threading.RLock
    optimization_llm_factory: Callable[..., Any]
    optimization_artifact_writer: OptimizationArtifactWriter


class ExecutionContextProtocol(Protocol):
    metadata: Mapping[str, Any]

    def report(self, **event: Any) -> None: ...

    def check_cancelled(self) -> None: ...

    def publish_artifact(
        self,
        source: Path,
        *,
        category: str,
        name: str | None = None,
    ) -> str: ...


ProgressReporter = Callable[[dict[str, Any]], None]
TokenReporter = Callable[[int, int, str, str], None]
SUPPORTED_ALGORITHMS = (*PYMOO_ALGORITHMS, "llm")


def _normalize_requested_algorithms(
    algorithms: Sequence[str] | None,
    algorithm: str | None,
) -> list[str]:
    """Resolve the canonical ordered algorithm subset.

    A non-empty structured list takes precedence.  The legacy scalar keeps
    supporting ``all``; structured lists must contain concrete names.
    """

    if algorithms:
        raw = list(algorithms)
        if len(raw) > len(SUPPORTED_ALGORITHMS):
            raise ValueError("algorithms 最多允许六项")
        if any(str(value).strip().lower() == "all" for value in raw):
            raise ValueError("all 只允许用于旧标量 algorithm")
    else:
        scalar = str(algorithm or "ga").strip().lower()
        raw = list(SUPPORTED_ALGORITHMS) if scalar == "all" else [scalar]

    normalized: list[str] = []
    for value in raw:
        name = str(value).strip().lower()
        if name not in SUPPORTED_ALGORITHMS:
            raise ValueError(
                f"Unsupported algorithm: {value}; supported: "
                f"{', '.join((*SUPPORTED_ALGORITHMS, 'all'))}"
            )
        if name not in normalized:
            normalized.append(name)
    if not normalized:
        raise ValueError("algorithms 不能为空")
    return normalized


def _json_native(value: Any) -> Any:
    """Convert numerical optimizer output into strict checkpoint-safe JSON values."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, np.ndarray):
        return _json_native(value.tolist())
    if isinstance(value, np.generic):
        return _json_native(value.item())
    if isinstance(value, Mapping):
        return {str(key): _json_native(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_native(item) for item in value]
    raise TypeError(f"optimization result is not JSON serializable: {type(value).__name__}")


def _report(
    context: ExecutionContextProtocol | None,
    reporter: ProgressReporter | None,
    stage: str,
    progress: float,
    message: str,
    **extra: Any,
) -> None:
    event = {"stage": stage, "progress": progress, "message": message, **extra}
    if context is not None:
        context.report(**event)
    elif reporter is not None:
        reporter(event)


def _performance_adapter(
    runtime: Any,
    context: ExecutionContextProtocol | None,
) -> Callable[[list[list[float]]], dict[str, Any]]:
    def call(designs: list[list[float]]) -> dict[str, Any]:
        return blade_performance_evaluation(
            designs,
            verbose=False,
            runtime=runtime,
            context=context,
        )

    return call


def _raw_unit_batch_adapter(
    runtime: Any,
    context: ExecutionContextProtocol | None,
) -> Callable[[Sequence[np.ndarray]], list[Performance]]:
    """构造优化专用全精度批量评估器，公开评估结果的舍入合同不变。"""

    session = resolve_evaluation_session(runtime=runtime, local_cache_fallback=True)

    def call(unit_designs: Sequence[np.ndarray]) -> list[Performance]:
        if not unit_designs:
            return []
        actual_designs = [params_to_actual(np.asarray(row, dtype=float)) for row in unit_designs]
        prediction = predict_performance_batch_raw(
            actual_designs,
            verbose=False,
            context=context,
            model_loader=session.model_loader,
            model_dir=session.model_dir,
            cache=session.cache,
            cache_lock=session.cache_lock,
            device=session.device,
        )
        return [
            {
                "flow": float(row[0]),
                "efficiency": float(row[1]),
                "pressure_ratio": float(row[2]),
            }
            for row in prediction
        ]

    return call


def _evaluate(
    unit_params: np.ndarray,
    *,
    runtime: Any | None = None,
    context: ExecutionContextProtocol | None = None,
    performance_evaluator: Callable[[list[list[float]]], dict[str, Any]] | None = None,
) -> Performance:
    evaluator = performance_evaluator
    if evaluator is None:
        if runtime is None:
            raise RuntimeError("optimization evaluation requires an explicit runtime")
        evaluator = _performance_adapter(runtime, context)
    return evaluate(unit_params, evaluator)


def _evaluate_batch(
    unit_params_list: Sequence[np.ndarray],
    *,
    runtime: Any | None = None,
    context: ExecutionContextProtocol | None = None,
    performance_evaluator: Callable[[list[list[float]]], dict[str, Any]] | None = None,
) -> list[Performance]:
    evaluator = performance_evaluator
    if evaluator is None:
        if runtime is None:
            raise RuntimeError("optimization batch evaluation requires an explicit runtime")
        evaluator = _performance_adapter(runtime, context)
    return evaluate_batch(unit_params_list, evaluator)


def _run_ga(
    objective_fn: Callable[[np.ndarray], float],
    init_params: np.ndarray,
    max_gen: int,
    pop_size: int,
    verbose: bool,
    reward_fn: Callable[[Performance], float] | None = None,
    seed: int | None = None,
):
    """Compatibility-facing seeded helper backed by pymoo GA."""

    del reward_fn
    return run_scalar_pymoo(
        "ga",
        objective_fn,
        init_params,
        max_gen,
        pop_size,
        verbose=verbose,
        seed=seed,
    )


def _run_pso(
    objective_fn: Callable[[np.ndarray], float],
    init_params: np.ndarray,
    max_gen: int,
    pop_size: int,
    verbose: bool,
    reward_fn: Callable[[Performance], float] | None = None,
    seed: int | None = None,
):
    """Compatibility-facing seeded helper backed by pymoo PSO."""

    del reward_fn
    return run_scalar_pymoo(
        "pso",
        objective_fn,
        init_params,
        max_gen,
        pop_size,
        verbose=verbose,
        seed=seed,
    )


_normalize_metric = normalize_metric
_params_to_unit = params_to_unit
_params_to_actual = params_to_actual
_calculate_reward = calculate_reward


def _target_contracts(
    initial_performance: Mapping[str, float],
    *,
    flow_target: str,
    flow_value: float | None,
    efficiency_target: str,
    efficiency_value: float | None,
    pressure_ratio_target: str,
    pressure_ratio_value: float | None,
    flow_tolerance: float = DEFAULT_TOLERANCE,
    efficiency_tolerance: float = DEFAULT_TOLERANCE,
    pressure_ratio_tolerance: float = DEFAULT_TOLERANCE,
    flow_penalty_weight: float = DEFAULT_PENALTY_WEIGHT,
    efficiency_penalty_weight: float = DEFAULT_PENALTY_WEIGHT,
    pressure_ratio_penalty_weight: float = DEFAULT_PENALTY_WEIGHT,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    objectives = [
        {"metric": metric, "type": target, "weight": 1.0}
        for metric, target in (
            ("efficiency", efficiency_target),
            ("flow", flow_target),
            ("pressure_ratio", pressure_ratio_target),
        )
        if target in {"maximize", "minimize"}
    ]
    constraints = []
    for metric, target, value, tolerance, penalty_weight in (
        (
            "efficiency",
            efficiency_target,
            efficiency_value,
            efficiency_tolerance,
            efficiency_penalty_weight,
        ),
        ("flow", flow_target, flow_value, flow_tolerance, flow_penalty_weight),
        (
            "pressure_ratio",
            pressure_ratio_target,
            pressure_ratio_value,
            pressure_ratio_tolerance,
            pressure_ratio_penalty_weight,
        ),
    ):
        if target == "equal":
            constraints.append(
                {
                    "metric": metric,
                    "type": "equal",
                    "value": initial_performance[metric] if value is None else value,
                    "weight": 1.0,
                    "tolerance": tolerance,
                    "penalty_weight": penalty_weight,
                }
            )
    return objectives, constraints


def optimize_blade_simple(
    initial_design: list[float],
    flow_target: str = "equal",
    flow_value: float | None = None,
    efficiency_target: str = "maximize",
    efficiency_value: float | None = None,
    pressure_ratio_target: str = "equal",
    pressure_ratio_value: float | None = None,
    algorithm: str = "ga",
    algorithms: Sequence[str] | None = None,
    max_generations: int = 50,
    population_size: int = 10,
    llm_model: str = "deepseek-chat",
    llm_temperature: float = 1,
    task_id: str | None = None,
    verbose: bool = True,
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None = None,
    reporter: ProgressReporter | None = None,
    token_reporter: TokenReporter | None = None,
    constraint_mode: str = "soft",
    flow_tolerance: float = DEFAULT_TOLERANCE,
    efficiency_tolerance: float = DEFAULT_TOLERANCE,
    pressure_ratio_tolerance: float = DEFAULT_TOLERANCE,
    flow_penalty_weight: float = DEFAULT_PENALTY_WEIGHT,
    efficiency_penalty_weight: float = DEFAULT_PENALTY_WEIGHT,
    pressure_ratio_penalty_weight: float = DEFAULT_PENALTY_WEIGHT,
    seed: int | None = None,
) -> dict[str, Any]:
    """使用 pymoo 数值算法或独立 LLM Opt 优化 21 维叶片。"""

    if len(initial_design) != NUM_PARAMS:
        return {
            "success": False,
            "error": (
                f"Design parameter dimension error: expected {NUM_PARAMS}D, "
                f"got {len(initial_design)}D"
            ),
            "message": "Optimization failed: incorrect parameter dimension",
        }
    if not 1 <= max_generations <= 200 or not 5 <= population_size <= 100:
        return {
            "success": False,
            "error": "max_generations must be 1-200 and population_size must be 5-100",
            "message": "Optimization failed: invalid search configuration",
        }
    try:
        requested_algorithms = _normalize_requested_algorithms(algorithms, algorithm)
    except ValueError as exc:
        return {
            "success": False,
            "status": "error",
            "error": str(exc),
            "message": "Optimization failed: invalid algorithm selection",
            "algorithm_results": [],
            "selected_algorithm": None,
            "selected_output": None,
        }

    evaluate_many = _raw_unit_batch_adapter(runtime, context)
    initial_unit = params_to_unit(initial_design)
    try:
        initial_performance = evaluate_many([initial_unit])[0]
    except ExecutionCancelled:
        raise
    except Exception as exc:
        error = f"Failed to evaluate initial design: {exc}"
        return {
            "success": False,
            "status": "error",
            "error": error,
            "message": "Optimization failed: cannot evaluate initial design performance",
            "algorithm_results": [
                {
                    "algorithm": name,
                    "status": "error",
                    "success": False,
                    "feasible": False,
                    "error": error,
                }
                for name in requested_algorithms
            ],
            "selected_algorithm": None,
            "selected_output": None,
        }
    if "error" in initial_performance:
        error = f"Failed to evaluate initial design: {initial_performance['error']}"
        return {
            "success": False,
            "status": "error",
            "error": error,
            "message": "Optimization failed: cannot evaluate initial design performance",
            "algorithm_results": [
                {
                    "algorithm": name,
                    "status": "error",
                    "success": False,
                    "feasible": False,
                    "error": error,
                }
                for name in requested_algorithms
            ],
            "selected_algorithm": None,
            "selected_output": None,
        }

    objectives, constraints = _target_contracts(
        initial_performance,
        flow_target=flow_target,
        flow_value=flow_value,
        efficiency_target=efficiency_target,
        efficiency_value=efficiency_value,
        pressure_ratio_target=pressure_ratio_target,
        pressure_ratio_value=pressure_ratio_value,
        flow_tolerance=flow_tolerance,
        efficiency_tolerance=efficiency_tolerance,
        pressure_ratio_tolerance=pressure_ratio_tolerance,
        flow_penalty_weight=flow_penalty_weight,
        efficiency_penalty_weight=efficiency_penalty_weight,
        pressure_ratio_penalty_weight=pressure_ratio_penalty_weight,
    )
    try:
        policy = ObjectivePolicy(tuple(objectives), tuple(constraints), constraint_mode)
    except ValueError as exc:
        return {
            "success": False,
            "error": str(exc),
            "message": "Optimization failed: invalid constraint configuration",
        }
    resolved_task_id = task_id or datetime.now().strftime("%Y%m%d_%H%M%S")
    start_time = time.time()
    resolved_seed = int(time.time()) % 10000 if seed is None else int(seed)

    def evaluate_one(parameters: np.ndarray) -> Performance:
        return evaluate_many([np.asarray(parameters, dtype=float)])[0]

    def reward(performance: Performance) -> float:
        return policy.reward(performance)

    def objective(parameters: np.ndarray) -> float:
        return policy.objective_value(evaluate_one(parameters))

    def report(stage: str, progress: float, message: str, **extra: Any) -> None:
        _report(context, reporter, stage, progress, message, **extra)

    check_cancelled = context.check_cancelled if context is not None else None
    results = []
    algorithm_results: list[dict[str, Any]] = []
    for current in requested_algorithms:
        try:
            if current in PYMOO_ALGORITHMS:
                result = run_pymoo(
                    current,
                    initial_unit,
                    policy,
                    evaluate_many,
                    max_generations,
                    population_size,
                    seed=resolved_seed,
                    verbose=verbose,
                    reporter=report,
                    check_cancelled=check_cancelled,
                )
            elif current == "llm":
                parameters, best_reward, evaluations, history = run_llm(
                    objective,
                    evaluate_one,
                    reward,
                    initial_unit,
                    objectives,
                    constraints,
                    max_generations,
                    population_size,
                    llm_model,
                    llm_temperature,
                    verbose,
                    seed=resolved_seed,
                    llm_factory=runtime.optimization_llm_factory,
                    batch_evaluator=evaluate_many,
                    reporter=report,
                    check_cancelled=check_cancelled,
                    token_reporter=token_reporter,
                    selection_key_fn=policy.selection_key,
                    constraint_mode=policy.constraint_mode,
                )
                performance = evaluate_one(parameters)
                feasibility = policy.feasibility(performance)
                for history_item in history:
                    history_performance = history_item.get("best_performance", {})
                    history_feasibility = policy.feasibility(history_performance)
                    history_item["best_objective"] = policy.objective_value(history_performance)
                    history_item["feasible"] = history_feasibility["feasible"]
                    history_item["constraint_violation"] = history_feasibility["total_violation"]
                result = {
                    "algorithm": current,
                    "params": parameters,
                    "performance": performance,
                    "reward": best_reward,
                    "objective": policy.objective_value(performance),
                    "evaluations": evaluations + 1,
                    "history": history,
                    "feasible": feasibility["feasible"],
                    "constraint_violation": feasibility["total_violation"],
                    "constraint_details": feasibility["constraints"],
                }
            else:
                raise ValueError(
                    f"Unsupported algorithm: {current}, supported: "
                    f"{', '.join((*PYMOO_ALGORITHMS, 'llm', 'all'))}"
                )
            results.append(result)
            canonical_result = {
                "algorithm": current,
                "status": (
                    "infeasible"
                    if policy.constraint_mode == "hard" and not result.get("feasible", True)
                    else "success"
                ),
                "success": True,
                "feasible": bool(result.get("feasible", True)),
                "constraint_violation": float(result.get("constraint_violation", 0.0)),
                "constraint_details": result.get("constraint_details", []),
                "optimized_design": params_to_actual(result["params"]),
                "optimized_performance": dict(result["performance"]),
                "reward": float(result.get("reward", 0.0)),
                "objective": float(result.get("objective", 0.0)),
                "evaluations": int(result.get("evaluations", 0)),
                "history": result.get("history", []),
                "constraint_mode": policy.constraint_mode,
            }
            algorithm_results.append(canonical_result)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            if verbose:
                print(f"  [ERROR] {current} failed: {exc}")
            algorithm_results.append(
                {
                    "algorithm": current,
                    "status": "error",
                    "success": False,
                    "feasible": False,
                    "error": str(exc),
                    "constraint_mode": policy.constraint_mode,
                }
            )

    adoptable_results = (
        [result for result in results if result.get("feasible", False)]
        if policy.constraint_mode == "hard"
        else list(results)
    )
    best = (
        min(adoptable_results, key=lambda value: policy.selection_key(value["performance"]))
        if adoptable_results
        else None
    )
    optimized_design = params_to_actual(best["params"]) if best is not None else []
    optimized_performance = dict(best["performance"]) if best is not None else {}
    best_feasibility = (
        policy.feasibility(optimized_performance)
        if best is not None
        else {"feasible": False, "total_violation": None, "constraints": []}
    )
    improvement = {}
    if best is not None:
        for metric in ("flow", "efficiency", "pressure_ratio"):
            before = initial_performance[metric]
            after = optimized_performance[metric]
            if abs(before) > 1e-10:
                percentage = (after - before) / abs(before) * 100
            else:
                percentage = (
                    0.0 if abs(after) < 1e-10 else float("inf") if after > 0 else float("-inf")
                )
            improvement[metric] = {
                "before": before,
                "after": after,
                "change": after - before,
                "percent": percentage,
            }
    for item in algorithm_results:
        performance = item.get("optimized_performance")
        if not isinstance(performance, Mapping):
            continue
        per_algorithm_improvement: dict[str, Any] = {}
        for metric in ("flow", "efficiency", "pressure_ratio"):
            before = float(initial_performance[metric])
            after = float(performance[metric])
            percentage = (after - before) / abs(before) * 100 if abs(before) > 1e-10 else 0.0
            per_algorithm_improvement[metric] = {
                "before": before,
                "after": after,
                "change": after - before,
                "percent": percentage,
            }
        item["initial_performance"] = dict(initial_performance)
        item["improvement"] = per_algorithm_improvement

    contextual_writer = (
        context.metadata.get("optimization_artifact_writer") if context is not None else None
    )
    writer = contextual_writer or runtime.optimization_artifact_writer
    history_path = save_optimization_history(
        algorithm_results,
        initial_performance,
        objectives,
        constraints,
        max_generations,
        population_size,
        ",".join(requested_algorithms),
        task_id=resolved_task_id,
        writer=writer,
        evaluator=evaluate_one,
        params_to_actual=params_to_actual,
        constraint_mode=policy.constraint_mode,
        verbose=verbose,
    )
    plot_path = plot_optimization_history(
        results,
        max_generations,
        optimized_performance,
        task_id=resolved_task_id,
        writer=writer,
        evaluator=evaluate_one,
        verbose=verbose,
    )
    artifact_refs: dict[str, str] = {}
    if context is not None:
        if history_path:
            artifact_refs["history"] = context.publish_artifact(
                Path(history_path), category="optimization"
            )
        if plot_path:
            artifact_refs["plot"] = context.publish_artifact(
                Path(plot_path), category="optimization"
            )
        history_path = artifact_refs.get("history", "")
        plot_path = artifact_refs.get("plot", "")
    elapsed = time.time() - start_time
    selected_algorithm = best["algorithm"] if best is not None else None
    selected_output = next(
        (dict(item) for item in algorithm_results if item.get("algorithm") == selected_algorithm),
        None,
    )
    incomplete = [item for item in algorithm_results if item.get("status") != "success"]
    status = (
        "partial"
        if selected_output is not None and incomplete
        else "success" if selected_output is not None else "infeasible" if results else "error"
    )
    warnings = [
        (f"{item.get('algorithm')}: {item.get('error', 'no feasible hard-constraint output')}")
        for item in incomplete
    ]
    all_results = [
        {
            "algorithm": result["algorithm"],
            "reward": result["reward"],
            "evaluations": result["evaluations"],
            "history": result["history"],
            "optimized_design": params_to_actual(result["params"]),
            "optimized_performance": result["performance"],
            "objective": result["objective"],
            "feasible": result["feasible"],
            "constraint_violation": result["constraint_violation"],
            "constraint_details": result["constraint_details"],
            "constraint_mode": policy.constraint_mode,
        }
        for result in results
    ]
    return _json_native(
        {
            "success": selected_output is not None,
            "status": status,
            "optimized_design": optimized_design,
            "optimized_performance": optimized_performance,
            "initial_performance": initial_performance,
            "improvement": improvement,
            "algorithm": selected_algorithm
            or (requested_algorithms[0] if requested_algorithms else None),
            "algorithm_used": selected_algorithm
            or (requested_algorithms[0] if requested_algorithms else None),
            "best_reward": best["reward"] if best is not None else None,
            "evaluations": best["evaluations"] if best is not None else 0,
            "elapsed_time": elapsed,
            "objectives": objectives,
            "constraints": constraints,
            "algorithm_results": algorithm_results,
            "selected_algorithm": selected_algorithm,
            "selected_output": selected_output,
            "all_results": all_results if len(requested_algorithms) > 1 else None,
            "optimization_history": best.get("history", []) if best is not None else [],
            "constraint_mode": policy.constraint_mode,
            "feasible": best_feasibility["feasible"],
            "constraint_violation": best_feasibility["total_violation"],
            "constraint_details": best_feasibility["constraints"],
            "plot_path": plot_path,
            "history_path": history_path,
            "artifacts": artifact_refs,
            "warnings": warnings,
            "error": (None if selected_output is not None else "No adoptable optimization result"),
            "message": (
                f"Optimization completed successfully with reward {best['reward']:.2f}"
                if best is not None and not incomplete
                else (
                    f"Optimization completed partially with {selected_algorithm}"
                    if best is not None
                    else "Optimization completed, but no adoptable result was found"
                )
            ),
        }
    )


def _parse_optimization_config(
    initial_performance: Mapping[str, float],
    optimization_config: Mapping[str, Any] | None,
) -> dict[str, Any]:
    config = dict(optimization_config or {})
    constraint_mode = str(config.get("constraint_mode", "soft")).lower()
    if constraint_mode not in {"soft", "hard"}:
        raise ValueError("constraint_mode 必须是 soft 或 hard")
    constraint_settings: dict[str, Any] = {"constraint_mode": constraint_mode}
    for metric in ("flow", "efficiency", "pressure_ratio"):
        tolerance_key = f"{metric}_tolerance"
        penalty_key = f"{metric}_penalty_weight"
        tolerance = float(config.get(tolerance_key, DEFAULT_TOLERANCE))
        penalty_weight = float(config.get(penalty_key, DEFAULT_PENALTY_WEIGHT))
        if not np.isfinite(tolerance) or tolerance <= 0:
            raise ValueError(f"{tolerance_key} 必须是大于 0 的有限数")
        if not np.isfinite(penalty_weight) or penalty_weight < 0:
            raise ValueError(f"{penalty_key} 必须是非负有限数")
        constraint_settings[tolerance_key] = tolerance
        constraint_settings[penalty_key] = penalty_weight
    if any(key.endswith("_target") for key in config):
        values = {
            "flow_target": config.get("flow_target", "equal"),
            "flow_value": config.get("flow_value"),
            "efficiency_target": config.get("efficiency_target", "maximize"),
            "efficiency_value": config.get("efficiency_value"),
            "pressure_ratio_target": config.get("pressure_ratio_target", "equal"),
            "pressure_ratio_value": config.get("pressure_ratio_value"),
        }
        for metric in ("flow", "efficiency", "pressure_ratio"):
            if values[f"{metric}_target"] == "equal" and values[f"{metric}_value"] is None:
                values[f"{metric}_value"] = initial_performance[metric]
        primary = next(
            (
                metric
                for metric in ("efficiency", "flow", "pressure_ratio")
                if values[f"{metric}_target"] in {"maximize", "minimize"}
            ),
            "efficiency",
        )
        values.update(
            primary_objective=primary,
            target_type=values[f"{primary}_target"],
            target_value=values[f"{primary}_value"],
        )
        values.update(constraint_settings)
        return values

    primary = config.get("primary_objective", "efficiency")
    target_type = config.get("target_type", "maximize")
    constraints = config.get("constraints", {})
    targets = {
        "flow_target": "equal",
        "efficiency_target": "equal",
        "pressure_ratio_target": "equal",
        "flow_value": initial_performance["flow"],
        "efficiency_value": initial_performance["efficiency"],
        "pressure_ratio_value": initial_performance["pressure_ratio"],
    }
    if primary in {"flow", "efficiency", "pressure_ratio"}:
        targets[f"{primary}_target"] = (
            target_type if target_type in {"maximize", "minimize", "equal"} else "maximize"
        )
        if target_type != "equal":
            targets[f"{primary}_value"] = None
    for metric in ("flow", "efficiency", "pressure_ratio"):
        constraint = constraints.get(metric)
        if constraint and constraint.get("type") == "equal":
            targets[f"{metric}_target"] = "equal"
            targets[f"{metric}_value"] = constraint.get("value", initial_performance[metric])
    target_value = config.get("target_value")
    if target_value is not None and primary in {"flow", "efficiency", "pressure_ratio"}:
        targets[f"{primary}_value"] = target_value
    targets.update(
        primary_objective=primary,
        target_type=target_type,
        target_value=target_value,
    )
    targets.update(constraint_settings)
    return targets


def blade_optimization(
    initial_design: list[float],
    initial_performance: dict[str, float],
    optimization_config: dict[str, Any] | None = None,
    max_generations: int = 50,
    population_size: int = 10,
    algorithm: str = "ga",
    algorithms: Sequence[str] | None = None,
    task_id: str | None = None,
    verbose: bool = True,
    progress_callback: ProgressReporter | None = None,
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None = None,
    reporter: ProgressReporter | None = None,
    token_reporter: TokenReporter | None = None,
) -> dict[str, Any]:
    """Compatibility-shaped public optimization service using explicit dependencies."""

    active_reporter = reporter or progress_callback
    if len(initial_design) != NUM_PARAMS:
        return {
            "success": False,
            "error": f"设计参数维度错误：期望21维，实际{len(initial_design)}维",
            "message": "优化失败：设计参数维度不正确",
        }
    for metric in ("flow", "efficiency", "pressure_ratio"):
        if metric not in initial_performance:
            return {
                "success": False,
                "error": f"缺少必要的性能指标：{metric}",
                "message": f"优化失败：初始性能中缺少{metric}",
            }
    normalized_algorithm = (algorithm or "ga").lower()
    try:
        requested_algorithms = _normalize_requested_algorithms(algorithms, normalized_algorithm)
    except ValueError as exc:
        return {
            "success": False,
            "status": "error",
            "error": str(exc),
            "message": "优化失败：算法配置无效",
            "algorithm_results": [],
            "selected_algorithm": None,
            "selected_output": None,
        }
    resolved_task_id = task_id or datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        parsed = _parse_optimization_config(initial_performance, optimization_config)
    except (TypeError, ValueError) as exc:
        return {
            "success": False,
            "error": str(exc),
            "message": "优化失败：约束配置无效",
        }
    _report(context, active_reporter, "optimization_start", 0, "开始优化...")
    try:
        result = optimize_blade_simple(
            initial_design=initial_design,
            flow_target=parsed["flow_target"],
            flow_value=parsed["flow_value"],
            efficiency_target=parsed["efficiency_target"],
            efficiency_value=parsed["efficiency_value"],
            pressure_ratio_target=parsed["pressure_ratio_target"],
            pressure_ratio_value=parsed["pressure_ratio_value"],
            algorithm=normalized_algorithm,
            algorithms=requested_algorithms,
            max_generations=max_generations,
            population_size=population_size,
            task_id=resolved_task_id,
            verbose=verbose,
            runtime=runtime,
            context=context,
            reporter=active_reporter,
            token_reporter=token_reporter,
            constraint_mode=parsed["constraint_mode"],
            flow_tolerance=parsed["flow_tolerance"],
            efficiency_tolerance=parsed["efficiency_tolerance"],
            pressure_ratio_tolerance=parsed["pressure_ratio_tolerance"],
            flow_penalty_weight=parsed["flow_penalty_weight"],
            efficiency_penalty_weight=parsed["efficiency_penalty_weight"],
            pressure_ratio_penalty_weight=parsed["pressure_ratio_penalty_weight"],
        )
    except ExecutionCancelled:
        raise
    except Exception as exc:
        _report(
            context,
            active_reporter,
            "optimization_complete",
            100,
            f"优化失败: {exc}",
        )
        return {"success": False, "error": str(exc), "message": f"优化失败: {exc}"}
    if not result.get("success", False):
        _report(context, active_reporter, "optimization_complete", 100, "优化失败")
        return result
    _report(context, active_reporter, "optimization_complete", 100, "优化完成")

    optimized_performance = result.get("optimized_performance", {})
    recalculated = {}
    for metric in ("flow", "efficiency", "pressure_ratio"):
        before = initial_performance.get(metric, 0)
        after = optimized_performance.get(metric, 0)
        recalculated[metric] = {
            "before": before,
            "after": after,
            "change": after - before,
            "percent": (after - before) / abs(before) * 100 if abs(before) > 1e-10 else 0.0,
        }
    primary = parsed["primary_objective"]
    primary_change = recalculated.get(primary, {}).get("percent", 0)
    metric_name = {"flow": "流量", "efficiency": "效率", "pressure_ratio": "压比"}.get(
        primary, primary
    )
    if primary_change > 0:
        parts = [f"{metric_name}提升了{abs(primary_change):.2f}%"]
    elif primary_change < 0:
        parts = [f"{metric_name}降低了{abs(primary_change):.2f}%"]
    else:
        parts = [f"{metric_name}保持不变"]
    other = []
    for metric in ("flow", "efficiency", "pressure_ratio"):
        if metric == primary:
            continue
        change = recalculated[metric]["percent"]
        if abs(change) >= 0.1:
            name = {"flow": "流量", "efficiency": "效率", "pressure_ratio": "压比"}[metric]
            other.append(f"{name}+{change:.2f}%" if change > 0 else f"{name}{change:.2f}%")
    if other:
        parts.append(f"同时{', '.join(other)}")

    history = result.get("optimization_history", [])
    converted_history = []
    for index, item in enumerate(history):
        if isinstance(item, dict):
            converted_history.append(
                {
                    "generation": item.get("generation", index),
                    "best_performance": item.get("best_performance", {}),
                    "best_design": item.get("best_params", []),
                    "gen_best_reward": item.get("best_reward", 0),
                    "improved": True,
                    "timestamp": time.time(),
                    "feasible": item.get("feasible"),
                    "constraint_violation": item.get("constraint_violation", 0.0),
                }
            )
        else:
            converted_history.append(
                {
                    "generation": index,
                    "best_performance": {},
                    "best_design": [],
                    "gen_best_reward": item if isinstance(item, (int, float)) else 0,
                    "improved": True,
                    "timestamp": time.time(),
                }
            )
    algorithm_used = result.get("algorithm", normalized_algorithm)
    return {
        "success": True,
        "status": result.get("status", "success"),
        "optimized_design": result.get("optimized_design", []),
        "optimized_performance": optimized_performance,
        "initial_performance": initial_performance,
        "improvement": recalculated,
        "total_generations": len(history) if history else max_generations,
        "optimization_history": converted_history,
        "optimization_config": {
            "flow_target": parsed["flow_target"],
            "flow_value": parsed["flow_value"],
            "efficiency_target": parsed["efficiency_target"],
            "efficiency_value": parsed["efficiency_value"],
            "pressure_ratio_target": parsed["pressure_ratio_target"],
            "pressure_ratio_value": parsed["pressure_ratio_value"],
            "primary_objective": primary,
            "target_type": parsed["target_type"],
            "target_value": parsed["target_value"],
            "max_generations": max_generations,
            "population_size": population_size,
            "algorithm": normalized_algorithm,
            "algorithms": requested_algorithms,
            "algorithm_used": algorithm_used,
            "constraint_mode": parsed["constraint_mode"],
            "flow_tolerance": parsed["flow_tolerance"],
            "efficiency_tolerance": parsed["efficiency_tolerance"],
            "pressure_ratio_tolerance": parsed["pressure_ratio_tolerance"],
            "flow_penalty_weight": parsed["flow_penalty_weight"],
            "efficiency_penalty_weight": parsed["efficiency_penalty_weight"],
            "pressure_ratio_penalty_weight": parsed["pressure_ratio_penalty_weight"],
        },
        "algorithm_used": algorithm_used,
        "algorithm_results": result.get("algorithm_results", []),
        "selected_algorithm": result.get("selected_algorithm", algorithm_used),
        "selected_output": result.get("selected_output"),
        "constraint_mode": result.get("constraint_mode", parsed["constraint_mode"]),
        "feasible": result.get("feasible", True),
        "constraint_violation": result.get("constraint_violation", 0.0),
        "constraint_details": result.get("constraint_details", []),
        "all_results": result.get("all_results"),
        "plot_path": result.get("plot_path"),
        "history_path": result.get("history_path"),
        "artifacts": result.get("artifacts", {}),
        "warnings": result.get("warnings", []),
        "message": (
            "优化完成，但未找到满足硬约束的可行方案"
            if parsed["constraint_mode"] == "hard" and not result.get("feasible", False)
            else "优化完成，" + "，".join(parts)
        ),
    }


__all__ = ["blade_optimization", "optimize_blade_simple"]
