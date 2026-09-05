"""Reference writer entry names backed by the unified geomTurbo core."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping

import numpy as np

from engine_agent.engineering.turbine.data.schemas import (
    BladeCascade,
    BladeSection,
    ChannelCurve,
    GeomTurboProject,
)

from .contracts import Blade3DSectionsData
from .geomturbo_writer import (
    GeomTurboBaseline,
    WriterMode,
    prepare_geomturbo_baseline,
    write_geomturbo,
)
from .section_io import read_blade_sections_dat


def generate_cascade_geomturbo(
    output_filename,
    hub_file,
    shroud_file,
    blade_data_file,
    cascade_idx,
    blade_num,
    rpm,
    inlet_ext_factor=0.2,
    outlet_ext_factor=0.5,
    tip_clearance=0.0,
) -> bool:
    """Provide the reference single-cascade signature without hidden preprocessing."""

    del inlet_ext_factor, outlet_ext_factor
    try:
        sections = read_blade_sections_dat(blade_data_file)
        project = _single_cascade_project(
            hub_file=hub_file,
            shroud_file=shroud_file,
            cascade_idx=int(cascade_idx),
            blade_num=int(blade_num),
            rpm=float(rpm),
            sections=sections,
        )
        baseline = GeomTurboBaseline(
            source_path=Path(blade_data_file).resolve(),
            source_text="",
            newline="\n",
            project=project,
        )
        write_geomturbo(
            baseline,
            {0: sections},
            output_filename,
            mode="reference_render",
            tip_clearance_by_cascade={0: float(tip_clearance)},
        )
    except (OSError, TypeError, ValueError):
        return False
    return True


def generate_geomturbo(
    file_path_1D,
    file_path_3D,
    inlet_ext_factor=0.3,
    outlet_ext_factor=0.5,
) -> bool:
    """Provide the reference all-cascade signature using saved section files."""

    del inlet_ext_factor, outlet_ext_factor
    try:
        one_d = Path(file_path_1D)
        three_d = Path(file_path_3D)
        design = json.loads(
            (one_d / "turbine_design.json").read_text(encoding="utf-8")
        )
        cascade_designs = design["cascade"]
        stages = design.get("stage", [])
        sections_by_cascade: dict[int, Blade3DSectionsData] = {}
        cascades: list[BladeCascade] = []
        for cascade_idx, cascade_design in enumerate(cascade_designs):
            data = read_blade_sections_dat(
                three_d / f"cascade_{cascade_idx}" / "blade_sections.dat"
            )
            sections_by_cascade[cascade_idx] = data
            stage_idx = cascade_idx // 2
            rpm = (
                0.0
                if cascade_idx % 2 == 0
                else float(stages[stage_idx].get("RPM", 0.0))
            )
            blade_num = int(cascade_design["z"])
            cascades.append(
                BladeCascade(
                    cascade_idx=cascade_idx,
                    cascade_id=f"cascade_{cascade_idx}",
                    name=f"row {cascade_idx + 1}",
                    blade_name="Main Blade",
                    periodicity=blade_num,
                    blade_count=blade_num,
                    rpm=rpm,
                    sections=_contract_sections(data),
                )
            )
        project = GeomTurboProject(
            source_path=str(one_d.resolve()),
            source_sha256="",
            source_line_count=0,
            source_units="m",
            units_factor=1.0,
            source_to_internal_scale=1.0,
            blade_source_coordinate_columns=[
                "radial_source",
                "tangential_source",
                "axial_source",
            ],
            channel_curves={
                "hub": ChannelCurve(
                    name="hub", points=_read_channel_points(one_d / "hub.txt")
                ),
                "shroud": ChannelCurve(
                    name="shroud", points=_read_channel_points(one_d / "shroud.txt")
                ),
            },
            cascades=cascades,
        )
        baseline = GeomTurboBaseline(
            source_path=one_d.resolve(),
            source_text="",
            newline="\n",
            project=project,
        )
        write_geomturbo(
            baseline,
            sections_by_cascade,
            three_d / "turbine_all.geomTurbo",
            mode="reference_render",
        )
    except (KeyError, OSError, TypeError, ValueError):
        return False
    return True


class TurbineBlade3DUnit:
    """Small compatibility facade that retains a parsed source baseline."""

    def __init__(self, source_geomturbo: str | Path):
        self.baseline = prepare_geomturbo_baseline(source_geomturbo)

    def export_geomturbo_all(
        self,
        sections_by_cascade: Mapping[int, Blade3DSectionsData],
        output_filename: str | Path,
        *,
        mode: WriterMode = "template_preserving",
    ) -> Path:
        return write_geomturbo(
            self.baseline,
            sections_by_cascade,
            output_filename,
            mode=mode,
        )

    def export_geomturbo(
        self,
        cascade_idx: int,
        sections: Blade3DSectionsData,
        output_filename: str | Path,
        *,
        mode: WriterMode = "template_preserving",
    ) -> Path:
        return write_geomturbo(
            self.baseline,
            {cascade_idx: sections},
            output_filename,
            mode=mode,
        )


def _single_cascade_project(
    *,
    hub_file: str | Path,
    shroud_file: str | Path,
    cascade_idx: int,
    blade_num: int,
    rpm: float,
    sections: Blade3DSectionsData,
) -> GeomTurboProject:
    cascade = BladeCascade(
        cascade_idx=0,
        cascade_id="cascade_0",
        name=f"row {cascade_idx + 1}",
        blade_name="Main Blade",
        periodicity=blade_num,
        blade_count=blade_num,
        rpm=rpm,
        sections=_contract_sections(sections),
    )
    return GeomTurboProject(
        source_path=str(Path(hub_file).resolve()),
        source_sha256="",
        source_line_count=0,
        source_units="m",
        units_factor=1.0,
        source_to_internal_scale=1.0,
        blade_source_coordinate_columns=[
            "radial_source",
            "tangential_source",
            "axial_source",
        ],
        channel_curves={
            "hub": ChannelCurve(name="hub", points=_read_channel_points(hub_file)),
            "shroud": ChannelCurve(
                name="shroud", points=_read_channel_points(shroud_file)
            ),
        },
        cascades=[cascade],
    )


def _read_channel_points(path: str | Path) -> list[list[float]]:
    points = np.loadtxt(path, dtype=float, ndmin=2)
    if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 2:
        raise ValueError(f"channel file must contain at least two Nx2 points: {path}")
    if not np.isfinite(points).all():
        raise ValueError(f"channel file contains non-finite points: {path}")
    return points.tolist()


def _contract_sections(data: Blade3DSectionsData) -> list[BladeSection]:
    return [
        BladeSection(
            section_idx=index,
            section_id=f"section_{index}",
            suction_points=section.suction_side.tolist(),
            pressure_points=section.pressure_side.tolist(),
        )
        for index, section in enumerate(data.Blade3DSections)
    ]
