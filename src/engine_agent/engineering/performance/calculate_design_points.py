"""Stage 2: evaluate every generated candidate at its design point."""

from __future__ import annotations

import argparse
import math
from collections import Counter
from pathlib import Path

from .model_adapter import (
    CONDITION_NAMES,
    DESIGN_NAMES,
    PERFORMANCE_NAMES,
    extract_performance,
    parse_float,
    read_csv_rows,
    require_columns,
    reset_outputs,
    resolve_run_dir,
    result_error_total,
    run_design_point,
    validate_runtime_assets,
    write_csv_rows,
    write_json,
)


GENERATED_FILE = "generated_schemes.csv"
SUMMARY_FILE = "design_summary.csv"
DETAIL_DIR = "design_details"
DOWNSTREAM_OUTPUTS = (
    SUMMARY_FILE,
    DETAIL_DIR,
    "ranked_schemes.csv",
    "pareto_front.png",
    "offdesign_summary.csv",
    "offdesign_details",
)


def _compressor_inlet_actual_flow(result: object) -> float | None:
    if not isinstance(result, dict):
        return None
    try:
        value = float(result["ref_params"]["Compressor"]["mfr_in"])
    except (KeyError, TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0.0 else None


def _candidate_id(row: dict[str, str]) -> int:
    try:
        value = int(row["candidate_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid candidate_id: {row.get('candidate_id')!r}") from exc
    if value <= 0:
        raise ValueError(f"candidate_id must be positive, got {value}.")
    return value


def calculate_design_points(run_dir: str | Path) -> Path:
    output_dir = resolve_run_dir(run_dir)
    input_path = output_dir / GENERATED_FILE
    input_fields, input_rows = read_csv_rows(input_path)
    require_columns(
        input_fields,
        ("candidate_id", *CONDITION_NAMES, *DESIGN_NAMES),
        input_path,
    )
    candidate_ids = [_candidate_id(row) for row in input_rows]
    duplicates = [key for key, count in Counter(candidate_ids).items() if count > 1]
    if duplicates:
        raise ValueError(f"Duplicate candidate_id values: {duplicates}")

    validate_runtime_assets(engine=True)
    reset_outputs(output_dir, DOWNSTREAM_OUTPUTS)
    summary_rows: list[dict[str, object]] = []
    counts: Counter[str] = Counter()

    for row, candidate_id in zip(input_rows, candidate_ids):
        target: list[float] = []
        design: list[float] = []
        result = None
        history = None
        converged = False
        status = "exception"
        error_message = ""
        performance = {name: "" for name in PERFORMANCE_NAMES}
        try:
            target = [parse_float(row[name], name) for name in CONDITION_NAMES]
            design = [parse_float(row[name], name) for name in DESIGN_NAMES]
            result, history, converged = run_design_point(target, design)
            status = "success" if converged else "not_converged"
            if result is not None:
                performance = extract_performance(result)
        except ValueError as exc:
            status = "invalid_input" if result is None else "exception"
            error_message = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # candidate-level isolation
            status = "exception"
            error_message = f"{type(exc).__name__}: {exc}"

        actual_thrust = performance.get("Actual_Thrust", "")
        thrust_error_absolute: float | str = ""
        thrust_error_relative: float | str = ""
        if actual_thrust != "" and target:
            actual = float(actual_thrust)
            thrust_error_absolute = abs(actual - target[3])
            thrust_error_relative = thrust_error_absolute / max(abs(target[3]), 100.0)
        actual_compressor_flow = _compressor_inlet_actual_flow(result)
        compressor_flow_error_relative: float | str = ""
        if actual_compressor_flow is not None and target:
            compressor_flow_error_relative = abs(
                actual_compressor_flow - target[4]
            ) / abs(target[4])
        burner_temperature_within_training_bounds = bool(
            design and 1000.0 <= design[5] <= 1338.0
        )
        error_total = result_error_total(result)
        if status == "success" and (
            error_total is None
            or not all(
                isinstance(performance.get(name), (int, float))
                and math.isfinite(float(performance[name]))
                for name in PERFORMANCE_NAMES
            )
        ):
            status = "exception"
            error_message = "Solver reported convergence but returned incomplete/non-finite output."

        detail_relative = Path(DETAIL_DIR) / f"candidate_{candidate_id:04d}.json"
        detail = {
            "candidate_id": candidate_id,
            "input": {
                "target": dict(zip(CONDITION_NAMES, target)) if target else row,
                "design": dict(zip(DESIGN_NAMES, design)) if design else row,
            },
            "status": status,
            "converged": bool(converged),
            "error_total": error_total,
            "error_message": error_message,
            "result": result,
        }
        if status != "success" and history is not None:
            detail["history"] = history
        write_json(output_dir / detail_relative, detail)

        summary = dict(row)
        summary.update(
            {
                "design_status": status,
                "design_converged": str(bool(converged)).lower(),
                "design_error_total": "" if error_total is None else error_total,
                "design_error_message": error_message,
                **performance,
                "thrust_error_absolute": thrust_error_absolute,
                "thrust_error_relative": thrust_error_relative,
                "calculated_Compressor_mfr_in": (
                    "" if actual_compressor_flow is None else actual_compressor_flow
                ),
                "compressor_mfr_in_error_relative": compressor_flow_error_relative,
                "burner_tt_ex_within_training_bounds": str(
                    burner_temperature_within_training_bounds
                ).lower(),
                "design_detail_path": detail_relative.as_posix(),
            }
        )
        summary_rows.append(summary)
        counts[status] += 1

    added_fields = [
        "design_status",
        "design_converged",
        "design_error_total",
        "design_error_message",
        *PERFORMANCE_NAMES,
        "thrust_error_absolute",
        "thrust_error_relative",
        "calculated_Compressor_mfr_in",
        "compressor_mfr_in_error_relative",
        "burner_tt_ex_within_training_bounds",
        "design_detail_path",
    ]
    output = write_csv_rows(
        output_dir / SUMMARY_FILE,
        [*input_fields, *added_fields],
        summary_rows,
    )
    print(f"Design-point batch complete: {dict(counts)} -> {output}")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate all generated design points.")
    parser.add_argument("--run-dir", required=True)
    args = parser.parse_args()
    calculate_design_points(args.run_dir)


if __name__ == "__main__":
    main()
