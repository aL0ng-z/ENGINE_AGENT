"""Stage 4: evaluate selected Top-K candidates at explicit off-design cases."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from typing import Sequence

from .model_adapter import (
    PERFORMANCE_NAMES,
    extract_performance,
    normalise_offdesign_case,
    parse_bool,
    read_csv_rows,
    read_json,
    require_columns,
    reset_outputs,
    resolve_run_dir,
    result_error_total,
    run_offdesign_point,
    validate_runtime_assets,
    write_csv_rows,
    write_json,
)


RANKED_FILE = "ranked_schemes.csv"
SUMMARY_FILE = "offdesign_summary.csv"
DETAIL_DIR = "offdesign_details"


def _safe_design_detail_path(run_dir: Path, relative_path: str) -> Path:
    path = (run_dir / relative_path).resolve()
    if run_dir != path and run_dir not in path.parents:
        raise ValueError(f"Unsafe design detail path: {relative_path}")
    return path


def calculate_offdesign_points(
    run_dir: str | Path,
    cases: Sequence[Sequence[float]],
    control_steps: int = 5,
) -> Path:
    if not cases:
        raise ValueError("At least one off-design case is required.")
    if int(control_steps) != control_steps or control_steps < 0:
        raise ValueError("control_steps must be a non-negative integer.")
    output_dir = resolve_run_dir(run_dir)
    input_path = output_dir / RANKED_FILE
    input_fields, rows = read_csv_rows(input_path)
    require_columns(
        input_fields,
        (
            "candidate_id",
            "rank",
            "ranking_score",
            "selected_for_offdesign",
            "design_detail_path",
        ),
        input_path,
    )
    selected = [row for row in rows if parse_bool(row["selected_for_offdesign"])]
    selected.sort(key=lambda row: int(row["rank"]))
    case_specs: list[tuple[int, tuple[float, float, float] | None, str]] = []
    for case_id, case in enumerate(cases, start=1):
        try:
            normalised = normalise_offdesign_case(case)
            case_specs.append((case_id, normalised, ""))
        except Exception as exc:
            case_specs.append((case_id, None, f"{type(exc).__name__}: {exc}"))

    validate_runtime_assets(engine=True)
    reset_outputs(output_dir, (SUMMARY_FILE, DETAIL_DIR))
    summary_rows: list[dict[str, object]] = []
    counts: Counter[str] = Counter()

    for candidate in selected:
        candidate_id = int(candidate["candidate_id"])
        rank = int(candidate["rank"])
        design_result = None
        design_error = ""
        try:
            detail_path = _safe_design_detail_path(output_dir, candidate["design_detail_path"])
            design_detail = read_json(detail_path)
            design_result = design_detail.get("result")
            if not isinstance(design_result, dict):
                raise ValueError("Design detail does not contain a solver result.")
        except Exception as exc:
            design_error = f"{type(exc).__name__}: {exc}"

        for case_id, case, case_error in case_specs:
            result = None
            history = None
            converged = False
            performance = {name: "" for name in PERFORMANCE_NAMES}
            error_message = case_error or design_error
            status = "invalid_input" if case_error else "exception"
            if not error_message:
                try:
                    result, history, converged = run_offdesign_point(
                        design_result,
                        case,
                        control_steps=int(control_steps),
                    )
                    status = "success" if converged else "not_converged"
                    if result is not None:
                        performance = extract_performance(result)
                except ValueError as exc:
                    status = "invalid_input" if result is None else "exception"
                    error_message = f"{type(exc).__name__}: {exc}"
                except Exception as exc:  # condition-level isolation
                    status = "exception"
                    error_message = f"{type(exc).__name__}: {exc}"

            error_total = result_error_total(result)
            if status == "success" and error_total is None:
                status = "exception"
                error_message = "Solver reported convergence but returned an invalid total residual."
            detail_relative = (
                Path(DETAIL_DIR)
                / f"candidate_{candidate_id:04d}"
                / f"case_{case_id:04d}.json"
            )
            detail = {
                "candidate_id": candidate_id,
                "rank": rank,
                "case_id": case_id,
                "case": {
                    "altitude_m": case[0] if case is not None else None,
                    "mach": case[1] if case is not None else None,
                    "shaft_speed_rpm": case[2] if case is not None else None,
                },
                "control_steps": int(control_steps),
                "status": status,
                "converged": bool(converged),
                "error_total": error_total,
                "error_message": error_message,
                "result": result,
            }
            if status != "success" and history is not None:
                detail["history"] = history
            write_json(output_dir / detail_relative, detail)

            summary_rows.append(
                {
                    "candidate_id": candidate_id,
                    "rank": rank,
                    "ranking_score": candidate["ranking_score"],
                    "case_id": case_id,
                    "altitude_m": "" if case is None else case[0],
                    "mach": "" if case is None else case[1],
                    "shaft_speed_rpm": "" if case is None else case[2],
                    "control_steps": int(control_steps),
                    "offdesign_status": status,
                    "offdesign_converged": str(bool(converged)).lower(),
                    "offdesign_error_total": "" if error_total is None else error_total,
                    "offdesign_error_message": error_message,
                    **performance,
                    "offdesign_detail_path": detail_relative.as_posix(),
                }
            )
            counts[status] += 1

    fieldnames = [
        "candidate_id",
        "rank",
        "ranking_score",
        "case_id",
        "altitude_m",
        "mach",
        "shaft_speed_rpm",
        "control_steps",
        "offdesign_status",
        "offdesign_converged",
        "offdesign_error_total",
        "offdesign_error_message",
        *PERFORMANCE_NAMES,
        "offdesign_detail_path",
    ]
    output = write_csv_rows(output_dir / SUMMARY_FILE, fieldnames, summary_rows)
    print(
        f"Off-design batch complete: {len(selected)} candidates × {len(cases)} cases; "
        f"{dict(counts)} -> {output}"
    )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate selected candidates off design.")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument(
        "--case",
        type=float,
        nargs=3,
        action="append",
        required=True,
        metavar=("ALT_M", "MACH", "SHAFT_RPM"),
    )
    parser.add_argument("--control-steps", type=int, default=5)
    args = parser.parse_args()
    calculate_offdesign_points(args.run_dir, args.case, args.control_steps)


if __name__ == "__main__":
    main()
