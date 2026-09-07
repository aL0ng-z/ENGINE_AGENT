"""整机与集成结果展示（PLAN.md Phase 7，从 component_expert 原样下移）。

渲染整机各部件最终性能、与原始总体目标的误差对照和已保存整机结果；
不调用工具、不读 state。函数体原样下移；总体目标修复
``recover_overall_target_from_candidates`` 为纯投影函数，依赖
orchestration.parsing 的既有验证原语。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from engine_agent.orchestration.parsing.common import is_rp3_lhv
from engine_agent.orchestration.parsing.quantities import overall_validation_error

from engine_agent.orchestration.presentation.common import (
    display_number,
    display_percent_fraction,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_full_annulus_flows,
)


def recover_overall_target_from_candidates(
    component_state: Mapping[str, Any], target: Mapping[str, Any]
) -> dict[str, Any]:
    """Repair the known legacy corruption caused by parsing a scheme number.

    A successful overall design stores its immutable request target on every
    candidate.  That record is the authoritative recovery source when a prior
    failed read-only turn left an out-of-range target in the workspace.
    """

    current = dict(target)
    if overall_validation_error(current, 1, "en") is None:
        return current
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return current
    selected = int(component_state.get("selected_scheme_index") or 1)
    ordered = sorted(
        (item for item in candidates if isinstance(item, Mapping)),
        key=lambda item: 0 if int(item.get("rank") or -1) == selected else 1,
    )
    aliases = {
        "altitude_m": ("altitude_m", "FlightInFlow_alt"),
        "mach": ("mach", "FlightInFlow_ma"),
        "target_thrust_n": ("target_thrust_n", "Thrust"),
        "compressor_inlet_actual_mass_flow_kg_s": (
            "compressor_inlet_actual_mass_flow_kg_s",
            "Compressor_mfr_in",
        ),
    }
    for candidate in ordered:
        saved = candidate.get("target")
        if not isinstance(saved, Mapping):
            continue
        recovered: dict[str, Any] = {}
        for canonical, names in aliases.items():
            value = next((saved[name] for name in names if saved.get(name) is not None), None)
            if value is not None:
                recovered[canonical] = value
        saved_fuel = str(saved.get("fuel_type") or "").upper()
        saved_lhv = saved.get("fuel_lower_heating_value_kj_kg", saved.get("Burner_fhv"))
        if saved_fuel == "RP3" or is_rp3_lhv(saved_lhv):
            recovered["fuel_type"] = "RP3"
        if overall_validation_error(recovered, 1, "en") is None:
            return recovered
    return current


def whole_engine_performance_lines(
    performances: Mapping[str, Any], language: str = "zh"
) -> list[str]:
    if language == "en":
        lines: list[str] = []
        overall = performances.get("overall")
        if isinstance(overall, Mapping):
            lines.extend(
                [
                    "\nOverall thermodynamic design-point performance:",
                    f"- Calculated thrust: {display_number(overall.get('Actual_Thrust'))} N",
                    f"- SFC: {display_number(overall.get('SFC'))} kg/(h·N)",
                    f"- Specific thrust: {display_number(overall.get('Thrust_Specific'))} N·s/kg",
                ]
            )
        weak = performances.get("overall_weak_coupling")
        if isinstance(weak, Mapping) and weak:
            lines.extend(
                [
                    "\nWhole-engine weak-coupling performance at 100% speed:",
                    f"- Actual thrust: {display_number(weak.get('Actual_Thrust'))} N",
                    f"- Turbine expansion ratio: {display_number(weak.get('ExpanRatio_Turb'))}",
                    f"- SFC: {display_number(weak.get('SFC'))} kg/(h·N)",
                    f"- Specific thrust: {display_number(weak.get('Thrust_Specific'))} N·s/kg",
                ]
            )
        compressor = performances.get("compressor")
        if isinstance(compressor, Mapping):
            lines.extend(
                [
                    "\nFinal compressor CFD performance:",
                    f"- Mass flow: {display_number(compressor.get('MassOut'))} kg/s",
                    f"- Total pressure ratio: {display_number(compressor.get('PressRatio'))}",
                    f"- Isentropic efficiency: {display_percent_fraction(compressor.get('IsEff2'))}",
                ]
            )
        turbine = performances.get("turbine")
        if isinstance(turbine, Mapping):
            mass_flow = turbine.get("massflow", turbine.get("mass_flow"))
            ratio = turbine.get("ExpRatio", turbine.get("expansion_ratio"))
            efficiency = turbine.get("isEff", turbine.get("efficiency"))
            lines.extend(
                [
                    "\nFinal turbine CFD performance:",
                    f"- Mass flow: {display_number(mass_flow)} kg/s",
                    f"- Expansion ratio: {display_number(ratio)}",
                    f"- Isentropic efficiency: {display_percent_fraction(efficiency)}",
                ]
            )
        combustion = performances.get("combustion")
        if isinstance(combustion, Mapping):
            metrics = combustion.get("metrics")
            if isinstance(metrics, Mapping):
                efficiency = metrics.get("combustion_efficiency_pct")
                flows = combustion_full_annulus_flows(combustion)
                lines.extend(
                    [
                        "\nFinal combustor Fluent performance:",
                        f"- Full-annulus air mass flow: {display_number(flows.get('air_in'))} kg/s",
                        f"- Full-annulus fuel mass flow: {display_number(flows.get('fuel_in'))} kg/s",
                        f"- Total-pressure loss: {display_number(metrics.get('total_pressure_loss_pct'))}%",
                        f"- Temperature rise: {display_number(metrics.get('temperature_rise_k'))} K",
                        "- Combustion efficiency: "
                        + (
                            f"{display_number(efficiency)}%"
                            if efficiency is not None
                            else "not evaluated"
                        ),
                    ]
                )
        return lines
    lines: list[str] = []
    overall = performances.get("overall")
    if isinstance(overall, Mapping):
        lines.extend(
            [
                "\n总体实际性能：",
                f"- 实际推力：{display_number(overall.get('Actual_Thrust'))} N",
                f"- SFC：{display_number(overall.get('SFC'))}",
                "- 单位流量推力：" f"{display_number(overall.get('Thrust_Specific'))}",
            ]
        )
    weak = performances.get("overall_weak_coupling")
    if isinstance(weak, Mapping) and weak:
        lines.extend(
            [
                "\n100% 转速特性下的总体弱耦合性能：",
                f"- 实际推力：{display_number(weak.get('Actual_Thrust'))} N",
                f"- 涡轮膨胀比：{display_number(weak.get('ExpanRatio_Turb'))}",
                f"- SFC：{display_number(weak.get('SFC'))} kg/(h·N)",
                f"- 单位流量推力：{display_number(weak.get('Thrust_Specific'))} N·s/kg",
            ]
        )
    compressor = performances.get("compressor")
    if isinstance(compressor, Mapping):
        lines.extend(
            [
                "\n压气机最终 CFD 性能：",
                f"- 流量：{display_number(compressor.get('MassOut'))} kg/s",
                f"- 总压比：{display_number(compressor.get('PressRatio'))}",
                "- 等熵效率：" f"{display_percent_fraction(compressor.get('IsEff2'))}",
            ]
        )
    turbine = performances.get("turbine")
    if isinstance(turbine, Mapping):
        mass_flow = turbine.get("massflow", turbine.get("mass_flow"))
        ratio = turbine.get("ExpRatio", turbine.get("expansion_ratio"))
        efficiency = turbine.get("isEff", turbine.get("efficiency"))
        lines.extend(
            [
                "\n涡轮最终 CFD 性能：",
                f"- 流量：{display_number(mass_flow)} kg/s",
                f"- 膨胀比：{display_number(ratio)}",
                f"- 等熵效率：{display_percent_fraction(efficiency)}",
            ]
        )
    combustion = performances.get("combustion")
    if isinstance(combustion, Mapping):
        metrics = combustion.get("metrics")
        if isinstance(metrics, Mapping):
            efficiency = metrics.get("combustion_efficiency_pct")
            flows = combustion_full_annulus_flows(combustion)
            lines.extend(
                [
                    "\n燃烧室最终 Fluent 性能：",
                    f"- 全环空气质量流量：{display_number(flows.get('air_in'))} kg/s",
                    f"- 全环燃料质量流量：{display_number(flows.get('fuel_in'))} kg/s",
                    "- 总压损失：" f"{display_number(metrics.get('total_pressure_loss_pct'))}%",
                    f"- 温升：{display_number(metrics.get('temperature_rise_k'))} K",
                    "- 燃烧效率："
                    + (f"{display_number(efficiency)}%" if efficiency is not None else "未评估"),
                ]
            )
    return lines


def integrated_target_comparison_lines(
    result: Mapping[str, Any],
    performances: Mapping[str, Any],
    language: str = "zh",
) -> list[str]:
    """Compare saved final results with the immutable original overall target."""

    target = result.get("target")
    pipeline = result.get("whole_engine_pipeline")
    if not isinstance(target, Mapping) and isinstance(pipeline, Mapping):
        target = pipeline.get("target")
    if not isinstance(target, Mapping):
        target = {}
    target = recover_overall_target_from_candidates(result, target)

    policy = result.get("solver_policy")
    if not isinstance(policy, Mapping) and isinstance(pipeline, Mapping):
        policy = pipeline.get("solver_policy")
    policy = policy if isinstance(policy, Mapping) else {}
    conditional = policy.get("conditional_optimization")
    conditional = conditional if isinstance(conditional, Mapping) else {}
    try:
        tolerance = float(conditional.get("relative_error_tolerance") or 0.03)
    except (TypeError, ValueError):
        tolerance = 0.03
    if not math.isfinite(tolerance) or tolerance <= 0.0:
        tolerance = 0.03

    rows: list[tuple[str, float, float, str]] = []

    def append_row(label: str, target_value: Any, actual_value: Any, unit: str) -> None:
        try:
            expected = float(target_value)
            actual = float(actual_value)
        except (TypeError, ValueError):
            return
        if not math.isfinite(expected) or not math.isfinite(actual) or expected == 0.0:
            return
        rows.append((label, expected, actual, unit))

    overall = performances.get("overall")
    weak = performances.get("overall_weak_coupling")
    compressor = performances.get("compressor")
    thrust_target = target.get("target_thrust_n")
    if isinstance(overall, Mapping):
        append_row(
            "Overall thermodynamic thrust" if language == "en" else "总体热力设计点推力",
            thrust_target,
            overall.get("Actual_Thrust"),
            "N",
        )
    if isinstance(weak, Mapping):
        append_row(
            "Weak-coupling thrust" if language == "en" else "100%转速弱耦合推力",
            thrust_target,
            weak.get("Actual_Thrust"),
            "N",
        )
    if isinstance(compressor, Mapping):
        append_row(
            "Compressor CFD mass flow" if language == "en" else "压气机 CFD 流量",
            target.get("compressor_inlet_actual_mass_flow_kg_s"),
            compressor.get("MassOut"),
            "kg/s",
        )
    if not rows:
        return []

    if language == "en":
        lines = [
            "\nComparison with the original overall target:",
            "",
            "| Validation item | Target | Actual | Absolute error | Relative error | Within tolerance |",
            "|---|---:|---:|---:|---:|---|",
        ]
    else:
        lines = [
            "\n与本轮原始总体目标的误差：",
            "",
            "| 验证项 | 目标值 | 实际值 | 绝对误差 | 相对误差 | 是否满足误差要求 |",
            "|---|---:|---:|---:|---:|---|",
        ]
    evaluated: list[tuple[str, float, float]] = []
    for label, expected, actual, unit in rows:
        absolute_error = abs(actual - expected)
        relative_error = absolute_error / abs(expected)
        evaluated.append((label, relative_error, actual - expected))
        status = (
            f"Yes (≤ {tolerance * 100:g}%)"
            if language == "en" and relative_error <= tolerance
            else (
                f"No (> {tolerance * 100:g}%)"
                if language == "en"
                else (
                    f"是（≤ {tolerance * 100:g}%）"
                    if relative_error <= tolerance
                    else f"否（> {tolerance * 100:g}%）"
                )
            )
        )
        lines.append(
            f"| {label} | {display_number(expected)} {unit} | "
            f"{display_number(actual)} {unit} | "
            f"{display_number(absolute_error)} {unit} | "
            f"{relative_error * 100:.3f}% | {status} |"
        )

    largest_label, largest_error, signed_difference = max(evaluated, key=lambda item: item[1])
    if language == "en":
        lines.extend(
            [
                "",
                (
                    f"- All {len(evaluated)} available validation items satisfy the "
                    f"{tolerance * 100:g}% criterion."
                    if all(item[1] <= tolerance for item in evaluated)
                    else "- At least one available validation item exceeds the "
                    f"{tolerance * 100:g}% criterion."
                ),
                f"- The largest available relative error is {largest_label} at "
                f"{largest_error * 100:.3f}%.",
            ]
        )
    else:
        direction = "偏高" if signed_difference > 0.0 else "偏低"
        lines.extend(
            [
                "",
                (
                    f"- 当前可比较的 {len(evaluated)} 项最终验证结果均满足 "
                    f"{tolerance * 100:g}% 误差要求。"
                    if all(item[1] <= tolerance for item in evaluated)
                    else f"- 当前至少一项最终验证结果超过 {tolerance * 100:g}% 误差要求。"
                ),
                f"- 当前最大相对误差来自“{largest_label}”："
                f"{largest_error * 100:.3f}%（实际值{direction}），后续改进应优先围绕该项进行匹配。",
            ]
        )
    return lines


def existing_integrated_performance_lines(
    result: Mapping[str, Any], language: str = "zh"
) -> list[str]:
    performances = result.get("component_performance")
    if not isinstance(performances, Mapping):
        return [
            (
                "No coupled whole-engine performance is available."
                if language == "en"
                else "当前没有可展示的整机实际性能。"
            )
        ]
    lines = [
        (
            "Here is the final saved performance from the latest coupled whole-engine test; no rerun was performed."
            if language == "en"
            else "以下是本会话最近一次整机测试的最终实际性能；没有重新运行。"
        )
    ]
    lines.extend(
        integrated_target_comparison_lines(
            result,
            performances,
            language=language,
        )
    )
    lines.extend(whole_engine_performance_lines(performances, language=language))
    if result.get("run_id"):
        lines.append(
            f"\n- Whole-engine summary run: `{result['run_id']}`"
            if language == "en"
            else f"\n- 整机汇总运行编号：`{result['run_id']}`"
        )
    return lines


__all__ = [
    "recover_overall_target_from_candidates",
    "whole_engine_performance_lines",
    "integrated_target_comparison_lines",
    "existing_integrated_performance_lines",
]
