"""Run a turbine rotor thermal-centrifugal structural calculation."""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from engine_agent.platform.process import CommandRunner, CommandSpec

from engine_agent.engineering.turbine._project_config import project_root

from .cfx_res_to_dat import export_boundary
from .rotor_from_geomturbo import extract_row


ROOT = Path(__file__).resolve().parent
ASSETS = project_root() / "var" / "assets" / "turbine" / "structural"
DEFAULT_CONFIG = ASSETS / "config.json"
ASSET_NAMES = (
    "Blade_DTrans.exe",
    "Blade_mesh.exe",
    "TChazhi.exe",
    "CacuTemp_3D20.exe",
    "Solve_3D20.exe",
    "libiomp5md.dll",
)
_FLOAT = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
STRUCTURAL_CORE_COUNT = 30


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def read_rotation_speed(geometry_text: str) -> float:
    values = re.findall(rf"(?im)^\s*ROTATION_SPEED\s+({_FLOAT})\s*$", geometry_text)
    if len(values) != 1:
        raise ValueError(f"Expected one ROTATION_SPEED, found {len(values)}")
    return float(values[0])


def resolve_rpm(cli_rpm: float | None, config: dict, geometry_text: str) -> float:
    if cli_rpm is not None:
        return cli_rpm
    configured = config["rotation"].get("rpm")
    return float(configured) if configured is not None else read_rotation_speed(geometry_text)


def rpm_to_rad_s(rpm: float) -> float:
    return rpm * 2.0 * math.pi / 60.0


def write_mesh_parameters(path: Path, values: list[float]) -> None:
    path.write_text("\n".join(str(value) for value in values) + "\n", encoding="ascii")


def write_structural_boundary(path: Path, rotation: dict, constraint: dict) -> float:
    axis_codes = {"x": 31, "y": 32, "z": 33}
    omega = rpm_to_rad_s(float(rotation["rpm"]))
    values = {31: 0.0, 32: 0.0, 33: 0.0}
    values[axis_codes[rotation["axis"].lower()]] = omega
    lines = [f"{code} {values[code]:.12g}" for code in (31, 32, 33)]
    lines.append(f"{int(constraint['code'])} {int(constraint['surface'])}")
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return omega


def write_structural_material(path: Path, material: dict) -> None:
    elastic = material["elastic"]
    expansion = material["thermal_expansion"]
    lines = ["1", f"1 {len(elastic)} {len(expansion)} 1"]
    lines.extend(
        f"1 2 {row['temperature']} {row['young_modulus']} {row['poisson_ratio']}"
        for row in elastic
    )
    lines.extend(
        f"1 3 {row['temperature']} {row['coefficient']}" for row in expansion
    )
    lines.append(f"1 4 {material['density']}")
    path.write_text("\n".join(lines) + "\n", encoding="ascii")


def write_thermal_material(path: Path, thermal_material: dict) -> None:
    conductivity = thermal_material["conductivity"]
    lines = ["1", f"1 {len(conductivity)}"]
    lines.extend(f"{row['temperature']} {row['value']}" for row in conductivity)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")


def run_program(command: list[str | Path], work_dir: Path, *, env=None) -> None:
    environment = dict(os.environ)
    environment["OMP_NUM_THREADS"] = str(STRUCTURAL_CORE_COUNT)
    environment["MKL_NUM_THREADS"] = str(STRUCTURAL_CORE_COUNT)
    CommandRunner().run(CommandSpec(command, cwd=work_dir, check=True,
        env=env or environment, timeout=3600, capture_output=False))


def require_nonempty(work_dir: Path, *names: str) -> None:
    for name in names:
        path = work_dir / name
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"Missing output: {path}")


def read_mesh_shape(path: Path) -> tuple[int, int]:
    fields = path.read_text(encoding="ascii").splitlines()[0].split()
    return int(fields[0]), int(fields[1])


def read_temperature_file(path: Path, has_header: bool) -> dict:
    lines = [line for line in path.read_text(encoding="ascii").splitlines() if line.strip()]
    data = lines[1:] if has_header else lines
    values = [float(line.split()[1]) for line in data]
    return {"node_count": len(values), "minimum": min(values), "maximum": max(values)}


def convert_nt_to_rth(nt_path: Path, rth_path: Path, node_count: int) -> dict:
    temperatures: list[float] = []
    for line in nt_path.read_text(encoding="ascii").splitlines():
        if not line.strip():
            continue
        node_id, value = line.split()
        if int(node_id) != len(temperatures):
            raise ValueError("Nt.dat node ids must be contiguous and zero-based")
        temperatures.append(float(value))
    if len(temperatures) != node_count:
        raise ValueError(f"Nt.dat has {len(temperatures)} nodes; expected {node_count}")

    with rth_path.open("w", encoding="ascii", newline="\n") as stream:
        stream.write(f"{node_count}\n")
        for node_id, value in enumerate(temperatures, start=1):
            stream.write(f"{node_id} {value:.10e}\n")
    return {
        "node_count": node_count,
        "minimum": min(temperatures),
        "maximum": max(temperatures),
    }


def read_equivalent_stress(path: Path) -> tuple[float, float]:
    for line in path.read_text(encoding="gbk", errors="replace").splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[0] == "7":
            return float(fields[1]), float(fields[2])
    raise ValueError(f"Equivalent stress row not found in {path}")


