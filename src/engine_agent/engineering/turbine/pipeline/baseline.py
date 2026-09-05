"""Load the frozen portable baseline used by WP100 design rows."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re

from engine_agent.engineering.turbine.data.channel_geometry import ChannelGeometryV2, load_channel_geometry
from engine_agent.engineering.turbine.geometry3d import GeomTurboBaseline, prepare_geomturbo_baseline
from engine_agent.engineering.turbine.geometry3d.contracts import DesignInput3D
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D


@dataclass(frozen=True)
class BaselinePackage:
    root: Path
    package_id: str
    baseline_id: str
    parameterization_id: str
    doe_id: str
    designs_2d: dict[tuple[int, int], DesignInput2D]
    designs_3d: dict[int, DesignInput3D]
    channel: ChannelGeometryV2
    geomturbo: GeomTurboBaseline
    shape_generation_modes: dict[tuple[int, int], str]
    blade_expansion_factors: dict[int, dict[str, float]]


def load_baseline_package(root: str | Path) -> BaselinePackage:
    package = Path(root).expanduser().resolve()
    if not package.is_dir():
        raise FileNotFoundError(f"baseline package directory is missing: {package}")
    payload = json.loads((package / "baseline.json").read_text(encoding="utf-8-sig"))
    if payload.get("schema_version") != "wp100_baseline_v1":
        raise ValueError("unsupported baseline package")

    def resolve(relative: str) -> Path:
        posix = PurePosixPath(relative)
        if posix.is_absolute() or ".." in posix.parts:
            raise ValueError("baseline path must be package-relative")
        path = package.joinpath(*posix.parts).resolve()
        if not path.is_relative_to(package) or not path.is_file():
            raise FileNotFoundError(f"baseline file is missing: {relative}")
        return path

    design_pattern = str(payload["design_input_2d_pattern"])
    designs_2d = {
        (cascade_index, section_index): DesignInput2D.model_validate_json(
            resolve(
                design_pattern.format(
                    cascade_index=cascade_index,
                    section_index=section_index,
                )
            ).read_text(encoding="utf-8")
        )
        for cascade_index in (0, 1)
        for section_index in (0, 1, 2)
    }
    design_3d_pattern = str(payload["design_input_3d_pattern"])
    designs_3d = {
        cascade_index: DesignInput3D.model_validate_json(
            resolve(design_3d_pattern.format(cascade_index=cascade_index)).read_text(
                encoding="utf-8"
            )
        )
        for cascade_index in (0, 1)
    }
    declared_stacking = {
        cascade_index: str(payload["stacking_modes"][f"cascade_{cascade_index}"])
        for cascade_index in (0, 1)
    }
    actual_stacking = {
        cascade_index: design.stacking_mode
        for cascade_index, design in designs_3d.items()
    }
    if declared_stacking != actual_stacking or declared_stacking != {
        0: "leading_edge",
        1: "centroid",
    }:
        raise ValueError("baseline stacking policy differs from final D001")
    modes = {
        (cascade_index, section_index): str(
            payload["shape_generation_modes"][
                f"cascade_{cascade_index}_section_{section_index}"
            ]
        )
        for cascade_index in (0, 1)
        for section_index in (0, 1, 2)
    }
    if any(
        modes[(0, section_index)] != "parametric_rebuild"
        or modes[(1, section_index)] != "preserve_edited_residuals"
        for section_index in (0, 1, 2)
    ):
        raise ValueError("baseline shape-preservation policy differs from D001")
    declared_expansion = {
        cascade_index: {
            boundary: float(
                payload["blade_expansion_factors"][f"cascade_{cascade_index}"][boundary]
            )
            for boundary in ("hub", "shroud")
        }
        for cascade_index in (0, 1)
    }
    expected_expansion = {
        cascade_index: {"hub": 0.15, "shroud": 0.15} for cascade_index in (0, 1)
    }
    if declared_expansion != expected_expansion:
        raise ValueError("baseline blade expansion differs from final D001")
    source_geomturbo = resolve(str(payload["source_geomturbo"]))
    if _read_blade_expansion_factors(source_geomturbo) != declared_expansion:
        raise ValueError("baseline geomTurbo and declared blade expansion differ")
    return BaselinePackage(
        root=package,
        package_id=str(payload["package_id"]),
        baseline_id=str(payload["baseline_id"]),
        parameterization_id=str(payload["parameterization_id"]),
        doe_id=str(payload["doe_id"]),
        designs_2d=designs_2d,
        designs_3d=designs_3d,
        channel=load_channel_geometry(resolve(str(payload["channel_geometry"]))),
        geomturbo=prepare_geomturbo_baseline(
            source_geomturbo,
            calculate_source_sha256=False,
        ),
        shape_generation_modes=modes,
        blade_expansion_factors=declared_expansion,
    )


def _read_blade_expansion_factors(path: Path) -> dict[int, dict[str, float]]:
    text = path.read_text(encoding="utf-8-sig")
    values = {
        boundary: [
            float(value)
            for value in re.findall(
                rf"(?im)^\s*blade_expansion_factor_{boundary}\s+([^\s#]+)",
                text,
            )
        ]
        for boundary in ("hub", "shroud")
    }
    if any(len(items) != 2 for items in values.values()):
        raise ValueError("baseline geomTurbo must define two blade expansions")
    return {
        cascade_index: {
            boundary: values[boundary][cascade_index] for boundary in ("hub", "shroud")
        }
        for cascade_index in (0, 1)
    }
