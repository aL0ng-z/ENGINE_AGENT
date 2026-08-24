"""Characteristic-line file and plotting artifact operations."""

from __future__ import annotations

import os
from typing import Dict, List

from ..matplotlib_policy import matplotlib_serialized
import matplotlib.pyplot as plt

from .atomic import (
    build_characteristic_statistics,
    format_speed_percentage,
    format_pressure as _format_pressure,
    nearest_initial_field as _nearest_initial_field,
    parse_numeric_value as _parse_numeric_value,
    read_performance_tsv as _read_performance_tsv,
    write_characteristic_csv as _write_characteristic_csv,
    write_multi_speed_csv as _write_multi_speed_csv,
)

plt.rcParams.update(
    {
        "font.family": "serif",
        "font.serif": ["Times New Roman"],
        "mathtext.fontset": "stix",  # 数学公式也用 Times 风格
        "axes.unicode_minus": False,
        "axes.linewidth": 1.2,
        "axes.labelsize": 13,
        "axes.titlesize": 14,
        "xtick.labelsize": 11,
        "ytick.labelsize": 11,
        "xtick.direction": "in",
        "ytick.direction": "in",
        "xtick.major.width": 1.0,
        "ytick.major.width": 1.0,
        "xtick.minor.visible": True,
        "ytick.minor.visible": True,
        "legend.fontsize": 10,
        "legend.frameon": True,
        "legend.edgecolor": "black",
        "legend.fancybox": False,
        "figure.dpi": 150,
        "savefig.dpi": 600,
        "savefig.bbox": "tight",
    }
)


def format_pressure_for_filename(pressure: int) -> str:
    """格式化背压为文件名（负数用0开头替代负号）"""
    return _format_pressure(pressure)


def find_nearest_initial_field(target_pressure: int, success_results: Dict[int, str]) -> str:
    """查找距离目标背压最近的已成功计算的结果文件作为初场"""
    try:
        return _nearest_initial_field(target_pressure, success_results)
    except ValueError as exc:
        raise ValueError("没有可用的初场文件") from exc


def read_performance_file(perf_file: str, pressure: int) -> dict:
    """读取性能数据文件（保留原始字符串，不强制转换）"""
    try:
        return _read_performance_tsv(perf_file, pressure)
    except Exception as e:
        return {"error": f"读取性能文件失败: {str(e)}"}


def parse_value_to_float(value) -> float:
    """安全地将值转换为浮点数（用于绘图和保存）"""
    return _parse_numeric_value(value)


def save_txt_summary(characteristic_data: List[dict], case_id: int, base_dir: str) -> str:
    """保存TXT汇总文件"""
    if not characteristic_data:
        raise ValueError("特性线数据为空，无法保存")

    txt_file = os.path.join(base_dir, f"characteristic_line_{case_id}.txt")

    with open(txt_file, "w", encoding="utf-8") as f:
        f.write("=" * 80 + "\n")
        f.write(f"涡轮特性线数据汇总 - 案例 {case_id}\n")
        f.write("=" * 80 + "\n\n")

        f.write(f"{'背压(Pa)':<12} {'流量(kg/s)':<15} {'压比':<12} {'效率':<12}\n")
        f.write("-" * 80 + "\n")
        for data in characteristic_data:
            try:
                f.write(
                    f"{int(data.get('BackPressure', 0)):<12} "
                    f"{parse_value_to_float(data.get('MassFlow', 0)):<15.4f} "
                    f"{parse_value_to_float(data.get('PressureRatio', 0)):<12.6f} "
                    f"{parse_value_to_float(data.get('Efficiency', 0)):<12.6f}\n"
                )
            except (ValueError, TypeError):
                f.write(
                    f"{data.get('BackPressure', 0):<12} "
                    f"{str(data.get('MassFlow', 0)):<15} "
                    f"{str(data.get('PressureRatio', 0)):<12} "
                    f"{str(data.get('Efficiency', 0)):<12}\n"
                )
        f.write("-" * 80 + "\n\n")

        statistics = build_characteristic_statistics(characteristic_data)
        mass_flows = statistics.mass_flows
        pressure_ratios = statistics.pressure_ratios
        efficiencies = statistics.efficiencies

        choke_idx = statistics.choke_index
        f.write(
            f"堵点:  背压={characteristic_data[choke_idx]['BackPressure']}Pa, "
            f"流量={mass_flows[choke_idx]:.4f}, 压比={pressure_ratios[choke_idx]:.6f}, "
            f"效率={efficiencies[choke_idx]:.6f}\n"
        )

        max_eff_idx = statistics.peak_efficiency_index
        f.write(
            f"最高效率点:  背压={characteristic_data[max_eff_idx]['BackPressure']}Pa, "
            f"流量={mass_flows[max_eff_idx]:.4f}, 压比={pressure_ratios[max_eff_idx]:.6f}, "
            f"效率={efficiencies[max_eff_idx]:.6f}\n"
        )

        near_stall_idx = statistics.near_stall_index
        f.write(
            f"近失速点:  背压={characteristic_data[near_stall_idx]['BackPressure']}Pa, "
            f"流量={mass_flows[near_stall_idx]:.4f}, 压比={pressure_ratios[near_stall_idx]:.6f}, "
            f"效率={efficiencies[near_stall_idx]:.6f}\n"
        )

        f.write("=" * 80 + "\n")

    return txt_file


