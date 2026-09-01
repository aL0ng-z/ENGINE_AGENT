"""One-command orchestration for generation through Top-K off-design evaluation."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from .calculate_design_points import calculate_design_points
from .calculate_offdesign_points import calculate_offdesign_points
from .generate_schemes import generate_schemes
from .model_adapter import make_run_dir
from .sort_schemes import sort_schemes


def run_pipeline(
    target: Sequence[float],
    n_schemes: int,
    cases: Sequence[Sequence[float]],
    top_k: int = 5,
    run_dir: str | Path | None = None,
    seed: int = 20260830,
    device: str | None = None,
    guidance_scale: float | None = None,
    steps: int | None = 200,
    control_steps: int = 5,
    checkpoint_path: str | Path | None = None,
) -> Path:
    output_dir = make_run_dir(run_dir)
    generate_schemes(
        target,
        n_schemes,
        output_dir,
        seed,
        device,
        guidance_scale,
        steps,
        checkpoint_path,
    )
    calculate_design_points(output_dir)
    sort_schemes(output_dir, top_k=top_k)
    calculate_offdesign_points(output_dir, cases, control_steps=control_steps)
    print(f"Pipeline complete: {output_dir}")
    return output_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the complete engine-design workflow.")
    parser.add_argument(
        "--target",
        type=float,
        nargs=5,
        required=True,
        metavar=(
            "ALT_M",
            "MACH",
            "FHV_KJ_KG",
            "TARGET_THRUST_N",
            "COMPRESSOR_MFR_IN_KG_S",
        ),
    )
    parser.add_argument("--n-schemes", type=int, default=200)
    parser.add_argument(
        "--case",
        type=float,
        nargs=3,
        action="append",
        required=True,
        metavar=("ALT_M", "MACH", "SHAFT_RPM"),
    )
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--control-steps", type=int, default=5)
    parser.add_argument("--run-dir", default=None)
    parser.add_argument("--seed", type=int, default=20260830)
    parser.add_argument("--device", default=None)
    parser.add_argument("--guidance-scale", type=float, default=None)
    parser.add_argument("--steps", type=int, default=200)
    parser.add_argument("--checkpoint-path", default=None)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    run_pipeline(
        args.target,
        args.n_schemes,
        args.case,
        args.top_k,
        args.run_dir,
        args.seed,
        args.device,
        args.guidance_scale,
        args.steps,
        args.control_steps,
        args.checkpoint_path,
    )


if __name__ == "__main__":
    main()
