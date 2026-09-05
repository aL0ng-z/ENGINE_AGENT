"""Discover current two-dimensional projects for three-dimensional design."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from engine_agent.engineering.turbine.data.channel_geometry import (
    ChannelGeometryComparison,
    ChannelGeometryV2,
    channel_geometry_from_geomturbo,
    compare_channel_geometry_to_geomturbo,
    load_channel_geometry,
)
from engine_agent.engineering.turbine.data.schemas import GeomTurboProject
from engine_agent.engineering.turbine.data.schemas import TipGapSpec, TipGapValues
from engine_agent.engineering.turbine.parameterization_profile_design.schems import Points2D
from engine_agent.engineering.turbine.profile_reverse_parameterization.blade_reader import (
    read_geomturbo_project,
)

from .advanced_contracts import Advanced3DRequest, Locked3DRequest
from .contracts import Blade3DFilepath, Blade3DSectionsData, DesignInput3D
from .output_paths import validate_3d_output_path
from .profile_input import load_points_2d
from .section_io import load_sections_json, write_blade_sections_dat, write_sections_json


_CASCADE_PATTERN = re.compile(r"cascade_(\d+)$")
_SECTION_PATTERN = re.compile(r"section_(\d+)$")


@dataclass(frozen=True)
class Blade2DProjectSection:
    section_idx: int
    directory: Path
    points: Points2D


@dataclass(frozen=True)
class SavedBlade3DDesign:
    """A saved result plus reproducibility checks against current 2D inputs."""

    directory: Path
    sections: Blade3DSectionsData | None
    manifest: dict[str, object] | None
    input_matches: bool
    source_sha256: str | None
    stale_reason: str | None = None


@dataclass(frozen=True)
class Blade2DProjectCascade:
    cascade_idx: int
    directory: Path
    sections: tuple[Blade2DProjectSection, ...]
    design_3d: DesignInput3D | None = None
    saved_design: SavedBlade3DDesign | None = None


@dataclass(frozen=True)
class Blade2DProject:
    selected_path: Path
    project_root: Path
    blade_2d_root: Path
    cascades: tuple[Blade2DProjectCascade, ...]
    channel_geometry: ChannelGeometryV2 | None = None
    channel_geometry_path: Path | None = None
    channel_geometry_sha256: str | None = None
    geomturbo_template_sha256: str | None = None

    def cascade(self, cascade_idx: int) -> Blade2DProjectCascade:
        for cascade in self.cascades:
            if cascade.cascade_idx == cascade_idx:
                return cascade
        raise ValueError(f"2D project has no cascade {cascade_idx}")


def discover_blade_2d_project(path: str | Path) -> Blade2DProject:
    """Load a project root or a direct ``turbine_blade_2D`` directory."""

    selected = Path(path).expanduser().resolve()
    if selected.name == "turbine_blade_2D":
        blade_root = selected
        project_root = selected.parent
    elif selected.name == "turbine_3D":
        project_root = selected.parent
        blade_root = project_root / "turbine_blade_2D"
    else:
        blade_root = selected / "turbine_blade_2D"
        project_root = selected
    from engine_agent.engineering.turbine.design1d.project import project_two_d_status

    managed_status = project_two_d_status(project_root)
    if managed_status == "stale":
        raise ValueError(
            "managed turbine project 2D geometry is stale; "
            "republish radial and 2D initialization before 3D design or export"
        )
    if not blade_root.is_dir():
        raise FileNotFoundError(f"turbine_blade_2D directory not found under {selected}")

    cascade_dirs = _numbered_directories(blade_root, _CASCADE_PATTERN, "cascade")
    if not cascade_dirs:
        raise ValueError(f"no cascade directories found in {blade_root}")
    channel_path = project_root / "channel_geometry.json"
    channel = load_channel_geometry(channel_path) if channel_path.is_file() else None
    channel_sha256 = _sha256(channel_path) if channel is not None else None
    try:
        from engine_agent.engineering.turbine.channel_project import load_project_template

        _template_path, template_manifest = load_project_template(project_root)
        template_sha256 = template_manifest.sha256
    except FileNotFoundError:
        template_sha256 = None
    cascades = []
    for cascade_idx, cascade_dir in cascade_dirs:
        section_dirs = _numbered_directories(cascade_dir, _SECTION_PATTERN, "section")
        if not section_dirs:
            raise ValueError(f"cascade {cascade_idx} has no section directories")
        sections = tuple(
            Blade2DProjectSection(
                section_idx=section_idx,
                directory=section_dir,
                points=load_points_2d(section_dir),
            )
            for section_idx, section_dir in section_dirs
        )
        design_path = (
            project_root
            / "turbine_3D"
            / f"cascade_{cascade_idx}"
            / "DesignInput3D.json"
        )
        design = (
            DesignInput3D.model_validate_json(design_path.read_text(encoding="utf-8"))
            if design_path.is_file()
            else None
        )
        saved_design = _load_saved_design(
            design_path.parent,
            [section.directory for section in sections],
            current_channel_sha256=channel_sha256,
            current_design_sha256=(
                _sha256(design_path) if design_path.is_file() else None
            ),
            current_template_sha256=template_sha256,
        )
        cascades.append(
            Blade2DProjectCascade(
                cascade_idx=cascade_idx,
                directory=cascade_dir,
                sections=sections,
                design_3d=design,
                saved_design=saved_design,
            )
        )
    if managed_status == "current":
        from engine_agent.engineering.turbine.design1d.project import open_turbine_project

        manifest = open_turbine_project(project_root)
        expected_sections = {
            (item.cascade_idx, item.section_idx)
            for item in manifest.two_d.sections
        }
        actual_sections = {
            (cascade.cascade_idx, section.section_idx)
            for cascade in cascades
            for section in cascade.sections
        }
        if actual_sections != expected_sections:
            raise ValueError(
                "managed turbine project 2D section set differs from its manifest"
            )
    return Blade2DProject(
        selected_path=selected,
        project_root=project_root,
        blade_2d_root=blade_root,
        cascades=tuple(cascades),
        channel_geometry=channel,
        channel_geometry_path=channel_path if channel is not None else None,
        channel_geometry_sha256=channel_sha256,
        geomturbo_template_sha256=template_sha256,
    )


def resolve_channel_geometry(
    project_channel: ChannelGeometryV2 | None,
    geomturbo_project: GeomTurboProject | None,
) -> tuple[ChannelGeometryV2, ChannelGeometryComparison | None]:
    """Resolve one exact channel and reject project/source conflicts."""

    if project_channel is None and geomturbo_project is None:
        raise ValueError("no project or geomTurbo channel is available")
    if geomturbo_project is None:
        assert project_channel is not None
        return project_channel, None
    parsed = channel_geometry_from_geomturbo(geomturbo_project)
    if project_channel is None:
        return parsed, None
    comparison = compare_channel_geometry_to_geomturbo(
        project_channel,
        geomturbo_project,
    )
    if not comparison.matches:
        failed = [
            name
            for name, matches in comparison.to_manifest().items()
            if name not in {"matches", "regions_required"} and not matches
        ]
        raise ValueError(
            "project channel_geometry.json differs from loaded geomTurbo: "
            + ", ".join(failed)
        )
    return project_channel, comparison


def _load_saved_design(
    directory: Path,
    input_section_dirs: list[Path],
    *,
    current_channel_sha256: str | None,
    current_design_sha256: str | None,
    current_template_sha256: str | None,
) -> SavedBlade3DDesign | None:
    sections_path = directory / "Blade3DSectionsData.json"
    manifest_path = directory / "blade_3d_build_manifest.json"
    if not sections_path.exists() and not manifest_path.exists():
        return None
    if not sections_path.is_file() or not manifest_path.is_file():
        return SavedBlade3DDesign(
            directory=directory,
            sections=None,
            manifest=None,
            input_matches=False,
            source_sha256=None,
            stale_reason="saved 3D bundle is incomplete",
        )
    try:
        sections = load_sections_json(sections_path)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected_hashes = manifest.get("input_points_sha256")
        actual_hashes = [_section_points_sha256(path) for path in input_section_dirs]
        saved_channel_sha256 = manifest.get("channel_geometry_sha256")
        channel_matches = saved_channel_sha256 == current_channel_sha256
        design_matches = (
            manifest.get("design_input_3d_sha256") == current_design_sha256
        )
        template_matches = (
            manifest.get("geomturbo_template_sha256")
            == current_template_sha256
        )
        input_matches = (
            expected_hashes == actual_hashes
            and channel_matches
            and design_matches
            and template_matches
        )
        source_sha256 = manifest.get("source_geomturbo_sha256")
        if source_sha256 is not None and not isinstance(source_sha256, str):
            raise ValueError("source_geomturbo_sha256 must be a string or null")
        return SavedBlade3DDesign(
            directory=directory,
            sections=sections,
            manifest=manifest,
            input_matches=input_matches,
            source_sha256=source_sha256,
            stale_reason=(
                None
                if input_matches
                else (
                    "2D input SHA256 changed"
                    if expected_hashes != actual_hashes
                    else (
                        "channel geometry SHA256 changed"
                        if not channel_matches
                        else (
                            "DesignInput3D SHA256 changed"
                            if not design_matches
                            else "geomTurbo template SHA256 changed"
                        )
                    )
                )
            ),
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return SavedBlade3DDesign(
            directory=directory,
            sections=None,
            manifest=None,
            input_matches=False,
            source_sha256=None,
            stale_reason=f"saved 3D bundle cannot be read: {exc}",
        )


def save_blade_3d_design(
    output_dir: str | Path,
    *,
    request: Advanced3DRequest | Locked3DRequest | None,
    result: Blade3DSectionsData | None,
    input_section_dirs: list[Path],
    source_geomturbo: str | Path | None = None,
    source_sha256: str | None = None,
    channel_geometry_path: str | Path | None = None,
    channel_geometry_sha256: str | None = None,
    channel_comparison: ChannelGeometryComparison | None = None,
) -> Path:
    """Save one reproducible 3D design bundle outside the frozen reference tree."""

    target = validate_3d_output_path(output_dir)
    if request is None or result is None:
        raise ValueError("request and result are required to save a 3D design")
    target.mkdir(parents=True, exist_ok=True)
    design = (
        request.design.model_copy(deep=True)
        if isinstance(request, Advanced3DRequest)
        else (
            request.design.model_copy(deep=True)
            if request.design is not None
            else _locked_design(result, request.tip_gap)
        )
    )
    design_path = target / "DesignInput3D.json"
    sections_path = target / "Blade3DSectionsData.json"
    dat_path = target / "blade_sections.dat"
    filepath_path = target / "Blade3DPointsFilepath.json"
    manifest_path = target / "blade_3d_build_manifest.json"
    _atomic_write_text(design_path, design.model_dump_json(indent=2) + "\n")
    write_sections_json(result, sections_path)
    write_blade_sections_dat(result, dat_path)
    filepath = Blade3DFilepath(data_filepath=dat_path.name)
    _atomic_write_text(
        filepath_path,
        filepath.model_dump_json(indent=2, exclude_none=True) + "\n",
    )
    manifest = {
        "schema_version": "blade_3d_build_manifest_v3",
        "mode": request.mode,
        "surface_mode": (
            request.surface_mode
            if isinstance(request, Advanced3DRequest)
            else "source_surface"
        ),
        "cascade_idx": request.cascade_idx,
        "source_geomturbo": str(Path(source_geomturbo).resolve())
        if source_geomturbo is not None
        else None,
        "source_geomturbo_sha256": source_sha256,
        "geomturbo_template_sha256": source_sha256,
        "channel_geometry": (
            str(Path(channel_geometry_path).resolve())
            if channel_geometry_path is not None
            else None
        ),
        "channel_geometry_sha256": channel_geometry_sha256,
        "channel_comparison": (
            channel_comparison.to_manifest()
            if channel_comparison is not None
            else None
        ),
        "design_input_3d_sha256": _sha256(design_path),
        "input_sections": [str(path.resolve()) for path in input_section_dirs],
        "input_points_sha256": [_section_points_sha256(path) for path in input_section_dirs],
        "baseline_deviation": {
            "advanced_unlocked": isinstance(request, Advanced3DRequest)
            and request.surface_mode == "source_surface"
        },
        "tip_gap": _tip_gap_manifest(
            request,
            source_geomturbo=source_geomturbo,
        ),
        "output_sha256": {
            design_path.name: _sha256(design_path),
            sections_path.name: _sha256(sections_path),
            dat_path.name: _sha256(dat_path),
            filepath_path.name: _sha256(filepath_path),
        },
    }
    _atomic_write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return target


def _locked_design(result: Blade3DSectionsData, tip_gap: TipGapSpec) -> DesignInput3D:
    sections = result.Blade3DSections
    radii = [float(section.stacking_point[2]) for section in sections]
    low, high = min(radii), max(radii)
    span = high - low
    positions = (
        [(radius - low) / span for radius in radii]
        if span > 0.0
        else [float(section.radial_position) for section in sections]
    )
    return DesignInput3D(
        blade_height=max(span, 1e-12),
        mean_radius=0.5 * (low + high),
        tip_gap=tip_gap.model_copy(deep=True),
        section_r=positions,
        design_mode="multi",
        stacking_mode="leading_edge",
    )


def _tip_gap_manifest(
    request: Advanced3DRequest | Locked3DRequest,
    *,
    source_geomturbo: str | Path | None,
) -> dict[str, object]:
    requested = (
        request.design.resolved_tip_gap_spec()
        if isinstance(request, Advanced3DRequest)
        else request.tip_gap.model_copy(deep=True)
    )
    source: TipGapValues | None = None
    if source_geomturbo is not None:
        project = read_geomturbo_project(source_geomturbo)
        if request.cascade_idx >= len(project.cascades):
            raise ValueError(
                f"source geomTurbo has no cascade {request.cascade_idx} for tip gap"
            )
        source = project.cascades[request.cascade_idx].tip_gap
    if requested.mode == "inherit":
        effective = source
    elif requested.mode == "explicit":
        effective = requested.explicit_values()
    else:
        effective = None
    return {
        "source": None if source is None else source.model_dump(),
        "requested": requested.model_dump(),
        "effective": None if effective is None else effective.model_dump(),
    }

def _section_points_sha256(directory: Path) -> str:
    digest = hashlib.sha256()
    points = load_points_2d(directory)
    digest.update(points.model_dump_json().encode("utf-8"))
    return digest.hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_write_text(path: Path, content: str) -> None:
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


def _numbered_directories(root: Path, pattern: re.Pattern[str], label: str):
    numbered = []
    for directory in root.iterdir():
        if not directory.is_dir():
            continue
        match = pattern.fullmatch(directory.name)
        if match is None:
            continue
        numbered.append((int(match.group(1)), directory))
    numbered.sort(key=lambda item: item[0])
    indexes = [item[0] for item in numbered]
    if len(indexes) != len(set(indexes)):
        raise ValueError(f"duplicate {label} indexes in {root}")
    return numbered
