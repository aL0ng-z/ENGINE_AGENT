#!/usr/bin/env python3
"""燃烧室目标驱动生成式设计的当前候选方案实现。"""

from __future__ import annotations

import argparse
import math
import os
import random
import secrets
import shutil
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import IO, Mapping, Sequence

from .common import (
    DEFAULT_CATALOG_PATH,
    GEOMETRY_IDS,
    PROJECT_ROOT,
    ValidationError,
    load_geometry_catalog,
    write_json_atomic,
)


@dataclass(frozen=True)
class DesignTargets:
    """燃烧室目标驱动生成式设计输入契约。"""

    efficiency_target: float
    pressure_loss_target_pct: float
    temperature_rise_target_k: float
    air_mass_flow: float

    def __post_init__(self) -> None:
        values = {
            "efficiency_target": self.efficiency_target,
            "pressure_loss_target_pct": self.pressure_loss_target_pct,
            "temperature_rise_target_k": self.temperature_rise_target_k,
            "air_mass_flow": self.air_mass_flow,
        }
        for name, value in values.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValidationError(f"{name} 必须是有限数")
            if not math.isfinite(float(value)):
                raise ValidationError(f"{name} 必须是有限数")
        if not 0 < float(self.efficiency_target) <= 1:
            raise ValidationError("efficiency_target 必须满足 0 < eta <= 1")
        if float(self.pressure_loss_target_pct) < 0:
            raise ValidationError("pressure_loss_target_pct 不能为负数")
        if float(self.temperature_rise_target_k) <= 0:
            raise ValidationError("temperature_rise_target_k 必须为正数")
        if float(self.air_mass_flow) <= 0:
            raise ValidationError("air_mass_flow 必须为正数")

    def as_json(self) -> dict[str, float]:
        return {
            "efficiency_target": float(self.efficiency_target),
            "pressure_loss_target_pct": float(self.pressure_loss_target_pct),
            "temperature_rise_target_k": float(self.temperature_rise_target_k),
            "air_mass_flow_kg_s": float(self.air_mass_flow),
        }


def _positive_finite(value: object, label: str) -> float:
    if isinstance(value, bool):
        raise ValidationError(f"{label} 必须是正有限数")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{label} 不是有效数字：{value!r}") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValidationError(f"{label} 必须是正有限数：{value!r}")
    return number


def _validate_hole_rows(value: object, label: str) -> list[dict[str, object]]:
    if not isinstance(value, list) or not value:
        raise ValidationError(f"{label} 必须是非空数组")
    checked: list[dict[str, object]] = []
    for index, row in enumerate(value, start=1):
        context = f"{label}[{index}]"
        if not isinstance(row, dict):
            raise ValidationError(f"{context} 必须是对象")
        missing = {
            "diameter_mm",
            "reference_center_xyz_mm",
            "count",
        } - set(row)
        if missing:
            raise ValidationError(f"{context} 缺少字段：{', '.join(sorted(missing))}")
        diameter = _positive_finite(row["diameter_mm"], f"{context}.diameter_mm")
        center = row["reference_center_xyz_mm"]
        if not isinstance(center, list) or len(center) != 3:
            raise ValidationError(
                f"{context}.reference_center_xyz_mm 必须含三个 mm 坐标"
            )
        coordinates: list[float] = []
        for coordinate in center:
            if isinstance(coordinate, bool):
                raise ValidationError(f"{context} 的孔心坐标必须是有限数")
            try:
                number = float(coordinate)
            except (TypeError, ValueError) as exc:
                raise ValidationError(f"{context} 的孔心坐标必须是有限数") from exc
            if not math.isfinite(number):
                raise ValidationError(f"{context} 的孔心坐标必须是有限数")
            coordinates.append(number)
        count = row["count"]
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValidationError(f"{context}.count 必须是正整数")
        checked.append(
            {
                "diameter_mm": diameter,
                "reference_center_xyz_mm": coordinates,
                "count": count,
            }
        )
    return checked


def _resolve_geometry_asset(
    asset_root: Path, relative_value: object, expected_suffix: str, label: str
) -> tuple[str, Path]:
    if not isinstance(relative_value, str) or not relative_value:
        raise ValidationError(f"{label} 必须是非空相对路径")
    relative = PurePosixPath(relative_value)
    if relative.is_absolute() or ".." in relative.parts or relative.name in {"", "."}:
        raise ValidationError(f"{label} 不是合法的资产相对路径：{relative_value!r}")
    if relative.suffix.lower() != expected_suffix.lower():
        raise ValidationError(f"{label} 必须使用 {expected_suffix} 文件")
    root = asset_root.resolve()
    candidate = (root / Path(*relative.parts)).resolve(strict=False)
    try:
        valid = (
            candidate.is_relative_to(root)
            and candidate.is_file()
            and candidate.stat().st_size > 0
        )
    except OSError:
        valid = False
    if not valid:
        raise ValidationError(f"{label} 缺失、为空、不是普通文件或路径逃逸：{candidate}")
    return relative.as_posix(), candidate


