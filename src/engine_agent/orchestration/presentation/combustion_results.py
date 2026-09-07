"""燃烧室结果展示（PLAN.md Phase 7，从 component_expert 原样下移）。

渲染燃烧室设计目标、几何参数、性能数值与各动作汇总消息；
不调用工具、不读 state。函数体原样下移，扇区数量取自
engineering.combustion.common 的既有常量。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine_agent.engineering.combustion.common import COMBUSTION_SECTOR_COUNT

from engine_agent.orchestration.presentation.common import (
    display_number,
    display_percent_fraction,
)


def combustion_target_lines(target: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(target, Mapping):
        return []
    return [
        "设计目标：",
        f"- 燃烧效率：{display_percent_fraction(target.get('efficiency_target'))}",
        f"- 总压损失：{display_number(target.get('pressure_loss_target_pct'))}%",
        f"- 温升：{display_number(target.get('temperature_rise_target_k'))} K",
        f"- 全环空气流量：{display_number(target.get('air_mass_flow_kg_s'))} kg/s",
    ]


def combustion_hole_rows_text(value: Any, label: str) -> str:
    if not isinstance(value, list) or not value:
        return f"{label}：—"
    rendered: list[str] = []
    for row_index, row in enumerate(value, start=1):
        if not isinstance(row, Mapping):
            continue
        center = row.get("reference_center_xyz_mm")
        center_text = (
            "(" + ", ".join(display_number(item) for item in center) + ") mm"
            if isinstance(center, list) and len(center) == 3
            else "—"
        )
        rendered.append(
            f"第{row_index}排 Φ{display_number(row.get('diameter_mm'))} mm × "
            f"{int(row.get('count') or 0)}，参考孔心 {center_text}"
        )
    return f"{label}：" + "；".join(rendered)


def combustion_candidate_parameter_lines(candidate: Mapping[str, Any]) -> list[str]:
    scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
    params = candidate.get("design_params")
    if not isinstance(params, Mapping):
        return [f"方案{scheme}：没有可用的几何参数。"]
    return [
        f"方案{scheme}几何参数：",
        f"- {combustion_hole_rows_text(params.get('main_hole_rows'), '主燃孔')}",
        f"- {combustion_hole_rows_text(params.get('dilution_hole_rows'), '掺混孔')}",
        f"- 冷却孔直径：{display_number(params.get('cooling_hole_diameter_mm'))} mm",
    ]


def combustion_candidate_parameter_table(candidates: Any) -> list[str]:
    """Render saved combustor geometry parameters without LLM rewriting."""

    if not isinstance(candidates, list) or not candidates:
        return ["当前没有可用的燃烧室几何参数。"]
    lines = [
        "| 方案 | 几何方案 | 参数类别 | 排次 | 直径 (mm) | 数量 | 参考孔心 x, y, z (mm) |",
        "|---:|---|---|---:|---:|---:|---|",
    ]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
        geometry_id = str(candidate.get("geometry_id") or "—")
        params = candidate.get("design_params")
        if not isinstance(params, Mapping):
            lines.append(f"| {scheme} | {geometry_id} | 参数不可用 | — | — | — | — |")
            continue
        for field, label in (
            ("main_hole_rows", "主燃孔"),
            ("dilution_hole_rows", "掺混孔"),
        ):
            rows = params.get(field)
            if not isinstance(rows, list) or not rows:
                lines.append(f"| {scheme} | {geometry_id} | {label} | — | — | — | — |")
                continue
            for row_index, row in enumerate(rows, start=1):
                if not isinstance(row, Mapping):
                    continue
                center = row.get("reference_center_xyz_mm")
                center_text = (
                    ", ".join(display_number(value) for value in center)
                    if isinstance(center, list) and len(center) == 3
                    else "—"
                )
                lines.append(
                    f"| {scheme} | {geometry_id} | {label} | {row_index} | "
                    f"{display_number(row.get('diameter_mm'))} | "
                    f"{int(row.get('count') or 0)} | {center_text} |"
                )
        lines.append(
            f"| {scheme} | {geometry_id} | 冷却孔 | — | "
            f"{display_number(params.get('cooling_hole_diameter_mm'))} | — | — |"
        )
    return lines


def combustion_full_annulus_flows(
    performance: Mapping[str, Any],
) -> dict[str, float]:
    """Return display-only full-annulus flows without changing sector CFD metrics."""

    projected = performance.get("full_annulus_flow_rates_kg_s")
    if isinstance(projected, Mapping):
        result: dict[str, float] = {}
        for key in ("air_in", "fuel_in", "outlet"):
            try:
                result[key] = float(projected[key])
            except (KeyError, TypeError, ValueError):
                continue
        if result:
            return result
    raw_values = performance.get("raw_report_values")
    if not isinstance(raw_values, Mapping):
        return {}
    result = {}
    for key, raw_key in (
        ("air_in", "mass_flow_air_in_kg_s"),
        ("fuel_in", "mass_flow_fuel_in_kg_s"),
        ("outlet", "mass_flow_out_kg_s"),
    ):
        try:
            result[key] = abs(float(raw_values[raw_key])) * COMBUSTION_SECTOR_COUNT
        except (KeyError, TypeError, ValueError):
            continue
    return result


def combustion_performance_lines(performance: Mapping[str, Any] | None, *, title: str) -> list[str]:
    if not isinstance(performance, Mapping):
        return [f"{title}：尚未执行设计点 Fluent 仿真，当前没有实际求解性能。"]
    metrics = performance.get("metrics")
    values = metrics if isinstance(metrics, Mapping) else performance
    pressure_loss = values.get("total_pressure_loss_pct", values.get("pressure_loss_pct"))
    temperature_rise = values.get("temperature_rise_k")
    efficiency = values.get(
        "combustion_efficiency_fraction",
        values.get("combustion_efficiency", values.get("combustion_efficiency_pct")),
    )
    lines = [
        f"{title}：",
        f"- 总压损失：{display_number(pressure_loss)}%",
        f"- 温升：{display_number(temperature_rise)} K",
        f"- 燃烧效率：{display_percent_fraction(efficiency)}",
    ]
    flows = combustion_full_annulus_flows(performance)
    if flows.get("air_in") is not None:
        lines.append(f"- 全环空气质量流量：{display_number(flows['air_in'])} kg/s")
    if flows.get("fuel_in") is not None:
        lines.append(f"- 全环燃料质量流量：{display_number(flows['fuel_in'])} kg/s")
    if flows.get("outlet") is not None:
        lines.append(f"- 全环出口质量流量：{display_number(flows['outlet'])} kg/s")
    return lines


def combustion_performance_table(
    candidates: Any,
    performance_by_scheme: Mapping[str, Any],
    selected_performance: Any,
    selected_scheme: int,
) -> list[str]:
    lines = [
        "| 方案 | CFD状态 | 全环空气流量 (kg/s) | 总压损失 (%) | 温升 (K) | 燃烧效率 |",
        "|---:|---|---:|---:|---:|---:|",
    ]
    for candidate in candidates if isinstance(candidates, list) else []:
        if not isinstance(candidate, Mapping):
            continue
        scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
        performance = performance_by_scheme.get(str(scheme))
        if not isinstance(performance, Mapping) and scheme == selected_scheme:
            performance = selected_performance
        if not isinstance(performance, Mapping):
            lines.append(f"| {scheme} | 尚未仿真 | — | — | — | — |")
            continue
        metrics = performance.get("metrics")
        values = metrics if isinstance(metrics, Mapping) else performance
        pressure_loss = values.get("total_pressure_loss_pct", values.get("pressure_loss_pct"))
        efficiency = values.get(
            "combustion_efficiency_fraction",
            values.get("combustion_efficiency", values.get("combustion_efficiency_pct")),
        )
        full_annulus_air_flow = combustion_full_annulus_flows(performance).get("air_in")
        lines.append(
            f"| {scheme} | 已有实际结果 | {display_number(full_annulus_air_flow)} | "
            f"{display_number(pressure_loss)} | "
            f"{display_number(values.get('temperature_rise_k'))} | "
            f"{display_percent_fraction(efficiency)} |"
        )
    return lines


def combustion_summary_message(action: str, result: Mapping[str, Any]) -> str:
    if result.get("error"):
        return f"燃烧室任务失败：{result['error']}"
    selected = int(result.get("selected_scheme_index") or 1)
    if action == "design":
        candidates = result.get("candidates")
        candidates = candidates if isinstance(candidates, list) else []
        lines = [
            f"燃烧室目标驱动生成式设计完成，共生成 {len(candidates) or int(result.get('generated_count') or 1)} 个互不重复候选方案。",
            f"- 当前方案：方案{selected}",
        ]
        lines.extend(combustion_target_lines(result.get("targets")))
        for candidate in candidates:
            if isinstance(candidate, Mapping):
                lines.extend(combustion_candidate_parameter_lines(candidate))
        lines.append("- 以上是设计几何参数与设计目标；尚未启动 Fluent，不代表实际仿真性能。")
    elif action == "postprocess":
        label = str(result.get("requested_field_label") or "燃烧室流场图")
        lines = [
            f"已从当前会话已有的燃烧室 Fluent 后处理结果读取：{label}。",
            "- 本次只读取已发布的后处理图片，没有重新启动 Fluent。",
        ]
        if result.get("requested_field") == "outlet_surface_fields":
            lines.append(
                "- 出口静温位于出口表面四联图的“静温”子图；同图还包含表压、速度模和混合分数。"
            )
    elif action == "report":
        mode = str(result.get("mode") or "summary")
        table_requested = result.get("table_requested") is True
        include_performance = result.get("include_performance") is True
        candidates = result.get("reported_candidates")
        candidates = candidates if isinstance(candidates, list) else []
        count = int(result.get("candidate_count") or len(result.get("candidates") or []))
        if mode == "variables":
            lines = [
                "燃烧室固定 Fluent 工况当前支持查看以下结果：",
                "- 流场云图：纵向 mid 截面总温；出口表面的静温、表压、速度模和混合分数。",
                "- 性能数值：燃烧效率、总压损失、温升、全环空气/燃料/出口质量流量和质量不平衡率。",
                "- 边界统计：空气入口、燃料入口和出口的质量流量、总压、总温及表面统计值。",
                "- 求解诊断：本次续算区间的残差历史和收敛状态。",
                "其中云图属于 CFD 后处理结果；燃烧室几何预览只展示几何，不承载流场云图。",
                "当前固定后处理尚未导出的其他 Fluent 变量，不能仅通过对话直接生成。",
            ]
        elif mode == "count":
            lines = [
                f"当前会话保存了 {count} 个燃烧室方案，当前为方案{selected}；没有重新生成方案。"
            ]
        elif mode == "select":
            lines = [f"已将燃烧室方案{selected}设为当前方案；没有重新生成方案。"]
        elif mode == "compare":
            labels = "、".join(
                str(int(item.get("scheme_index", item.get("rank")) or 0))
                for item in candidates
                if isinstance(item, Mapping)
            )
            compared_content = "已有设计结果" if include_performance else "已有几何参数"
            lines = [f"以下比较燃烧室方案{labels}的{compared_content}；没有重新生成方案。"]
        else:
            lines = [f"以下读取燃烧室已有方案结果；当前为方案{selected}，没有重新生成方案。"]
        if mode != "parameters":
            lines.extend(combustion_target_lines(result.get("targets")))
        if mode in {"parameters", "compare", "select", "summary"}:
            if table_requested:
                lines.extend(["", *combustion_candidate_parameter_table(candidates)])
            else:
                for candidate in candidates:
                    if isinstance(candidate, Mapping):
                        lines.extend(combustion_candidate_parameter_lines(candidate))
        if mode in {"performance", "select", "summary"} or include_performance:
            performance_by_scheme = result.get("cfd_performance_by_scheme")
            performance_by_scheme = (
                performance_by_scheme if isinstance(performance_by_scheme, Mapping) else {}
            )
            if table_requested:
                lines.extend(
                    [
                        "",
                        *combustion_performance_table(
                            candidates,
                            performance_by_scheme,
                            result.get("cfd_performance"),
                            selected,
                        ),
                    ]
                )
            else:
                for candidate in candidates:
                    if not isinstance(candidate, Mapping):
                        continue
                    scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
                    performance = performance_by_scheme.get(str(scheme))
                    if not isinstance(performance, Mapping) and scheme == selected:
                        performance = result.get("cfd_performance")
                    lines.extend(
                        combustion_performance_lines(
                            performance if isinstance(performance, Mapping) else None,
                            title=f"方案{scheme}设计点实际性能",
                        )
                    )
            lines.append(
                "- 设计目标与 Fluent 实际性能是两类数据，未仿真时不会用目标值冒充实际性能。"
            )
    elif action == "visualize":
        schemes = result.get("visualized_scheme_indices")
        schemes = schemes if isinstance(schemes, list) else [selected]
        labels = "、".join(str(int(item)) for item in schemes)
        lines = [f"燃烧室方案{labels}的完整几何已加载到工作区，共 {len(schemes)} 个方案。"]
        if result.get("geometry_id"):
            lines.append(f"- 当前几何方案：`{result['geometry_id']}`")
        geometry = result.get("geometry_summary")
        if isinstance(geometry, Mapping):
            lines.extend(
                [
                    f"- 原始几何节点：{display_number(geometry.get('node_count'))}",
                    f"- 原始三角面：{display_number(geometry.get('triangle_count'))}",
                    f"- 交互预览三角面："
                    f"{display_number(geometry.get('preview_triangle_count'))}",
                ]
            )
        failures = result.get("visualization_failures")
        if isinstance(failures, list) and failures:
            lines.append("- 未完成：" + "；".join(str(item) for item in failures))
    elif action == "simulate":
        schemes = result.get("simulated_scheme_indices")
        schemes = schemes if isinstance(schemes, list) else [selected]
        lines = [
            "燃烧室设计点 Fluent 仿真任务完成。",
            "- 工况策略：所有被指定方案均使用本次确认的固定设计点和求解配置。",
        ]
        solver = result.get("solver")
        if isinstance(solver, Mapping):
            lines.append(
                f"- 求解配置：{solver.get('name') or 'Fluent'} "
                f"{solver.get('version') or ''}，{display_number(solver.get('cores'))} 核，"
                f"请求 {display_number(result.get('iterations_requested'))} 轮。"
            )
        if result.get("convergence_status") is not None:
            lines.append(f"- 收敛状态：{result['convergence_status']}")
        if result.get("results_usable") is not None:
            lines.append(
                f"- 求解结果可用性：{'可用' if result.get('results_usable') else '不可用'}。"
            )
        performance_by_scheme = result.get("cfd_performance_by_scheme")
        performance_by_scheme = (
            performance_by_scheme if isinstance(performance_by_scheme, Mapping) else {}
        )
        for scheme in schemes:
            performance = performance_by_scheme.get(str(int(scheme)))
            if not isinstance(performance, Mapping) and int(scheme) == selected:
                performance = result.get("performance")
            lines.extend(
                combustion_performance_lines(
                    performance if isinstance(performance, Mapping) else None,
                    title=f"方案{int(scheme)}设计点实际性能",
                )
            )
    else:
        return ""
    if result.get("run_id"):
        lines.append(f"- 关联运行编号：`{result['run_id']}`")
    return "\n".join(lines)


__all__ = [
    "combustion_target_lines",
    "combustion_hole_rows_text",
    "combustion_candidate_parameter_lines",
    "combustion_candidate_parameter_table",
    "combustion_full_annulus_flows",
    "combustion_performance_lines",
    "combustion_performance_table",
    "combustion_summary_message",
]
