#!/usr/bin/env python3
"""燃烧室设计与 Fluent 流水线共用数据合同、路径和原子写入。"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Mapping, Sequence

CSV_HEADERS = (
    "CASE_ID",
    "GEOMETRY_ID",
    "MFR_A",
    "MFR_F",
    "P0",
    "T_F",
    "T_A",
    "FUEL_LHV",
    "ITS",
    "OUT",
)
GEOMETRY_IDS = tuple(f"scheme_{index:02d}" for index in range(1, 11))
GEOMETRY_ID_SET = frozenset(GEOMETRY_IDS)
from engine_agent.core.component_contracts import COMBUSTION_SECTOR_COUNT

PROJECT_ROOT = Path(__file__).resolve().parents[4]
ASSET_ROOT = PROJECT_ROOT / "var" / "assets" / "combustion"
DEFAULT_CATALOG_PATH = ASSET_ROOT / "geometry" / "geometry_catalog.json"

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "CLOCK$",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


class PipelineError(Exception):
    """设计或仿真流水线中可向用户报告的错误基类。"""


class ValidationError(PipelineError):
    """输入、路径、静态资产或模板未通过预检。"""


# 保留旧执行器的公开异常名，便于迁移调用方和测试。
BatchError = PipelineError


@dataclass(frozen=True)
class ProjectPaths:
    """从 ``Code`` 根目录派生的唯一路径合同。"""

    root: Path
    assets: Path
    geometry_catalog: Path
    design_point_case: Path
    design_point_data: Path
    journal_template: Path
    design_outputs: Path
    simulation_outputs: Path
    output_root: Path | None = None

    @classmethod
    def from_root(cls, root: Path | str, *, asset_dir=None, data_dir=None) -> "ProjectPaths":
        root_path = Path(root).resolve()
        assets = (Path(asset_dir).resolve() if asset_dir is not None else root_path / "var" / "assets") / "combustion"
        geometry_assets = assets / "geometry"
        simulation_assets = assets / "fluent"
        design_point = simulation_assets / "design_point"
        output_root = Path(data_dir).resolve() if data_dir is not None else root_path
        runs = (output_root / "runs" if data_dir is not None else root_path / "var" / "runs") / "combustion"
        return cls(
            root=root_path,
            assets=assets,
            geometry_catalog=geometry_assets / "geometry_catalog.json",
            design_point_case=design_point / "100G_DP.cas.h5",
            design_point_data=design_point / "100G_DP.dat.h5",
            journal_template=simulation_assets / "run.jou.template",
            design_outputs=runs / "design",
            simulation_outputs=runs / "simulation",
            output_root=output_root,
        )


def _positive_float(value: object, field: str, context: str) -> float:
    if isinstance(value, bool):
        raise ValidationError(f"{context}的 {field} 必须是正有限数")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{context}的 {field} 不是有效数字：{value!r}") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValidationError(f"{context}的 {field} 必须是正有限数：{value!r}")
    return number


def _positive_integer(value: object, field: str, context: str) -> int:
    if isinstance(value, bool):
        raise ValidationError(f"{context}的 {field} 必须是正整数")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdecimal():
        number = int(value.strip())
    else:
        raise ValidationError(f"{context}的 {field} 必须是正整数：{value!r}")
    if number <= 0:
        raise ValidationError(f"{context}的 {field} 必须是正整数：{value!r}")
    return number


def _validate_case_id(value: object, context: str) -> str:
    if not isinstance(value, str) or not _SAFE_NAME_RE.fullmatch(value):
        raise ValidationError(
            f"{context}的 CASE_ID 仅允许字母、数字、点、下划线和连字符：{value!r}"
        )
    return value


def _validate_geometry_id(value: object, context: str) -> str:
    if not isinstance(value, str) or value not in GEOMETRY_ID_SET:
        raise ValidationError(f"{context}的 GEOMETRY_ID 必须是 scheme_01～scheme_10：{value!r}")
    return value


def _validate_output_name(value: object, context: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{context}的 OUT 不是安全的单级目录名：{value!r}")
    path = PureWindowsPath(value)
    invalid = (
        not _SAFE_NAME_RE.fullmatch(value)
        or len(path.parts) != 1
        or value in {".", ".."}
        or value.endswith((" ", "."))
        or value.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
    )
    if invalid:
        raise ValidationError(f"{context}的 OUT 不是安全的单级目录名：{value!r}")
    return value


@dataclass(frozen=True)
class CaseSpec:
    """一个已完成语法与数值校验的仿真工况。"""

    case_id: str
    geometry_id: str
    mfr_a: float
    mfr_f: float
    p0: float
    t_f: float
    t_a: float
    fuel_lhv: float
    iterations: int
    out: str

    def __post_init__(self) -> None:
        context = f"工况 {self.case_id!r}"
        object.__setattr__(self, "case_id", _validate_case_id(self.case_id, context))
        object.__setattr__(self, "geometry_id", _validate_geometry_id(self.geometry_id, context))
        object.__setattr__(self, "mfr_a", _positive_float(self.mfr_a, "MFR_A", context))
        object.__setattr__(self, "mfr_f", _positive_float(self.mfr_f, "MFR_F", context))
        object.__setattr__(self, "p0", _positive_float(self.p0, "P0", context))
        object.__setattr__(self, "t_f", _positive_float(self.t_f, "T_F", context))
        object.__setattr__(self, "t_a", _positive_float(self.t_a, "T_A", context))
        object.__setattr__(self, "fuel_lhv", _positive_float(self.fuel_lhv, "FUEL_LHV", context))
        object.__setattr__(self, "iterations", _positive_integer(self.iterations, "ITS", context))
        object.__setattr__(self, "out", _validate_output_name(self.out, context))

    def parameters(self) -> dict[str, object]:
        """返回与 CSV 合同一致、可直接写入 JSON 的参数。"""

        return {
            "CASE_ID": self.case_id,
            "GEOMETRY_ID": self.geometry_id,
            "MFR_A": self.mfr_a,
            "MFR_F": self.mfr_f,
            "P0": self.p0,
            "T_F": self.t_f,
            "T_A": self.t_a,
            "FUEL_LHV": self.fuel_lhv,
            "ITS": self.iterations,
            "OUT": self.out,
        }


@dataclass(frozen=True)
class PreparedCase:
    """全部预检完成后可交给 Fluent 执行的工况。"""

    spec: CaseSpec
    journal_text: str
    output_dir: Path
    journal_path: Path
    command: list[str]


def case_from_mapping(values: Mapping[str, object], *, context: str = "工况") -> CaseSpec:
    """从一组严格字段构造工况，供 CSV 和单工况 CLI 共用。"""

    missing = [name for name in CSV_HEADERS if name not in values]
    extra = [name for name in values if name not in CSV_HEADERS]
    if missing or extra:
        details: list[str] = []
        if missing:
            details.append("缺少字段 " + ", ".join(missing))
        if extra:
            details.append("未知字段 " + ", ".join(extra))
        raise ValidationError(f"{context}数据合同不完整：" + "；".join(details))
    empty = [name for name in CSV_HEADERS if values[name] == ""]
    if empty:
        raise ValidationError(f"{context}存在空字段：{', '.join(empty)}")
    return CaseSpec(
        case_id=str(values["CASE_ID"]),
        geometry_id=str(values["GEOMETRY_ID"]),
        mfr_a=_positive_float(values["MFR_A"], "MFR_A", context),
        mfr_f=_positive_float(values["MFR_F"], "MFR_F", context),
        p0=_positive_float(values["P0"], "P0", context),
        t_f=_positive_float(values["T_F"], "T_F", context),
        t_a=_positive_float(values["T_A"], "T_A", context),
        fuel_lhv=_positive_float(values["FUEL_LHV"], "FUEL_LHV", context),
        iterations=_positive_integer(values["ITS"], "ITS", context),
        out=str(values["OUT"]),
    )


def _validate_unique_cases(cases: Sequence[CaseSpec], context: str) -> None:
    seen_ids: set[str] = set()
    seen_outputs: set[str] = set()
    for case in cases:
        case_key = case.case_id.casefold()
        output_key = case.out.casefold()
        if case_key in seen_ids:
            raise ValidationError(
                f"{context}的 CASE_ID 按 Windows 大小写不敏感规则重复：{case.case_id!r}"
            )
        if output_key in seen_outputs:
            raise ValidationError(f"{context}的 OUT 按 Windows 大小写不敏感规则重复：{case.out!r}")
        seen_ids.add(case_key)
        seen_outputs.add(output_key)


def parse_input(path: Path | str) -> list[CaseSpec]:
    """读取 UTF-8（兼容 BOM）CSV，校验固定表头与全局唯一性。"""

    source = Path(path)
    try:
        stream = source.open("r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise ValidationError(f"无法读取输入文件 {source}：{exc}") from exc

    cases: list[CaseSpec] = []
    try:
        with stream:
            reader = csv.reader(stream, strict=True)
            try:
                header = next(reader)
            except StopIteration as exc:
                raise ValidationError(f"{source} 为空") from exc
            if tuple(header) != CSV_HEADERS:
                raise ValidationError(
                    "CSV 表头必须完整且顺序固定；" f"期望 {list(CSV_HEADERS)!r}，实际 {header!r}"
                )
            for row_number, row in enumerate(reader, start=2):
                if len(row) != len(CSV_HEADERS):
                    raise ValidationError(
                        f"{source} 第 {row_number} 行应有 {len(CSV_HEADERS)} 列，"
                        f"实际为 {len(row)} 列"
                    )
                cases.append(
                    case_from_mapping(
                        dict(zip(CSV_HEADERS, row, strict=True)),
                        context=f"{source} 第 {row_number} 行",
                    )
                )
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValidationError(f"{source} 不是有效的 UTF-8 CSV：{exc}") from exc
    if not cases:
        raise ValidationError(f"{source} 不包含任何工况")
    _validate_unique_cases(cases, str(source))
    return cases


def _nonempty_regular_file(path: Path, *, label: str, allowed_root: Path) -> Path:
    """检查普通非空文件，并拒绝解析后逃逸指定根目录的链接。"""

    try:
        resolved = path.resolve(strict=True)
        root = allowed_root.resolve(strict=True)
        valid = resolved.is_relative_to(root) and resolved.is_file() and resolved.stat().st_size > 0
    except OSError:
        valid = False
        resolved = path.resolve(strict=False)
    if not valid:
        raise ValidationError(f"{label}缺失、为空、不是普通文件或路径逃逸：{path}")
    return resolved


def load_geometry_catalog(
    path: Path | str | None = None,
) -> dict[str, dict[str, object]]:
    """读取静态几何目录，并确认其几何 ID 恰好为十个规定方案。"""

    source = Path(path) if path is not None else DEFAULT_CATALOG_PATH
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"无法解析几何目录 {source}：{exc}") from exc
    if isinstance(value, dict) and isinstance(value.get("geometries"), list):
        records = value["geometries"]
    elif isinstance(value, list):
        records = value
    else:
        raise ValidationError(f"几何目录 {source} 必须是 JSON 数组")
    if not all(isinstance(record, dict) for record in records):
        raise ValidationError(f"几何目录 {source} 的每项必须是对象")
    identifiers = [record.get("geometry_id") for record in records]
    if len(identifiers) != len(set(identifiers)):
        raise ValidationError(f"几何目录 {source} 含重复 geometry_id")
    if len(records) != 10 or set(identifiers) != GEOMETRY_ID_SET:
        raise ValidationError(f"几何目录 {source} 必须恰好包含 scheme_01～scheme_10")

    assets_root = source.resolve().parent
    validated: dict[str, dict[str, object]] = {}
    for record_index, raw_record in enumerate(records, start=1):
        record = dict(raw_record)
        geometry_id = str(record["geometry_id"])
        context = f"几何目录 {source} 的 {geometry_id}"
        required = {
            "geometry_id",
            "main_hole_rows",
            "dilution_hole_rows",
            "cooling_hole_diameter_mm",
            "fluid_geometry",
            "solid_geometry",
        }
        missing = sorted(required - set(record))
        if missing:
            raise ValidationError(f"{context} 缺少字段：{', '.join(missing)}")

        for field in ("main_hole_rows", "dilution_hole_rows"):
            rows = record[field]
            if not isinstance(rows, list) or not rows:
                raise ValidationError(f"{context}的 {field} 必须是非空孔排数组")
            for row_index, row in enumerate(rows, start=1):
                row_context = f"{context}的 {field}[{row_index}]"
                if not isinstance(row, dict):
                    raise ValidationError(f"{row_context} 必须是对象")
                row_required = {"diameter_mm", "reference_center_xyz_mm", "count"}
                row_missing = sorted(row_required - set(row))
                if row_missing:
                    raise ValidationError(f"{row_context} 缺少字段：{', '.join(row_missing)}")
                _positive_float(row["diameter_mm"], "diameter_mm", row_context)
                _positive_integer(row["count"], "count", row_context)
                center = row["reference_center_xyz_mm"]
                if (
                    not isinstance(center, list)
                    or len(center) != 3
                    or any(isinstance(value, bool) for value in center)
                ):
                    raise ValidationError(
                        f"{row_context}的 reference_center_xyz_mm 必须是三个有限数"
                    )
                try:
                    center_values = [float(value) for value in center]
                except (TypeError, ValueError) as exc:
                    raise ValidationError(
                        f"{row_context}的 reference_center_xyz_mm 必须是三个有限数"
                    ) from exc
                if not all(math.isfinite(value) for value in center_values):
                    raise ValidationError(
                        f"{row_context}的 reference_center_xyz_mm 必须是三个有限数"
                    )

        _positive_float(
            record["cooling_hole_diameter_mm"],
            "cooling_hole_diameter_mm",
            context,
        )
        geometry_paths = (
            (
                "fluid_geometry",
                ".x_t",
                PurePosixPath("geometries") / geometry_id / "fluid.x_t",
            ),
            (
                "solid_geometry",
                ".STEP",
                PurePosixPath("geometries") / geometry_id / "solid.STEP",
            ),
        )
        for field, suffix, expected in geometry_paths:
            value = record[field]
            if not isinstance(value, str) or "\\" in value:
                raise ValidationError(f"{context}的 {field} 必须是 POSIX 相对路径")
            relative = PurePosixPath(value)
            windows = PureWindowsPath(value)
            if (
                relative.is_absolute()
                or windows.is_absolute()
                or windows.drive
                or any(part in {"", ".", ".."} for part in relative.parts)
                or relative.suffix != suffix
                or relative != expected
            ):
                raise ValidationError(f"{context}的 {field} 必须恰为 {expected.as_posix()}")
            _nonempty_regular_file(
                assets_root.joinpath(*relative.parts),
                label=f"{geometry_id} {field}",
                allowed_root=assets_root,
            )
        validated[geometry_id] = record
    return validated


def validate_simulation_assets(
    paths: ProjectPaths,
) -> dict[str, dict[str, object]]:
    """无写入地检查目录、固定 design point 和 Journal 模板。"""

    _nonempty_regular_file(
        paths.geometry_catalog,
        label="geometry_catalog.json",
        allowed_root=paths.assets,
    )
    records = load_geometry_catalog(paths.geometry_catalog)
    _nonempty_regular_file(
        paths.design_point_case,
        label="固定 design point Case",
        allowed_root=paths.assets,
    )
    _nonempty_regular_file(
        paths.design_point_data,
        label="固定 design point Data",
        allowed_root=paths.assets,
    )
    _nonempty_regular_file(
        paths.journal_template,
        label="Journal 模板",
        allowed_root=paths.assets,
    )
    return records


def validate_case_outputs(cases: Sequence[CaseSpec], paths: ProjectPaths) -> None:
    """在任何写入前验证整批 OUT 唯一、直属且尚不存在。"""

    if not cases:
        raise ValidationError("未选择任何工况")
    _validate_unique_cases(cases, "选中工况")
    output_root = paths.simulation_outputs.resolve(strict=False)
    if not output_root.is_relative_to((paths.output_root or paths.root).resolve()):
        raise ValidationError(f"仿真输出根目录逃逸受管运行目录：{output_root}")
    if output_root.exists() and not output_root.is_dir():
        raise ValidationError(f"仿真输出根路径不是目录：{output_root}")
    errors: list[str] = []
    for case in cases:
        output_dir = (output_root / case.out).resolve(strict=False)
        if output_dir.parent != output_root:
            errors.append(f"工况 {case.case_id} 的 OUT 不是输出根目录的直接子目录")
        elif output_dir.exists():
            errors.append(f"工况 {case.case_id} 的输出目录已存在：{output_dir}")
    if errors:
        raise ValidationError("全批预检失败：\n- " + "\n- ".join(errors))


def atomic_write_text(path: Path | str, text: str) -> None:
    """以 UTF-8/LF 和同目录原子替换写入文本。"""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
            delete=False,
        ) as stream:
            temporary_name = stream.name
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
        temporary_name = None
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def atomic_write_json(path: Path | str, value: object) -> None:
    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    atomic_write_text(path, payload)


def write_json_atomic(path: Path | str, payload: object) -> None:
    """与 ``atomic_write_json`` 等价的设计入口公开名。"""

    atomic_write_json(path, payload)


def atomic_write_csv(
    path: Path | str,
    rows: Sequence[Mapping[str, object]],
    headers: Sequence[str],
) -> None:
    """以原子替换写入 CSV，不放宽字段合同。"""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
            delete=False,
        ) as stream:
            temporary_name = stream.name
            writer = csv.DictWriter(stream, fieldnames=list(headers), extrasaction="raise")
            writer.writeheader()
            writer.writerows(rows)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
        temporary_name = None
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass
