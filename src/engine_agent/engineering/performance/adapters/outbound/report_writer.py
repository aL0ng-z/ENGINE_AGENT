"""总体整机设计报告的 Markdown 渲染（出站适配器）。"""

from __future__ import annotations

from typing import Any, Mapping

from engine_agent.core.display import display_number
from engine_agent.core.provenance import result_provenance

from engine_agent.engineering.performance.adapters.inbound.tool_specs import (
    OverallPipelineSummaryInput,
)


def _markdown_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return display_number(value)
    if isinstance(value, Mapping):
        pairs = (f"{_markdown_value(key)}={_markdown_value(item)}" for key, item in value.items())
        return "{" + ", ".join(pairs) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_markdown_value(item) for item in value) + "]"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _markdown_mapping_table(values: Mapping[str, Any]) -> list[str]:
    rows = ["| 参数 | 数值 |", "|---|---:|"]
    rows.extend(
        f"| `{_markdown_value(key)}` | {_markdown_value(value)} |" for key, value in values.items()
    )
    return rows


def _metric_value(metrics: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if metrics.get(name) is not None:
            return metrics[name]
    return None


def _build_whole_engine_design_report(
    payload: OverallPipelineSummaryInput,
    *,
    summary_run_id: str,
) -> str:
    """Render the complete, user-facing Markdown design handoff."""

    document = payload.model_dump(mode="json")
    target = document["target"]
    bridge = document["target_bridge"]
    policy = document["solver_policy"]
    performances = document["component_performance"]
    selected_overall = document["selected_overall_design"]
    component_designs = document["component_designs"]
    evaluations = document["component_evaluations"]
    artifacts = document["component_artifacts"]
    characteristics = document["characteristic_results"]
    reference_characteristics = any(
        isinstance(item, Mapping) and item.get("source_kind") == "reference_map"
        for item in characteristics.values()
    )
    weak_coupling = document["weak_coupling"]
    status_names = {"success": "完成", "partial": "部分完成", "failed": "失败"}
    extended_scope = (
        "、100% 转速特性、总体弱耦合"
        if document["weak_coupling_executed"]
        else "、100% 转速特性" if document["characteristic_executed"] else ""
    )
    execution_route = (
        "总体 → 压气机 → 燃烧室 → 涡轮 → 特性匹配 → 弱耦合 → 整机装配 → 设计报告"
        if document["weak_coupling_executed"]
        else (
            "总体 → 压气机 → 燃烧室 → 涡轮 → 特性匹配 → 整机装配 → 设计报告"
            if document["characteristic_executed"]
            else "总体 → 压气机 → 燃烧室 → 涡轮 → 整机装配 → 设计报告"
        )
    )
    lines = [
        "# 航空发动机目标驱动生成式设计报告",
        "",
        f"> 报告运行编号：`{summary_run_id}`  ",
        f"> 流水线：`{payload.pipeline_version}`  ",
        f"> 状态：{status_names.get(payload.pipeline_status, payload.pipeline_status)}",
        "",
        "## 1. 任务范围与执行结论",
        "",
        "本报告覆盖总体方案生成与优选、压气机/燃烧室/涡轮多方案设计、性能评估、"
        "二维与三维几何、设计点 CFD、后处理"
        f"{extended_scope}、三部件整机装配及目标—实际性能对比。",
        "",
        f"执行顺序：**{execution_route}**。",
        "",
        "| 部件 | 状态 | 关联运行编号 |",
        "|---|---|---|",
    ]
    names = {"compressor": "压气机", "combustion": "燃烧室", "turbine": "涡轮"}
    for component in ("compressor", "combustion", "turbine"):
        run_ids = ", ".join(f"`{item}`" for item in document["component_runs"].get(component, []))
        status = document["component_statuses"].get(component, "failed")
        lines.append(
            f"| {names[component]} | {status_names.get(status, status)} | {run_ids or '—'} |"
        )

    lines.extend(["", "## 2. 总体设计工况", ""])
    lines.extend(_markdown_mapping_table(target))
    lines.extend(
        [
            "",
            "## 3. 求解与验证配置",
            "",
            "| 项目 | 配置 |",
            "|---|---|",
            f"| 总体候选方案数 | {policy.get('overall_candidate_count', '—')} |",
            f"| 各部件候选方案数 | {policy.get('component_candidate_count', '—')} |",
        ]
    )
    for component, label, iteration_key in (
        ("compressor", "压气机", "maximum_iterations"),
        ("combustion", "燃烧室", "iterations"),
        ("turbine", "涡轮", "maximum_iterations"),
    ):
        config = policy.get(component) if isinstance(policy.get(component), Mapping) else {}
        lines.append(
            f"| {label}设计点仿真 | {config.get('cores', '—')} 核，"
            f"{config.get(iteration_key, '—')} 轮 |"
        )
    optimization_policy = policy.get("conditional_optimization")
    optimization_policy = optimization_policy if isinstance(optimization_policy, Mapping) else {}
    if optimization_policy.get("enabled"):
        lines.append(
            "| 压气机/涡轮条件优化 | "
            f"总体目标误差超过 {float(optimization_policy.get('relative_error_tolerance') or 0.03) * 100:g}% 时触发；"
            f"种群 {optimization_policy.get('population_size', 50)}，"
            f"迭代 {optimization_policy.get('generations', 100)} 轮 |"
        )
    lines.extend(
        [
            f"| 100% 转速特性 | {'内置参考图整理，未执行当前几何 CFD' if reference_characteristics else '已处理，来源见部件结果' if document['characteristic_executed'] else '按要求未执行'} |",
            f"| 总体 0D 弱耦合 | {'已执行' if document['weak_coupling_executed'] else '按要求未执行'} |",
            f"| 结构强度 | {'已执行' if policy.get('structural_enabled') else '按要求未执行'} |",
            "",
            "## 4. 总体候选方案与最优方案",
            "",
            "| 方案 | 排名 | 是否选中 | 实际推力 (N) | SFC | 单位流量推力 |",
            "|---:|---:|---|---:|---:|---:|",
        ]
    )
    for index, candidate in enumerate(document["overall_candidates"], start=1):
        performance = (
            candidate.get("performance")
            if isinstance(candidate.get("performance"), Mapping)
            else {}
        )
        lines.append(
            f"| {candidate.get('candidate_id', index)} | {candidate.get('rank', index)} | "
            f"{'是' if candidate.get('selected') else '否'} | "
            f"{_markdown_value(performance.get('Actual_Thrust'))} | "
            f"{_markdown_value(performance.get('SFC'))} | "
            f"{_markdown_value(performance.get('Thrust_Specific'))} |"
        )
    overall_params = selected_overall.get("design_params")
    if isinstance(overall_params, Mapping):
        lines.extend(["", "### 4.1 最优总体方案设计参数", ""])
        lines.extend(_markdown_mapping_table(overall_params))

    overall_perf = (
        performances.get("overall") if isinstance(performances.get("overall"), Mapping) else {}
    )
    target_thrust = target.get("target_thrust_n")
    actual_thrust = overall_perf.get("Actual_Thrust")
    thrust_error = (
        (float(actual_thrust) - float(target_thrust)) / float(target_thrust) * 100.0
        if actual_thrust is not None and target_thrust not in (None, 0)
        else None
    )
    lines.extend(
        [
            "",
            "### 4.2 总体目标与实际性能",
            "",
            "| 指标 | 目标 | 实际 | 相对偏差 |",
            "|---|---:|---:|---:|",
            f"| 推力 (N) | {_markdown_value(target_thrust)} | {_markdown_value(actual_thrust)} | "
            f"{_markdown_value(thrust_error)}% |",
            f"| SFC | — | {_markdown_value(overall_perf.get('SFC'))} | — |",
            f"| 单位流量推力 | — | {_markdown_value(overall_perf.get('Thrust_Specific'))} | — |",
        ]
    )
    if document["weak_coupling_executed"] and isinstance(weak_coupling, Mapping):
        weak_performance = weak_coupling.get("performance")
        weak_performance = weak_performance if isinstance(weak_performance, Mapping) else {}
        weak_condition = weak_coupling.get("condition")
        weak_condition = weak_condition if isinstance(weak_condition, Mapping) else {}
        lines.extend(
            [
                "",
                "### 4.3 100% 转速特性下的总体弱耦合结果",
                "",
                "| 指标 | 数值 |",
                "|---|---:|",
                f"| 高度 (m) | {_markdown_value(weak_condition.get('altitude_m'))} |",
                f"| 马赫数 | {_markdown_value(weak_condition.get('mach'))} |",
                f"| 轴转速 (rpm) | {_markdown_value(weak_condition.get('shaft_speed_rpm'))} |",
                f"| 压气机进口实际流量 (kg/s) | {_markdown_value(weak_coupling.get('compressor_inlet_mass_flow_kg_s'))} |",
                f"| 涡轮膨胀比 | {_markdown_value(weak_performance.get('ExpanRatio_Turb'))} |",
                f"| 实际推力 (N) | {_markdown_value(weak_performance.get('Actual_Thrust'))} |",
                f"| SFC (kg/(h·N)) | {_markdown_value(weak_performance.get('SFC'))} |",
                f"| 单位流量推力 (N·s/kg) | {_markdown_value(weak_performance.get('Thrust_Specific'))} |",
                f"| 平衡残差 | {_markdown_value(weak_coupling.get('error_total'))} |",
            ]
        )
    lines.extend(["", "## 5. 总体到部件的设计需求与仿真边界"])
    boundaries = bridge.get("component_simulation_boundaries")
    boundaries = boundaries if isinstance(boundaries, Mapping) else {}
    component_targets = {
        "compressor": bridge.get("compressor"),
        "combustion": bridge.get("combustion"),
        "turbine": bridge.get("turbine"),
    }
    for component in ("compressor", "combustion", "turbine"):
        lines.extend(
            [
                "",
                f"### 5.{('compressor','combustion','turbine').index(component)+1} {names[component]}",
                "",
            ]
        )
        values = component_targets.get(component)
        if isinstance(values, Mapping):
            lines.append("设计目标：")
            lines.append("")
            lines.extend(_markdown_mapping_table(values))
        values = boundaries.get(component)
        if isinstance(values, Mapping):
            lines.extend(["", "设计点仿真边界：", ""])
            lines.extend(_markdown_mapping_table(values))

    for section_number, component in enumerate(("compressor", "combustion", "turbine"), start=6):
        design = component_designs.get(component)
        design = design if isinstance(design, Mapping) else {}
        selected = design.get("selected_design")
        selected = selected if isinstance(selected, Mapping) else {}
        lines.extend(["", f"## {section_number}. {names[component]}设计与验证", ""])
        lines.append(
            f"共生成 **{design.get('candidate_count', 0)}** 个方案；"
            f"设计运行编号：`{design.get('run_id') or '—'}`。"
        )
        candidates = design.get("candidates")
        if isinstance(candidates, list) and candidates:
            lines.extend(
                [
                    "",
                    "### 候选方案",
                    "",
                    "| 序号 | 排名 | 方案标识 | 可行性/选中 | 预测性能 |",
                    "|---:|---:|---|---|---|",
                ]
            )
            for index, candidate in enumerate(candidates, start=1):
                if not isinstance(candidate, Mapping):
                    continue
                predicted = (
                    candidate.get("predicted_performance") or candidate.get("performance") or {}
                )
                identifier = (
                    candidate.get("geometry_id")
                    or candidate.get("design_id")
                    or candidate.get("candidate_id")
                    or index
                )
                flag = candidate.get("selected")
                if flag is None:
                    flag = candidate.get("feasible")
                lines.append(
                    f"| {index} | {candidate.get('rank', index)} | {_markdown_value(identifier)} | "
                    f"{_markdown_value(flag)} | {_markdown_value(predicted)} |"
                )
        params = selected.get("params_by_name") or selected.get("design_params")
        if not isinstance(params, Mapping) or not params:
            params = {
                f"parameter_{index:02d}": value
                for index, value in enumerate(
                    selected.get("params_22d") or selected.get("params_66d") or [],
                    start=1,
                )
            }
        if params:
            lines.extend(["", "### 最佳方案设计参数", ""])
            lines.extend(_markdown_mapping_table(params))
        evaluation = evaluations.get(component)
        evaluation = evaluation if isinstance(evaluation, Mapping) else {}
        predicted = evaluation.get("performance")
        if isinstance(predicted, Mapping) and predicted:
            lines.extend(["", "### 性能评估结果", ""])
            lines.extend(_markdown_mapping_table(predicted))
        optimization = evaluation.get("optimization")
        if isinstance(optimization, Mapping) and optimization:
            if optimization.get("optimization_triggered"):
                lines.extend(["", "### 总体目标驱动优化", ""])
                lines.append(
                    f"已对当前最佳方案执行优化：种群 {optimization.get('population_size', 50)}，"
                    f"迭代 {optimization.get('generations', 100)} 轮。"
                )
                before = optimization.get("target_assessment_before")
                after = optimization.get("target_assessment_after")
                if isinstance(before, Mapping):
                    lines.append(
                        f"优化前最大相对误差：{_markdown_value(before.get('maximum_relative_error_pct'))}%。"
                    )
                if isinstance(after, Mapping):
                    lines.append(
                        f"优化后最大相对误差：{_markdown_value(after.get('maximum_relative_error_pct'))}%。"
                    )
            elif optimization.get("skipped"):
                lines.extend(["", "### 总体目标误差检查", ""])
                lines.append(str(optimization.get("error") or "当前方案无需启动优化。"))
        actual = performances.get(component)
        if isinstance(actual, Mapping) and actual:
            provenance = result_provenance(actual)
            lines.extend(
                [
                    "",
                    "### 设计点性能/后处理",
                    "",
                    f"结果来源：`{provenance['source_kind']}`；可用于当前 CFD 验收：{'是' if provenance['eligible_for_acceptance'] else '否'}。",
                ]
            )
            actual_values = (
                actual.get("metrics") if isinstance(actual.get("metrics"), Mapping) else actual
            )
            lines.extend(_markdown_mapping_table(actual_values))
            if actual.get("performance_status"):
                lines.append("")
                lines.append(
                    f"性能有效性：`{actual.get('performance_status')}`；"
                    f"诊断：{_markdown_value(actual.get('invalid_reasons') or [])}。"
                )
        characteristic = characteristics.get(component)
        characteristic = characteristic if isinstance(characteristic, Mapping) else {}
        if characteristic.get("source_kind") == "reference_map":
            lines.extend(
                ["", "特性数据来自内置 WP100 参考图；未对当前几何求解，不作为本次 CFD 验收证据。"]
            )
        points = characteristic.get("characteristic_points")
        if isinstance(points, list) and points:
            lines.extend(
                [
                    "",
                    "### 100% 转速特性",
                    "",
                    f"共 {len(points)} 个有效工况点。",
                    "",
                ]
            )
            if component == "compressor":
                lines.extend(
                    [
                        "| 工况点 | 修正流量 (kg/s) | 总压比 | 等熵效率 |",
                        "|---:|---:|---:|---:|",
                    ]
                )
                for point in points:
                    if isinstance(point, Mapping):
                        lines.append(
                            f"| {point.get('point_index')} | "
                            f"{_markdown_value(point.get('corrected_mass_flow_kg_s'))} | "
                            f"{_markdown_value(point.get('pressure_ratio'))} | "
                            f"{_markdown_value(point.get('isentropic_efficiency'))} |"
                        )
            elif component == "turbine":
                lines.extend(
                    [
                        "| 工况点 | 修正流量 (kg/s) | 总压膨胀比 | 等熵效率 |",
                        "|---:|---:|---:|---:|",
                    ]
                )
                for point in points:
                    if isinstance(point, Mapping):
                        lines.append(
                            f"| {point.get('point_index')} | "
                            f"{_markdown_value(point.get('corrected_mass_flow_kg_s'))} | "
                            f"{_markdown_value(point.get('expansion_ratio'))} | "
                            f"{_markdown_value(point.get('isentropic_efficiency'))} |"
                        )
        component_links = artifacts.get(component)
        if isinstance(component_links, Mapping) and component_links:
            lines.extend(["", "### 几何、仿真与后处理产物", ""])
            for name, url in component_links.items():
                lines.append(f"- [{name}]({url})")

    overall_links = artifacts.get("overall")
    lines.extend(["", "## 9. 整机三维装配与汇总产物", ""])
    if isinstance(overall_links, Mapping) and overall_links:
        for name, url in overall_links.items():
            lines.append(f"- [{name}]({url})")
    else:
        lines.append("- 整机装配产物未形成；请查看流水线诊断。")
    lines.extend(
        [
            "",
            "## 10. 结果解释与限制",
            "",
            "- 本次 CFD 仅执行用户指定的短迭代设计点验证；实际性能应结合残差与性能历史判断，不能等同于充分收敛结果。",
            "- 燃烧室当前对多个几何方案进行目标驱动选择，但 CFD 使用固定设计点网格与可修改工况边界。",
            (
                "- 已整理参考特性图；参考图不证明当前几何通过 CFD 验收。"
                if reference_characteristics
                else (
                    "- 已完成压气机与涡轮 100% 转速特性数据处理；求解来源以各部件记录为准。"
                    if document["characteristic_executed"]
                    else "- 本次未执行压气机与涡轮特性计算。"
                )
            ),
            (
                "- 总体弱耦合调用本机 0D 求解器，并以压气机、涡轮特性参与部件匹配。"
                if document["weak_coupling_executed"]
                else "- 本次未执行总体弱耦合。"
            ),
            f"- 结构强度{'已执行；具体结论见对应部件章节' if policy.get('structural_enabled') else '按要求未执行'}。",
            "- 完整机器可视化仅装配压气机、燃烧室和涡轮的已有几何，不虚构未提供的轴、机匣、短舱或过渡段。",
            "",
            "## 11. 机器可读数据",
            "",
            "表中常规数值按约 5 位有效数字显示。与报告一同发布的 `whole_engine_summary.json` "
            "保存原始目标、边界、运行编号、设计参数和性能数值，可用于复算和比较接近的方案。",
            "",
        ]
    )
    return "\n".join(lines)
