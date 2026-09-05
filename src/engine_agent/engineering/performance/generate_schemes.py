"""Stage 1: generate a batch of physical engine-design candidates."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from .model_adapter import (
    CONDITION_NAMES,
    DESIGN_NAMES,
    DesignGenerator,
    make_run_dir,
    parse_float,
    reset_outputs,
    write_csv_rows,
)


GENERATED_FILE = "generated_schemes.csv"
DOWNSTREAM_OUTPUTS = (
    GENERATED_FILE,
    "design_summary.csv",
    "ranked_schemes.csv",
    "pareto_front.png",
    "offdesign_summary.csv",
    "design_details",
    "offdesign_details",
)


def generate_schemes(
    target: Sequence[float],
    n_schemes: int = 200,
    run_dir: str | Path | None = None,
    seed: int = 20260830,
    device: str | None = None,
    guidance_scale: float | None = None,
    steps: int | None = 200,
    checkpoint_path: str | Path | None = None,
) -> Path:
    """Generate candidates and return the resolved run directory."""

    if len(target) != len(CONDITION_NAMES):
        raise ValueError(
            f"target must contain {len(CONDITION_NAMES)} values in order {CONDITION_NAMES}."
        )
    resolved_target = [
        parse_float(value, name) for name, value in zip(CONDITION_NAMES, target)
    ]
    if int(n_schemes) != n_schemes or n_schemes <= 0:
        raise ValueError("n_schemes must be a positive integer.")

    generator = DesignGenerator(device=device, checkpoint_path=checkpoint_path)
    designs = generator.generate(
        resolved_target,
        n_schemes=int(n_schemes),
        seed=int(seed),
        guidance_scale=guidance_scale,
        steps=steps,
    )
    output_dir = make_run_dir(run_dir)
    reset_outputs(output_dir, DOWNSTREAM_OUTPUTS)

    used_guidance = (
        generator.model.guidance_scale if guidance_scale is None else guidance_scale
    )
    used_steps = generator.model.sampling_steps if steps is None else steps
    rows = []
    for index, design in enumerate(designs.tolist(), start=1):
        row = {
            "candidate_id": index,
            **dict(zip(CONDITION_NAMES, resolved_target)),
            "generation_seed": int(seed),
            "guidance_scale": float(used_guidance),
            "sampling_steps": int(used_steps),
            "generation_device": str(generator.device),
            **dict(zip(DESIGN_NAMES, design)),
        }
        rows.append(row)
    fieldnames = [
        "candidate_id",
        *CONDITION_NAMES,
        "generation_seed",
        "guidance_scale",
        "sampling_steps",
        "generation_device",
        *DESIGN_NAMES,
    ]
    output = write_csv_rows(output_dir / GENERATED_FILE, fieldnames, rows)
    print(f"Generated {len(rows)} candidates on {generator.device}: {output}")
    print(f"RUN_DIR={output_dir}")
    return output_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate engine-design candidates.")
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
    parser.add_argument("--run-dir", default=None)
    parser.add_argument("--seed", type=int, default=20260830)
    parser.add_argument("--device", default=None)
    parser.add_argument("--guidance-scale", type=float, default=None)
    parser.add_argument("--steps", type=int, default=200)
    parser.add_argument("--checkpoint-path", default=None)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    generate_schemes(
        args.target,
        args.n_schemes,
        args.run_dir,
        args.seed,
        args.device,
        args.guidance_scale,
        args.steps,
        args.checkpoint_path,
    )


if __name__ == "__main__":
    main()
