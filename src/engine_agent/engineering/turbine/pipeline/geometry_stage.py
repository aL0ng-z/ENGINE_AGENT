"""Validate design rows and build quality-gated WP100 GeomTurbo cases."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile

from engine_agent.engineering.turbine.config import PipelineSettings
from engine_agent.engineering.turbine.context import RunContext
from engine_agent.engineering.turbine.geometry3d import (
    Blade2DCaseSection,
    GeometryCaseRequest,
    run_geometry_cases,
)
from engine_agent.engineering.turbine.log import RunLogger
from engine_agent.engineering.turbine.parameterization_profile_design.blade_2d_unit import (
    TurbineBlade2DUnit,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.parameter_updates import (
    apply_parameter_updates_preserving_shape,
)
from engine_agent.engineering.turbine.quality import ProfileQuality2DSettings, evaluate_profile_quality_2d

from .baseline import BaselinePackage, load_baseline_package
from .contracts import (
    DesignParameterContract,
    DesignRecord,
    DesignTable,
    GeometryStageResult,
)
from .input_table import (
    load_design_parameter_contract,
    load_design_table,
    section_parameter_values,
)
from .io import atomic_write_json, atomic_write_text
from .resources import ResourceBundle, load_resource_bundle

_MANIFEST_NAME = "geometry_stage_manifest.json"


def run_geometry_stage(
    design_table: str | Path,
    run_dir: str | Path,
    *,
    settings: PipelineSettings | None = None,
    resources: ResourceBundle | None = None,
    run_id: str | None = None,
    quality_settings: ProfileQuality2DSettings | None = None,
) -> GeometryStageResult:
    """Validate every input row, then create isolated geometry case directories."""

    runtime_settings = settings or PipelineSettings()
    context = RunContext.resolve(
        run_dir,
        settings=runtime_settings,
        run_id=run_id,
    )
    logger = RunLogger(context)
    with logger.timed_stage("geometry") as outcome:
        result = _run_geometry_stage(
            Path(design_table).expanduser().resolve(),
            context,
            resources or load_resource_bundle(settings=runtime_settings),
            quality_settings or ProfileQuality2DSettings(),
        )
        outcome.status = (
            "completed"
            if len(result.downstream_case_ids) == len(result.case_ids)
            else "partial"
        )
        return result


def _run_geometry_stage(
    source_table: Path,
    context: RunContext,
    bundle: ResourceBundle,
    quality_settings: ProfileQuality2DSettings,
) -> GeometryStageResult:
    contract = load_design_parameter_contract(bundle.design_parameter_contract)
    table = load_design_table(source_table, contract, run_id=context.run_id)
    baseline = load_baseline_package(bundle.baseline_package)
    _validate_baseline_contract(baseline, contract)
    quality_payload = quality_settings.model_dump(mode="json")
    manifest_path = context.geometry_dir / _MANIFEST_NAME
    frozen_name = "design_table" + source_table.suffix.lower()
    frozen_table = context.geometry_input_dir / frozen_name

    if manifest_path.is_file():
        payload = _read_manifest(manifest_path)
        if payload.get("run_id") != context.run_id:
            raise ValueError("existing geometry run belongs to a different run_id")
        if payload.get("resource_profile_id") != bundle.profile_id:
            raise ValueError("resource profile differs from this run's frozen profile")
        if payload.get("design_parameter_contract_id") != contract.contract_id:
            raise ValueError("design parameter contract differs from this run")
        if payload.get("baseline_package_id") != baseline.package_id:
            raise ValueError("baseline package differs from this run")
        if payload.get("quality_settings") != quality_payload:
            raise ValueError("quality settings differ from this run's frozen settings")
        if (
            not frozen_table.is_file()
            or frozen_table.read_bytes() != source_table.read_bytes()
        ):
            raise ValueError("design table differs from this run's frozen input")
        frozen_contract = context.geometry_input_dir / "design_parameter_contract.json"
        if (
            not frozen_contract.is_file()
            or frozen_contract.read_bytes()
            != bundle.design_parameter_contract.read_bytes()
        ):
            raise ValueError("design parameter contract differs from its frozen input")
        case_ids = tuple(str(value) for value in payload["case_ids"])
        downstream_case_ids = tuple(
            str(value) for value in payload["downstream_case_ids"]
        )
        _validate_reusable_geometry(context, case_ids, downstream_case_ids)
        return GeometryStageResult(
            run_root=context.root,
            manifest_path=manifest_path,
            case_ids=case_ids,
            downstream_case_ids=downstream_case_ids,
        )

    _freeze_file(source_table, frozen_table)
    _freeze_file(
        bundle.design_parameter_contract,
        context.geometry_input_dir / "design_parameter_contract.json",
    )
    case_rows: list[dict[str, object]] = []
    downstream: list[str] = []
    flat_layout = len(table.records) == 1
    for record in table.records:
        result = _build_case(
            context,
            record,
            table,
            baseline,
            quality_settings,
            flat_layout=flat_layout,
        )
        case_rows.append(result)
        if result["status"] == "success":
            downstream.append(record.case_id)
    _write_case_mapping(context.geometry_dir, table)
    _write_design_parameters(context.geometry_dir, table)
    _write_rows(
        context.geometry_dir / "geometry_cases.csv",
        ("case_id", "design_id", "status", "failed_stage", "error", "geomturbo_path"),
        case_rows,
    )
    status = "completed" if len(downstream) == len(table.records) else "partial"
    atomic_write_json(
        manifest_path,
        {
            "schema_version": "wp100_geometry_stage_v1",
            "run_id": context.run_id,
            "status": status,
            "resource_profile_id": bundle.profile_id,
            "design_parameter_contract_id": contract.contract_id,
            "baseline_package_id": baseline.package_id,
            "quality_settings": quality_payload,
            "input_table": f"geometry/input/{frozen_name}",
            "input_sheet": table.source_sheet,
            "input_row_count": len(table.records),
            "success_count": len(downstream),
            "failed_count": len(table.records) - len(downstream),
            "case_ids": [record.case_id for record in table.records],
            "downstream_case_ids": downstream,
            "case_mapping": "geometry/case_mapping.csv",
            "design_parameters": "geometry/design_parameters.csv",
            "case_table": "geometry/geometry_cases.csv",
            "cases_root": "geometry",
        },
    )
    return GeometryStageResult(
        run_root=context.root,
        manifest_path=manifest_path,
        case_ids=tuple(record.case_id for record in table.records),
        downstream_case_ids=tuple(downstream),
    )


def _build_case(
    context: RunContext,
    record: DesignRecord,
    table: DesignTable,
    baseline: BaselinePackage,
    quality_settings: ProfileQuality2DSettings,
    *,
    flat_layout: bool,
) -> dict[str, object]:
    quality_reports = []
    sections_by_cascade: dict[int, list[Blade2DCaseSection]] = {0: [], 1: []}
    failed_stage = ""
    error = ""
    output_dir = (
        context.geometry_dir
        if flat_layout
        else context.case(record.case_id).geometry_dir
    )
    try:
        with tempfile.TemporaryDirectory(
            prefix=f".{record.case_id}.",
            dir=context.root,
        ) as temporary:
            temporary_root = Path(temporary)
            for cascade_index in (0, 1):
                for section_index in (0, 1, 2):
                    baseline_design = baseline.designs_2d[
                        (cascade_index, section_index)
                    ]
                    unit = TurbineBlade2DUnit(
                        baseline_design.model_copy(deep=True),
                        cascade_idx=cascade_index,
                        section_idx=section_index,
                        prj_path=temporary_root,
                        working_path="turbine_blade_2D",
                    )
                    updates: dict[str, object] = section_parameter_values(
                        record,
                        table.contract,
                        cascade_index,
                        section_index,
                    )
                    updates.update(
                        throat_input_mode="throat_pitch_ratio",
                        throat_mode="locked",
                    )
                    preserve = (
                        baseline.shape_generation_modes[(cascade_index, section_index)]
                        == "preserve_edited_residuals"
                    )
                    design = apply_parameter_updates_preserving_shape(
                        unit,
                        baseline_design.model_copy(deep=True),
                        updates,
                        preserve_shape=preserve,
                    )
                    unit.save_data()
                    points = unit.read_points()
                    report = evaluate_profile_quality_2d(
                        design,
                        points,
                        quality_settings,
                        cascade_index=cascade_index,
                        section_index=section_index,
                    )
                    quality_reports.append(report)
                    sections_by_cascade[cascade_index].append(
                        Blade2DCaseSection(design=design, points=points)
                    )
        quality_path = output_dir / "quality_2d.json"
        atomic_write_json(
            quality_path,
            {
                "schema_version": "wp100_quality_2d_v1",
                "case_id": record.case_id,
                "quality_settings": quality_settings.model_dump(mode="json"),
                "status": (
                    "passed"
                    if all(report.status == "passed" for report in quality_reports)
                    else "failed"
                ),
                "sections": [
                    report.model_dump(mode="json") for report in quality_reports
                ],
            },
        )
        if any(report.status != "passed" for report in quality_reports):
            failed_stage = "quality_2d"
            error = "one or more mandatory two-dimensional quality checks failed"
        else:
            request = GeometryCaseRequest(
                case_id=record.case_id,
                baseline_id=baseline.package_id,
                parameter_version=table.contract.contract_id,
                parameter_values={
                    "design_id": record.design_id,
                    **record.parameter_values,
                    **record.trace_values,
                },
                sections_by_cascade=sections_by_cascade,
                output_dir=output_dir,
                writer_mode="template_preserving",
                tip_gap_by_cascade={
                    cascade_index: design.resolved_tip_gap_spec()
                    for cascade_index, design in baseline.designs_3d.items()
                },
                channel_geometry=baseline.channel,
                design_3d_by_cascade=baseline.designs_3d,
            )
            geometry = run_geometry_cases(baseline.geomturbo, (request,))[0]
            if geometry.status != "success":
                failed_stage = geometry.failed_stage or "geometry"
                error = geometry.error or "geometry generation failed"
    except Exception as exc:
        failed_stage = failed_stage or "geometry2d"
        error = f"{type(exc).__name__}: {exc}"
    status = "failed" if failed_stage else "success"
    return {
        "case_id": record.case_id,
        "design_id": record.design_id,
        "status": status,
        "failed_stage": failed_stage,
        "error": error,
        "geomturbo_path": (
            (
                f"geometry/{record.case_id}.geomTurbo"
                if flat_layout
                else f"geometry/{record.case_id}/{record.case_id}.geomTurbo"
            )
            if status == "success"
            else ""
        ),
    }


def _validate_baseline_contract(
    baseline: BaselinePackage,
    contract: DesignParameterContract,
) -> None:
    modes = {
        (section.cascade_index, section.section_index): section.shape_generation_mode
        for section in contract.sections
    }
    if modes != baseline.shape_generation_modes:
        raise ValueError(
            "design parameter contract and baseline use different shape policies"
        )


def _write_case_mapping(run_root: Path, table: DesignTable) -> None:
    _write_rows(
        run_root / "case_mapping.csv",
        ("case_id", "design_id", "input_row_number"),
        [
            {
                "case_id": record.case_id,
                "design_id": record.design_id,
                "input_row_number": record.input_row_number,
            }
            for record in table.records
        ],
    )


def _write_design_parameters(run_root: Path, table: DesignTable) -> None:
    trace_columns = tuple(
        column
        for column in table.contract.optional_trace_columns
        if any(column in record.trace_values for record in table.records)
    )
    fields = (
        "case_id",
        "design_id",
        "input_row_number",
        *table.contract.independent_columns,
        *trace_columns,
    )
    _write_rows(
        run_root / "design_parameters.csv",
        fields,
        [
            {
                "case_id": record.case_id,
                "design_id": record.design_id,
                "input_row_number": record.input_row_number,
                **record.parameter_values,
                **record.trace_values,
            }
            for record in table.records
        ],
    )


def _write_rows(
    path: Path,
    fields: tuple[str, ...],
    rows: list[dict[str, object]],
) -> None:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    atomic_write_text(path, stream.getvalue())


def _freeze_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        if target.read_bytes() != source.read_bytes():
            raise ValueError(f"frozen input differs: {target.name}")
        return
    temporary = target.with_name(f".{target.name}.tmp")
    shutil.copy2(source, temporary)
    temporary.replace(target)


def _validate_reusable_geometry(
    context: RunContext,
    case_ids: tuple[str, ...],
    downstream_case_ids: tuple[str, ...],
) -> None:
    if not case_ids or len(set(case_ids)) != len(case_ids):
        raise ValueError("geometry manifest case IDs must be nonempty and unique")
    if len(set(downstream_case_ids)) != len(downstream_case_ids) or not set(
        downstream_case_ids
    ).issubset(case_ids):
        raise ValueError("geometry manifest downstream case IDs are invalid")
    for table_name in ("case_mapping.csv", "design_parameters.csv"):
        table_path = context.geometry_dir / table_name
        if not table_path.is_file() or table_path.stat().st_size <= 0:
            raise ValueError(
                f"reusable geometry table is missing or empty: {table_name}"
            )

    case_table = context.geometry_dir / "geometry_cases.csv"
    if not case_table.is_file() or case_table.stat().st_size <= 0:
        raise ValueError("reusable geometry case table is missing or empty")
    with case_table.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if tuple(str(row.get("case_id", "")) for row in rows) != case_ids:
        raise ValueError("geometry case table differs from the stage manifest")
    successful = tuple(
        str(row["case_id"]) for row in rows if row.get("status") == "success"
    )
    if successful != downstream_case_ids:
        raise ValueError("geometry success cases differ from the stage manifest")

    for row in rows:
        if row.get("status") != "success":
            continue
        case_id = str(row["case_id"])
        relative = str(row.get("geomturbo_path", ""))
        parts = PurePosixPath(relative).parts
        geomturbo = context.root.joinpath(*parts).resolve()
        expected = (
            context.geometry_dir / f"{case_id}.geomTurbo"
            if len(case_ids) == 1
            else context.case(case_id).geometry_dir / f"{case_id}.geomTurbo"
        ).resolve()
        if (
            geomturbo != expected
            or not geomturbo.is_file()
            or geomturbo.stat().st_size <= 0
        ):
            raise ValueError(f"reusable GeomTurbo evidence is invalid: {case_id}")
        for evidence_name in ("quality_2d.json", "geometry_case_manifest.json"):
            evidence = expected.parent / evidence_name
            if not evidence.is_file() or evidence.stat().st_size <= 0:
                raise ValueError(
                    f"reusable geometry evidence is missing: {case_id}/{evidence_name}"
                )


def _read_manifest(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != "wp100_geometry_stage_v1"
    ):
        raise ValueError("unsupported geometry stage manifest")
    return payload