def save_csv(
    characteristic_data: List[dict], case_id: int, base_dir: str, speed_frac: float = None
) -> str:
    """
    保存特性线数据为CSV文件，便于后续绘图和数据分析。

    Parameters
    ----------
    characteristic_data : list of dict
        特性线数据列表
    case_id : int
        案例编号
    base_dir : str
        保存目录
    speed_frac : float, optional
        转速百分比，写入CSV用于标识；None 表示设计转速

    Returns
    -------
    str
        CSV文件路径
    """
    suffix = f"_{format_speed_percentage(speed_frac)}pct" if speed_frac is not None else ""
    csv_path = os.path.join(base_dir, f"characteristic_{case_id}{suffix}.csv")

    _write_characteristic_csv(csv_path, characteristic_data)

    return csv_path


def save_multi_speed_csv(
    all_speed_data: Dict[float, List[dict]], case_id: int, base_dir: str, design_rpm: float
) -> str:
    """
    将多转速特性线数据保存为一个合并CSV。

    每行包含 Speed(%), RPM, BackPressure, MassFlow, PressureRatio, Efficiency。
    """
    csv_path = os.path.join(base_dir, f"multi_speed_characteristic_{case_id}.csv")

    _write_multi_speed_csv(csv_path, all_speed_data, design_rpm)

    return csv_path


_SCI_COLORS = [
    "#000000",
    "#E64B35",
    "#4DBBD5",
    "#00A087",
    "#3C5488",
    "#F39B7F",
    "#8491B4",
    "#91D1C2",
]
_SCI_MARKERS = ["o", "s", "^", "D", "v", "p", "h", "<"]


def _setup_sci_ax(ax):
    """给单个 Axes 加上 SCI 风格的四边框和刻度"""
    for spine in ax.spines.values():
        spine.set_linewidth(1.2)
    ax.tick_params(which="both", direction="in", top=True, right=True)
    ax.grid(True, linestyle="--", linewidth=0.4, alpha=0.5)


