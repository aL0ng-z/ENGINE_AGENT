"""涡轮结果展示（PLAN.md Phase 7，从 component_expert 原样下移）。

渲染涡轮设计目标、代理模型/CFD 性能、候选对比与各动作汇总消息；
不调用工具、不读 state。`turbine_summary_message` 对未迁移的
`_summary_message`/`_characteristic_summary_message` 依赖经参数注入委托，
默认回退到共享展示原语，避免 presentation 反向导入旧实现。
"""

from __future__ import annotations
from engine_agent.core.provenance import result_provenance

from collections.abc import Mapping
from typing import Any

from engine_agent.orchestration.presentation.common import (
    characteristic_summary_message,
    display_number,
    display_percent_fraction,
    metrics_lines,
    stress_extrema_table,
)


def turbine_target_lines(target: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(target, Mapping):
        return []
    efficiency = target.get("isentropic_efficiency", target.get("efficiency"))
    return [
        "设计目标：",
        f"- 流量：{display_number(target.get('mass_flow_kg_s', target.get('mass_flow')))} kg/s",
        f"- 总压膨胀比：{display_number(target.get('expansion_ratio'))}",
        f"- 等熵效率：{display_percent_fraction(efficiency)}",
    ]


def turbine_performance_lines(title: str, performance: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(performance, Mapping):
        return []
    return [title, *metrics_lines(performance)]


def turbine_target_comparison_lines(
    performance: Mapping[str, Any] | None,
    target: Mapping[str, Any] | None,
) -> list[str]:
    if not isinstance(performance, Mapping) or not isinstance(target, Mapping):
        return []

    definitions = (
        (
            "流量",
            performance.get(
                "massflow", performance.get("mass_flow", performance.get("mass_flow_kg_s"))
            ),
            target.get("mass_flow_kg_s", target.get("mass_flow")),
            " kg/s",
            False,
        ),
        (
            "总压膨胀比",
            performance.get("ExpRatio", performance.get("expansion_ratio")),
            target.get("expansion_ratio"),
            "",
            False,
        ),
        (
            "等熵效率",
            performance.get(
                "isEff", performance.get("efficiency", performance.get("isentropic_efficiency"))
            ),
            target.get("isentropic_efficiency", target.get("efficiency")),
            "",
            True,
        ),
    )
    lines = ["与设计目标的误差（实际值 - 目标值）："]
    for label, actual_raw, target_raw, unit, efficiency in definitions:
        if actual_raw is None or target_raw is None:
            continue
        try:
            actual = float(actual_raw)
            expected = float(target_raw)
        except (TypeError, ValueError):
            continue
        if efficiency:
            if abs(actual) > 1.0:
                actual /= 100.0
            if abs(expected) > 1.0:
                expected /= 100.0
        delta = actual - expected
        relative = abs(delta) / abs(expected) * 100.0 if expected else None
        if efficiency:
            detail = f"{delta * 100.0:+.4f} 个百分点"
        else:
            detail = f"{delta:+.6g}{unit}"
        if relative is not None:
            detail += f"；相对误差 {relative:.4f}%"
        lines.append(f"- {label}：{detail}")
    return lines if len(lines) > 1 else []


def turbine_candidate_performance_lines(
    candidates: Any, target: Mapping[str, Any] | None = None
) -> list[str]:
    if not isinstance(candidates, list) or len(candidates) <= 1:
        return []
    lines = ["候选方案按目标综合误差的当前排名及代理模型预测性能："]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        scheme = int(candidate.get("scheme_index") or candidate.get("rank") or 0)
        performance = candidate.get("performance") or candidate.get("predicted_performance")
        if not isinstance(performance, Mapping):
            continue
        efficiency = performance.get(
            "efficiency",
            performance.get("isEff", performance.get("isentropic_efficiency")),
        )
        predicted_mass_flow = performance.get(
            "mass_flow",
            performance.get("massflow", performance.get("mass_flow_kg_s")),
        )
        line = (
            f"- 方案{scheme}：流量 "
            f"{display_number(predicted_mass_flow)} "
            "kg/s；"
            f"总压膨胀比 "
            f"{display_number(performance.get('expansion_ratio', performance.get('ExpRatio')))}；"
            f"等熵效率 {display_percent_fraction(efficiency)}"
        )
        if isinstance(target, Mapping):
            target_mass_flow = target.get("mass_flow_kg_s", target.get("mass_flow"))
            predicted_ratio = performance.get("expansion_ratio", performance.get("ExpRatio"))
            target_ratio = target.get("expansion_ratio")
            target_efficiency = target.get("isentropic_efficiency", target.get("efficiency"))
            try:
                efficiency_value = float(efficiency)
                target_efficiency_value = float(target_efficiency)
                if abs(efficiency_value) > 1.0:
                    efficiency_value /= 100.0
                if abs(target_efficiency_value) > 1.0:
                    target_efficiency_value /= 100.0
                line += (
                    f"；相对目标误差：流量 "
                    f"{float(predicted_mass_flow) - float(target_mass_flow):+.6g} kg/s，"
                    f"总压膨胀比 {float(predicted_ratio) - float(target_ratio):+.6g}，"
                    f"等熵效率 "
                    f"{(efficiency_value - target_efficiency_value) * 100.0:+.4f} 个百分点"
                )
            except (TypeError, ValueError):
                pass
        lines.append(line)
    return lines


def turbine_candidate_performance_table(candidates: Any) -> list[str]:
    if not isinstance(candidates, list) or not candidates:
        return []
    rows = [
        "各候选方案的代理模型预测性能：",
        "| 方案 | 流量 (kg/s) | 总压膨胀比 | 等熵效率 |",
        "|---:|---:|---:|---:|",
    ]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        performance = candidate.get("performance") or candidate.get("predicted_performance")
        if not isinstance(performance, Mapping):
            continue
        scheme = int(candidate.get("scheme_index") or candidate.get("rank") or 0)
        efficiency = performance.get(
            "efficiency",
            performance.get("isEff", performance.get("isentropic_efficiency")),
        )
        mass_flow = performance.get(
            "mass_flow",
            performance.get("massflow", performance.get("mass_flow_kg_s")),
        )
        rows.append(
            f"| {scheme} | "
            f"{display_number(mass_flow)} "
            "| "
            f"{display_number(performance.get('expansion_ratio', performance.get('ExpRatio')))} | "
            f"{display_percent_fraction(efficiency)} |"
        )
    return rows


def turbine_selected_parameter_lines(result: Mapping[str, Any], selected_scheme: int) -> list[str]:
    parameter_sets: list[tuple[int, list[Any]]] = []
    candidates = result.get("candidates")
    if isinstance(candidates, list):
        for fallback_scheme, candidate in enumerate(candidates, start=1):
            if not isinstance(candidate, Mapping):
                continue
            params = candidate.get("params_66d")
            if not isinstance(params, list):
                continue
            scheme = int(candidate.get("scheme_index") or candidate.get("rank") or fallback_scheme)
            parameter_sets.append((scheme, params))
    if not parameter_sets and isinstance(result.get("params_66d"), list):
        parameter_sets.append((selected_scheme, result["params_66d"]))
    if not parameter_sets:
        return []
    lines = [
        f"完整 {len(parameter_sets[0][1])} 维气动设计参数（按模型输入顺序；"
        f"方案{selected_scheme}为后续采用方案）：",
        "",
    ]
    for group_start in range(0, len(parameter_sets), 4):
        group = parameter_sets[group_start : group_start + 4]
        if group_start:
            lines.append("")
        lines.append("| 参数 | " + " | ".join(f"方案{scheme}" for scheme, _params in group) + " |")
        lines.append("|---|" + "---:|" * len(group))
        parameter_count = min(len(params) for _scheme, params in group)
        for index in range(parameter_count):
            lines.append(
                f"| `p{index + 1}` | "
                + " | ".join(
                    display_number(params[index], precision=8) for _scheme, params in group
                )
                + " |"
            )
    return lines


def turbine_summary_message(
    action: str,
    result: Mapping[str, Any],
    *,
    fallback_summary: Any = None,
) -> str:
    if result.get("error"):
        return f"涡轮任务失败：{result['error']}"
    scheme_index = int(result.get("selected_scheme_index") or 1)
    if action == "design":
        candidates = result.get("candidates")
        count = (
            len(candidates)
            if isinstance(candidates, list)
            else int(result.get("generated_count") or result.get("candidate_count") or 1)
        )
        lines = [f"涡轮目标驱动生成式设计完成，共生成 {count} 个候选方案。"]
        lines.extend(turbine_target_lines(result.get("target")))
        lines.extend(
            turbine_performance_lines(
                f"方案{scheme_index}代理模型预测性能：",
                result.get("predicted_performance") or result.get("performance"),
            )
        )
        lines.extend(turbine_candidate_performance_lines(candidates, result.get("target")))
        lines.extend(turbine_selected_parameter_lines(result, scheme_index))
        lines.append("- 尚未执行CFD，以上不是最终CFD实际性能。")
    elif action == "report":
        lines = [f"以下是当前涡轮方案{scheme_index}的已有结果；没有重新设计。"]
        lines.extend(turbine_target_lines(result.get("target")))
        lines.extend(
            turbine_performance_lines("代理模型预测性能：", result.get("predicted_performance"))
        )
        cfd = result.get("cfd_performance")
        if isinstance(cfd, Mapping):
            lines.extend(turbine_performance_lines("CFD实际性能：", cfd))
            if result.get("include_target_comparison"):
                lines.extend(turbine_target_comparison_lines(cfd, result.get("target")))
        else:
            lines.append("CFD实际性能：尚未执行设计点CFD，当前没有实际求解性能。")
        if result.get("include_candidates"):
            if result.get("table_requested"):
                lines.extend(turbine_candidate_performance_table(result.get("candidates")))
            else:
                lines.extend(
                    turbine_candidate_performance_lines(
                        result.get("candidates"), result.get("target")
                    )
                )
        if result.get("include_parameters"):
            params = result.get("params_66d")
            if isinstance(params, list):
                lines.append("66维设计参数：")
                for start in range(0, len(params), 6):
                    chunk = ", ".join(
                        f"p{index + 1}={float(params[index]):.6g}"
                        for index in range(start, min(start + 6, len(params)))
                    )
                    lines.append(f"- {chunk}")
    elif action == "evaluate":
        lines = [f"涡轮方案{scheme_index}代理模型性能评估完成。"]
        lines.extend(
            turbine_performance_lines(
                "预测性能：",
                result.get("performance") or result.get("predicted_performance"),
            )
        )
        lines.append("- 该结果来自代理模型，不是CFD实际性能。")
    elif action == "simulate":
        lines = [f"涡轮方案{scheme_index}设计点仿真任务完成。"]
        lines.extend(turbine_target_lines(result.get("target")))
        provenance = result_provenance(result)
        source = provenance["source_kind"]
        title = {"cfd": "CFD实际性能：", "surrogate": "代理模型预测性能："}.get(
            source, "来源未确认的性能："
        )
        lines.extend(turbine_performance_lines(title, result.get("performance")))
        solver = result.get("solver")
        if isinstance(solver, Mapping):
            lines.append(
                f"- 求解配置：{solver.get('name') or 'ANSYS CFX'} "
                f"{solver.get('version') or ''}，{display_number(solver.get('cores'))} 核。"
            )
        condition = result.get("cfd_design_point")
        if isinstance(condition, Mapping):
            accepted = condition.get("accepted") and provenance["eligible_for_acceptance"]
            lines.append(f"- CFD 验收{'通过' if accepted else '未通过'}。")
            convergence = condition.get("convergence")
            if isinstance(convergence, Mapping):
                lines.append(
                    f"- 最终最大 RMS {display_number(convergence.get('final_max_rms'))}，"
                    f"质量不平衡率 "
                    f"{display_percent_fraction(convergence.get('mass_imbalance_rel'))}。"
                )
            reason = condition.get("rejection_reason")
            if not reason and isinstance(convergence, Mapping):
                reason = convergence.get("failure_reason")
            if reason:
                lines.append(f"- 验收未通过的原因是 {reason}。")
        if source == "surrogate":
            lines.append("- 当前未取得可用CFD性能，以上为代理模型预测值。")
        elif source != "cfd":
            lines.append("- 当前结果来源未确认，不能据此认定 CFD 验收通过。")
        demo = result.get("demo_performance")
        if isinstance(demo, Mapping):
            lines.extend(turbine_performance_lines("演示数据（不参与 CFD 验收）：", demo))
    elif action == "characteristic":
        if "characteristic_condition_count" in result:
            accepted = result["characteristic_accepted_count"]
            total = result["characteristic_condition_count"]
            lines = [f"涡轮特性线工况通过 CFD 验收 {accepted}/{total} 个。"]
            condition = result.get("cfd_design_point")
            if isinstance(condition, Mapping):
                lines.append(
                    f"- 设计点{'通过' if condition.get('accepted') else '未通过'} CFD 验收。"
                )
            if result.get("execution_status") == "stopped":
                lines.append("- 仿真已停止，已完成的工况和诊断产物已保留。")
            return "\n".join(lines)
        return characteristic_summary_message("turbine", result)
    elif action == "visualize":
        schemes = result.get("visualized_scheme_indices")
        if isinstance(schemes, list) and schemes:
            labels = "、".join(str(int(scheme)) for scheme in schemes)
            lines = [
                f"涡轮方案{labels}的完整两排全周几何已加载到工作区，" f"共 {len(schemes)} 个方案。"
            ]
        else:
            lines = [f"涡轮方案{scheme_index}的完整两排全周几何已加载到工作区。"]
        failures = result.get("visualization_failures")
        if isinstance(failures, list) and failures:
            lines.append("- 未完成：" + "；".join(str(item) for item in failures))
        views = result.get("visualization_all_schemes")
        if isinstance(views, list) and views:
            lines.append("生成视图：")
            for view in views:
                if isinstance(view, Mapping) and view.get("label"):
                    lines.append(f"- {view['label']}")
    elif action == "structural":
        lines = [f"涡轮方案{scheme_index}热—离心结构强度计算完成。"]
        summary = result.get("summary")
        summary = summary if isinstance(summary, Mapping) else {}
        mesh = summary.get("mesh")
        if isinstance(mesh, Mapping):
            lines.append(
                f"- 结构网格：{display_number(mesh.get('nodes'))} 个节点，"
                f"{display_number(mesh.get('elements'))} 个单元。"
            )
        loads = summary.get("loads")
        if isinstance(loads, Mapping):
            active_loads = [
                label
                for key, label in (
                    ("rotation", "离心载荷"),
                    ("temperature", "温度载荷"),
                    ("pressure", "压力载荷"),
                )
                if loads.get(key)
            ]
            lines.append("- 已施加载荷：" + ("、".join(active_loads) or "未返回"))
        stress = result.get("stress") or summary.get("stress")
        if isinstance(stress, Mapping):
            lines.extend(stress_extrema_table(stress))
            lines.append(
                "- 强度结论："
                + (
                    "尚未评估安全裕度"
                    if stress.get("verdict") in {None, "not_evaluated"}
                    else str(stress.get("verdict"))
                )
            )
        else:
            lines.append("- 当前结果未返回可展示的应力数值，不推断单位或安全裕度。")
        if result.get("source_cfd_run_id"):
            lines.append(f"- 来源气动仿真：`{result['source_cfd_run_id']}`")
    elif action == "postprocess":
        images = result.get("images")
        count = len(images) if isinstance(images, list) else 1
        lines = [f"涡轮已有CFD结果的二维叶高云图已生成，共 {count} 张。"]
        if isinstance(images, list):
            for image in images:
                if not isinstance(image, Mapping):
                    continue
                lines.append(
                    f"- {float(image.get('span') or 0.5) * 100:g}%叶高："
                    f"{image.get('label_zh') or image.get('variable_key')}"
                )
        lines.append("- 本次只运行CFX-Post，没有启动NUMECA、CFX-Pre或CFX求解器。")
        if result.get("source_run_id"):
            lines.append(f"- 来源仿真运行：`{result['source_run_id']}`")
    else:
        if fallback_summary is not None:
            return fallback_summary
        return ""
    if result.get("run_id"):
        lines.append(f"- 运行编号：`{result['run_id']}`")
    return "\n".join(lines)


__all__ = [
    "turbine_target_lines",
    "turbine_performance_lines",
    "turbine_target_comparison_lines",
    "turbine_candidate_performance_lines",
    "turbine_candidate_performance_table",
    "turbine_selected_parameter_lines",
    "turbine_summary_message",
]
