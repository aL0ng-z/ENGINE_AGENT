"""Stage 3: rank design-point results and draw the two-objective Pareto front."""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np

from .model_adapter import (
    parse_bool,
    parse_float,
    read_csv_rows,
    require_columns,
    reset_outputs,
    resolve_run_dir,
    write_csv_rows,
)


DESIGN_SUMMARY_FILE = "design_summary.csv"
RANKED_FILE = "ranked_schemes.csv"
PARETO_PLOT = "pareto_front.png"
def minmax(values: np.ndarray) -> np.ndarray:
    if values.size == 0:
        return values.copy()
    lower = float(np.min(values))
    upper = float(np.max(values))
    if math.isclose(lower, upper, rel_tol=0.0, abs_tol=1e-15):
        return np.zeros_like(values, dtype=float)
    return (values - lower) / (upper - lower)


def pareto_optimal_flags(points: np.ndarray) -> np.ndarray:
    """Return non-dominated flags for two minimisation objectives."""

    flags = np.ones(len(points), dtype=bool)
    for index, point in enumerate(points):
        dominated = np.all(points <= point, axis=1) & np.any(points < point, axis=1)
        dominated[index] = False
        if np.any(dominated):
            flags[index] = False
    return flags


def _draw_pareto_plot(
    path: Path,
    candidate_ids: np.ndarray,
    thrust_errors: np.ndarray,
    flow_errors: np.ndarray,
    scores: np.ndarray,
    pareto_flags: np.ndarray,
    selected_flags: np.ndarray,
    excluded_count: int,
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axis = plt.subplots(figsize=(8.5, 6), dpi=160)
    if len(candidate_ids) == 0:
        axis.text(0.5, 0.5, "No converged candidates with finite metrics", ha="center", va="center")
        axis.set_axis_off()
    else:
        x_values = thrust_errors * 100.0
        scatter = axis.scatter(
            x_values,
            flow_errors * 100.0,
            c=scores,
            cmap="viridis",
            s=44,
            alpha=0.85,
            label="Valid candidates",
        )
        figure.colorbar(scatter, ax=axis, label="Composite ranking score")
        front_order = np.argsort(x_values[pareto_flags])
        front_x = x_values[pareto_flags][front_order]
        front_y = (flow_errors * 100.0)[pareto_flags][front_order]
        axis.plot(front_x, front_y, color="crimson", linewidth=1.5, label="Pareto front")
        axis.scatter(
            front_x,
            front_y,
            facecolors="none",
            edgecolors="crimson",
            linewidths=1.6,
            s=90,
        )
        if np.any(selected_flags):
            axis.scatter(
                x_values[selected_flags],
                (flow_errors * 100.0)[selected_flags],
                marker="*",
                color="darkorange",
                edgecolors="black",
                linewidths=0.5,
                s=165,
                label="Selected Top-K",
            )
        axis.set_xlabel("Relative thrust error (%)")
        axis.set_ylabel("Relative compressor inlet-flow error (%)")
        axis.set_title("Design-point thrust / compressor-flow target trade-off")
        axis.grid(alpha=0.25)
        axis.legend()
        axis.text(
            0.99,
            0.01,
            f"Excluded non-converged/non-finite: {excluded_count}",
            transform=axis.transAxes,
            ha="right",
            va="bottom",
            fontsize=9,
        )
    figure.tight_layout()
    figure.savefig(path, dpi=300)
    plt.close(figure)


def sort_schemes(run_dir: str | Path, top_k: int = 5) -> Path:
    if int(top_k) != top_k or top_k <= 0:
        raise ValueError("top_k must be a positive integer.")
    output_dir = resolve_run_dir(run_dir)
    input_path = output_dir / DESIGN_SUMMARY_FILE
    input_fields, rows = read_csv_rows(input_path)
    require_columns(
        input_fields,
        (
            "candidate_id",
            "design_status",
            "design_converged",
            "thrust_error_relative",
            "compressor_mfr_in_error_relative",
            "burner_tt_ex_within_training_bounds",
            "SFC",
        ),
        input_path,
    )
    reset_outputs(
        output_dir,
        (RANKED_FILE, PARETO_PLOT, "offdesign_summary.csv", "offdesign_details"),
    )

    valid_indices: list[int] = []
    thrust_errors: list[float] = []
    flow_errors: list[float] = []
    sfc_values: list[float] = []
    candidate_ids: list[int] = []
    for index, row in enumerate(rows):
        try:
            candidate_id = int(row["candidate_id"])
            error = parse_float(row["thrust_error_relative"], "thrust_error_relative")
            flow_error = parse_float(
                row["compressor_mfr_in_error_relative"],
                "compressor_mfr_in_error_relative",
            )
            sfc = parse_float(row["SFC"], "SFC")
            valid = (
                row["design_status"] == "success"
                and parse_bool(row["design_converged"])
                and error >= 0
                and flow_error >= 0
                and sfc >= 0
                and parse_bool(row["burner_tt_ex_within_training_bounds"])
            )
        except (TypeError, ValueError):
            valid = False
            candidate_id, error, flow_error, sfc = 0, math.inf, math.inf, math.inf
        if valid:
            valid_indices.append(index)
            candidate_ids.append(candidate_id)
            thrust_errors.append(error)
            flow_errors.append(flow_error)
            sfc_values.append(sfc)

    error_array = np.asarray(thrust_errors, dtype=float)
    flow_error_array = np.asarray(flow_errors, dtype=float)
    sfc_array = np.asarray(sfc_values, dtype=float)
    candidate_array = np.asarray(candidate_ids, dtype=int)
    scores = error_array + flow_error_array
    points = (
        np.column_stack((error_array, flow_error_array))
        if len(error_array)
        else np.empty((0, 2))
    )
    pareto_flags = pareto_optimal_flags(points)

    valid_order = sorted(
        range(len(valid_indices)),
        key=lambda pos: (
            scores[pos],
            sfc_array[pos],
            error_array[pos],
            flow_error_array[pos],
            candidate_array[pos],
        ),
    )
    selected_positions = set(valid_order[: min(int(top_k), len(valid_order))])
    selected_flags = np.asarray(
        [position in selected_positions for position in range(len(valid_indices))],
        dtype=bool,
    )

    valid_by_row = {row_index: position for position, row_index in enumerate(valid_indices)}
    rank_by_position = {position: rank for rank, position in enumerate(valid_order, start=1)}
    invalid_indices = [index for index in range(len(rows)) if index not in valid_by_row]
    invalid_indices.sort(key=lambda index: int(rows[index].get("candidate_id", 0) or 0))
    ordered_row_indices = [valid_indices[position] for position in valid_order] + invalid_indices

    output_rows: list[dict[str, object]] = []
    for row_index in ordered_row_indices:
        output_row: dict[str, object] = dict(rows[row_index])
        if row_index in valid_by_row:
            position = valid_by_row[row_index]
            output_row.update(
                {
                    "two_target_relative_error_sum": scores[position],
                    "ranking_score": scores[position],
                    "is_pareto_optimal": str(bool(pareto_flags[position])).lower(),
                    "rank": rank_by_position[position],
                    "selected_for_offdesign": str(position in selected_positions).lower(),
                }
            )
        else:
            output_row.update(
                {
                    "two_target_relative_error_sum": "",
                    "ranking_score": "",
                    "is_pareto_optimal": "false",
                    "rank": "",
                    "selected_for_offdesign": "false",
                }
            )
        output_rows.append(output_row)

    added_fields = [
        "two_target_relative_error_sum",
        "ranking_score",
        "is_pareto_optimal",
        "rank",
        "selected_for_offdesign",
    ]
    output = write_csv_rows(output_dir / RANKED_FILE, [*input_fields, *added_fields], output_rows)
    _draw_pareto_plot(
        output_dir / PARETO_PLOT,
        candidate_array,
        error_array,
        flow_error_array,
        scores,
        pareto_flags,
        selected_flags,
        excluded_count=len(rows) - len(valid_indices),
    )
    print(
        f"Ranked {len(valid_indices)} valid candidates; selected "
        f"{len(selected_positions)} for off-design -> {output}"
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Rank candidates and draw the Pareto front.")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()
    sort_schemes(args.run_dir, args.top_k)


if __name__ == "__main__":
    main()