@matplotlib_serialized
def plot_characteristics(characteristic_data: List[dict], case_id: int, base_dir: str) -> str:
    """绘制单转速特性线 PNG（SCI 风格，Times New Roman）。"""
    if not characteristic_data:
        raise ValueError("特性线数据为空，无法绘图")

    mf = [parse_value_to_float(d.get("MassFlow", 0)) for d in characteristic_data]
    pr = [parse_value_to_float(d.get("PressureRatio", 0)) for d in characteristic_data]
    eff = [parse_value_to_float(d.get("Efficiency", 0)) for d in characteristic_data]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 5))
    try:
        # --- 流量-压比 ---
        ax1.plot(
            mf,
            pr,
            color=_SCI_COLORS[0],
            marker=_SCI_MARKERS[0],
            linewidth=1.5,
            markersize=5,
            markerfacecolor="white",
            markeredgewidth=1.2,
        )
        ax1.set_xlabel("Mass flow rate (kg/s)")
        ax1.set_ylabel("Pressure ratio")
        _setup_sci_ax(ax1)

        # --- 流量-效率 ---
        ax2.plot(
            mf,
            eff,
            color=_SCI_COLORS[1],
            marker=_SCI_MARKERS[1],
            linewidth=1.5,
            markersize=5,
            markerfacecolor="white",
            markeredgewidth=1.2,
        )
        ax2.set_xlabel("Mass flow rate (kg/s)")
        ax2.set_ylabel("Isentropic efficiency")
        _setup_sci_ax(ax2)

        save_path = os.path.join(base_dir, f"characteristic_line_{case_id}.png")
        fig.tight_layout(w_pad=3)
        fig.savefig(save_path)
        return save_path
    finally:
        plt.close(fig)


@matplotlib_serialized
def plot_multi_speed_characteristics(
    all_speed_data: Dict[float, List[dict]],
    case_id: int,
    base_dir: str,
    design_rpm: float = 22080.0,
) -> str:
    """
    绘制多转速特性图（SCI 风格，Times New Roman，所有转速线绘制在同一张图上）。

    Parameters
    ----------
    all_speed_data : dict
        {转速百分比: [特性线数据列表], ...}
        例如 {1.0: [...], 0.9: [...], 0.8: [...]}
    case_id : int
        案例编号
    base_dir : str
        保存目录
    design_rpm : float
        设计转速 (rev/min)

    Returns
    -------
    str
        PNG 图表保存路径
    """
    if not all_speed_data:
        raise ValueError("无特性线数据")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 5))
    try:
        sorted_speeds = sorted(all_speed_data.keys(), reverse=True)

        for idx, speed_frac in enumerate(sorted_speeds):
            data_list = all_speed_data[speed_frac]
            if not data_list:
                continue

            rpm = design_rpm * speed_frac
            label = f"{format_speed_percentage(speed_frac)}%N " f"({rpm:.12g} rpm)"
            color = _SCI_COLORS[idx % len(_SCI_COLORS)]
            marker = _SCI_MARKERS[idx % len(_SCI_MARKERS)]

            mf = [parse_value_to_float(d.get("MassFlow", 0)) for d in data_list]
            pr = [parse_value_to_float(d.get("PressureRatio", 0)) for d in data_list]
            eff = [parse_value_to_float(d.get("Efficiency", 0)) for d in data_list]

            ax1.plot(
                mf,
                pr,
                color=color,
                marker=marker,
                linewidth=1.5,
                markersize=5,
                markerfacecolor="white",
                markeredgewidth=1.2,
                label=label,
            )
            ax2.plot(
                mf,
                eff,
                color=color,
                marker=marker,
                linewidth=1.5,
                markersize=5,
                markerfacecolor="white",
                markeredgewidth=1.2,
                label=label,
            )

        ax1.set_xlabel("Mass flow rate (kg/s)")
        ax1.set_ylabel("Pressure ratio")
        ax1.legend(loc="best")
        _setup_sci_ax(ax1)

        ax2.set_xlabel("Mass flow rate (kg/s)")
        ax2.set_ylabel("Isentropic efficiency")
        ax2.legend(loc="best")
        _setup_sci_ax(ax2)

        save_path = os.path.join(base_dir, f"multi_speed_characteristic_{case_id}.png")
        fig.tight_layout(w_pad=3)
        fig.savefig(save_path)
        return save_path
    finally:
        plt.close(fig)


__all__ = [
    "find_nearest_initial_field",
    "format_pressure_for_filename",
    "parse_value_to_float",
    "plot_characteristics",
    "plot_multi_speed_characteristics",
    "read_performance_file",
    "save_csv",
    "save_multi_speed_csv",
    "save_txt_summary",
]
