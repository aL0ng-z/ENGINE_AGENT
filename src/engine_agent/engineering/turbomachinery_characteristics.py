"""Shared compressor and turbine characteristic-map processing."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Literal, Mapping

CharacteristicComponent = Literal["compressor", "turbine"]
WP100_CHARACTERISTIC_SCHEMA = "engine-agent-characteristic-v1"
WP100_DESIGN_SPEED_RPM = 61000.0

_MAP_ROOT = Path(__file__).resolve().parent / "performance" / "resources" / "maps"
_MAP_SPECS = MappingProxyType(
    {
        "compressor": {
            "map_name": "CompMap_WP100",
            "relative_path": Path("CompressorMap") / "CompMap_WP100" / "CompMap_WP100.data",
            "metric_names": (
                "corrected_mass_flow_kg_s",
                "pressure_ratio",
                "isentropic_efficiency",
            ),
        },
        "turbine": {
            "map_name": "TurbMap_WP100",
            "relative_path": Path("TurbineMap") / "TurbMap_WP100" / "TurbMap_WP100.data",
            "metric_names": (
                "corrected_mass_flow_kg_s",
                "expansion_ratio",
                "isentropic_efficiency",
            ),
        },
    }
)
_SPEED_LINE = re.compile(
    r"^\s*Speed\s*:\s*(?P<speed>[+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class WP100CharacteristicDataset:
    component: CharacteristicComponent
    map_name: str
    speed_fraction: float
    design_speed_rpm: float
    source_path: Path
    source_sha256: str
    rows: tuple[Mapping[str, float | int], ...]

    @property
    def rotation_speed_rpm(self) -> float:
        return self.design_speed_rpm * self.speed_fraction

    def as_dict(self) -> dict[str, Any]:
        from engine_agent.core.provenance import source_metadata

        return {
            **source_metadata(
                "reference_map",
                reference={
                    "name": self.map_name,
                    "file_name": self.source_path.name,
                    "sha256": self.source_sha256,
                    "speed_definition": "fraction_of_design_speed",
                    "design_speed_rpm": self.design_speed_rpm,
                },
            ),
            "schema": WP100_CHARACTERISTIC_SCHEMA,
            "component": self.component,
            "speed_fraction": self.speed_fraction,
            "speed_percent": self.speed_fraction * 100.0,
            "design_speed_rpm": self.design_speed_rpm,
            "rotation_speed_rpm": self.rotation_speed_rpm,
            "source": {
                "type": "reference_map",
                "name": self.map_name,
                "sha256": self.source_sha256,
            },
            "point_count": len(self.rows),
            "rows": [dict(row) for row in self.rows],
        }


@dataclass(frozen=True, slots=True)
class WP100CharacteristicOutputs:
    dataset: WP100CharacteristicDataset
    csv_path: Path
    json_path: Path
    png_path: Path


def wp100_map_root() -> Path:
    """Return the packaged map root consumed by the 0D weak-coupling solver."""

    return _MAP_ROOT


def wp100_map_path(component: CharacteristicComponent) -> Path:
    spec = _component_spec(component)
    return (_MAP_ROOT / spec["relative_path"]).resolve()


def load_wp100_characteristic(
    component: CharacteristicComponent,
    *,
    speed_fraction: float = 1.0,
    source_path: str | Path | None = None,
) -> WP100CharacteristicDataset:
    """Parse one exact speed line from the native TurboMap ``.data`` file."""

    spec = _component_spec(component)
    requested_speed = _finite_positive(speed_fraction, "speed_fraction")
    source = (
        Path(source_path).expanduser().resolve()
        if source_path is not None
        else wp100_map_path(component)
    )
    if not source.is_file():
        raise FileNotFoundError(f"{component} characteristic map is missing: {source}")

    active = False
    found = False
    raw_rows: list[tuple[float, float, float]] = []
    for line_number, raw_line in enumerate(
        source.read_text(encoding="utf-8").splitlines(), start=1
    ):
        speed_match = _SPEED_LINE.match(raw_line)
        if speed_match is not None:
            speed = _finite_positive(speed_match.group("speed"), "map speed")
            if active:
                break
            active = math.isclose(
                speed,
                requested_speed,
                rel_tol=0.0,
                abs_tol=1.0e-9,
            )
            found = found or active
            continue
        if not active:
            continue
        stripped = raw_line.strip()
        if not stripped:
            continue
        values = stripped.split()
        if len(values) != 3:
            raise ValueError(f"invalid {component} characteristic row at {line_number}")
        parsed = tuple(
            _finite_positive(value, f"{component} characteristic value") for value in values
        )
        raw_rows.append(parsed)

    if not found:
        raise ValueError(f"{component} characteristic has no speed fraction {requested_speed:g}")
    if len(raw_rows) < 2:
        raise ValueError(f"{component} speed {requested_speed:g} has fewer than two points")

    metric_names = tuple(spec["metric_names"])
    rows: list[Mapping[str, float | int]] = []
    for point_index, values in enumerate(raw_rows, start=1):
        efficiency = values[2]
        if efficiency > 1.0:
            raise ValueError(f"{component} efficiency exceeds one at point {point_index}")
        rows.append(
            MappingProxyType(
                {
                    "point_index": point_index,
                    "speed_fraction": requested_speed,
                    "rotation_speed_rpm": requested_speed * WP100_DESIGN_SPEED_RPM,
                    **dict(zip(metric_names, values, strict=True)),
                }
            )
        )
    return WP100CharacteristicDataset(
        component=component,
        map_name=str(spec["map_name"]),
        speed_fraction=requested_speed,
        design_speed_rpm=WP100_DESIGN_SPEED_RPM,
        source_path=source,
        source_sha256=_sha256(source),
        rows=tuple(rows),
    )


def write_wp100_characteristic(
    component: CharacteristicComponent,
    output_dir: str | Path,
    *,
    speed_fraction: float = 1.0,
) -> WP100CharacteristicOutputs:
    """Write browser-ready CSV, JSON and PNG outputs for one speed line."""

    dataset = load_wp100_characteristic(component, speed_fraction=speed_fraction)
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    stem = f"{component}_characteristic_speed_{dataset.speed_fraction * 100:g}"
    csv_path = root / f"{stem}.csv"
    json_path = root / f"{stem}.json"
    png_path = root / f"{stem}.png"

    fieldnames = list(dataset.rows[0])
    temporary_csv = csv_path.with_name(f".{csv_path.name}.tmp")
    with temporary_csv.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(dataset.rows)
    os.replace(temporary_csv, csv_path)

    _atomic_text(
        json_path,
        json.dumps(dataset.as_dict(), ensure_ascii=False, indent=2) + "\n",
    )
    _plot_dataset(dataset, png_path)
    return WP100CharacteristicOutputs(dataset, csv_path, json_path, png_path)


def _plot_dataset(dataset: WP100CharacteristicDataset, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = dataset.rows
    x_values = [float(row["corrected_mass_flow_kg_s"]) for row in rows]
    figure, (upper, lower) = plt.subplots(2, 1, figsize=(7.4, 7.2), dpi=160)
    if dataset.component == "compressor":
        upper.plot(
            x_values,
            [float(row["pressure_ratio"]) for row in rows],
            marker="o",
            linewidth=1.8,
            markersize=4,
        )
        upper.set_ylabel("Total pressure ratio")
        lower.set_xlabel("Corrected mass flow (kg/s)")
    else:
        expansion_ratio = [float(row["expansion_ratio"]) for row in rows]
        upper.plot(
            expansion_ratio,
            x_values,
            marker="o",
            linewidth=1.8,
            markersize=4,
        )
        upper.set_ylabel("Corrected mass flow (kg/s)")
        lower.set_xlabel("Expansion ratio")
        x_values = expansion_ratio
    lower.plot(
        x_values,
        [float(row["isentropic_efficiency"]) for row in rows],
        marker="s",
        color="#d97706",
        linewidth=1.8,
        markersize=4,
    )
    lower.set_ylabel("Isentropic efficiency")
    for axis in (upper, lower):
        axis.grid(True, linestyle="--", linewidth=0.55, alpha=0.45)
    figure.suptitle(
        f"{dataset.component.title()} Characteristic at "
        f"{dataset.speed_fraction * 100:g}% Speed\nWP100 reference data; no new CFD"
    )
    figure.tight_layout()
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        figure.savefig(temporary, format="png")
        os.replace(temporary, path)
    finally:
        plt.close(figure)
        temporary.unlink(missing_ok=True)


def _component_spec(component: str) -> Mapping[str, Any]:
    try:
        return _MAP_SPECS[component]
    except KeyError as exc:
        raise ValueError(f"unsupported characteristic component: {component}") from exc


def _finite_positive(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive finite number")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive finite number") from exc
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError(f"{name} must be a positive finite number")
    return result


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_text(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8", newline="\n")
    os.replace(temporary, path)


__all__ = [
    "CharacteristicComponent",
    "WP100_CHARACTERISTIC_SCHEMA",
    "WP100_DESIGN_SPEED_RPM",
    "WP100CharacteristicDataset",
    "WP100CharacteristicOutputs",
    "load_wp100_characteristic",
    "wp100_map_path",
    "wp100_map_root",
    "write_wp100_characteristic",
]
