"""展示层共享原语（PLAN.md Phase 7，从 component_expert 原样下移）。

数值格式化与百分比显示；不调用工具、不读 state。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any
from copy import deepcopy
from engine_agent.core.provenance import result_provenance


def sourced_performance(
    performance: Mapping[str, Any], result: Mapping[str, Any]
) -> dict[str, Any]:
    """来源必须与所选性能来自同一结果，不能借用另一 CFD 阶段的身份。"""
    if not performance:
        return {}
    snapshot = {**deepcopy(dict(performance)), **result_provenance(result)}
    for field in ("accepted", "demo_performance"):
        if field in result:
            snapshot[field] = deepcopy(result[field])
    return snapshot


def display_number(value: Any, *, precision: int = 6) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    return f"{number:.{precision}g}"


def display_percent_fraction(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    percent = number * 100.0 if abs(number) <= 1.0 else number
    return f"{percent:.4f}%"


def metrics_lines(performance: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(performance, Mapping):
        return []
    aliases = (
        ("Actual_Thrust", "实际推力"),
        ("SFC", "耗油率"),
        ("Thrust_Specific", "单位流量推力"),
        ("ExpanRatio_Turb", "涡轮膨胀比"),
        ("mass_flow", "流量"),
        ("mass_flow_kg_s", "流量"),
        ("massflow", "流量"),
        ("MassOut", "流量"),
        ("expansion_ratio", "总压膨胀比"),
        ("ExpRatio", "总压膨胀比"),
        ("PressRatio", "总压比"),
        ("efficiency", "等熵效率"),
        ("isentropic_efficiency", "等熵效率"),
        ("isEff", "等熵效率"),
        ("IsEff2", "等熵效率"),
    )
    emitted: set[str] = set()
    lines: list[str] = []
    for key, label in aliases:
        value = performance.get(key)
        if value is None or label in emitted:
            continue
        emitted.add(label)
        number = float(value)
        if label == "等熵效率":
            percent = number * 100.0 if abs(number) <= 1.0 else number
            lines.append(f"- {label}：{percent:.4f}%")
        else:
            lines.append(f"- {label}：{number:.6g}")
    return lines


def result_performance(result: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract the performance mapping from a tool result (shared primitive)."""

    if not isinstance(result, Mapping):
        return {}
    for key in ("performance", "predicted_performance"):
        value = result.get(key)
        if isinstance(value, Mapping):
            return dict(value)
    nested = result.get("results")
    if isinstance(nested, Mapping):
        post = nested.get("post")
        if isinstance(post, Mapping) and isinstance(post.get("performance"), Mapping):
            return dict(post["performance"])
    return {}


def stress_extrema_table(stress: Mapping[str, Any]) -> list[str]:
    unit = str(stress.get("unit") or "solver_raw")
    rows: list[tuple[str, Any, Any]] = []
    components = stress.get("components")
    if isinstance(components, Mapping):
        for name in ("Sx", "Sy", "Sz", "Sxy", "Syz", "Sxz", "Seq"):
            values = components.get(name)
            if not isinstance(values, Mapping):
                continue
            rows.append((name, values.get("maximum"), values.get("minimum")))
    if not rows:
        rows.append(
            (
                "等效应力",
                stress.get("max_equivalent"),
                stress.get("min_equivalent"),
            )
        )
    lines = [
        "",
        "| 应力分量 | 最大值 | 最小值 | 单位 |",
        "|---|---:|---:|---|",
    ]
    lines.extend(
        f"| {name} | {display_number(maximum)} | {display_number(minimum)} | {unit} |"
        for name, maximum, minimum in rows
    )
    return lines


def characteristic_summary_message(component: str, result: Mapping[str, Any]) -> str:
    name = "压气机" if component == "compressor" else "涡轮"
    points = result.get("characteristic_points")
    points = points if isinstance(points, list) else []
    lines = [
        f"{name} 100% 转速特性计算完成。",
        f"- 转速：{display_number(result.get('rotation_speed_rpm') or 61000.0)} rpm",
        f"- 有效工况点：{len(points)} 个",
    ]
    if result.get("source_kind") == "reference_map":
        reference = result.get("source_reference") or {}
        lines[0] = f"{name}内置参考特性图整理完成。"
        lines.insert(
            1,
            f"- 来源：{reference.get('name') or '内置参考数据'}；未对当前几何求解，不能作为本次 CFD 验收证据。",
        )
    elif not result.get("source_kind"):
        lines.insert(1, "- 历史数据未记录来源，不能据此确认本次 CFD 验收。")
    if component == "compressor":
        lines.extend(
            [
                "",
                "| 工况点 | 修正流量 (kg/s) | 总压比 | 等熵效率 |",
                "|---:|---:|---:|---:|",
            ]
        )
        for point in points:
            if not isinstance(point, Mapping):
                continue
            lines.append(
                f"| {int(point.get('point_index') or 0)} | "
                f"{display_number(point.get('corrected_mass_flow_kg_s'), precision=8)} | "
                f"{display_number(point.get('pressure_ratio'), precision=8)} | "
                f"{display_percent_fraction(point.get('isentropic_efficiency'))} |"
            )
    else:
        lines.extend(
            [
                "",
                "| 工况点 | 修正流量 (kg/s) | 总压膨胀比 | 等熵效率 |",
                "|---:|---:|---:|---:|",
            ]
        )
        for point in points:
            if not isinstance(point, Mapping):
                continue
            lines.append(
                f"| {int(point.get('point_index') or 0)} | "
                f"{display_number(point.get('corrected_mass_flow_kg_s'), precision=8)} | "
                f"{display_number(point.get('expansion_ratio'), precision=8)} | "
                f"{display_percent_fraction(point.get('isentropic_efficiency'))} |"
            )
    if result.get("run_id"):
        lines.append(f"\n- 特性计算运行编号：`{result['run_id']}`")
    return "\n".join(lines)


__all__ = [
    "display_number",
    "display_percent_fraction",
    "metrics_lines",
    "result_performance",
    "stress_extrema_table",
    "characteristic_summary_message",
]
