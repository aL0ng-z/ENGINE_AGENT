"""涡轮几何文件定位与设计表写入的出站适配器。"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Mapping

from engine_agent.engineering.turbine.design.parameter_space import (
    design_table_row,
    load_parameter_space,
)


def _write_design_table(
    path: Path,
    params: list[float],
    target: Mapping[str, float],
) -> Path:
    row = design_table_row("FINAL_66D", params, target=target, space=load_parameter_space())
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=tuple(row), lineterminator="\n")
        writer.writeheader()
        writer.writerow(row)
    return path


def _find_geomturbo(root: Path) -> Path:
    candidates = sorted(root.glob("geometry/**/*.geomTurbo"))
    generated = [item for item in candidates if item.name != "WP100_Turb_Scale.geomTurbo"]
    selected = generated or candidates
    if len(selected) != 1:
        raise RuntimeError(f"expected one final turbine geomTurbo, found {len(selected)}")
    return selected[0]
