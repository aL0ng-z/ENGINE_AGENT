"""Publish final, case-complete pipeline status and result tables."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import json
from pathlib import Path
from typing import Any, TYPE_CHECKING

from engine_agent.engineering.turbine.cfd.cfx_stage_contracts import load_cfx_stage_manifest
from engine_agent.engineering.turbine.cfd.mesh_stage_contracts import load_mesh_stage_manifest
from engine_agent.engineering.turbine.characteristic import (
    TurbineCharacteristicOutputs,
    write_turbine_characteristic,
)
from engine_agent.engineering.turbine.postprocess import PostprocessBatchResult

from .io import atomic_write_text

if TYPE_CHECKING:
    from engine_agent.engineering.turbine.cfd.solver_contracts import SolverStageManifestV1


P001_RESULT_NAMES = (
    "massflow",
    "ExpRatio",
    "isEff",
    "ployEff",
    "PowerH",
    "PowerT",
    "Yp1",
    "Yp2",
    "n",
    "PtIn",
    "Pt1Out",
    "Pt2In",
    "Pt2Out",
    "PtOut",
    "PsIn",
    "Ps1Out",
    "PsOut",
    "TtIn",
    "TtOut",
    "TsIn",
    "Ts1Out",
    "TsOut",
    "MaIn",
    "Ma1Out",
    "Ma2In",
    "Ma2Out",
)
CORE_RESULT_NAMES = ("massflow", "ExpRatio", "isEff")
CFX_RESULT_FIELDS = (
    "cfx__inlet_total_temperature_k",
    "cfx__inlet_total_pressure_pa",
    "cfx__outlet_static_pressure_pa",
    "cfx__rotation_speed_rpm",
)
STATUS_FIELDS = (
    "geometry_stage_status",
    "mesh_stage_status",
    "cfx_pre_stage_status",
    "solver_stage_status",
    "solver_attempt_id",
    "solver_exit_code",
    "solver_convergence",
    "solver_quality",
    "result_path",
    "output_path",
    "postprocess_stage_status",
    "postprocess_warning",
    "postprocess_error",
    "pipeline_status",
    "final_stage",
    "failure_reason",
)
TURBINE_CONDITION_STATUS_FIELDS = (
    "condition_id",
    "execution_status",
    "is_design_point",
    "speed_percent",
    "rotation_speed_rpm",
    "outlet_pressure_offset_pa",
    "outlet_static_pressure_pa",
    "cfx_pre_status",
    "solver_status",
    "postprocess_status",
    "initial_condition_id",
    "initial_result_path",
    "convergence_passed",
    "target_passed",
    "accepted",
    "rejection_reason",
    "result_path",
    "output_path",
    "convergence_csv",
    "convergence_png",
    "performance_history_csv",
    "performance_history_png",
    "final_max_rms",
    "mass_imbalance_rel",
    "performance_stability_status",
    "postprocess_path",
    "mass_flow",
    "expansion_ratio",
    "efficiency",
)


@dataclass(frozen=True)
class PipelineResults:
    case_status_path: Path
    full_results_path: Path
    simple_results_path: Path


@dataclass(frozen=True)
class TurbineConditionOutputs:
    condition_status_path: Path
    characteristic: TurbineCharacteristicOutputs
    condition_count: int
    accepted_count: int


def composite_condition_acceptance(
    *,
    convergence_passed: bool,
    is_design_point: bool,
    target_passed: bool | None,
) -> bool:
    """Return the formal composite acceptance for one turbine condition."""

    return bool(
        convergence_passed
        and (not is_design_point or target_passed is True)
    )


def publish_turbine_condition_results(
    run_root: str | Path,
    condition_rows: list[dict[str, Any]],
) -> TurbineConditionOutputs:
    """Write all pair statuses and accepted-only turbine characteristic outputs."""

    root = Path(run_root).expanduser().resolve()
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source in condition_rows:
        condition_id = str(source.get("condition_id") or "").strip()
        if not condition_id:
            raise ValueError("turbine condition status has no condition identity")
        if condition_id in seen:
            raise ValueError(f"duplicate turbine condition status: {condition_id}")
        seen.add(condition_id)
        is_design = _truth(source.get("is_design_point")) or condition_id == "design"
        convergence_passed = _truth(source.get("convergence_passed"))
        target_value = source.get("target_passed")
        target_passed = (
            _truth(target_value)
            if target_value not in (None, "")
            else None
        )
        accepted = composite_condition_acceptance(
            convergence_passed=convergence_passed,
            is_design_point=is_design,
            target_passed=target_passed,
        )
        if "accepted" in source and _truth(source.get("accepted")) != accepted:
            raise ValueError(
                "turbine condition accepted flag conflicts with assessments: "
                f"{condition_id}"
            )
        row = {
            field: source.get(field, "") for field in TURBINE_CONDITION_STATUS_FIELDS
        }
        row.update(
            {
                "condition_id": condition_id,
                "is_design_point": is_design,
                "convergence_passed": convergence_passed,
                "target_passed": target_passed if target_passed is not None else "",
                "accepted": accepted,
            }
        )
        if not str(row.get("performance_stability_status") or "").strip():
            row["performance_stability_status"] = "uncertain"
        if not accepted and not str(row.get("rejection_reason") or "").strip():
            row["rejection_reason"] = (
                "convergence rejected"
                if not convergence_passed
                else "design target rejected"
            )
        normalized.append(row)

    characteristic_dir = root / "cfd" / "characteristic"
    condition_status_path = characteristic_dir / "condition_status.csv"
    _write_csv(
        condition_status_path,
        TURBINE_CONDITION_STATUS_FIELDS,
        normalized,
    )
    characteristic = write_turbine_characteristic(
        normalized,
        characteristic_dir,
        case_id=root.name,
    )
    return TurbineConditionOutputs(
        condition_status_path=condition_status_path,
        characteristic=characteristic,
        condition_count=len(normalized),
        accepted_count=characteristic.accepted_count,
    )


def _truth(value: object) -> bool:
    if value is True or value == 1:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "accepted"}
    return False


def publish_pipeline_results(
    run_root: str | Path,
    solver_manifest: "SolverStageManifestV1 | None" = None,
    postprocess_result: PostprocessBatchResult | None = None,
) -> PipelineResults:
    """Publish all input cases, including cases that stopped before Solver."""

    root = Path(run_root).expanduser().resolve()
    geometry_dir = root / "geometry"
    design_fields, design_rows = _read_csv(geometry_dir / "design_parameters.csv")
    if design_fields[:3] != ("case_id", "design_id", "input_row_number"):
        raise ValueError("design parameters use an unsupported schema")
    design_by_case = _unique(design_rows, "case_id", "design parameters")
    geometry = _optional_csv_by_case(geometry_dir / "geometry_cases.csv")
    mesh = _optional_mesh_cases(root)
    cfx_manifest, cfx = _optional_cfx_cases(root)
    solver = (
        {summary.case_id: summary for summary in solver_manifest.cases}
        if solver_manifest is not None
        else {}
    )
    postprocess = (
        {manifest.case_id: manifest for manifest in postprocess_result.case_manifests}
        if postprocess_result is not None
        else {}
    )
    for label, records in (
        ("geometry", geometry),
        ("mesh", mesh),
        ("CFX-Pre", cfx),
        ("Solver", solver),
        ("postprocess", postprocess),
    ):
        unknown = sorted(set(records) - set(design_by_case))
        if unknown:
            raise ValueError(f"{label} contains unknown case IDs: {', '.join(unknown)}")

    condition_values = _resolved_cfx_condition(root, cfx_manifest)
    status_rows: list[dict[str, Any]] = []
    result_rows: list[dict[str, Any]] = []
    for case_id, design in design_by_case.items():
        status = _case_status(
            geometry.get(case_id),
            mesh.get(case_id),
            cfx.get(case_id),
            solver.get(case_id),
            postprocess.get(case_id),
        )
        status_rows.append(
            {
                "case_id": case_id,
                "design_id": design["design_id"],
                **status,
            }
        )
        post = postprocess.get(case_id)
        metrics = (
            {f"result__{name}": post.metrics[name] for name in P001_RESULT_NAMES}
            if post is not None and post.status == "success"
            else {}
        )
        result_rows.append(
            {
                "design_id": design["design_id"],
                "case_id": case_id,
                "input_row_number": design["input_row_number"],
                **{field: design[field] for field in design_fields[3:]},
                **condition_values,
                **status,
                **metrics,
            }
        )

    output_dir = root / "cfd" / "post"
    case_status_path = output_dir / "case_status.csv"
    full_results_path = output_dir / "generated_design_results_full.csv"
    simple_results_path = output_dir / "generated_design_results_simple.csv"
    _write_csv(
        case_status_path,
        ("case_id", "design_id", *STATUS_FIELDS),
        status_rows,
    )
    prefix_fields = (
        "design_id",
        "case_id",
        "input_row_number",
        *design_fields[3:],
        *CFX_RESULT_FIELDS,
        *STATUS_FIELDS,
    )
    _write_csv(
        full_results_path,
        (*prefix_fields, *(f"result__{name}" for name in P001_RESULT_NAMES)),
        result_rows,
    )
    _write_csv(
        simple_results_path,
        (*prefix_fields, *(f"result__{name}" for name in CORE_RESULT_NAMES)),
        result_rows,
    )
    return PipelineResults(
        case_status_path=case_status_path,
        full_results_path=full_results_path,
        simple_results_path=simple_results_path,
    )


def _case_status(
    geometry: dict[str, str] | None,
    mesh: Any,
    cfx: Any,
    solver: Any,
    postprocess: Any,
) -> dict[str, Any]:
    geometry_status = _normalize_status(geometry.get("status") if geometry else None)
    mesh_status = _normalize_status(mesh.status if mesh is not None else None)
    cfx_status = _normalize_status(cfx.status if cfx is not None else None)
    solver_status = _normalize_status(solver.status if solver is not None else None)
    postprocess_status = _normalize_status(
        postprocess.status if postprocess is not None else None
    )
    if geometry_status != "success":
        final_status = _failure(
            "geometry",
            (geometry or {}).get("error") or "geometry did not complete",
        )
    elif mesh_status != "success":
        final_status = _failure("mesh", "mesh generation did not complete")
    elif cfx_status != "success":
        final_status = _failure("cfx_pre", "CFX-Pre did not produce a definition")
    elif solver_status != "success":
        final_status = _failure(
            "solver",
            (solver.error if solver is not None else "") or "Solver did not complete",
        )
    elif postprocess_status != "success":
        final_status = _failure(
            "postprocess",
            (postprocess.error if postprocess is not None else "")
            or "CFD-Post did not complete",
        )
    else:
        final_status = {
            "pipeline_status": "success",
            "final_stage": "postprocess",
            "failure_reason": "",
        }
    return {
        "geometry_stage_status": geometry_status,
        "mesh_stage_status": mesh_status,
        "cfx_pre_stage_status": cfx_status,
        "solver_stage_status": solver_status,
        "solver_attempt_id": solver.attempt_id if solver is not None else "",
        "solver_exit_code": (
            solver.exit_code
            if solver is not None and solver.exit_code is not None
            else ""
        ),
        "solver_convergence": solver.convergence if solver is not None else "",
        "solver_quality": solver.quality if solver is not None else "",
        "result_path": solver.result_path if solver is not None else "",
        "output_path": solver.output_path if solver is not None else "",
        "postprocess_stage_status": postprocess_status,
        "postprocess_warning": postprocess.warning if postprocess is not None else "",
        "postprocess_error": postprocess.error if postprocess is not None else "",
        **final_status,
    }


def _normalize_status(raw: str | None) -> str:
    if raw in {"success", "completed"}:
        return "success"
    if raw == "failed":
        return "failed"
    if raw == "stopped":
        return "stopped"
    if raw in {"pending", "running"}:
        return raw
    return "not_run"


def _failure(stage: str, reason: str) -> dict[str, str]:
    return {
        "pipeline_status": "failed",
        "final_stage": stage,
        "failure_reason": reason,
    }


def _optional_mesh_cases(root: Path) -> dict[str, Any]:
    path = root / "cfd" / "mesh" / "mesh_stage_manifest.json"
    if not path.is_file():
        return {}
    manifest = load_mesh_stage_manifest(path)
    return {summary.case_id: summary for summary in manifest.cases}


def _optional_cfx_cases(root: Path) -> tuple[Any | None, dict[str, Any]]:
    path = root / "cfd" / "mesh" / "cfx" / "cfx_stage_manifest.json"
    if not path.is_file():
        return None, {}
    manifest = load_cfx_stage_manifest(path)
    return manifest, {summary.case_id: summary for summary in manifest.conditions}


def _resolved_cfx_condition(root: Path, manifest: Any | None) -> dict[str, Any]:
    empty = {field: "" for field in CFX_RESULT_FIELDS}
    if manifest is None:
        return empty
    completed = next(
        (item for item in manifest.conditions if item.status == "completed"),
        None,
    )
    if completed is None or completed.condition_manifest_path is None:
        return empty
    condition_manifest = _read_json(root / completed.condition_manifest_path)
    attempt_id = condition_manifest.get("successful_attempt_id")
    attempt = next(
        (
            item
            for item in condition_manifest.get("attempts", ())
            if item.get("attempt_id") == attempt_id
        ),
        None,
    )
    if attempt is None:
        raise ValueError("completed CFX-Pre case has no successful attempt evidence")
    pre_manifest = _read_json(root / str(attempt["manifest_path"]))
    fields = pre_manifest.get("operating_condition", {}).get("fields", {})
    source_names = tuple(field.removeprefix("cfx__") for field in CFX_RESULT_FIELDS)
    if set(fields) != set(source_names):
        raise ValueError("resolved CFX operating-condition fields are incomplete")
    return {
        result_field: float(fields[source_name]["final_si_value"])
        for result_field, source_name in zip(
            CFX_RESULT_FIELDS,
            source_names,
            strict=True,
        )
    }


def _read_csv(path: Path) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = tuple(reader.fieldnames or ())
        rows = list(reader)
    if not fields or any(None in row for row in rows):
        raise ValueError(f"malformed CSV table: {path}")
    return fields, rows


def _optional_csv_by_case(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    _fields, rows = _read_csv(path)
    return _unique(rows, "case_id", path.name)


def _unique(
    rows: list[dict[str, str]],
    key: str,
    label: str,
) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for row in rows:
        value = row.get(key, "")
        if not value or value in result:
            raise ValueError(f"{label} has missing or duplicate {key}: {value!r}")
        result[value] = row
    return result


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload


def _write_csv(
    path: Path,
    fields: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> None:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows({field: row.get(field, "") for field in fields} for row in rows)
    atomic_write_text(path, stream.getvalue())


__all__ = [
    "CFX_RESULT_FIELDS",
    "CORE_RESULT_NAMES",
    "P001_RESULT_NAMES",
    "PipelineResults",
    "STATUS_FIELDS",
    "TURBINE_CONDITION_STATUS_FIELDS",
    "TurbineConditionOutputs",
    "composite_condition_acceptance",
    "publish_turbine_condition_results",
    "publish_pipeline_results",
]
