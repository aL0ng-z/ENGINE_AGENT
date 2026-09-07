"""压气机结果展示（PLAN.md Phase 7，从 component_expert 原样下移）。

渲染压气机设计目标、22 维参数表、代理模型性能与各动作汇总消息；
不调用工具、不读 state。函数体原样下移；22 维参数顺序取
``engineering.compressor.contracts.blade`` 的唯一领域合同（与旧
``agents.compressor.planning.BLADE_22D_PARAMS_ORDER`` 同源同序）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from engine_agent.engineering.compressor.contracts.blade import (
    BLADE_22D_PARAM_NAMES as BLADE_22D_PARAMS_ORDER,
)

from engine_agent.orchestration.presentation.common import (
    characteristic_summary_message,
    display_number,
    display_percent_fraction,
    metrics_lines,
    result_performance,
    stress_extrema_table,
)

COMPRESSOR_PARAMETER_LABELS = {
    "angle_in_metal": "进口金属角",
    "angle_out_metal": "出口金属角",
    "stack_offset_y": "周向叠加偏移",
    "thickness.max_thickness": "最大厚度",
    "thickness.max_thick_pos": "最大厚度位置",
    "thickness.rcir_LE": "前缘圆角系数",
    "thickness.rcir_TE": "尾缘圆角系数",
    "camber.coefficient[1]": "中弧线系数 1",
    "camber.coefficient[2]": "中弧线系数 2",
    "camber.coefficient[3]": "中弧线系数 3",
    "camber.coefficient[4]": "中弧线系数 4",
}


def compressor_target(result: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for key in ("target_performance", "target", "targets"):
        target = result.get(key)
        if isinstance(target, Mapping):
            return target
    return None


def compressor_target_lines(target: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(target, Mapping):
        return []
    return [
        "设计目标：",
        "",
        "| 流量 MassOut (kg/s) | 总压比 PressRatio | 等熵效率 IsEff2 |",
        "|---:|---:|---:|",
        f"| {display_number(target.get('MassOut'))} | "
        f"{display_number(target.get('PressRatio'))} | "
        f"{display_percent_fraction(target.get('IsEff2'))} |",
    ]


def compressor_parameter_mapping(entry: Mapping[str, Any]) -> dict[str, Any]:
    by_name = entry.get("params_by_name")
    if isinstance(by_name, Mapping):
        return {
            name: by_name[name] for name in BLADE_22D_PARAMS_ORDER if by_name.get(name) is not None
        }
    values = entry.get("params_22d")
    if isinstance(values, (list, tuple)) and len(values) == len(BLADE_22D_PARAMS_ORDER):
        return dict(zip(BLADE_22D_PARAMS_ORDER, values, strict=True))
    return {}


def compressor_parameter_table_lines(
    entries: list[Mapping[str, Any]],
) -> list[str]:
    lines: list[str] = []
    for fallback_rank, entry in enumerate(entries, start=1):
        parameters = compressor_parameter_mapping(entry)
        if not parameters:
            continue
        rank = int(entry.get("rank") or entry.get("scheme_index") or fallback_rank)
        lines.extend(
            [
                "",
                f"方案{rank}的完整 22 维设计参数（按模型输入顺序）：",
                "",
                "| 参数 | 叶根 span=0 | 叶尖 span=1 |",
                "|---|---:|---:|",
            ]
        )
        for root_name, tip_name in zip(
            BLADE_22D_PARAMS_ORDER[:11],
            BLADE_22D_PARAMS_ORDER[11:],
            strict=True,
        ):
            short_name = root_name.removeprefix("span=0.")
            label = COMPRESSOR_PARAMETER_LABELS.get(short_name, short_name)
            lines.append(
                f"| {label} (`{short_name}`) | "
                f"{display_number(parameters.get(root_name), precision=8)} | "
                f"{display_number(parameters.get(tip_name), precision=8)} |"
            )
    if lines:
        lines.extend(
            [
                "",
                "- 参数值采用离心压气机 `centrifugal-22d-v1` 模型输入口径；"
                "当前参数化截面为叶根和叶尖。",
            ]
        )
    return lines


def compressor_relative_error(value: Any, target: Any) -> float | None:
    try:
        value_number = float(value)
        target_number = float(target)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value_number) or not math.isfinite(target_number) or not target_number:
        return None
    return abs(value_number - target_number) / abs(target_number)


def compressor_performance_table_lines(
    entries: list[Mapping[str, Any]],
    target: Mapping[str, Any] | None,
    *,
    selected_rank: int | None = None,
    evaluated: bool = False,
) -> list[str]:
    if not entries:
        return []
    lines = [
        ("代理模型性能评估结果：" if evaluated else "候选方案排序及代理模型预测性能："),
        "",
        "| 方案/排名 | 流量 (kg/s) | 流量偏差 | 总压比 | 压比偏差 | 等熵效率 | 效率目标 | 流量/压比约束 |",
        "|---|---:|---:|---:|---:|---:|---|---|",
    ]
    target = target if isinstance(target, Mapping) else {}
    for fallback_rank, entry in enumerate(entries, start=1):
        performance = entry.get("performance") or entry.get("predicted_performance")
        if not isinstance(performance, Mapping):
            continue
        rank = int(entry.get("rank") or entry.get("scheme_index") or fallback_rank)
        mass_error = entry.get("MassOut_relative_error")
        if mass_error is None:
            mass_error = compressor_relative_error(
                performance.get("MassOut"), target.get("MassOut")
            )
        ratio_error = entry.get("PressRatio_relative_error")
        if ratio_error is None:
            ratio_error = compressor_relative_error(
                performance.get("PressRatio"), target.get("PressRatio")
            )
        efficiency_met = entry.get("IsEff2_target_met")
        if efficiency_met is None and target.get("IsEff2") is not None:
            try:
                efficiency_met = float(performance.get("IsEff2")) >= float(target["IsEff2"])
            except (TypeError, ValueError):
                efficiency_met = None
        feasible = entry.get("feasible")
        label = f"方案{rank}"
        if selected_rank == rank:
            label += "（后续采用）"
        lines.append(
            f"| {label} | {display_number(performance.get('MassOut'), precision=8)} | "
            f"{display_percent_fraction(mass_error)} | "
            f"{display_number(performance.get('PressRatio'), precision=8)} | "
            f"{display_percent_fraction(ratio_error)} | "
            f"{display_percent_fraction(performance.get('IsEff2'))} | "
            f"{'达标' if efficiency_met is True else '未达标' if efficiency_met is False else '—'} | "
            f"{'满足' if feasible is True else '不满足' if feasible is False else '—'} |"
        )
    return lines if len(lines) > 4 else []


def compressor_design_summary(result: Mapping[str, Any]) -> str:
    raw_designs = result.get("designs")
    designs = (
        [item for item in raw_designs if isinstance(item, Mapping)]
        if isinstance(raw_designs, list)
        else []
    )
    if not designs and isinstance(result.get("params_22d"), (list, tuple)):
        designs = [result]
    count = int(result.get("scheme_count") or len(designs) or 1)
    selected_rank = int(
        result.get("selected_scheme_index") or (designs[0].get("rank") if designs else 1) or 1
    )
    lines = [f"压气机目标驱动生成式设计完成，共生成并保留 {count} 个候选方案。"]
    target = compressor_target(result)
    lines.extend(compressor_target_lines(target))
    lines.extend(
        compressor_performance_table_lines(
            designs,
            target,
            selected_rank=selected_rank,
        )
    )
    if designs:
        lines.extend(
            [
                "",
                f"当前选择：**方案{selected_rank}**。后续性能复核、几何造型和工程仿真均使用该排名方案。",
                "- 排序先区分是否满足流量与总压比容差，再以等熵效率为主、"
                "流量和压比误差为修正进行排序。",
            ]
        )
        lines.extend(compressor_parameter_table_lines(designs))
    lines.append("- 上述性能为 ViT 代理模型预测值，不是 CFD 实际求解性能。")
    if result.get("run_id"):
        lines.append(f"- 设计运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def compressor_evaluation_summary(result: Mapping[str, Any]) -> str:
    raw_predictions = result.get("predictions")
    predictions = (
        [item for item in raw_predictions if isinstance(item, Mapping)]
        if isinstance(raw_predictions, list)
        else []
    )
    if not predictions:
        performance = result.get("performance") or result.get("predicted_performance")
        if isinstance(performance, Mapping):
            predictions = [
                {
                    "scheme_index": int(result.get("scheme_index") or 1),
                    "performance": performance,
                    "params_22d": result.get("params_22d"),
                }
            ]
    first_scheme = int(result.get("scheme_index") or 1)
    normalized: list[Mapping[str, Any]] = []
    for offset, prediction in enumerate(predictions):
        row = dict(prediction)
        row.setdefault("scheme_index", first_scheme + offset)
        normalized.append(row)
    lines = [
        f"压气机性能评估完成，共复核 {len(normalized) or 1} 个方案。",
        f"- 本阶段评估对象：方案{first_scheme}的 22 维离心压气机设计参数。",
    ]
    target = compressor_target(result)
    lines.extend(compressor_target_lines(target))
    lines.extend(
        compressor_performance_table_lines(
            normalized,
            target,
            selected_rank=first_scheme,
            evaluated=True,
        )
    )
    lines.extend(
        [
            "- 评估输出字段固定为 `MassOut`、`PressRatio` 和 `IsEff2`。",
            "- 该结果来自 ViT 代理模型，是对当前设计方案的独立复核，不是 CFD 实际性能。",
        ]
    )
    if result.get("run_id"):
        lines.append(f"- 评估运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def compressor_visualization_summary(result: Mapping[str, Any]) -> str:
    scheme = int(result.get("scheme_index") or 1)
    lines = [f"压气机方案{scheme}的完整几何已加载到工作区。"]
    views = result.get("views")
    if isinstance(views, list) and views:
        lines.append("生成视图：")
        for view in views:
            if not isinstance(view, Mapping):
                continue
            label = view.get("label") or view.get("view")
            if label:
                lines.append(f"- {label}")
    else:
        lines.extend(
            [
                "- 二维：叶型截面平面图与完整子午面图。",
                "- 三维：完整全周离心压气机交互式装配。",
            ]
        )

    component_labels = {
        "imp_main": "叶轮主叶片",
        "imp_spl": "叶轮分流叶片",
        "diff_rad": "径向扩压器",
        "diff_ax": "轴向扩压器",
        "hub": "轮毂流道",
        "shroud": "机匣流道",
    }
    counts = result.get("instance_counts")
    diagnostic = result.get("diagnostic_summary")
    displayed_sections = (
        diagnostic.get("displayed_sections")
        if isinstance(diagnostic, Mapping)
        and isinstance(diagnostic.get("displayed_sections"), Mapping)
        else {}
    )
    components = result.get("components")
    component_ids = (
        [str(item) for item in components]
        if isinstance(components, list)
        else list(counts) if isinstance(counts, Mapping) else []
    )
    if component_ids:
        lines.extend(
            [
                "",
                "几何组成与实际全周实例数：",
                "",
                "| 部件 | 已绘制截面 | 全周实例数 |",
                "|---|---|---:|",
            ]
        )
        for component_id in component_ids:
            sections = displayed_sections.get(component_id)
            section_text = (
                "、".join(str(item) for item in sections)
                if isinstance(sections, list) and sections
                else "完整流道" if component_id in {"hub", "shroud"} else "—"
            )
            instance_count = counts.get(component_id) if isinstance(counts, Mapping) else None
            lines.append(
                f"| {component_labels.get(component_id, component_id)} (`{component_id}`) | "
                f"{section_text} | {display_number(instance_count)} |"
            )
    lines.append(
        "- 三维造型以最终 `geomTurbo` 为唯一来源；叶片采用基础网格加周期实例，"
        "不会在交互 JSON 中重复展开全周顶点。"
    )
    if result.get("schema_version"):
        lines.append(f"- 几何数据版本：`{result['schema_version']}`")
    if result.get("run_id"):
        lines.append(f"- 可视化运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def compressor_simulation_summary(result: Mapping[str, Any]) -> str:
    scheme = int(result.get("scheme_index") or 1)
    lines = [f"压气机方案{scheme}设计点仿真与后处理完成。"]
    nested = result.get("results")
    nested = nested if isinstance(nested, Mapping) else {}
    mesh = nested.get("mesh_pre")
    if isinstance(mesh, Mapping):
        domains = mesh.get("domains")
        if isinstance(domains, list) and domains:
            lines.append("- 计算域：" + "、".join(str(item) for item in domains))
    performance = result_performance(result)
    if performance:
        lines.extend(["CFD 后处理性能：", *metrics_lines(performance)])
    solve = nested.get("solve")
    solve = solve if isinstance(solve, Mapping) else {}
    assessment = solve.get("convergence_assessment")
    if isinstance(assessment, Mapping):
        converged = assessment.get("converged")
        convergence_label = (
            "已收敛"
            if converged is True
            else "未收敛" if converged is False else assessment.get("status", "未返回")
        )
        lines.append(
            f"- 收敛判定：{convergence_label}；"
            f"最差 RMS 残差 {display_number(assessment.get('worst_rms'))}，"
            f"最差最大残差 {display_number(assessment.get('worst_max'))}。"
        )
    usable = result.get("results_usable")
    if usable is None:
        usable = solve.get("usable")
    if usable is not None:
        lines.append(f"- 求解结果可用性：{'可用' if usable else '不可用'}。")
    if result.get("run_id"):
        lines.append(f"- CFD 运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def compressor_structural_summary(result: Mapping[str, Any]) -> str:
    scheme = int(result.get("scheme_index") or 1)
    lines = [f"压气机方案{scheme}结构强度任务完成。"]
    nested = result.get("results")
    nested = nested if isinstance(nested, Mapping) else {}
    solve = nested.get("structural_solve")
    if isinstance(solve, Mapping):
        if solve.get("message"):
            lines.append(f"- 结构求解：{solve['message']}")
        plot_files = solve.get("plt_files")
        if isinstance(plot_files, list):
            lines.append(f"- 结构场结果文件：{len(plot_files)} 个。")
        if solve.get("stress_result_file"):
            lines.append("- 应力结果文件：已生成并登记为运行产物。")
        stress = solve.get("stress")
        if isinstance(stress, Mapping) and stress:
            lines.extend(stress_extrema_table(stress))
            lines.append("- 求解器未声明应力单位，尚未评估安全裕度。")
        conditions = solve.get("conditions")
        if isinstance(conditions, Mapping) and conditions:
            lines.append(
                "- 结构输入："
                f"转速 {display_number(conditions.get('rotation_speed_rpm'))} rpm / "
                f"{display_number(conditions.get('rotation_speed_rad_s'))} rad/s；"
                f"密度 {display_number(conditions.get('density_kg_m3'))} kg/m³；"
                f"杨氏模量 {display_number(conditions.get('youngs_modulus_pa'))} Pa；"
                f"泊松比 {display_number(conditions.get('poisson_ratio'))}。"
            )
    performance = result_performance(result)
    lines.extend(metrics_lines(performance or None))
    has_stress = isinstance(solve, Mapping) and isinstance(solve.get("stress"), Mapping)
    if not performance and not has_stress:
        lines.append(
            "- 当前工具结果未返回可可靠展示的应力数值、单位或安全裕度，" "阶段卡不作推断。"
        )
    if result.get("run_id"):
        lines.append(f"- 结构运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def compressor_summary_message(action: str, result: Mapping[str, Any]) -> str | None:
    if result.get("error"):
        return f"压气机任务失败：{result['error']}"
    if action == "design":
        return compressor_design_summary(result)
    if action == "evaluate":
        return compressor_evaluation_summary(result)
    if action == "visualize":
        return compressor_visualization_summary(result)
    if action == "simulate":
        return compressor_simulation_summary(result)
    if action == "characteristic":
        return characteristic_summary_message("compressor", result)
    if action == "structural":
        return compressor_structural_summary(result)
    return None


__all__ = [
    "COMPRESSOR_PARAMETER_LABELS",
    "compressor_target",
    "compressor_target_lines",
    "compressor_parameter_mapping",
    "compressor_parameter_table_lines",
    "compressor_relative_error",
    "compressor_performance_table_lines",
    "compressor_design_summary",
    "compressor_evaluation_summary",
    "compressor_visualization_summary",
    "compressor_simulation_summary",
    "compressor_structural_summary",
    "compressor_summary_message",
]
