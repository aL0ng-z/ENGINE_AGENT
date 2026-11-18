"""22D centrifugal optimization service preserving the existing algorithm framework."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from engine_agent.tooling.contracts import ExecutionCancelled

from ..contracts import validate_blade_parameters
from ..evaluation.service import predict_performance_batch_raw, resolve_evaluation_session
from .llm import run_llm
from .artifacts import plot_optimization_history
from .config import OptimizationConfig
from .objective import (
    DEFAULT_PENALTY_WEIGHT,
    DEFAULT_TOLERANCE,
    NUM_PARAMS,
    ObjectivePolicy,
    Performance,
    params_to_actual,
    params_to_unit,
)
from .pymoo_runner import PYMOO_ALGORITHMS, run_pymoo


class RuntimeProtocol(Protocol):
    config: Any
    model_loader: Any
    evaluation_cache: MutableMapping[Any, tuple]
    evaluation_lock: Any
    optimization_llm_factory: Callable[..., Any]
    optimization_artifact_writer: Any


class ExecutionContextProtocol(Protocol):
    metadata: Mapping[str, Any]

    def report(self, **event: Any) -> None: ...

    def check_cancelled(self) -> None: ...

    def publish_artifact(
        self, source: Path, *, category: str, name: str | None = None
    ) -> str: ...


ProgressReporter = Callable[[dict[str, Any]], None]
TokenReporter = Callable[[int, int, str, str], None]
SUPPORTED_ALGORITHMS = (*PYMOO_ALGORITHMS, "llm")
PERFORMANCE_FIELDS = ("IsEff2", "MassOut", "PressRatio")


def _normalize_requested_algorithms(
    algorithms: Sequence[str] | None, algorithm: str | None
) -> list[str]:
    if algorithms:
        raw = list(algorithms)
        if len(raw) > len(SUPPORTED_ALGORITHMS):
            raise ValueError("algorithms may contain at most six entries")
        if any(str(value).strip().lower() == "all" for value in raw):
            raise ValueError("all is only valid for the scalar algorithm field")
    else:
        scalar = str(algorithm or "ga").strip().lower()
        raw = list(SUPPORTED_ALGORITHMS) if scalar == "all" else [scalar]
    normalized: list[str] = []
    for value in raw:
        name = str(value).strip().lower()
        if name not in SUPPORTED_ALGORITHMS:
            raise ValueError(
                f"unsupported algorithm {value}; supported: "
                f"{', '.join((*SUPPORTED_ALGORITHMS, 'all'))}"
            )
        if name not in normalized:
            normalized.append(name)
    return normalized


def _json_native(value: Any) -> Any:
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


def _parse_optimization_config(
    initial_performance: Mapping[str, float],
    optimization_config: Mapping[str, Any] | None,
) -> dict[str, Any]:
    config = dict(optimization_config or {})
    allowed_prefixes = PERFORMANCE_FIELDS
    legacy = [
        key
        for key in config
        if key.startswith(("flow_", "efficiency_", "pressure_ratio_"))
        or config.get("primary_objective") in {"flow", "efficiency", "pressure_ratio"}
    ]
    if legacy:
        raise ValueError("axial optimization metric fields are no longer supported")
    config = OptimizationConfig.model_validate(config).model_dump()
    mode = str(config.get("constraint_mode", "soft")).lower()
    if mode not in {"soft", "hard"}:
        raise ValueError("constraint_mode must be soft or hard")
    parsed: dict[str, Any] = {"constraint_mode": mode}
    defaults = {"IsEff2": "maximize", "MassOut": "equal", "PressRatio": "equal"}
    for metric in allowed_prefixes:
        target = str(config.get(f"{metric}_target", defaults[metric])).lower()
        if target not in {"maximize", "minimize", "equal"}:
            raise ValueError(f"{metric}_target must be maximize, minimize or equal")
        value = config.get(f"{metric}_value")
        if target == "equal" and value is None:
            value = initial_performance[metric]
        if value is not None:
            value = float(value)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{metric}_value must be positive and finite")
        tolerance = float(config.get(f"{metric}_tolerance", DEFAULT_TOLERANCE))
        penalty = float(config.get(f"{metric}_penalty_weight", DEFAULT_PENALTY_WEIGHT))
        if not math.isfinite(tolerance) or tolerance <= 0:
            raise ValueError(f"{metric}_tolerance must be positive and finite")
        if not math.isfinite(penalty) or penalty < 0:
            raise ValueError(f"{metric}_penalty_weight must be non-negative and finite")
        parsed.update(
            {
                f"{metric}_target": target,
                f"{metric}_value": value,
                f"{metric}_tolerance": tolerance,
                f"{metric}_penalty_weight": penalty,
            }
        )
    primary = str(config.get("primary_objective", "IsEff2"))
    if primary not in PERFORMANCE_FIELDS:
        raise ValueError(f"primary_objective must be one of {PERFORMANCE_FIELDS}")
    parsed["primary_objective"] = primary
    return parsed


def _build_policy(parsed: Mapping[str, Any]) -> ObjectivePolicy:
    objectives = tuple(
        {"metric": metric, "type": parsed[f"{metric}_target"], "weight": 1.0}
        for metric in PERFORMANCE_FIELDS
        if parsed[f"{metric}_target"] in {"maximize", "minimize"}
    )
    constraints = tuple(
        {
            "metric": metric,
            "type": "equal",
            "value": parsed[f"{metric}_value"],
            "weight": 1.0,
            "tolerance": parsed[f"{metric}_tolerance"],
            "penalty_weight": parsed[f"{metric}_penalty_weight"],
        }
        for metric in PERFORMANCE_FIELDS
        if parsed[f"{metric}_target"] == "equal"
    )
    return ObjectivePolicy(objectives, constraints, str(parsed["constraint_mode"]))


def _unit_batch_evaluator(
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None,
) -> Callable[[Sequence[np.ndarray]], list[Performance]]:
    session = resolve_evaluation_session(runtime=runtime, local_cache_fallback=True)

    def evaluate(unit_designs: Sequence[np.ndarray]) -> list[Performance]:
        if not unit_designs:
            return []
        actual = [params_to_actual(np.asarray(row, dtype=float)) for row in unit_designs]
        prediction = predict_performance_batch_raw(
            actual,
            verbose=False,
            context=context,
            model_loader=session.model_loader,
            model_dir=session.model_dir,
            cache=session.cache,
            cache_lock=session.cache_lock,
            device=session.device,
        )
        return [
            {field: float(row[index]) for index, field in enumerate(PERFORMANCE_FIELDS)}
            for row in prediction
        ]

    return evaluate


def _write_artifacts(
    runtime: RuntimeProtocol,
    *,
    context: ExecutionContextProtocol | None,
    task_id: str,
    max_generations: int,
    initial_performance: Mapping[str, float],
    parsed: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    selected: Mapping[str, Any],
    evaluator: Callable[[np.ndarray], Mapping[str, float]],
) -> dict[str, str]:
    payload = {
        "schema_version": "centrifugal-optimization-v1",
        "timestamp": datetime.now().isoformat(),
        "parameter_contract": "centrifugal-22d-v1",
        "performance_fields": list(PERFORMANCE_FIELDS),
        "initial_performance": dict(initial_performance),
        "configuration": dict(parsed),
        "selected_algorithm": selected.get("algorithm"),
        "algorithms": _json_native(results),
    }
    contextual_writer = (
        context.metadata.get("optimization_artifact_writer")
        if context is not None
        else None
    )
    writer = contextual_writer or runtime.optimization_artifact_writer
    history_path = writer.write_history(payload, task_id=task_id)
    plot_path = plot_optimization_history(
        results,
        max_generations,
        selected.get("performance"),
        task_id=task_id,
        writer=writer,
        evaluator=evaluator,
        verbose=False,
    )
    artifacts = {"history": history_path}
    if plot_path:
        artifacts["plot"] = plot_path
    if context is not None:
        artifacts = {
            name: context.publish_artifact(Path(path), category="optimization")
            for name, path in artifacts.items()
        }
    return artifacts


def optimize_blade_simple(
    initial_design: list[float],
    *,
    initial_performance: Mapping[str, float] | None = None,
    optimization_config: Mapping[str, Any] | None = None,
    algorithm: str = "ga",
    algorithms: Sequence[str] | None = None,
    max_generations: int = 50,
    population_size: int = 10,
    llm_model: str = "deepseek-chat",
    llm_temperature: float = 1.0,
    task_id: str | None = None,
    verbose: bool = True,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None = None,
    reporter: ProgressReporter | None = None,
    token_reporter: TokenReporter | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    actual_initial = list(validate_blade_parameters(initial_design))
    if max_generations < 1 or population_size < 2:
        raise ValueError("max_generations must be >= 1 and population_size must be >= 2")
    requested = _normalize_requested_algorithms(algorithms, algorithm)
    evaluate_many = _unit_batch_evaluator(runtime, context)
    initial_unit = params_to_unit(actual_initial)
    measured_initial = evaluate_many([initial_unit])[0]
    if not ObjectivePolicy.is_valid_performance(measured_initial):
        raise ValueError("initial centrifugal design prediction contains missing or non-finite metrics")
    if initial_performance is not None:
        provided = {field: float(initial_performance[field]) for field in PERFORMANCE_FIELDS}
        if not all(math.isfinite(value) for value in provided.values()):
            raise ValueError("initial_performance must contain finite native metrics")
    parsed = _parse_optimization_config(measured_initial, optimization_config)
    policy = _build_policy(parsed)
    resolved_seed = int(time.time()) % 10_000 if seed is None else int(seed)
    resolved_task_id = task_id or datetime.now().strftime("%Y%m%d_%H%M%S")
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for position, name in enumerate(requested, start=1):
        if context is not None:
            context.check_cancelled()
        _report(
            context,
            reporter,
            "optimization",
            (position - 1) / len(requested) * 100,
            f"正在运行 {name.upper()} 离心 22D 优化",
            algorithm=name,
        )
        try:
            if name in PYMOO_ALGORITHMS:
                result = run_pymoo(
                    name,
                    initial_unit,
                    policy,
                    evaluate_many,
                    max_generations,
                    population_size,
                    seed=resolved_seed,
                    verbose=verbose,
                    reporter=(
                        lambda stage, progress, message, _name=name: _report(
                            context,
                            reporter,
                            stage,
                            ((position - 1) + progress / 100) / len(requested) * 100,
                            message,
                            algorithm=_name,
                        )
                    ),
                    check_cancelled=context.check_cancelled if context is not None else None,
                )
            else:
                def evaluate_one(parameters: np.ndarray) -> Performance:
                    return evaluate_many([parameters])[0]

                parameters, reward, evaluations, history = run_llm(
                    lambda parameters: policy.objective_value(evaluate_one(parameters)),
                    evaluate_one,
                    policy.reward,
                    initial_unit,
                    policy.objectives,
                    policy.constraints,
                    max_generations,
                    population_size,
                    llm_model,
                    llm_temperature,
                    verbose,
                    seed=resolved_seed,
                    llm_factory=runtime.optimization_llm_factory,
                    batch_evaluator=evaluate_many,
                    reporter=None,
                    check_cancelled=context.check_cancelled if context is not None else None,
                    token_reporter=token_reporter,
                    selection_key_fn=policy.selection_key,
                    constraint_mode=policy.constraint_mode,
                )
                performance = evaluate_one(parameters)
                feasibility = policy.feasibility(performance)
                result = {
                    "algorithm": "llm",
                    "params": parameters,
                    "performance": performance,
                    "reward": reward,
                    "objective": policy.objective_value(performance),
                    "evaluations": evaluations,
                    "history": history,
                    "feasible": feasibility["feasible"],
                    "constraint_violation": feasibility["total_violation"],
                    "constraint_details": feasibility["constraints"],
                }
            if not policy.is_valid_performance(result["performance"]):
                raise RuntimeError("优化未产生三个性能指标均为有限数值的候选方案")
            result["status"] = "success"
            result["success"] = True
            result["constraint_mode"] = policy.constraint_mode
            result["optimized_design"] = params_to_actual(
                np.asarray(result["params"], dtype=float)
            )
            result["optimized_performance"] = dict(result["performance"])
            results.append(result)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            failure = {
                "algorithm": name,
                "status": "error",
                "success": False,
                "error": str(exc),
                "feasible": False,
                "constraint_mode": policy.constraint_mode,
            }
            failures.append(failure)
    if not results:
        return {
            "success": False,
            "status": "error",
            "message": "all requested optimization algorithms failed",
            "algorithm_results": failures,
            "selected_algorithm": None,
        }
    ordered_results = sorted(
        [*results, *failures], key=lambda item: requested.index(str(item["algorithm"]))
    )
    selectable = results
    if policy.constraint_mode == "hard":
        selectable = [item for item in results if bool(item.get("feasible"))]
        if not selectable:
            infeasible_results = []
            for item in results:
                infeasible_results.append(
                    {
                        **item,
                        "status": "infeasible",
                        "success": False,
                    }
                )
            return {
                "success": False,
                "status": "infeasible",
                "message": "no hard-constraint-feasible centrifugal design was found",
                "parameter_contract": "centrifugal-22d-v1",
                "performance_fields": list(PERFORMANCE_FIELDS),
                "algorithm_results": _json_native(
                    sorted(
                        [*infeasible_results, *failures],
                        key=lambda item: requested.index(str(item["algorithm"])),
                    )
                ),
                "all_results": _json_native(
                    sorted(
                        [*infeasible_results, *failures],
                        key=lambda item: requested.index(str(item["algorithm"])),
                    )
                ),
                "selected_algorithm": None,
                "selected_output": None,
                "constraint_mode": policy.constraint_mode,
                "warnings": [item["error"] for item in failures],
            }
    selected = min(selectable, key=lambda item: policy.selection_key(item["performance"]))
    optimized_design = params_to_actual(np.asarray(selected["params"], dtype=float))
    optimized_performance = dict(selected["performance"])
    artifacts = _write_artifacts(
        runtime,
        context=context,
        task_id=resolved_task_id,
        max_generations=max_generations,
        initial_performance=measured_initial,
        parsed=parsed,
        results=ordered_results,
        selected=selected,
        evaluator=lambda parameters: evaluate_many(
            [np.asarray(parameters, dtype=float)]
        )[0],
    )
    return {
        "success": True,
        "status": "partial" if failures else "success",
        "parameter_contract": "centrifugal-22d-v1",
        "performance_fields": list(PERFORMANCE_FIELDS),
        "optimized_design": list(optimized_design),
        "optimized_performance": optimized_performance,
        "initial_performance": measured_initial,
        "optimization_history": _json_native(selected.get("history", [])),
        "algorithm": selected["algorithm"],
        "selected_algorithm": selected["algorithm"],
        "selected_output": _json_native(selected),
        "algorithm_results": _json_native(ordered_results),
        "all_results": _json_native(ordered_results),
        "constraint_mode": policy.constraint_mode,
        "feasible": bool(selected.get("feasible", True)),
        "constraint_violation": float(selected.get("constraint_violation", 0.0)),
        "constraint_details": _json_native(selected.get("constraint_details", [])),
        "optimization_config": dict(parsed),
        "artifacts": artifacts,
        "history_path": artifacts.get("history"),
        "plot_path": artifacts.get("plot"),
        "warnings": [item["error"] for item in failures],
        "message": (
            f"离心压气机优化完成，选用 {selected['algorithm'].upper()}"
            + (f"；{len(failures)} 个算法失败" if failures else "")
        ),
    }


def blade_optimization(
    initial_design: list[float],
    initial_performance: dict[str, float] | None,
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
    active_reporter = reporter or progress_callback
    try:
        validate_blade_parameters(initial_design)
        missing = [
            field
            for field in PERFORMANCE_FIELDS
            if initial_performance is not None and field not in initial_performance
        ]
        if missing:
            raise ValueError(f"initial_performance is missing native fields: {missing}")
        _report(context, active_reporter, "optimization_start", 0, "开始离心 22D 优化")
        result = optimize_blade_simple(
            initial_design,
            initial_performance=initial_performance,
            optimization_config=optimization_config,
            max_generations=max_generations,
            population_size=population_size,
            algorithm=algorithm,
            algorithms=algorithms,
            task_id=task_id,
            verbose=verbose,
            runtime=runtime,
            context=context,
            reporter=active_reporter,
            token_reporter=token_reporter,
        )
        _report(context, active_reporter, "optimization_complete", 100, result["message"])
        if result.get("success"):
            initial = result["initial_performance"]
            optimized = result["optimized_performance"]
            result["improvement"] = {
                field: {
                    "before": initial[field],
                    "after": optimized[field],
                    "change": optimized[field] - initial[field],
                    "percent": (
                        (optimized[field] - initial[field]) / abs(initial[field]) * 100
                        if abs(initial[field]) > 1.0e-12
                        else 0.0
                    ),
                }
                for field in PERFORMANCE_FIELDS
            }
        return result
    except ExecutionCancelled:
        raise
    except Exception as exc:
        message = f"离心压气机优化失败: {exc}"
        _report(context, active_reporter, "optimization_complete", 100, message)
        return {"success": False, "status": "error", "error": str(exc), "message": message}


__all__ = [
    "PERFORMANCE_FIELDS",
    "_normalize_requested_algorithms",
    "_parse_optimization_config",
    "blade_optimization",
    "optimize_blade_simple",
]
