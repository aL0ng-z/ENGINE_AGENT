"""Project-level channel/template import and acceptance workflow."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from engine_agent.engineering.turbine.data.channel_authoring import (
    DEFAULT_CHANNEL_FIT_TARGET_M,
    ChannelAuthorStateV1,
    bind_accepted_channel,
    evaluate_channel_author_state,
    exact_channel_author_state,
    file_sha256,
    fit_channel_author_state,
    save_channel_author_state,
)
from engine_agent.engineering.turbine.data.channel_geometry import (
    ChannelGeometryV2,
    channel_geometry_from_geomturbo,
    save_channel_geometry,
)
from engine_agent.engineering.turbine.data.schemas import BladeSection, GeomTurboProject, TipGapSpec
from engine_agent.engineering.turbine.geometry3d.contracts import DesignInput3D, StackingModeType
from engine_agent.engineering.turbine.geometry3d.source_surfaces import source_section_positions
from engine_agent.engineering.turbine.profile_reverse_parameterization.blade_reader import (
    read_geomturbo_project,
)


CHANNEL_AUTHOR_STATE_NAME = "channel_author_state.json"
CHANNEL_GEOMETRY_NAME = "channel_geometry.json"
TEMPLATE_DIRECTORY_NAME = "geomturbo_template"
TEMPLATE_MANIFEST_NAME = "manifest.json"
DOWNSTREAM_STALE_NAME = "downstream_stale.json"


class GeomTurboTemplateManifestV1(BaseModel):
    """Project-local frozen template context, excluding geometry authority."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    format_version: Literal["geomturbo_template_manifest_v1"] = (
        "geomturbo_template_manifest_v1"
    )
    artifact_name: str = Field(min_length=1)
    artifact_relative_path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_units: str
    source_to_internal_scale: float = Field(gt=0.0)
    cascade_count: int = Field(ge=1)


@dataclass(frozen=True)
class ChannelImportCandidate:
    """Parsed import candidate that cannot mutate the project until accepted."""

    source_path: Path
    source_project: GeomTurboProject
    channel: ChannelGeometryV2
    exact_state: ChannelAuthorStateV1
    fitted_state: ChannelAuthorStateV1 | None
    initial_stacking: tuple[DesignInput3D, ...]

    def state_for(
        self,
        mode: Literal["exact_polyline", "bspline"],
    ) -> ChannelAuthorStateV1:
        if mode == "exact_polyline":
            return self.exact_state
        if self.fitted_state is None:
            raise ValueError("this candidate was prepared without a fitted channel")
        return self.fitted_state


@dataclass(frozen=True)
class AcceptedChannelProject:
    project_root: Path
    channel_path: Path
    author_state_path: Path
    template_path: Path
    template_manifest_path: Path
    stale_marker_path: Path
    backup_path: Path | None
    design_paths: tuple[Path, ...]


def prepare_geomturbo_channel_candidate(
    geomturbo_path: str | Path,
    *,
    include_fit: bool = True,
    fit_target_m: float = DEFAULT_CHANNEL_FIT_TARGET_M,
) -> ChannelImportCandidate:
    """Parse geomTurbo once and prepare exact/fitted channel plus initial stacking."""

    source = Path(geomturbo_path).expanduser().resolve()
    project = read_geomturbo_project(source)
    channel = channel_geometry_from_geomturbo(project)
    exact = exact_channel_author_state(channel)
    fitted = (
        fit_channel_author_state(channel, fit_target_m=fit_target_m)
        if include_fit
        else None
    )
    return ChannelImportCandidate(
        source_path=source,
        source_project=project,
        channel=channel,
        exact_state=exact,
        fitted_state=fitted,
        initial_stacking=tuple(
            design_input_3d_from_geomturbo(project, cascade.cascade_idx)
            for cascade in project.cascades
        ),
    )


