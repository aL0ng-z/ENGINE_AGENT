"""叶片几何的原子文件、数据变换与单次外部命令动作。

完整几何生成链位于 geometry.step，只读产物探测位于 geometry.status。
"""

from __future__ import annotations

import glob
import os
import shutil
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.interpolate import CubicSpline

from engine_agent.engineering.compressor.context import current_compressor_runtime
from engine_agent.engineering.compressor.paths import (
    current_versioned_paths as VersionedPaths,
)
from engine_agent.platform.process import CommandSpec


def _default_paths() -> Dict[str, str]:
    runtime = current_compressor_runtime()
    paths = runtime.paths
    return {
        "csv_dir": VersionedPaths.get_csv_base_dir(),
        "dat_dir": VersionedPaths.get_dat_base_dir(),
        "geomturbo_dir": VersionedPaths.get_geomturbo_base_dir(),
        "cfd_results_dir": VersionedPaths.get_cfd_base_dir(),
        "output_dir": os.path.join(str(paths.geometry_dir), "output_files"),
        "dependent_dir": str(paths.geometry_asset_dir),
        "cfd_dependent_dir": str(paths.cfx_seed_dir),
    }


def _find_cfx_seed_file(name: str) -> str:
    """Resolve a machine-local file that belongs to the configured CFX seed."""

    path = os.path.join(_default_paths()["cfd_dependent_dir"], name)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"CFX种子资产不存在: {path}")
    return path


# ---------------- 文件复制 ----------------


def copy_files_to_new_folder(
    dependent_folder,
    destination_folder,
    file_names,
    index,
    source_files=None,
):
    """
    将指定依赖文件从依赖文件夹复制到目标文件夹，并生成BGin.dat文件
    """
    os.makedirs(destination_folder, exist_ok=True)

    source_files = source_files or {}
    for file_name in file_names:
        src = source_files.get(file_name, os.path.join(dependent_folder, file_name))
        dst = os.path.join(destination_folder, file_name)
        if os.path.exists(src):
            shutil.copy2(src, dst)
        else:
            raise FileNotFoundError(f"文件 {file_name} 不存在: {src}")

    # The legacy geometry executable runs with ``destination_folder`` as its
    # working directory.  Keep its input/output paths relative: long absolute
    # paths can overflow its MSVCR100-era fixed buffers and abort with
    # 0xC0000417 before the ``*_SM.dat`` files are written.
    bg_file = os.path.join(destination_folder, "BGin.dat")
    with open(bg_file, "w", encoding="utf-8") as f:
        f.write("processed_data.txt\n")
        f.write(f"{index}.prt\n")


# ---------------- 数据处理与插值 ----------------


def read_and_process_dat_file(folder, i, sample_file, start_index=1):
    file_path = os.path.join(folder, "Rotor-BH13.TXT")
    with open(file_path, "r") as f:
        lines = [line.split() for line in f if line.strip()]
    max_cols = max(len(line) for line in lines)
    lines = [line + [""] * (max_cols - len(line)) for line in lines]
    df = pd.DataFrame(lines)

    df_sample = pd.read_csv(sample_file, sep="\t", header=0)
    idx = i - start_index
    rows = [26, 27, 28]
    cols_y = [7, 12, 13, 18, 20]
    cols_x = [4, 5]

    for r, start_col in zip(rows, [3, 10, 17]):
        df.iloc[r, cols_y] = df_sample.iloc[idx, start_col : start_col + 5].values
        df.iloc[r, cols_x] = -df_sample.iloc[idx, [start_col - 2, start_col - 1]].values

    output_file = os.path.join(folder, f"R0_{i}.TXT")
    df.to_csv(output_file, index=False, sep="\t", header=False)
    return df


def format_and_save(df, output_file_path):
    col_widths = [df[col].astype(str).map(len).max() for col in df.columns]
    lines = [
        " ".join(str(val).ljust(col_widths[i] + 1) for i, val in enumerate(row))
        for row in df.values
    ]
    with open(output_file_path, "w") as f:
        f.write("\n".join(lines))


