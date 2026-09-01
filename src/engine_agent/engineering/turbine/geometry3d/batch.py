"""Synchronous, UI-free geometry case service for future DoE orchestration."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Literal, Mapping, Sequence

import numpy as np

from engine_agent.engineering.turbine.data.channel_geometry import (
    ChannelGeometryV2,
    compare_channel_geometry_to_geomturbo,
)
from engine_agent.engineering.turbine.data.schemas import TipGapSpec

from engine_agent.engineering.turbine.parameterization_profile_design.schems import (
    Blade2DPointsFilepath,
    DesignInput2D,
    Points2D,
)
from engine_agent.engineering.turbine.profile_reverse_parameterization.blade_reader import (
    read_geomturbo_project,
)

from .channel_builder import build_channel_blade_row
from .contracts import Blade3DSectionsData, DesignInput3D
from .geomturbo_writer import (
    GeomTurboBaseline,
    WriterMode,
    resolve_tip_gaps,
    write_geomturbo,
)
from .locked_builder import build_locked_blade_row
from .output_paths import validate_3d_output_path
from .section_io import write_blade_sections_dat, write_sections_json


@dataclass(frozen=True)
class Blade2DCaseSection:
    """One independent 2D design state and its already-generated formal points."""

    design: DesignInput2D
    points: Points2D
    editor_state: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class GeometryCaseRequest:
    """All immutable inputs and the exclusive output directory for one case."""

    case_id: str
    baseline_id: str
    parameter_version: str
    parameter_values: Mapping[str, float | int | str | bool | None]
    sections_by_cascade: Mapping[int, Sequence[Blade2DCaseSection]]
    output_dir: Path
    writer_mode: WriterMode = "template_preserving"
    parameter_deltas: Mapping[str, float | int | str | bool | None] = field(
        default_factory=dict
    )
    tip_gap_by_cascade: Mapping[int, TipGapSpec] = field(default_factory=dict)
    channel_geometry: ChannelGeometryV2 | None = None
    design_3d_by_cascade: Mapping[int, DesignInput3D] = field(default_factory=dict)


@dataclass(frozen=True)
class GeometryCaseResult:
    """Case-local result; failures are returned rather than aborting the batch."""

    case_id: str
    status: Literal["success", "failed"]
    output_dir: Path
    manifest_path: Path | None
    geomturbo_path: Path | None = None
    failed_stage: str | None = None
    error: str | None = None


def run_geometry_cases(
    baseline: GeomTurboBaseline,
    requests: Sequence[GeometryCaseRequest],
) -> list[GeometryCaseResult]:
    """Run cases serially with shared read-only baseline and isolated failures."""

    _validate_batch_requests(requests)
    return [_run_geometry_case(baseline, request) for request in requests]


def _validate_batch_requests(requests: Sequence[GeometryCaseRequest]) -> None:
    case_ids = [request.case_id for request in requests]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("geometry case IDs must be unique")
    resolved_outputs = [
        validate_3d_output_path(request.output_dir) for request in requests
    ]
    if len(resolved_outputs) != len(set(resolved_outputs)):
        raise ValueError("geometry case output directories must be unique")
    for request in requests:
        if request.channel_geometry is not None:
            expected = set(request.sections_by_cascade)
            if set(request.design_3d_by_cascade) != expected:
                raise ValueError(
                    "project-channel cases require one DesignInput3D per cascade"
                )


def _run_geometry_case(
    baseline: GeomTurboBaseline,
    request: GeometryCaseRequest,
) -> GeometryCaseResult:
    output_dir = request.output_dir
    manifest_path = output_dir / "geometry_case_manifest.json"
    stage = "input"
    deviation: Mapping[str, float | None] = {"max_abs_2d_m": None}
    geomturbo_path: Path | None = None
    channel_reopen_comparison: Mapping[str, bool] | None = None
    stages = {
        "geometry2d": "not_started",
        "geometry3d": "not_started",
        "geomturbo": "not_started",
    }
    try:
        deviation = _baseline_deviation(baseline, request)
        stage = "geometry2d"
        _write_formal_2d_files(request)
        stages[stage] = "success"
        stage = "geometry3d"
        sections_by_cascade = _build_and_write_3d(baseline, request)
        stages[stage] = "success"
        stage = "geomturbo"
        geomturbo_path = output_dir / f"{request.case_id}.geomTurbo"
        write_geomturbo(
            baseline,
            sections_by_cascade,
            geomturbo_path,
            mode=request.writer_mode,
            tip_gap_by_cascade=request.tip_gap_by_cascade or None,
            channel_geometry=request.channel_geometry,
            writer_manifest_path=(
                output_dir / f"{request.case_id}.writer_manifest.json"
                if request.channel_geometry is not None
                else None
            ),
        )
        reopened = read_geomturbo_project(
            geomturbo_path,
            calculate_source_sha256=False,
        )
        if request.channel_geometry is not None:
            comparison = compare_channel_geometry_to_geomturbo(
                request.channel_geometry,
                reopened,
            )
            channel_reopen_comparison = comparison.to_geometry_manifest()
            if not comparison.boundaries_match:
                raise ValueError(
                    "generated geomTurbo changed the frozen hub/shroud channel"
                )
            deviation = {**deviation, "channel_max_abs_m": 0.0}
        stages[stage] = "success"
    except Exception as exc:
        if stage in stages:
            stages[stage] = "failed"
        manifest = _manifest_payload(
            request,
            baseline,
            status="failed",
            deviation=deviation,
            stages=stages,
            channel_reopen_comparison=channel_reopen_comparison,
            failed_stage=stage,
            error=f"{type(exc).__name__}: {exc}",
        )
        try:
            _write_json(manifest_path, manifest)
        except Exception as manifest_exc:
            return GeometryCaseResult(
                case_id=request.case_id,
                status="failed",
                output_dir=output_dir,
                manifest_path=None,
                failed_stage=stage,
                error=(
                    f"{manifest['error']}; manifest write failed: "
                    f"{type(manifest_exc).__name__}: {manifest_exc}"
                ),
            )
        return GeometryCaseResult(
            case_id=request.case_id,
            status="failed",
            output_dir=output_dir,
            manifest_path=manifest_path,
            failed_stage=stage,
            error=manifest["error"],
        )

    manifest = _manifest_payload(
        request,
        baseline,
        status="success",
        deviation=deviation,
        stages=stages,
        channel_reopen_comparison=channel_reopen_comparison,
        failed_stage=None,
        error=None,
    )
    try:
        _write_json(manifest_path, manifest)
    except Exception as exc:
        return GeometryCaseResult(
            case_id=request.case_id,
            status="failed",
            output_dir=output_dir,
            manifest_path=None,
            failed_stage="manifest",
            error=f"manifest write failed: {type(exc).__name__}: {exc}",
        )
    return GeometryCaseResult(
        case_id=request.case_id,
        status="success",
        output_dir=output_dir,
        manifest_path=manifest_path,
        geomturbo_path=geomturbo_path,
    )


def _write_formal_2d_files(request: GeometryCaseRequest) -> None:
    for cascade_idx, sections in request.sections_by_cascade.items():
        for section_idx, case_section in enumerate(sections):
            directory = (
                request.output_dir
                / "turbine_blade_2D"
                / f"cascade_{cascade_idx}"
                / f"section_{section_idx}"
            )
            design = case_section.design.model_copy(deep=True)
            points = case_section.points.model_copy(deep=True)
            _write_text(
                directory / "DesignInput2D.json",
                design.model_dump_json(indent=2) + "\n",
            )
            _write_text(
                directory / "Points2D.json",
                points.model_dump_json(indent=2) + "\n",
            )
            filepath = Blade2DPointsFilepath(
                points_suction="points_suction.txt",
                points_pressure="points_pressure.txt",
            )
            _write_text(
                directory / "Blade2DPointsFilepath.json",
                filepath.model_dump_json(indent=2) + "\n",
            )
            _write_json(
                directory / "EditorState2D.json",
                dict(case_section.editor_state or {}),
            )
            _write_points(directory / "points_suction.txt", points.suction_points)
            _write_points(directory / "points_pressure.txt", points.pressure_points)


def _build_and_write_3d(
    baseline: GeomTurboBaseline,
    request: GeometryCaseRequest,
) -> dict[int, Blade3DSectionsData]:
    expected_rows = set(range(len(baseline.project.cascades)))
    actual_rows = set(request.sections_by_cascade)
    if actual_rows != expected_rows:
        raise ValueError(
            f"case must provide cascades {sorted(expected_rows)}; got {sorted(actual_rows)}"
        )
    results: dict[int, Blade3DSectionsData] = {}
    for cascade_idx in sorted(actual_rows):
        profiles = [
            section.points.model_copy(deep=True)
            for section in request.sections_by_cascade[cascade_idx]
        ]
        directory = request.output_dir / "turbine_3D" / f"cascade_{cascade_idx}"
        if request.channel_geometry is not None:
            design = request.design_3d_by_cascade[cascade_idx]
            data = build_channel_blade_row(
                request.channel_geometry,
                cascade_idx,
                design,
                profiles,
            )
            _write_text(
                directory / "DesignInput3D.json",
                design.model_dump_json(indent=2) + "\n",
            )
        else:
            data = build_locked_blade_row(baseline.project, cascade_idx, profiles)
        write_sections_json(data, directory / "Blade3DSectionsData.json")
        write_blade_sections_dat(data, directory / "blade_sections.dat")
        results[cascade_idx] = data
    return results


def _baseline_deviation(
    baseline: GeomTurboBaseline,
    request: GeometryCaseRequest,
) -> dict[str, float | None]:
    maximum = 0.0
    for cascade_idx, sections in request.sections_by_cascade.items():
        if cascade_idx >= len(baseline.project.cascades):
            return {"max_abs_2d_m": None}
        source_sections = baseline.project.cascades[cascade_idx].sections
        if len(sections) != len(source_sections):
            return {"max_abs_2d_m": None}
        for case_section, source in zip(sections, source_sections, strict=True):
            origin = np.asarray(source.suction_points[0][:2], dtype=float)
            for side_name, source_name in (
                ("suction_points", "suction_points"),
                ("pressure_points", "pressure_points"),
            ):
                actual = np.asarray(getattr(case_section.points, side_name), dtype=float)
                expected = np.asarray(getattr(source, source_name), dtype=float)[:, :2] - origin
                if actual.shape != expected.shape:
                    return {"max_abs_2d_m": None}
                maximum = max(maximum, float(np.max(np.abs(actual - expected))))
    return {"max_abs_2d_m": maximum}


def _manifest_payload(
    request: GeometryCaseRequest,
    baseline: GeomTurboBaseline,
    *,
    status: str,
    deviation: Mapping[str, float | None],
    stages: Mapping[str, str],
    channel_reopen_comparison: Mapping[str, bool] | None,
    failed_stage: str | None,
    error: str | None,
) -> dict[str, Any]:
    return {
        "schema_version": "geometry_case_manifest_v4",
        "case_id": request.case_id,
        "baseline_id": request.baseline_id,
        "parameter_version": request.parameter_version,
        "parameter_values": dict(request.parameter_values),
        "parameter_deltas": dict(request.parameter_deltas),
        "writer_mode": request.writer_mode,
        "tip_gap": {
            str(cascade_idx): resolution.model_dump()
            for cascade_idx, resolution in resolve_tip_gaps(
                baseline.project,
                request.sections_by_cascade,
                mode=request.writer_mode,
                tip_gap_by_cascade=request.tip_gap_by_cascade or None,
            ).items()
        },
        "channel_reopen_comparison": (
            dict(channel_reopen_comparison)
            if channel_reopen_comparison is not None
            else None
        ),
        "stages": dict(stages),
        "baseline_deviation": dict(deviation),
        "status": status,
        "failed_stage": failed_stage,
        "error": error,
    }


def _write_points(path: Path, points) -> None:
    array = np.asarray(points, dtype=float)
    content = "".join(
        " ".join(f"{value:.15e}" for value in point) + "\n" for point in array
    )
    _write_text(path, content)


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary.write(content)
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