def prepare_run_directory(output_dir: Path | None, case_name: str) -> Path:
    if output_dir is None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_dir = ROOT / "runs" / f"{case_name}_{stamp}"
    output_dir = output_dir.expanduser().resolve()
    if output_dir.exists():
        raise FileExistsError(output_dir)
    (output_dir / "work").mkdir(parents=True)
    (output_dir / "results").mkdir()
    return output_dir


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geom", type=Path, required=True)
    parser.add_argument("--res", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--rpm", type=float)
    parser.add_argument("--cfx5export", type=Path)
    parser.add_argument("--output-dir", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, run_command=None) -> int:
    execute = run_command or run_program
    args = parse_args(argv)
    geom = args.geom.expanduser().resolve()
    res = args.res.expanduser().resolve()
    config = load_config(args.config.expanduser().resolve())
    run_dir = prepare_run_directory(args.output_dir, geom.stem)
    work = run_dir / "work"
    results = run_dir / "results"

    for name in ASSET_NAMES:
        shutil.copy2(args.config.expanduser().resolve().parent / name, work / name)

    rotor_geom = work / f"{geom.stem}_{config['rotor_row']}.geomTurbo"
    extract_row(geom, rotor_geom, config["rotor_row"])
    geometry_text = rotor_geom.read_text(encoding="utf-8")
    rpm = resolve_rpm(args.rpm, config, geometry_text)

    resolved = copy.deepcopy(config)
    resolved["rotation"]["rpm"] = rpm
    cfx5export = (
        args.cfx5export.expanduser().resolve()
        if args.cfx5export
        else Path(resolved["cfx"]["cfx5export"]).expanduser().resolve()
    )
    resolved["cfx"]["cfx5export"] = str(cfx5export)
    omega = write_structural_boundary(
        work / "strBC.dat", resolved["rotation"], resolved["constraint"]
    )
    resolved["rotation"]["omega_rad_s"] = omega
    write_json(run_dir / "resolved_config.json", resolved)

    (work / "Bladename.dat").write_text(rotor_geom.name + "\n", encoding="ascii")
    write_mesh_parameters(work / "MeshPar.dat", resolved["mesh_parameters"])
    write_structural_material(work / "strmat.dat", resolved["material"])
    write_thermal_material(work / "Tmat.dat", resolved["thermal_material"])

    execute([work / "Blade_DTrans.exe"], work)
    require_nonempty(work, "PSdata.dat", "para.dat")
    execute([work / "Blade_mesh.exe"], work)
    require_nonempty(work, "FEM_3D20.dat", "bdsurface.dat", "nodeFxyz.dat")
    nodes, elements = read_mesh_shape(work / "FEM_3D20.dat")

    cfx = resolved["cfx"]
    cfx_temperature = export_boundary(
        res,
        work / "cfx_surface_temperature.dat",
        cfx5export,
        int(cfx["domain"]),
        cfx["zone"],
        cfx["boundary"],
        cfx["variable"],
        cfx["temperature_unit"],
        run_command=execute,
    )

    execute(
        [
            work / "TChazhi.exe",
            "--source",
            "cfx_surface_temperature.dat",
            "--target",
            "nodeFxyz.dat",
            "--mesh",
            "FEM_3D20.dat",
            "--output",
            "TBc.dat",
            "--diagnostics",
            "temperature_mapping_diagnostics.csv",
            "--source-scale",
            str(cfx["source_scale"]),
            "--target-scale",
            str(cfx["target_scale"]),
            "--alignment",
            cfx["alignment"],
        ],
        work,
    )
    require_nonempty(work, "TBc.dat", "temperature_mapping_diagnostics.csv")
    mapped_temperature = read_temperature_file(work / "TBc.dat", has_header=True)

    execute([work / "CacuTemp_3D20.exe"], work)
    require_nonempty(work, "Nt.dat")
    volume_temperature = convert_nt_to_rth(
        work / "Nt.dat", work / "nT.rth", nodes
    )

    execute([work / "Solve_3D20.exe"], work)
    require_nonempty(work, "tecplot.plt", "应力计算结果.dat", "file.log")
    log = (work / "file.log").read_text(encoding="gbk", errors="replace")
    if "Solution is done!" not in log or "Cannot open the file nT.rth" in log:
        raise RuntimeError("Structural solver did not load the temperature field")
    stress_max, stress_min = read_equivalent_stress(work / "应力计算结果.dat")

    final_files = (
        "tecplot.plt",
        "应力计算结果.dat",
        "file.log",
        "temperature_mapping_diagnostics.csv",
    )
    for name in final_files:
        shutil.copy2(work / name, results / name)

    summary = {
        "status": "succeeded",
        "component": "turbine",
        "inputs": {"geomturbo": str(geom), "cfx_result": str(res)},
        "rotor_row": resolved["rotor_row"],
        "rotation": resolved["rotation"],
        "mesh": {"nodes": nodes, "elements": elements},
        "compute": {"cores": STRUCTURAL_CORE_COUNT},
        "loads": {"rotation": True, "temperature": True, "pressure": False},
        "temperature": {
            "cfx_surface": cfx_temperature,
            "mapped_surface": mapped_temperature,
            "volume": volume_temperature,
        },
        "stress": {
            "max_equivalent": stress_max,
            "min_equivalent": stress_min,
            "unit": "solver_raw",
            "verdict": "not_evaluated",
        },
        "results": {name: str(results / name) for name in final_files},
    }
    write_json(run_dir / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
