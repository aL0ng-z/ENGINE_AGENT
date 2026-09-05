"""Accepted-only turbine characteristic tables and static plot outputs."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


TURBINE_CHARACTERISTIC_FIELDS = (
    "condition_id",
    "speed_percent",
    "rotation_speed_rpm",
    "outlet_static_pressure_pa",
    "mass_flow",
    "expansion_ratio",
    "efficiency",
)


@dataclass(frozen=True, slots=True)
class TurbineCharacteristicOutputs:
    csv_path: Path
    png_path: Path
    accepted_count: int


def accepted_characteristic_rows(
    condition_rows: Sequence[Mapping[str, object]],
) -> list[dict[str, float | str]]:
    """Normalize and return only rows with explicit composite acceptance."""

    accepted: list[dict[str, float | str]] = []
    seen: set[str] = set()
    for raw in condition_rows:
        if not _is_true(raw.get("accepted")):
            continue
        condition_id = str(raw.get("condition_id") or "").strip()
        if not condition_id:
            raise ValueError("accepted turbine row has no condition identity")
        if condition_id in seen:
            raise ValueError(f"duplicate accepted turbine condition: {condition_id}")
        seen.add(condition_id)
        accepted.append(
            {
                "condition_id": condition_id,
                "speed_percent": _finite_alias(raw, "speed_percent"),
                "rotation_speed_rpm": _finite_alias(raw, "rotation_speed_rpm"),
                "outlet_static_pressure_pa": _finite_alias(
                    raw,
                    "outlet_static_pressure_pa",
                ),
                "mass_flow": _finite_alias(
                    raw,
                    "mass_flow",
                    "massflow",
                    "result__massflow",
                ),
                "expansion_ratio": _finite_alias(
                    raw,
                    "expansion_ratio",
                    "ExpRatio",
                    "result__ExpRatio",
                ),
                "efficiency": _finite_alias(
                    raw,
                    "efficiency",
                    "isEff",
                    "result__isEff",
                ),
            }
        )
    return sorted(
        accepted,
        key=lambda row: (
            float(row["speed_percent"]),
            float(row["outlet_static_pressure_pa"]),
            str(row["condition_id"]),
        ),
    )


def write_turbine_characteristic(
    condition_rows: Sequence[Mapping[str, object]],
    output_dir: str | Path,
    *,
    case_id: str,
) -> TurbineCharacteristicOutputs:
    """Write CSV/PNG for accepted points, including valid empty outputs."""

    rows = accepted_characteristic_rows(condition_rows)
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    stem = f"characteristic_map_{case_id}"
    csv_path = root / f"{stem}.csv"
    png_path = root / f"{stem}.png"

    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=TURBINE_CHARACTERISTIC_FIELDS,
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)
    _atomic_text(csv_path, stream.getvalue())

    _plot_characteristic(rows, png_path)
    return TurbineCharacteristicOutputs(
        csv_path=csv_path,
        png_path=png_path,
        accepted_count=len(rows),
    )


def _plot_characteristic(
    rows: Sequence[Mapping[str, float | str]],
    path: Path,
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, (ratio_axis, efficiency_axis) = plt.subplots(
        2,
        1,
        figsize=(7.2, 7.0),
        dpi=160,
        sharex=True,
    )
    if rows:
        by_speed: dict[float, list[Mapping[str, float | str]]] = {}
        for row in rows:
            by_speed.setdefault(float(row["speed_percent"]), []).append(row)
        for speed, speed_rows in sorted(by_speed.items()):
            ordered = sorted(speed_rows, key=lambda row: float(row["mass_flow"]))
            mass_flow = [float(row["mass_flow"]) for row in ordered]
            ratio_axis.plot(
                mass_flow,
                [float(row["expansion_ratio"]) for row in ordered],
                marker="o",
                label=f"{speed:g}%",
            )
            efficiency_axis.plot(
                mass_flow,
                [float(row["efficiency"]) for row in ordered],
                marker="s",
                label=f"{speed:g}%",
            )
        ratio_axis.set_ylabel("Expansion ratio")
        efficiency_axis.set_ylabel("Isentropic efficiency")
        efficiency_axis.set_xlabel("Mass flow")
        ratio_axis.legend(frameon=False)
        efficiency_axis.legend(frameon=False)
        for axis in (ratio_axis, efficiency_axis):
            axis.grid(True, linestyle="--", linewidth=0.5, alpha=0.45)
    else:
        ratio_axis.text(
            0.5,
            0.5,
            "No accepted turbine conditions",
            ha="center",
            va="center",
            transform=ratio_axis.transAxes,
        )
        efficiency_axis.text(
            0.5,
            0.5,
            "Accepted count: 0",
            ha="center",
            va="center",
            transform=efficiency_axis.transAxes,
        )
        for axis in (ratio_axis, efficiency_axis):
            axis.set_axis_off()
    figure.suptitle("Turbine characteristic")
    figure.tight_layout()
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        figure.savefig(temporary, format="png")
        os.replace(temporary, path)
    finally:
        plt.close(figure)
        temporary.unlink(missing_ok=True)


def _finite_alias(row: Mapping[str, object], *names: str) -> float:
    for name in names:
        if name not in row:
            continue
        try:
            value = float(row[name])
        except (TypeError, ValueError):
            break
        if math.isfinite(value):
            return value
        break
    raise ValueError(f"accepted turbine row has invalid field: {names[0]}")


def _is_true(value: Any) -> bool:
    if value is True or value == 1:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "yes", "accepted", "1"}
    return False


def _atomic_text(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    os.replace(temporary, path)


__all__ = [
    "TURBINE_CHARACTERISTIC_FIELDS",
    "TurbineCharacteristicOutputs",
    "accepted_characteristic_rows",
    "write_turbine_characteristic",
]