def validate_geometry_record(
    record: Mapping[str, object], *, asset_root: Path
) -> tuple[dict[str, object], Path, Path]:
    """校验设计所需的完整静态记录和两个几何文件。"""

    geometry_id = record.get("geometry_id")
    if geometry_id not in GEOMETRY_IDS:
        raise ValidationError(f"未知 geometry_id：{geometry_id!r}")
    main_rows = _validate_hole_rows(record.get("main_hole_rows"), "main_hole_rows")
    dilution_rows = _validate_hole_rows(
        record.get("dilution_hole_rows"), "dilution_hole_rows"
    )
    cooling = _positive_finite(
        record.get("cooling_hole_diameter_mm"), "cooling_hole_diameter_mm"
    )
    fluid_relative, fluid_source = _resolve_geometry_asset(
        asset_root, record.get("fluid_geometry"), ".x_t", "fluid_geometry"
    )
    solid_relative, solid_source = _resolve_geometry_asset(
        asset_root, record.get("solid_geometry"), ".STEP", "solid_geometry"
    )
    normalized = {
        "geometry_id": geometry_id,
        "main_hole_rows": main_rows,
        "dilution_hole_rows": dilution_rows,
        "cooling_hole_diameter_mm": cooling,
        "fluid_geometry": fluid_relative,
        "solid_geometry": solid_relative,
    }
    return normalized, fluid_source, solid_source


def choose_geometry_id(seed: int | None = None) -> str:
    """从当前候选空间生成一个可复现的几何方案标识。"""

    return choose_geometry_ids(1, seed=seed)[0]


def choose_geometry_ids(count: int, seed: int | None = None) -> list[str]:
    """从十套候选几何中无放回抽取指定数量的方案。"""

    generator: random.Random
    if isinstance(count, bool) or not isinstance(count, int):
        raise ValidationError("candidate_count 必须是整数")
    if count < 1 or count > len(GEOMETRY_IDS):
        raise ValidationError(
            f"candidate_count 必须在 1–{len(GEOMETRY_IDS)} 之间"
        )
    if seed is None:
        generator = secrets.SystemRandom()
    else:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValidationError("seed 必须是整数")
        generator = random.Random(seed)
    return list(generator.sample(GEOMETRY_IDS, count))


def default_output_path() -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    return PROJECT_ROOT / "var" / "runs" / "combustion" / "design" / f"run_{timestamp}"


def export_design(
    targets: DesignTargets,
    *,
    seed: int | None = None,
    geometry_id: str | None = None,
    output: Path | str | None = None,
    catalog_path: Path | str = DEFAULT_CATALOG_PATH,
) -> dict[str, object]:
    """生成并以目录级事务导出几何和 ``design.json``。"""

    catalog_source = Path(catalog_path).resolve()
    catalog = load_geometry_catalog(catalog_source)
    geometry_id = choose_geometry_id(seed) if geometry_id is None else geometry_id
    if geometry_id not in catalog:
        raise ValidationError(f"未知 geometry_id：{geometry_id!r}")
    normalized, fluid_source, solid_source = validate_geometry_record(
        catalog[geometry_id], asset_root=catalog_source.parent
    )

    target = (Path(output) if output is not None else default_output_path()).resolve()
    if target.exists():
        raise ValidationError(f"设计输出目录已存在：{target}")
    if target.name in {"", ".", ".."}:
        raise ValidationError(f"设计输出路径无效：{target}")
    parent = target.parent
    if parent.exists() and not parent.is_dir():
        raise ValidationError(f"设计输出父路径不是目录：{parent}")
    parent.mkdir(parents=True, exist_ok=True)

    fluid_name = f"{geometry_id}_fluid.x_t"
    solid_name = f"{geometry_id}_solid.STEP"
    payload: dict[str, object] = {
        "targets": targets.as_json(),
        "seed": seed,
        "geometry_id": geometry_id,
        "main_hole_rows": normalized["main_hole_rows"],
        "dilution_hole_rows": normalized["dilution_hole_rows"],
        "cooling_hole_diameter_mm": normalized["cooling_hole_diameter_mm"],
        "fluid_geometry": fluid_name,
        "solid_geometry": solid_name,
    }

    temporary = parent / f".{target.name}.tmp-{uuid.uuid4().hex}"
    try:
        temporary.mkdir(parents=False, exist_ok=False)
        shutil.copyfile(fluid_source, temporary / fluid_name)
        shutil.copyfile(solid_source, temporary / solid_name)
        write_json_atomic(temporary / "design.json", payload)
        produced = {item.name for item in temporary.iterdir()}
        expected = {fluid_name, solid_name, "design.json"}
        if produced != expected:
            raise ValidationError(
                f"设计临时目录产物不完整：期望 {sorted(expected)}，实际 {sorted(produced)}"
            )
        os.replace(temporary, target)
    except Exception:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)
        raise
    return payload


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成一套目标驱动燃烧室参数方案")
    parser.add_argument("--efficiency-target", type=float, required=True)
    parser.add_argument("--pressure-loss-target-pct", type=float, required=True)
    parser.add_argument("--temperature-rise-target-k", type=float, required=True)
    parser.add_argument("--air-mass-flow", type=float, required=True)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--catalog",
        type=Path,
        default=DEFAULT_CATALOG_PATH,
        help=argparse.SUPPRESS,
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    console: IO[str] | None = None,
    error_console: IO[str] | None = None,
) -> int:
    args = build_argument_parser().parse_args(argv)
    stdout = console if console is not None else sys.stdout
    stderr = error_console if error_console is not None else sys.stderr
    try:
        targets = DesignTargets(
            efficiency_target=args.efficiency_target,
            pressure_loss_target_pct=args.pressure_loss_target_pct,
            temperature_rise_target_k=args.temperature_rise_target_k,
            air_mass_flow=args.air_mass_flow,
        )
        output = args.output if args.output is not None else default_output_path()
        payload = export_design(
            targets,
            seed=args.seed,
            output=output,
            catalog_path=args.catalog,
        )
        stdout.write(
            f"已生成 {payload['geometry_id']}，设计文件写入 {Path(output).resolve()}\n"
        )
        stdout.flush()
        return 0
    except (ValidationError, OSError) as exc:
        stderr.write(f"错误：{exc}\n")
        stderr.flush()
        return 2


def configure_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    configure_standard_streams()
    raise SystemExit(main())
