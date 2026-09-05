"""Unified template-preserving and reference-style geomTurbo writer."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile
from typing import Literal, Mapping

import numpy as np

from engine_agent.engineering.turbine.data.channel_geometry import (
    ChannelGeometryComparison,
    ChannelGeometryV2,
    compare_channel_geometry_to_geomturbo,
)
from engine_agent.engineering.turbine.data.schemas import (
    BladeCascade,
    ChannelCurve,
    GeomTurboProject,
    TipGapSpec,
    TipGapValues,
)
from engine_agent.engineering.turbine.profile_reverse_parameterization.blade_reader import (
    read_geomturbo_project,
)

from .contracts import Blade3DSectionsData
from .output_paths import validate_3d_output_path


WriterMode = Literal["template_preserving", "reference_render"]


@dataclass(frozen=True)
class GeomTurboBaseline:
    """A source template parsed once and reused read-only across writer calls."""

    source_path: Path
    source_text: str
    newline: str
    project: GeomTurboProject

@dataclass(frozen=True)
class TipGapResolution:
    """Source, requested, and effective tip-gap state for one cascade."""

    source: TipGapValues | None
    requested: TipGapSpec
    effective: TipGapValues | None

    def model_dump(self) -> dict[str, object]:
        return {
            "source": None if self.source is None else self.source.model_dump(),
            "requested": self.requested.model_dump(),
            "effective": None if self.effective is None else self.effective.model_dump(),
        }


def prepare_geomturbo_baseline(
    path: str | Path,
    *,
    calculate_source_sha256: bool = True,
) -> GeomTurboBaseline:
    """Read source text without newline conversion and parse its SI project once."""

    source = Path(path).resolve()
    with source.open("r", encoding="utf-8", errors="strict", newline="") as handle:
        text = handle.read()
    newline = "\r\n" if "\r\n" in text else "\n"
    return GeomTurboBaseline(
        source_path=source,
        source_text=text,
        newline=newline,
        project=read_geomturbo_project(
            source,
            calculate_source_sha256=calculate_source_sha256,
        ),
    )


def write_geomturbo(
    baseline: GeomTurboBaseline,
    sections_by_cascade: Mapping[int, Blade3DSectionsData],
    output_path: str | Path,
    *,
    mode: WriterMode = "template_preserving",
    tip_gap_by_cascade: Mapping[int, TipGapSpec | Mapping[str, object]] | None = None,
    tip_clearance_by_cascade: Mapping[int, float] | None = None,
    channel_geometry: ChannelGeometryV2 | None = None,
    writer_manifest_path: str | Path | None = None,
) -> Path:
    """Write project geometry while retaining template metadata and unknown blocks."""

    if mode not in {"template_preserving", "reference_render"}:
        raise ValueError(f"unsupported writer mode: {mode}")
    target = validate_3d_output_path(
        output_path,
        source_geomturbo=baseline.source_path,
    )
    manifest_target = (
        validate_3d_output_path(
            writer_manifest_path,
            source_geomturbo=baseline.source_path,
        )
        if writer_manifest_path is not None
        else None
    )
    if manifest_target == target:
        raise ValueError("writer manifest path must differ from geomTurbo output path")
    _validate_targets(baseline.project, sections_by_cascade)
    comparison = (
        compare_channel_geometry_to_geomturbo(
            channel_geometry,
            baseline.project,
        )
        if channel_geometry is not None
        else None
    )
    tip_gaps = resolve_tip_gaps(
        baseline.project,
        sections_by_cascade,
        mode=mode,
        tip_gap_by_cascade=tip_gap_by_cascade,
        tip_clearance_by_cascade=tip_clearance_by_cascade,
    )
    if mode == "template_preserving":
        content = _render_template(
            baseline,
            sections_by_cascade,
            tip_gaps,
            channel_geometry=channel_geometry,
        )
    else:
        render_project = baseline.project
        if channel_geometry is not None:
            render_project = baseline.project.model_copy(
                update={
                    "channel_curves": {
                        "hub": ChannelCurve(
                            name="hub",
                            points=[list(point) for point in channel_geometry.hub_points],
                        ),
                        "shroud": ChannelCurve(
                            name="shroud",
                            points=[
                                list(point) for point in channel_geometry.shroud_points
                            ],
                        ),
                    }
                },
                deep=True,
            )
        content = _render_reference(render_project, sections_by_cascade, tip_gaps)
    _write_validated_output(
        target,
        content,
        baseline=baseline,
        sections_by_cascade=sections_by_cascade,
        channel_geometry=channel_geometry,
    )
    if manifest_target is not None:
        _write_writer_manifest(
            manifest_target,
            baseline=baseline,
            output_path=target,
            mode=mode,
            channel_geometry=channel_geometry,
            comparison=comparison,
        )
    return target


def _write_writer_manifest(
    path: Path,
    *,
    baseline: GeomTurboBaseline,
    output_path: Path,
    mode: WriterMode,
    channel_geometry: ChannelGeometryV2 | None,
    comparison: ChannelGeometryComparison | None,
) -> None:
    payload = {
        "schema_version": "geomturbo_writer_manifest_v4",
        "writer_mode": mode,
        "source_geomturbo": baseline.source_path.name,
        "channel_comparison": (
            comparison.to_geometry_manifest() if comparison is not None else None
        ),
        "effective_channel_source": (
            "project_channel_geometry"
            if channel_geometry is not None
            else "geomturbo_template"
        ),
        "output_geomturbo": output_path.name,
    }
    _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def resolve_tip_gaps(
    project: GeomTurboProject,
    cascade_indices: Mapping[int, object] | list[int] | tuple[int, ...],
    *,
    mode: WriterMode,
    tip_gap_by_cascade: Mapping[int, TipGapSpec | Mapping[str, object]] | None = None,
    tip_clearance_by_cascade: Mapping[int, float] | None = None,
) -> dict[int, TipGapResolution]:
    """Resolve new requests while retaining the legacy scalar writer contract."""

    if tip_gap_by_cascade is not None and tip_clearance_by_cascade is not None:
        raise ValueError("tip_gap_by_cascade and tip_clearance_by_cascade are mutually exclusive")
    requested_indices = list(cascade_indices)
    for values in (tip_gap_by_cascade or {}, tip_clearance_by_cascade or {}):
        for cascade_idx in values:
            if cascade_idx < 0 or cascade_idx >= len(project.cascades):
                raise ValueError(f"tip gap cascade {cascade_idx} does not exist")

    resolved: dict[int, TipGapResolution] = {}
    for cascade_idx in requested_indices:
        source = project.cascades[cascade_idx].tip_gap
        if tip_gap_by_cascade is not None and cascade_idx in tip_gap_by_cascade:
            requested = TipGapSpec.model_validate(tip_gap_by_cascade[cascade_idx])
        elif (
            tip_clearance_by_cascade is not None
            and cascade_idx in tip_clearance_by_cascade
        ):
            value = float(tip_clearance_by_cascade[cascade_idx])
            if not np.isfinite(value) or value < 0.0:
                raise ValueError("tip clearance must be a finite non-negative value")
            requested = (
                TipGapSpec(
                    mode="explicit",
                    leading_edge_m=value,
                    trailing_edge_m=value,
                )
                if value > 0.0
                else TipGapSpec(mode="none")
            )
        else:
            requested = TipGapSpec(
                mode="inherit" if mode == "template_preserving" else "none"
            )

        if requested.mode == "inherit":
            effective = None if source is None else source.model_copy(deep=True)
        elif requested.mode == "explicit":
            effective = requested.explicit_values()
        else:
            effective = None
        resolved[cascade_idx] = TipGapResolution(
            source=None if source is None else source.model_copy(deep=True),
            requested=requested,
            effective=effective,
        )
    return resolved


def _validate_targets(
    project: GeomTurboProject,
    sections_by_cascade: Mapping[int, Blade3DSectionsData],
) -> None:
    if not sections_by_cascade:
        raise ValueError("at least one cascade is required")
    for cascade_idx, data in sections_by_cascade.items():
        if cascade_idx < 0 or cascade_idx >= len(project.cascades):
            raise ValueError(f"cascade {cascade_idx} does not exist")
        expected = len(project.cascades[cascade_idx].sections)
        actual = len(data.Blade3DSections)
        if actual != expected:
            raise ValueError(
                f"cascade {cascade_idx} requires {expected} sections; received {actual}"
            )
        for section_idx, section in enumerate(data.Blade3DSections):
            for side_name in ("suction_side", "pressure_side"):
                points = np.asarray(getattr(section, side_name), dtype=float)
                segment_lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
                duplicate_indices = np.flatnonzero(segment_lengths <= 1e-10)
                if duplicate_indices.size:
                    raise ValueError(
                        f"cascade {cascade_idx} section {section_idx} {side_name} "
                        "contains consecutive duplicate points at segment indices "
                        f"{duplicate_indices.tolist()}"
                    )


def _render_template(
    baseline: GeomTurboBaseline,
    sections_by_cascade: Mapping[int, Blade3DSectionsData],
    tip_gaps: Mapping[int, TipGapResolution],
    *,
    channel_geometry: ChannelGeometryV2 | None,
) -> str:
    lines = baseline.source_text.splitlines(keepends=True)
    row_spans = _find_block_spans(lines, "nirow")
    if len(row_spans) != len(baseline.project.cascades):
        raise ValueError("template row count does not agree with parsed project")

    replacements: list[tuple[int, int, list[str]]] = []
    if channel_geometry is not None:
        replacements.extend(
            _channel_coordinate_replacements(
                lines,
                baseline,
                channel_geometry,
            )
        )
    for cascade_idx, data in sections_by_cascade.items():
        row_start, row_end = row_spans[cascade_idx]
        geometry_spans = _find_block_spans(
            lines[row_start:row_end], "nibladegeometry"
        )
        if len(geometry_spans) != 1:
            raise ValueError(
                f"cascade {cascade_idx} must contain exactly one nibladegeometry block"
            )
        local_start, local_end = geometry_spans[0]
        start = row_start + local_start
        end = row_start + local_end
        geometry_lines = lines[start:end]
        side_indices = {
            line.strip().lower(): index
            for index, line in enumerate(geometry_lines)
            if line.strip().lower() in {"suction", "pressure"}
        }
        if set(side_indices) != {"suction", "pressure"}:
            raise ValueError(
                f"cascade {cascade_idx} geometry must contain suction and pressure"
            )
        suction_index = side_indices["suction"]
        pressure_index = side_indices["pressure"]
        if suction_index >= pressure_index:
            raise ValueError(f"cascade {cascade_idx} has invalid side order")
        for attribute, side_start, side_end in (
            ("suction_side", suction_index + 1, pressure_index),
            ("pressure_side", pressure_index + 1, len(geometry_lines) - 1),
        ):
            coordinate_spans = _find_coordinate_spans(
                geometry_lines,
                side_start,
                side_end,
                len(data.Blade3DSections),
            )
            for section, (count_index, coordinate_end) in zip(
                data.Blade3DSections, coordinate_spans, strict=True
            ):
                points = np.asarray(getattr(section, attribute), dtype=float)
                count_line = geometry_lines[count_index]
                count_indent = count_line[
                    : len(count_line) - len(count_line.lstrip())
                ]
                coordinate_indent = geometry_lines[count_index + 1][
                    : len(geometry_lines[count_index + 1])
                    - len(geometry_lines[count_index + 1].lstrip())
                ]
                rendered = [
                    f"{count_indent}{len(points)}{baseline.newline}",
                    *[
                        f"{coordinate_indent}"
                        f"{_format_source_point(point, baseline.project.blade_source_coordinate_columns, baseline.project.source_to_internal_scale)}"
                        f"{baseline.newline}"
                        for point in points
                    ],
                ]
                replacements.append(
                    (start + count_index, start + coordinate_end, rendered)
                )

        resolution = tip_gaps[cascade_idx]
        if resolution.requested.mode != "inherit":
            gap_spans = _find_block_spans(lines[row_start:row_end], "nitipgap")
            if len(gap_spans) > 1:
                raise ValueError(
                    f"cascade {cascade_idx} contains multiple NITipGap blocks"
                )
            if gap_spans:
                gap_start = row_start + gap_spans[0][0]
                gap_end = row_start + gap_spans[0][1]
                indent = lines[gap_start][: len(lines[gap_start]) - len(lines[gap_start].lstrip())]
            else:
                gap_start = start
                gap_end = start
                indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
            rendered_gap = (
                []
                if resolution.effective is None
                else _render_tip_gap_block(
                    resolution.effective,
                    source_scale=baseline.project.source_to_internal_scale,
                    indent=indent,
                    newline=baseline.newline,
                )
            )
            replacements.append((gap_start, gap_end, rendered_gap))

    for start, end, rendered in sorted(replacements, reverse=True):
        lines[start:end] = rendered
    return "".join(lines)


def _channel_coordinate_replacements(
    lines: list[str],
    baseline: GeomTurboBaseline,
    channel: ChannelGeometryV2,
) -> list[tuple[int, int, list[str]]]:
    replacements: list[tuple[int, int, list[str]]] = []
    desired = {
        "hub": np.asarray(channel.hub_points, dtype=float),
        "shroud": np.asarray(channel.shroud_points, dtype=float),
    }
    for name, points in desired.items():
        source = np.asarray(baseline.project.channel_curves[name].points, dtype=float)
        if source.shape == points.shape and np.array_equal(source, points):
            continue
        matches: list[tuple[int, int]] = []
        for start, end in _find_block_spans(lines, "basic_curve"):
            block_name = next(
                (
                    line.strip().split(maxsplit=1)[1].strip().lower()
                    for line in lines[start:end]
                    if len(line.strip().split(maxsplit=1)) == 2
                    and line.strip().split(maxsplit=1)[0].lower() == "name"
                ),
                None,
            )
            if block_name == name:
                matches.append((start, end))
        if len(matches) != 1:
            raise ValueError(
                f"template CHANNEL must contain exactly one {name} basic_curve"
            )
        curve_start, curve_end = matches[0]
        zr_spans = _find_block_spans(lines[curve_start:curve_end], "zrcurve")
        if len(zr_spans) != 1:
            raise ValueError(f"template {name} curve must contain one zrcurve")
        zr_start = curve_start + zr_spans[0][0]
        zr_end = curve_start + zr_spans[0][1]
        zr_index = next(
            (
                index
                for index in range(zr_start, zr_end)
                if lines[index].strip().lower() == "zr"
            ),
            None,
        )
        if zr_index is None or zr_index + 1 >= zr_end:
            raise ValueError(f"template {name} zrcurve has no ZR count")
        count_index = zr_index + 1
        try:
            source_count = int(lines[count_index].strip().split()[0])
        except (IndexError, ValueError) as exc:
            raise ValueError(f"template {name} zrcurve count is invalid") from exc
        coordinate_end = count_index + 1 + source_count
        if coordinate_end > zr_end:
            raise ValueError(f"template {name} zrcurve coordinates are incomplete")
        count_indent = lines[count_index][
            : len(lines[count_index]) - len(lines[count_index].lstrip())
        ]
        coordinate_indent = lines[count_index + 1][
            : len(lines[count_index + 1])
            - len(lines[count_index + 1].lstrip())
        ]
        rendered = [
            f"{count_indent}{len(points)}{baseline.newline}",
            *[
                f"{coordinate_indent}"
                f"{point[0] / baseline.project.source_to_internal_scale:.15e} "
                f"{point[1] / baseline.project.source_to_internal_scale:.15e}"
                f"{baseline.newline}"
                for point in points
            ],
        ]
        replacements.append((count_index, coordinate_end, rendered))
    return replacements


def _validate_round_trip(
    output_path: Path,
    *,
    baseline: GeomTurboBaseline,
    sections_by_cascade: Mapping[int, Blade3DSectionsData],
    channel_geometry: ChannelGeometryV2 | None,
) -> None:
    parsed = read_geomturbo_project(
        output_path,
        calculate_source_sha256=False,
    )
    expected_channel = (
        {
            "hub": np.asarray(channel_geometry.hub_points, dtype=float),
            "shroud": np.asarray(channel_geometry.shroud_points, dtype=float),
        }
        if channel_geometry is not None
        else {
            name: np.asarray(baseline.project.channel_curves[name].points, dtype=float)
            for name in ("hub", "shroud")
        }
    )
    for name, expected in expected_channel.items():
        np.testing.assert_allclose(
            np.asarray(parsed.channel_curves[name].points, dtype=float),
            expected,
            rtol=0.0,
            atol=2e-12,
            err_msg=f"round-trip changed {name} channel coordinates",
        )
    if len(parsed.cascades) != len(baseline.project.cascades):
        raise ValueError("round-trip changed the template cascade count")
    for cascade_idx, parsed_cascade in enumerate(parsed.cascades):
        replacement = sections_by_cascade.get(cascade_idx)
        if replacement is None:
            expected_sections = baseline.project.cascades[cascade_idx].sections
            expected_sides = [
                (section.suction_points, section.pressure_points)
                for section in expected_sections
            ]
        else:
            expected_sides = [
                (section.suction_side, section.pressure_side)
                for section in replacement.Blade3DSections
            ]
        if len(parsed_cascade.sections) != len(expected_sides):
            raise ValueError(
                f"round-trip changed cascade {cascade_idx} section count"
            )
        for section_idx, (parsed_section, expected) in enumerate(
            zip(parsed_cascade.sections, expected_sides, strict=True)
        ):
            for side_name, actual, wanted in (
                ("suction", parsed_section.suction_points, expected[0]),
                ("pressure", parsed_section.pressure_points, expected[1]),
            ):
                np.testing.assert_allclose(
                    np.asarray(actual, dtype=float),
                    np.asarray(wanted, dtype=float),
                    rtol=0.0,
                    atol=2e-12,
                    err_msg=(
                        f"round-trip changed cascade {cascade_idx} "
                        f"section {section_idx} {side_name}"
                    ),
                )


def _write_validated_output(
    target: Path,
    content: str,
    *,
    baseline: GeomTurboBaseline,
    sections_by_cascade: Mapping[int, Blade3DSectionsData],
    channel_geometry: ChannelGeometryV2 | None,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".validation.tmp",
            delete=False,
        ) as temporary:
            temporary.write(content)
            temporary_path = Path(temporary.name)
        _validate_round_trip(
            temporary_path,
            baseline=baseline,
            sections_by_cascade=sections_by_cascade,
            channel_geometry=channel_geometry,
        )
        os.replace(temporary_path, target)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _render_reference(
    project: GeomTurboProject,
    sections_by_cascade: Mapping[int, Blade3DSectionsData],
    tip_gaps: Mapping[int, TipGapResolution],
) -> str:
    newline = "\n"
    lines = [
        "GEOMETRY TURBO",
        "VERSION\t\t 5.8",
        "TOLERANCE\t 1e-06",
        "UNITS        Meters",
        "UNITS-FACTOR 1",
        "NI_BEGIN CHANNEL",
    ]
    for name in ("hub", "shroud"):
        curve = project.channel_curves[name]
        lines.extend(
            [
                " NI_BEGIN basic_curve",
                f"  NAME\t\t {name}",
                "  DISCRETISATION 10",
                "  DATA_REDUCTION 0",
                "  NI_BEGIN zrcurve",
                "   ZR",
                f"   {len(curve.points)}",
                *[
                    f"   {point[0]:.15e} {point[1]:.15e}"
                    for point in curve.points
                ],
                "  NI_END zrcurve",
                " NI_END basic_curve",
            ]
        )
    lines.extend(
        [
            " NI_BEGIN channel_curve hub",
            "  NAME hub",
            "  VERTEX CURVE_P hub 0",
            "  VERTEX CURVE_P hub 1",
            " NI_END channel_curve hub",
            " NI_BEGIN channel_curve shroud",
            "  NAME shroud",
            "  VERTEX CURVE_P shroud 0",
            "  VERTEX CURVE_P shroud 1",
            " NI_END channel_curve shroud",
            "NI_END CHANNEL",
        ]
    )
    for cascade_idx in sorted(sections_by_cascade):
        cascade = project.cascades[cascade_idx]
        lines.extend(
            _render_reference_row(
                cascade,
                sections_by_cascade[cascade_idx],
                tip_gaps[cascade_idx].effective,
            )
        )
    lines.append("NI_END GEOMTURBO")
    return newline.join(lines) + newline


def _render_reference_row(
    cascade: BladeCascade,
    data: Blade3DSectionsData,
    tip_gap: TipGapValues | None,
) -> list[str]:
    periodicity = cascade.periodicity if cascade.periodicity is not None else 1
    rpm = cascade.rpm if cascade.rpm is not None else 0.0
    blade_name = cascade.blade_name or "Main Blade"
    lines = [
        "NI_BEGIN nirow",
        f"  NAME\t\t\t{cascade.name}",
        "  TYPE\t\t\tnormal",
        f"  PERIODICITY\t\t\t{periodicity}",
        "  GEOMETRY_PERIODICITY_NUMBER 1",
        f"  ROTATION_SPEED\t\t{rpm:.15g}",
        " NI_BEGIN NIBlade",
        f"  NAME\t\t\t{blade_name}",
    ]
    if tip_gap is not None:
        lines.extend(
            line.rstrip("\n")
            for line in _render_tip_gap_block(
                tip_gap,
                source_scale=1.0,
                indent="  ",
                newline="\n",
            )
        )
    lines.extend(
        line.rstrip("\n")
        for line in _render_geometry_block(
            data,
            source_columns=["radial_source", "tangential_source", "axial_source"],
            source_scale=1.0,
            indent="  ",
            newline="\n",
        )
    )
    lines.extend([" NI_END NIBlade", "NI_END nirow"])
    return lines


def _render_tip_gap_block(
    values: TipGapValues,
    *,
    source_scale: float,
    indent: str,
    newline: str,
) -> list[str]:
    child = indent + " "
    leading = values.leading_edge_m / source_scale
    trailing = values.trailing_edge_m / source_scale
    return [
        f"{indent}NI_BEGIN NITipGap{newline}",
        f"{child}WIDTH_AT_LEADING_EDGE  {leading:.15g}{newline}",
        f"{child}WIDTH_AT_TRAILING_EDGE {trailing:.15g}{newline}",
        f"{child}NI_BEGIN NINonAxiSurfaces hub{newline}",
        f"{child} NAME non axisymmetric hub{newline}",
        f"{child} REPETITION 0{newline}",
        f"{child}NI_END NINonAxiSurfaces hub{newline}",
        f"{indent}NI_END NITipGap{newline}",
    ]

def _render_geometry_block(
    data: Blade3DSectionsData,
    *,
    source_columns: list[str],
    source_scale: float,
    indent: str,
    newline: str,
) -> list[str]:
    child = indent + "\t"
    lines = [
        f"{indent}NI_BEGIN nibladegeometry",
        f"{child}TYPE\tGEOMTURBO",
        f"{child}GEOMETRY_MODIFIED\t0",
        f"{child}intersection_npts\t10",
        f"{child}intersection_control\t0",
        f"{child}blade_expansion_factor_hub\t0.3",
        f"{child}blade_expansion_factor_shroud\t0.3",
        f"{child}blade_tangential_definition\t0",
    ]
    for side_name, attribute in (
        ("suction", "suction_side"),
        ("pressure", "pressure_side"),
    ):
        lines.append(f"{child}{side_name}")
        lines.extend(
            line.rstrip(newline)
            for line in _render_side_body(
                data,
                attribute,
                source_columns,
                source_scale,
                child,
                newline,
            )
        )
    lines.append(f"{indent}NI_END nibladegeometry")
    return [line + newline for line in lines]


def _render_side_body(
    data: Blade3DSectionsData,
    attribute: str,
    source_columns: list[str],
    source_scale: float,
    indent: str,
    newline: str,
) -> list[str]:
    lines = [f"{indent}SECTIONAL", f"{indent}{len(data.Blade3DSections)}"]
    for section_index, section in enumerate(data.Blade3DSections, start=1):
        points = np.asarray(getattr(section, attribute), dtype=float)
        lines.extend(
            [
                f"{indent}# section {section_index}",
                f"{indent}XYZ",
                f"{indent}{len(points)}",
            ]
        )
        lines.extend(
            f"{indent}{_format_source_point(point, source_columns, source_scale)}"
            for point in points
        )
    return [line + newline for line in lines]


def _find_coordinate_spans(
    lines: list[str],
    start: int,
    end: int,
    expected_sections: int,
) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    index = start
    while index < end:
        if lines[index].strip().lower() != "xyz":
            index += 1
            continue
        count_index = index + 1
        if count_index >= end:
            raise ValueError("XYZ record is missing its point count")
        try:
            point_count = int(lines[count_index].strip().split()[0])
        except (IndexError, ValueError) as exc:
            raise ValueError("XYZ record has an invalid point count") from exc
        coordinate_end = count_index + 1 + point_count
        if coordinate_end > end:
            raise ValueError("XYZ record extends beyond its blade side")
        spans.append((count_index, coordinate_end))
        index = coordinate_end
    if len(spans) != expected_sections:
        raise ValueError(
            f"template side contains {len(spans)} XYZ sections; "
            f"expected {expected_sections}"
        )
    return spans


def _format_source_point(
    point: np.ndarray,
    source_columns: list[str],
    source_scale: float,
) -> str:
    values = {
        "axial_source": point[0] / source_scale,
        "tangential_source": point[1] / source_scale,
        "radial_source": point[2] / source_scale,
    }
    try:
        ordered = [values[column] for column in source_columns]
    except KeyError as exc:
        raise ValueError(f"unsupported source coordinate column: {exc.args[0]}") from exc
    return " ".join(f"{value:.15e}" for value in ordered)


def _find_block_spans(lines: list[str], block_name: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    index = 0
    wanted = block_name.lower()
    while index < len(lines):
        tokens = lines[index].strip().lower().split()
        if len(tokens) < 2 or tokens[0] != "ni_begin" or tokens[1] != wanted:
            index += 1
            continue
        start = index
        depth = 1
        index += 1
        while index < len(lines) and depth:
            nested = lines[index].strip().lower().split()
            if nested[:1] == ["ni_begin"]:
                depth += 1
            elif nested[:1] == ["ni_end"]:
                depth -= 1
            index += 1
        if depth:
            raise ValueError(f"unterminated NI_BEGIN {block_name} block")
        spans.append((start, index))
    return spans


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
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