def accept_channel_candidate(
    project_root: str | Path,
    candidate: ChannelImportCandidate,
    *,
    state: ChannelAuthorStateV1,
    reset_stacking: bool = False,
) -> AcceptedChannelProject:
    """Accept one candidate without altering existing two-dimensional designs."""

    root = Path(project_root).expanduser().resolve()
    blade_2d = root / "turbine_blade_2D"
    if not blade_2d.is_dir():
        raise FileNotFoundError(f"project has no turbine_blade_2D directory: {root}")
    if state.source.sha256 != candidate.source_project.source_sha256:
        raise ValueError("channel author state source differs from import candidate")
    channel = evaluate_channel_author_state(state)

    channel_path = root / CHANNEL_GEOMETRY_NAME
    author_path = root / CHANNEL_AUTHOR_STATE_NAME
    template_dir = root / TEMPLATE_DIRECTORY_NAME
    template_path = template_dir / candidate.source_path.name
    template_manifest_path = template_dir / TEMPLATE_MANIFEST_NAME
    stale_path = root / DOWNSTREAM_STALE_NAME
    previous_channel_hash = file_sha256(channel_path) if channel_path.is_file() else None
    backup_path = _backup_downstream(root)

    staging = Path(tempfile.mkdtemp(prefix=".channel_accept.", dir=root))
    design_paths: list[Path] = []
    try:
        staged_channel = save_channel_geometry(channel, staging / CHANNEL_GEOMETRY_NAME)
        bound_state = bind_accepted_channel(state, staged_channel)
        staged_author = save_channel_author_state(
            bound_state,
            staging / CHANNEL_AUTHOR_STATE_NAME,
        )
        staged_template_dir = staging / TEMPLATE_DIRECTORY_NAME
        staged_template_dir.mkdir(parents=True, exist_ok=True)
        staged_template = staged_template_dir / candidate.source_path.name
        shutil.copy2(candidate.source_path, staged_template)
        manifest = GeomTurboTemplateManifestV1(
            artifact_name=candidate.source_path.name,
            artifact_relative_path=(
                f"{TEMPLATE_DIRECTORY_NAME}/{candidate.source_path.name}"
            ),
            sha256=file_sha256(staged_template),
            source_units=candidate.source_project.source_units,
            source_to_internal_scale=candidate.source_project.source_to_internal_scale,
            cascade_count=len(candidate.source_project.cascades),
        )
        staged_manifest = staged_template_dir / TEMPLATE_MANIFEST_NAME
        _atomic_write_text(staged_manifest, manifest.model_dump_json(indent=2) + "\n")

        staged_designs: list[tuple[Path, Path]] = []
        if reset_stacking:
            for cascade_idx, design in enumerate(candidate.initial_stacking):
                relative = (
                    Path("turbine_3D")
                    / f"cascade_{cascade_idx}"
                    / "DesignInput3D.json"
                )
                staged = staging / relative
                _atomic_write_text(staged, design.model_dump_json(indent=2) + "\n")
                staged_designs.append((staged, root / relative))

        _replace_file(staged_template, template_path)
        _replace_file(staged_manifest, template_manifest_path)
        _replace_file(staged_channel, channel_path)
        _replace_file(staged_author, author_path)
        for staged, target in staged_designs:
            _replace_file(staged, target)
            design_paths.append(target)

        stale_payload = {
            "format_version": "project_downstream_stale_v1",
            "reason": "project channel accepted",
            "previous_channel_sha256": previous_channel_hash,
            "channel_geometry_sha256": file_sha256(channel_path),
            "stacking_reset_from_template": reset_stacking,
            "design_input_sha256": {
                str(index): file_sha256(path)
                for index, path in enumerate(design_paths)
            },
        }
        _atomic_write_text(
            stale_path,
            json.dumps(stale_payload, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return AcceptedChannelProject(
        project_root=root,
        channel_path=channel_path,
        author_state_path=author_path,
        template_path=template_path,
        template_manifest_path=template_manifest_path,
        stale_marker_path=stale_path,
        backup_path=backup_path,
        design_paths=tuple(design_paths),
    )


def load_project_template(
    project_root: str | Path,
) -> tuple[Path, GeomTurboTemplateManifestV1]:
    """Resolve and verify the frozen project template."""

    root = Path(project_root).expanduser().resolve()
    manifest_path = root / TEMPLATE_DIRECTORY_NAME / TEMPLATE_MANIFEST_NAME
    if not manifest_path.is_file():
        raise FileNotFoundError(f"project template manifest not found: {manifest_path}")
    manifest = GeomTurboTemplateManifestV1.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )
    template = root / Path(manifest.artifact_relative_path)
    if not template.is_file():
        raise FileNotFoundError(f"project template artifact not found: {template}")
    actual = file_sha256(template)
    if actual != manifest.sha256:
        raise ValueError(
            f"project template SHA256 mismatch: expected {manifest.sha256}, got {actual}"
        )
    return template, manifest


def resolve_project_template_path(project_root: str | Path) -> Path:
    """Resolve the frozen project template without calculating a digest."""

    root = Path(project_root).expanduser().resolve()
    manifest_path = root / TEMPLATE_DIRECTORY_NAME / TEMPLATE_MANIFEST_NAME
    if not manifest_path.is_file():
        raise FileNotFoundError(f"project template manifest not found: {manifest_path}")
    manifest = GeomTurboTemplateManifestV1.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )
    template = root / Path(manifest.artifact_relative_path)
    if not template.is_file() or template.stat().st_size == 0:
        raise FileNotFoundError(
            f"project template artifact not found or empty: {template}"
        )
    return template


