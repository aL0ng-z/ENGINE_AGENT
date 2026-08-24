"""Filesystem implementation of compressor optimization artifact ports."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from ..matplotlib_policy import matplotlib_serialized
import matplotlib.pyplot as plt
import numpy as np

from engine_agent.tooling.contracts import ExecutionCancelled

from .objective import DEFAULT_TOLERANCE


class OptimizationArtifactWriter(Protocol):
    def write_history(self, payload: Mapping[str, Any], *, task_id: str) -> str: ...

    def write_plot(self, figure: Any, *, task_id: str) -> str: ...


class FilesystemOptimizationArtifactWriter:
    def __init__(self, outputs_dir: Path) -> None:
        self._root = Path(outputs_dir).expanduser().resolve() / "optimization"

    @property
    def root(self) -> Path:
        return self._root

    def write_history(self, payload: Mapping[str, Any], *, task_id: str) -> str:
        self._root.mkdir(parents=True, exist_ok=True)
        target = self._root / f"opt_{task_id}_history.json"
        with target.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False)
        return str(target)

    def write_plot(self, figure: Any, *, task_id: str) -> str:
        self._root.mkdir(parents=True, exist_ok=True)
        png = self._root / f"opt_{task_id}_curve.png"
        options = {
            "bbox_inches": "tight",
            "pad_inches": 0.08,
            "facecolor": "white",
        }
        figure.savefig(png, dpi=600, **options)
        figure.savefig(png.with_suffix(".pdf"), format="pdf", **options)
        figure.savefig(png.with_suffix(".eps"), format="eps", **options)
        return str(png)


def save_optimization_history(
    all_results: Sequence[dict[str, Any]],
    initial_performance: Mapping[str, float],
    objectives: Sequence[dict[str, Any]],
    constraints: Sequence[dict[str, Any]],
    max_generations: int,
    population_size: int,
    algorithm: str,
    *,
    task_id: str | None,
    writer: OptimizationArtifactWriter,
    evaluator: Callable[[np.ndarray], Mapping[str, float]],
    params_to_actual: Callable[[np.ndarray], list[float]],
    constraint_mode: str = "soft",
    verbose: bool = True,
) -> str | None:
    """Serialize optimization history through the runtime-owned writer."""

    try:
        resolved_task_id = task_id or datetime.now().strftime("%Y%m%d_%H%M%S")
        payload: dict[str, Any] = {
            "timestamp": datetime.now().isoformat(),
            "config": {
                "algorithm": algorithm,
                "max_generations": max_generations,
                "population_size": population_size,
                "constraint_mode": constraint_mode,
            },
            "initial_performance": {
                "flow": round(float(initial_performance.get("flow", 0)), 3),
                "efficiency": round(float(initial_performance.get("efficiency", 0)), 4),
                "pressure_ratio": round(float(initial_performance.get("pressure_ratio", 0)), 3),
            },
            "objectives": [
                {
                    "metric": objective.get("metric"),
                    "type": objective.get("type"),
                    "weight": float(objective.get("weight", 1.0)),
                }
                for objective in objectives
            ],
            "constraints": [
                {
                    "metric": constraint.get("metric"),
                    "type": constraint.get("type"),
                    "value": round(float(constraint.get("value", 0)), 4),
                    "weight": float(constraint.get("weight", 1.0)),
                    "tolerance": float(
                        constraint.get("tolerance", DEFAULT_TOLERANCE)
                    ),
                    "penalty_weight": float(constraint.get("penalty_weight", 0.01)),
                }
                for constraint in constraints
            ],
            "algorithms": [],
        }
        for result in all_results:
            status = str(result.get("status") or "success")
            if status == "error":
                payload["algorithms"].append(
                    {
                        "name": result.get("algorithm", "unknown"),
                        "status": "error",
                        "error": str(result.get("error", "optimization failed")),
                        "history": [],
                    }
                )
                continue
            history = []
            for item in result.get("history", []):
                if isinstance(item, dict):
                    performance = item.get("best_performance", {})
                    history.append(
                        {
                            "gen": item.get("generation", 0),
                            "reward": round(float(item.get("best_reward", 0)), 2),
                            "flow": (
                                round(float(performance.get("flow", 0)), 3)
                                if performance.get("flow")
                                else None
                            ),
                            "efficiency": (
                                round(float(performance.get("efficiency", 0)), 4)
                                if performance.get("efficiency")
                                else None
                            ),
                            "pressure_ratio": (
                                round(float(performance.get("pressure_ratio", 0)), 3)
                                if performance.get("pressure_ratio")
                                else None
                            ),
                        }
                    )
                else:
                    history.append(
                        {
                            "gen": len(history),
                            "reward": round(float(item), 2),
                            "flow": None,
                            "efficiency": None,
                            "pressure_ratio": None,
                        }
                    )
            parameters = result.get("params")
            performance = result.get("performance") or result.get("optimized_performance")
            if not performance and parameters is not None:
                performance = evaluator(parameters)
            performance = performance or {}
            if parameters is not None:
                final_design = params_to_actual(parameters)
            else:
                final_design = list(result.get("optimized_design", []))
            payload["algorithms"].append(
                {
                    "name": result["algorithm"],
                    "status": status,
                    "best_reward": round(float(result.get("reward", 0)), 2),
                    "best_objective": float(result.get("objective", -result.get("reward", 0))),
                    "evaluations": int(result.get("evaluations", 0)),
                    "feasible": bool(result.get("feasible", True)),
                    "constraint_violation": float(result.get("constraint_violation", 0.0)),
                    "constraint_details": result.get("constraint_details", []),
                    "history": history,
                    "final_performance": {
                        "flow": round(float(performance.get("flow", 0)), 3),
                        "efficiency": round(float(performance.get("efficiency", 0)), 4),
                        "pressure_ratio": round(float(performance.get("pressure_ratio", 0)), 3),
                    },
                    "final_design": [round(float(value), 4) for value in final_design],
                }
            )
        path = writer.write_history(payload, task_id=resolved_task_id)
        if verbose:
            print(f"    [INFO] Optimization history saved to: {path}")
        return path
    except ExecutionCancelled:
        raise
    except Exception as exc:
        if verbose:
            print(f"    [ERROR] Failed to save optimization history: {exc}")
        return None


@matplotlib_serialized
def plot_optimization_history(
    all_results: Sequence[dict[str, Any]],
    max_generations: int,
    optimized_performance: Mapping[str, float] | None = None,
    *,
    task_id: str | None,
    writer: OptimizationArtifactWriter,
    evaluator: Callable[[np.ndarray], Mapping[str, float]],
    verbose: bool = True,
) -> str | None:
    """Render the stable multi-algorithm reward plot through an injected writer."""

    del max_generations, optimized_performance
    try:
        styles = {
            "ga": ("#C44E52", "GA", "o", "-"),
            "de": ("#8172B2", "DE", "D", "--"),
            "pso": ("#4C72B0", "PSO", "s", "--"),
            "es": ("#CCB974", "ES", "v", "-."),
            "isres": ("#64B5CD", "ISRES", "P", ":"),
            "llm": ("#55A868", "LLM-Driven", "^", "-."),
        }
        rc = {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Times", "DejaVu Serif"],
            "mathtext.fontset": "stix",
            "font.size": 15,
            "axes.linewidth": 1.0,
            "xtick.direction": "in",
            "ytick.direction": "in",
        }
        with plt.rc_context(rc):
            plottable_count = sum(bool(result.get("history", [])) for result in all_results)
            legend_columns = max(1, min(4, plottable_count))
            legend_rows = max(1, int(np.ceil(plottable_count / legend_columns)))
            figure_height = 5.8 + 0.28 * max(0, legend_rows - 1) + 0.28 * plottable_count
            figure = plt.figure(figsize=(9.2, figure_height))
            grid = figure.add_gridspec(
                3,
                1,
                height_ratios=[
                    max(0.45, 0.34 * legend_rows),
                    4.2,
                    max(0.85, 0.42 * plottable_count),
                ],
            )
            axes = figure.add_subplot(grid[1])
            legend_axes = figure.add_subplot(grid[0])
            summary_axes = figure.add_subplot(grid[2])
            legend_axes.axis("off")
            summary_axes.axis("off")
            figure.subplots_adjust(left=0.10, right=0.97, bottom=0.05, top=0.98, hspace=0.42)
            performance_lines = []
            for result in all_results:
                history = result.get("history", [])
                if not history:
                    continue
                if isinstance(history[0], dict):
                    generations = [item["generation"] for item in history]
                    rewards = [item["best_reward"] for item in history]
                    final_performance = history[-1].get("best_performance", {})
                else:
                    generations = list(range(len(history)))
                    rewards = history
                    final_performance = result.get("performance") or evaluator(
                        result.get("params", np.zeros(21))
                    )
                color, label, marker, linestyle = styles.get(
                    result["algorithm"].lower(),
                    ("#666666", result["algorithm"].upper(), "x", "-"),
                )
                marker_interval = max(1, len(rewards) // (15 if len(rewards) > 40 else 10))
                axes.plot(
                    generations,
                    rewards,
                    color=color,
                    label=label,
                    marker=marker,
                    linestyle=linestyle,
                    markevery=marker_interval,
                )
                axes.axhline(rewards[-1], color=color, linestyle=":", linewidth=0.7, alpha=0.4)
                performance_lines.append(
                    f"{result['algorithm'].upper()}:  "
                    rf"$\dot{{m}}$ = {final_performance.get('flow', 0):.3f} kg/s,  "
                    rf"$\eta$ = {final_performance.get('efficiency', 0):.4f},  "
                    rf"$\pi$ = {final_performance.get('pressure_ratio', 0):.3f}"
                )
            axes.set_xlabel("Generation", fontsize=18)
            axes.set_ylabel("Best Reward", fontsize=18)
            axes.grid(True, alpha=0.20, linewidth=0.5, color="#999999")
            axes.set_axisbelow(True)
            axes.set_xlim(left=-0.5)
            if performance_lines:
                summary_axes.text(
                    0.5,
                    0.5,
                    "\n".join(performance_lines),
                    fontsize=12,
                    horizontalalignment="center",
                    verticalalignment="center",
                    transform=summary_axes.transAxes,
                    bbox={"boxstyle": "round,pad=0.4", "facecolor": "white", "alpha": 0.95},
                )
            if axes.lines:
                handles, labels = axes.get_legend_handles_labels()
                legend_axes.legend(
                    handles,
                    labels,
                    loc="center",
                    ncol=legend_columns,
                    borderaxespad=0.2,
                    fontsize=13,
                )
            resolved_task_id = task_id or datetime.now().strftime("%Y%m%d_%H%M%S")
            path = writer.write_plot(figure, task_id=resolved_task_id)
            plt.close(figure)
        if verbose:
            print(f"\n[Plot] Optimization history saved (SCI publication quality): {path}")
        return path
    except ExecutionCancelled:
        raise
    except Exception as exc:
        if verbose:
            print(f"    [ERROR] Plotting failed: {exc}")
        return None


__all__ = [
    "FilesystemOptimizationArtifactWriter",
    "OptimizationArtifactWriter",
    "plot_optimization_history",
    "save_optimization_history",
]
