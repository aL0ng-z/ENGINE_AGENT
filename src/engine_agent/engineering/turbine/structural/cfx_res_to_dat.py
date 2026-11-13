"""Export one CFX blade-boundary temperature field to four-column ASCII."""

from __future__ import annotations

import argparse
import json
import os
from engine_agent.platform.process import CommandRunner, CommandSpec
import sys
import tempfile
from pathlib import Path

import h5py
import numpy as np


def _isolated_cfx_environment(cfx5export: Path) -> dict[str, str]:
    """Keep Conda HDF5 DLLs out of the commercial CFX exporter process."""

    environment = dict(os.environ)
    conda_roots: list[Path] = []
    for candidate in (environment.get("CONDA_PREFIX"), sys.prefix):
        if not candidate:
            continue
        prefix = Path(candidate).expanduser().resolve()
        conda_roots.append(prefix)
        if prefix.parent.name.casefold() == "envs":
            conda_roots.append(prefix.parent.parent)

    def is_conda_path(value: str) -> bool:
        try:
            resolved = Path(value).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        return any(
            resolved == root or resolved.is_relative_to(root)
            for root in conda_roots
        )

    path_items = [
        item
        for item in environment.get("PATH", "").split(os.pathsep)
        if item and not is_conda_path(item)
    ]
    cfx_bin = cfx5export.parent.resolve()
    environment["PATH"] = os.pathsep.join(
        [str(cfx_bin / "winnt-amd64"), str(cfx_bin), *path_items]
    )
    for name in ("HDF5_DIR", "HDF5_PLUGIN_PATH"):
        environment.pop(name, None)
    return environment


def read_cgns_boundary(
    cgns_file: Path,
    zone_name: str,
    boundary_name: str,
    variable: str = "Temperature",
    temperature_unit: str = "celsius",
) -> np.ndarray:
    with h5py.File(cgns_file, "r") as data:
        zone = data["Base"][zone_name]
        point_ids = np.unique(
            zone["ZoneBC"][boundary_name]["PointList"][" data"][:].reshape(-1)
        ).astype(np.int64)
        indices = point_ids - 1
        coordinates = zone["GridCoordinates"]
        xyz = np.column_stack(
            [coordinates[name][" data"][:][indices] for name in (
                "CoordinateX",
                "CoordinateY",
                "CoordinateZ",
            )]
        )
        temperature = zone["FlowSolution"][variable][" data"][:][indices]

    if temperature_unit == "celsius":
        temperature = temperature - 273.15
    return np.column_stack((xyz, temperature))


def export_boundary(
    res_file: Path,
    output_file: Path,
    cfx5export: Path,
    domain: int,
    zone: str,
    boundary: str,
    variable: str = "Temperature",
    temperature_unit: str = "celsius",
    *,
    run_command=None,
) -> dict:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cfx_export_", dir=output_file.parent) as directory:
        cgns_file = Path(directory) / "boundary.cgns"
        command = [
                str(cfx5export),
                "-cgns",
                "-corrected",
                "-cgns-version",
                "Latest",
                "-HDF5",
                "-name",
                str(cgns_file),
                "-user",
                "3",
                "-domain",
                str(domain),
                "-boundaries-as-nodes",
                "-one-file-for-transient-cases",
                str(res_file),
            ]
        environment = _isolated_cfx_environment(cfx5export)
        if run_command is not None:
            run_command(command, output_file.parent, env=environment)
        else:
            CommandRunner().run(CommandSpec(command, cwd=output_file.parent,
                env=environment, check=True, timeout=3600, capture_output=False))
        values = read_cgns_boundary(
            cgns_file, zone, boundary, variable, temperature_unit
        )

    np.savetxt(output_file, values, fmt="%.9e")
    temperatures = values[:, 3]
    return {
        "domain": domain,
        "zone": zone,
        "boundary": boundary,
        "variable": variable,
        "temperature_unit": temperature_unit,
        "sample_count": int(len(values)),
        "temperature_min": float(temperatures.min()),
        "temperature_max": float(temperatures.max()),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("res", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cfx5export", type=Path, required=True)
    parser.add_argument("--domain", type=int, default=1)
    parser.add_argument("--zone", default="rotor")
    parser.add_argument("--boundary", default="r_blade")
    parser.add_argument("--variable", default="Temperature")
    parser.add_argument("--temperature-unit", choices=("celsius", "kelvin"), default="celsius")
    parser.add_argument("--metadata", type=Path)
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    metadata = export_boundary(
        args.res.resolve(),
        args.output.resolve(),
        args.cfx5export.resolve(),
        args.domain,
        args.zone,
        args.boundary,
        args.variable,
        args.temperature_unit,
    )
    if args.metadata:
        args.metadata.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
