"""Convert completed local Solver evidence into CFD-Post inputs."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .contracts import PostprocessInput, resolve_run_artifact

if TYPE_CHECKING:
    from engine_agent.engineering.turbine.cfd.solver_contracts import SolverStageManifestV1


def postprocess_inputs_from_solver_manifest(
    run_root: str | Path,
    manifest: "SolverStageManifestV1",
) -> tuple[PostprocessInput, ...]:
    """Validate completed Solver cases and resolve their immutable file evidence."""

    root = Path(run_root).expanduser().resolve()
    records: list[PostprocessInput] = []
    seen: set[tuple[str, str]] = set()
    for summary in manifest.cases:
        pair_id = (summary.case_id, summary.condition_id)
        if pair_id in seen:
            raise ValueError(
                "Solver manifest has duplicate pair ID: "
                f"{summary.case_id}/{summary.condition_id}"
            )
        seen.add(pair_id)
        if summary.status != "completed":
            continue
        required = {
            "attempt_id": summary.attempt_id,
            "exit_code": summary.exit_code,
            "convergence": summary.convergence,
            "quality": summary.quality,
            "result_path": summary.result_path,
            "output_path": summary.output_path,
        }
        missing = tuple(name for name, value in required.items() if value is None)
        if missing:
            raise ValueError(
                f"completed Solver case {summary.case_id} is missing: "
                + ", ".join(missing)
            )
        result_file = resolve_run_artifact(root, summary.result_path)
        output_file = resolve_run_artifact(root, summary.output_path)
        if not result_file.is_file() or result_file.stat().st_size <= 0:
            raise ValueError(
                f"completed Solver result is missing or empty for {summary.case_id}: "
                f"{result_file}"
            )
        if not output_file.is_file() or output_file.stat().st_size <= 0:
            raise ValueError(
                f"completed Solver output is missing or empty for {summary.case_id}: "
                f"{output_file}"
            )
        records.append(
            PostprocessInput(
                case_id=summary.case_id,
                condition_id=summary.condition_id,
                attempt_id=summary.attempt_id,
                exit_code=summary.exit_code,
                convergence=summary.convergence,
                quality=summary.quality,
                result_path=summary.result_path,
                result_size_bytes=result_file.stat().st_size,
                output_path=summary.output_path,
                output_size_bytes=output_file.stat().st_size,
            )
        )
    return tuple(records)


def load_postprocess_inputs(
    run_root: str | Path,
    solver_manifest_path: str | Path | None = None,
) -> tuple[PostprocessInput, ...]:
    """Load ``cfd/solve/solver_stage_manifest.json`` and return completed inputs."""

    from engine_agent.engineering.turbine.cfd.solver_contracts import load_solver_stage_manifest

    root = Path(run_root).expanduser().resolve()
    if solver_manifest_path is None:
        path = root / "cfd" / "solve" / "solver_stage_manifest.json"
    else:
        candidate = Path(solver_manifest_path).expanduser()
        path = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not path.is_file() or path.stat().st_size <= 0:
        raise FileNotFoundError(f"Solver stage manifest is missing or empty: {path}")
    manifest = load_solver_stage_manifest(path)
    return postprocess_inputs_from_solver_manifest(root, manifest)


__all__ = [
    "load_postprocess_inputs",
    "postprocess_inputs_from_solver_manifest",
]