def design_input_3d_from_geomturbo(
    project: GeomTurboProject,
    cascade_idx: int,
) -> DesignInput3D:
    """Extract the project stacking law: stator leading edge, rotor centroid."""

    try:
        cascade = project.cascades[cascade_idx]
    except IndexError as exc:
        raise ValueError(f"cascade {cascade_idx} does not exist") from exc
    if len(cascade.sections) < 2:
        raise ValueError("stacking initialization requires at least two source sections")
    heights = source_section_positions(cascade)
    stacking_mode = (
        StackingModeType.leading_edge
        if cascade_idx % 2 == 0
        else StackingModeType.centroid
    )
    anchors = np.asarray(
        [
            _section_stacking_anchor(section, stacking_mode)
            for section in cascade.sections
        ],
        dtype=float,
    )
    if len(anchors) != len(heights):
        raise ValueError("source stacking sections and normalized heights differ")
    radii = anchors[:, 2]
    tip_gap = (
        TipGapSpec(
            mode="explicit",
            leading_edge_m=cascade.tip_gap.leading_edge_m,
            trailing_edge_m=cascade.tip_gap.trailing_edge_m,
        )
        if cascade.tip_gap is not None
        and (
            cascade.tip_gap.leading_edge_m > 0.0
            or cascade.tip_gap.trailing_edge_m > 0.0
        )
        else TipGapSpec(mode="none")
    )
    degree = min(2, len(heights) - 1)
    scalar_controls = [[float(height), 0.0] for height in heights]
    return DesignInput3D(
        blade_height=float(radii[-1] - radii[0]),
        mean_radius=float(0.5 * (radii[0] + radii[-1])),
        blade_num=float(cascade.blade_count or cascade.periodicity or 30),
        tip_gap=tip_gap,
        section_r=[float(value) for value in heights],
        stacking_curve_control_points=[
            [float(anchor[0]), float(anchor[1]), float(height)]
            for anchor, height in zip(anchors, heights, strict=True)
        ],
        stacking_curve_degree=degree,
        stacking_curve_mode="direct",
        sweep_curve_control_points=scalar_controls,
        lean_curve_control_points=scalar_controls,
        bow_curve_control_points=scalar_controls,
        stacking_component_curve_degree=degree,
        twist_curve_control_points=scalar_controls,
        twist_curve_degree=degree,
        scale_curve_control_points=[
            [float(height), 1.0] for height in heights
        ],
        scale_curve_degree=degree,
        design_mode="multi",
        stacking_mode=stacking_mode,
        coordinate_source="geomturbo_absolute",
    )


def _section_stacking_anchor(
    section: BladeSection,
    mode: StackingModeType,
) -> np.ndarray:
    suction = np.asarray(section.suction_points, dtype=float)
    pressure = np.asarray(section.pressure_points, dtype=float)
    if (
        suction.ndim != 2
        or pressure.ndim != 2
        or suction.shape[1] != 3
        or pressure.shape[1] != 3
        or len(suction) < 2
        or len(pressure) < 2
    ):
        raise ValueError(f"section {section.section_id} sides must be Nx3 arrays")
    if mode == StackingModeType.centroid:
        polygon = np.vstack((suction[:, :2], pressure[::-1, :2]))
        x = polygon[:, 0]
        y = polygon[:, 1]
        cross = x * np.roll(y, -1) - np.roll(x, -1) * y
        area = 0.5 * cross.sum()
        if abs(area) <= 1e-15:
            centroid = polygon.mean(axis=0)
        else:
            centroid = np.asarray(
                [
                    np.sum((x + np.roll(x, -1)) * cross) / (6.0 * area),
                    np.sum((y + np.roll(y, -1)) * cross) / (6.0 * area),
                ]
            )
        radius = float(np.mean(np.concatenate((suction[:, 2], pressure[:, 2]))))
        return np.asarray([centroid[0], centroid[1], radius])

    direct = (
        np.linalg.norm(suction[0] - pressure[0])
        + np.linalg.norm(suction[-1] - pressure[-1])
    )
    crossed = (
        np.linalg.norm(suction[0] - pressure[-1])
        + np.linalg.norm(suction[-1] - pressure[0])
    )
    pairs = (
        ((suction[0], pressure[0]), (suction[-1], pressure[-1]))
        if direct <= crossed
        else ((suction[0], pressure[-1]), (suction[-1], pressure[0]))
    )
    midpoints = [0.5 * (left + right) for left, right in pairs]
    return min(midpoints, key=lambda point: float(point[0]))


def _backup_downstream(root: Path) -> Path | None:
    sources = [
        root / CHANNEL_GEOMETRY_NAME,
        root / CHANNEL_AUTHOR_STATE_NAME,
        root / TEMPLATE_DIRECTORY_NAME,
        root / "turbine_3D",
        root / DOWNSTREAM_STALE_NAME,
    ]
    existing = [source for source in sources if source.exists()]
    if not existing:
        return None
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = root / "backups" / "downstream" / timestamp
    backup.mkdir(parents=True, exist_ok=False)
    for source in existing:
        target = backup / source.name
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    return backup


def _replace_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