def read_and_split_file(file_path, split_lines):
    with open(file_path, "r") as f:
        lines = f.readlines()
    split_lines.append(len(lines))
    return [
        pd.DataFrame([line.split() for line in lines[start:end] if line.strip()])
        for start, end in zip([0] + split_lines[:-1], split_lines)
    ]


def spline_interpolation(df, x_col, y_cols, x_new_values):
    x = df.iloc[:, x_col].astype(float)
    interpolated_data = {x_col: x_new_values}
    for col in y_cols:
        y = df.iloc[:, col].astype(float)
        interpolated_data[col] = CubicSpline(x, y)(x_new_values)
    interpolated_df = pd.DataFrame(interpolated_data)
    for col in df.columns:
        if col not in y_cols and col != x_col:
            interpolated_df[col] = df.iloc[2, col]
    df_combined = pd.concat([df, interpolated_df], ignore_index=True)
    df_combined.iloc[:, x_col] = df_combined.iloc[:, x_col].astype(float)
    df_combined = df_combined.sort_values(by=x_col).reset_index(drop=True)
    df_combined.iloc[:, 0] = df_combined.index + 1
    return df_combined


def replace_none_with_space(input_file_path, output_file_path):
    with open(input_file_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    max_widths = [0] * len(lines[0].split())
    formatted_data = []
    for line in lines:
        tokens = []
        for i, token in enumerate(line.split()):
            if token in ("None", "nan"):
                token = " "
            else:
                try:
                    num = float(token)
                    token = str(int(num)) if num.is_integer() else f"{num:.7f}"
                except ValueError:
                    pass
            max_widths[i] = max(max_widths[i], len(token))
            tokens.append(token)
        formatted_data.append(tokens)

    processed_lines = [
        "\t".join(f"{val:>{max_widths[i]}}" for i, val in enumerate(row)) + "\n"
        for row in formatted_data
    ]

    with open(output_file_path, "w", encoding="utf-8") as f:
        f.writelines(processed_lines)


# ---------------- 运行exe（单进程版本，避免macOS兼容性问题） ----------------

# NX 二次开发 EXE 的 stdout 是 GBK 中文（如「未能初始化UG环境！」）。
_GEOMETRY_EXE_OUTPUT_ENCODING = "gbk"


class GeometryExecutableError(RuntimeError):
    """Raised when one legacy geometry executable cannot produce its core DAT."""

    def __init__(self, subfolder: str, detail: str) -> None:
        self.subfolder = subfolder
        self.detail = detail
        super().__init__(detail)


def _exe_output_excerpt(*chunks: Optional[str], limit: int = 200) -> str:
    text = " ".join(str(chunk).strip() for chunk in chunks if chunk and str(chunk).strip())
    text = " ".join(text.split())
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def run_exe_file_single(folder, subfolder):
    """Run one geometry executable or raise when its core DAT is unavailable."""
    new_dir = os.path.join(folder, subfolder)
    timeout_seconds = int(
        current_compressor_runtime().settings.environment_value(
            "ENGINE_AGENT_GEOMETRY_TIMEOUT_SECONDS", "300"
        )
        or "300"
    )
    timeout = timeout_seconds if timeout_seconds > 0 else None
    exe_path = os.path.join(new_dir, "Aerofoil_Con20190510.exe")

    # 检查是否在Windows上
    import platform

    if platform.system() == "Windows":
        proc = current_compressor_runtime().command_runner.run(
            CommandSpec(
                [exe_path],
                cwd=new_dir,
                timeout=timeout,
                capture_output=True,
                encoding=_GEOMETRY_EXE_OUTPUT_ENCODING,
            )
        )
    else:
        # 非Windows系统尝试使用Wine
        wine_path = shutil.which("wine")
        if wine_path:
            proc = current_compressor_runtime().command_runner.run(
                CommandSpec(
                    [wine_path, exe_path],
                    cwd=new_dir,
                    timeout=timeout,
                    capture_output=True,
                    encoding=_GEOMETRY_EXE_OUTPUT_ENCODING,
                )
            )
        else:
            raise GeometryExecutableError(
                subfolder,
                "当前平台不是 Windows，且未找到 Wine，无法执行几何 EXE",
            )

    if proc.timed_out:
        raise GeometryExecutableError(subfolder, f"几何 EXE 超时（{timeout_seconds} 秒）")
    if proc.launch_error:
        raise GeometryExecutableError(subfolder, f"几何 EXE 启动失败: {proc.launch_error}")

    # NX 许可等环境故障下 exe 会以退出码 0 结束且不产出任何 BladeIn DAT，
    # 只把错误原话打到 stdout；必须校验产物，否则失败会静默传递到下游的
    # FileNotFoundError / HTTP 422，根因极难定位。
    bladein_generated = bool(glob.glob(os.path.join(new_dir, "*BladeIn*.dat")))
    prt_generated = bool(glob.glob(os.path.join(new_dir, "*.prt")))
    detail = _exe_output_excerpt(proc.stdout, proc.stderr) or "exe无输出"
    if not bladein_generated:
        return_code = f"exe退出码{proc.returncode}" if proc.returncode else "exe退出码0"
        message = f"{return_code}但未产出BladeIn DAT文件；exe输出: {detail}"
        raise GeometryExecutableError(subfolder, message)

    # 该遗留 EXE 在 DAT 已完整生成后仍可能因 NX PRT 曲面缝合失败而非零退出。
    # DAT 才是后续 geomTurbo、可视化与工程链的实际输入，因此这种情况只告警。
    if proc.returncode != 0 or not prt_generated:
        prt_state = "已生成" if prt_generated else "未生成"
        warning = (
            f"exe退出码{proc.returncode}，但BladeIn DAT已生成；"
            f"PRT文件{prt_state}，不影响DAT/geomTurbo后续流程；exe输出: {detail}"
        )
        print(f"[警告] 运行exe存在可忽略异常 ({subfolder}): {warning}")
        return subfolder, None, warning

    return subfolder, None, None


def _blade_geometry_bounds(lines: List[str]) -> Tuple[int, int]:
    """Locate the replaceable suction/pressure block in NIBladeGeometry."""

    begin = None
    end = None
    for line_index, line in enumerate(lines):
        normalized = line.strip().casefold()
        if normalized.startswith("ni_begin") and "nibladegeometry" in normalized:
            begin = line_index
            continue
        if (
            begin is not None
            and normalized.startswith("ni_end")
            and "nibladegeometry" in normalized
        ):
            end = line_index
            break
    if begin is None or end is None:
        raise ValueError("geomTurbo模板缺少完整的NIBladeGeometry段")

    for line_index in range(begin + 1, end):
        if lines[line_index].strip().casefold() == "suction":
            return line_index, end
    raise ValueError("geomTurbo模板的NIBladeGeometry段缺少suction数据")


def _template_blade_section_count(lines: List[str], blade_start: int) -> int:
    """Read the number of blade span sections required by the template."""

    for line_index in range(blade_start + 1, min(blade_start + 8, len(lines))):
        if lines[line_index].strip().casefold() != "sectional":
            continue
        for count_index in range(line_index + 1, min(line_index + 4, len(lines))):
            value = lines[count_index].strip()
            if value.isdigit() and int(value) > 0:
                return int(value)
    raise ValueError("无法从geomTurbo模板读取叶片跨高截面数")


def _read_blade_dat_geometry(
    blade_file: str,
) -> Tuple[np.ndarray, int, int, int]:
    """Read Aerofoil DAT coordinates and its section/side point layout."""

    numeric_rows = []
    field_counts = []
    with open(blade_file, "r", encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            fields = line.split()
            if len(fields) < 3:
                continue
            try:
                numeric_rows.append(tuple(float(value) for value in fields[:3]))
                field_counts.append(len(fields))
            except ValueError:
                continue
    if not numeric_rows:
        raise ValueError(f"DAT文件不包含有效坐标: {blade_file}")

    source_sections = 7
    suction_points = 101
    pressure_points = 101
    first = numeric_rows[0]
    inferred = tuple(int(value) for value in first)
    expected = inferred[0] * (inferred[1] + inferred[2])
    if (
        inferred == first
        and all(value > 0 for value in inferred)
        and field_counts[0] >= 3
        and len(numeric_rows) - 1 >= expected
    ):
        source_sections, suction_points, pressure_points = inferred
        numeric_rows = numeric_rows[1 : expected + 1]
    else:
        expected = source_sections * (suction_points + pressure_points)
        if len(numeric_rows) < expected:
            raise ValueError(f"DAT坐标不足: 需要{expected}行，实际{len(numeric_rows)}行")
        numeric_rows = numeric_rows[:expected]

    return (
        np.asarray(numeric_rows, dtype=float),
        source_sections,
        suction_points,
        pressure_points,
    )


def _build_blade_sections(
    rows: np.ndarray,
    sections: int,
    suction_points: int,
    pressure_points: int,
    *,
    scale: float = 1.0,
) -> str:
    """Format resampled DAT coordinates as a geomTurbo blade block."""

    stride = suction_points + pressure_points

    def format_rows(chunk: np.ndarray) -> str:
        return "".join(
            f"{row[2] * scale:.6f} {row[1] * scale:.6f} " f"{row[0] * scale:.6f}\n" for row in chunk
        )

    parts = ["suction\n", "SECTIONAL\n", f"{sections}\n"]
    for section in range(sections):
        start = section * stride
        chunk = rows[start : start + suction_points]
        parts.extend([f"# section {section + 1}\n", "XYZ\n", f"{len(chunk)}\n"])
        parts.append(format_rows(chunk))

    parts.extend(["pressure\n", "SECTIONAL\n", f"{sections}\n"])
    for section in range(sections):
        start = section * stride + suction_points
        chunk = rows[start : start + pressure_points]
        parts.extend([f"# section {section + 1}\n", "XYZ\n", f"{len(chunk)}\n"])
        parts.append(format_rows(chunk))
    return "".join(parts)


def generate_geomturbo(index, template_path, output_root):
    """Generate geomTurbo files without changing the seed's section layout."""

    with open(template_path, "r", encoding="utf-8") as handle:
        template_lines = handle.readlines()
    blade_start, blade_end = _blade_geometry_bounds(template_lines)
    target_sections = _template_blade_section_count(template_lines, blade_start)

    blade_file = os.path.join(
        output_root,
        f"folder_{index}",
        f"{index}_BladeIn_SM.dat",
    )
    rows, source_sections, suction_points, pressure_points = _read_blade_dat_geometry(blade_file)
    if source_sections != target_sections:
        raise ValueError(
            "DAT与CFX种子模板的跨高截面数不一致: " f"DAT={source_sections}, 模板={target_sections}"
        )

    prefix = "".join(template_lines[:blade_start])
    suffix = "".join(template_lines[blade_end:])
    output_dir = os.path.join(output_root, f"folder_{index}")
    os.makedirs(output_dir, exist_ok=True)

    output_file = os.path.join(output_dir, f"{index}.geomTurbo")
    blade_sections = _build_blade_sections(
        rows,
        target_sections,
        suction_points,
        pressure_points,
    )
    with open(output_file, "w", encoding="utf-8") as handle:
        handle.write(prefix + blade_sections + suffix)

    # Keep the existing structural-analysis scale and the same section layout.
    output_file_scaled = os.path.join(output_dir, f"{index}_scaled.geomTurbo")
    scaled_sections = _build_blade_sections(
        rows,
        target_sections,
        suction_points,
        pressure_points,
        scale=0.000434783,
    )
    with open(output_file_scaled, "w", encoding="utf-8") as handle:
        handle.write(prefix + scaled_sections + suffix)
    return output_file


def get_csv_scheme_count(csv_path: str) -> int:
    """
    获取CSV文件中的方案数量

    Args:
        csv_path: CSV文件路径

    Returns:
        方案数量
    """
    df = pd.read_csv(csv_path, sep="\t", header=0)
    return len(df)
