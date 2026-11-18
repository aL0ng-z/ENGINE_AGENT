"""总体候选汇总与需求展示（PLAN.md Phase 7，从 component_expert 原样下移）。

渲染总体候选方案汇总表、由总体方案派生的部件设计目标与仿真输入条件；
不调用工具、不读 state。函数体与常量原样下移，唯一外部依赖是
engineering.performance.component 的接口条件投影。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from engine_agent.core.component_contracts import (
    project_component_simulation_requirements,
)

from engine_agent.orchestration.presentation.common import (
    display_number,
    display_percent_fraction,
)
from engine_agent.orchestration.presentation.component_results import (
    overall_parameter_lines,
    overall_ranking_explanation_lines,
)


def component_state_simulation_requirements(
    component: str,
    component_state: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """Read current fields or project the raw stations of a saved old session."""

    interface = component_state.get("overall_interface_conditions")
    fixed_cfd = component_state.get("overall_fixed_cfd")
    projected = project_component_simulation_requirements(
        {component: interface} if isinstance(interface, Mapping) else {},
        fixed_cfd if isinstance(fixed_cfd, Mapping) else {},
    )
    explicit_boundary = component_state.get("overall_simulation_boundaries")
    boundary = (
        deepcopy(dict(explicit_boundary))
        if isinstance(explicit_boundary, Mapping)
        else deepcopy(dict(projected["boundaries"].get(component) or {}))
    )
    explicit_controls = component_state.get("overall_simulation_controls")
    controls = (
        deepcopy(dict(explicit_controls))
        if isinstance(explicit_controls, Mapping)
        else deepcopy(dict(projected["controls"].get(component) or {}))
    )
    source = component_state.get("overall_simulation_boundary_source")
    if not isinstance(source, str) or not source:
        projected_source = projected["sources"].get(component)
        source = projected_source if isinstance(projected_source, str) else None
    return boundary, controls, source


def requested_requirement_components(text: str) -> tuple[str, ...]:
    """Return the explicitly requested component subset in display order."""

    normalized = text.casefold()
    patterns = {
        "compressor": r"压气机|压缩机|compressor",
        "turbine": r"涡轮|透平|turbine",
        "combustion": r"燃烧室|燃烧器|combustor|combustion",
    }
    requested = tuple(
        component
        for component in ("compressor", "turbine", "combustion")
        if re.search(patterns[component], normalized)
    )
    return requested or ("compressor", "turbine", "combustion")


SIMULATION_BOUNDARY_FIELDS = {
    "compressor": (
        ("inlet_total_temperature_k", "进口总温", "inlet total temperature", "K"),
        ("inlet_total_pressure_pa", "进口总压", "inlet total pressure", "Pa"),
        ("outlet_static_pressure_pa", "出口静压", "outlet static pressure", "Pa"),
        ("rotation_speed_rpm", "转速", "rotation speed", "rpm"),
    ),
    "turbine": (
        ("inlet_total_temperature_k", "进口总温", "inlet total temperature", "K"),
        ("inlet_total_pressure_pa", "进口总压", "inlet total pressure", "Pa"),
        ("outlet_static_pressure_pa", "出口静压", "outlet static pressure", "Pa"),
        ("rotation_speed_rpm", "转速", "rotation speed", "rpm"),
    ),
    "combustion": (
        ("air_mass_flow_kg_s", "1/5扇区空气质量流量", "one-fifth-sector air mass flow", "kg/s"),
        ("fuel_mass_flow_kg_s", "1/5扇区燃料质量流量", "one-fifth-sector fuel mass flow", "kg/s"),
        ("operating_pressure_pa", "操作压力", "operating pressure", "Pa"),
        ("fuel_temperature_k", "燃料入口温度", "fuel inlet temperature", "K"),
        ("air_temperature_k", "空气入口温度", "air inlet temperature", "K"),
        (
            "fuel_lower_heating_value_j_kg",
            "燃料低热值",
            "fuel lower heating value",
            "J/kg",
        ),
    ),
}
SIMULATION_CONTROL_FIELDS = {
    "combustion": (("cores", "并行核数", "parallel cores", ""),),
}


def bridge_simulation_requirements(bridge: Mapping[str, Any]) -> dict[str, Any]:
    """Return explicit solver inputs, upgrading a legacy target bridge if needed."""

    projected = project_component_simulation_requirements(
        bridge.get("component_interfaces"),
        bridge.get("combustion_fixed_cfd"),
    )
    result: dict[str, Any] = {}
    for output_key, bridge_key in (
        ("boundaries", "component_simulation_boundaries"),
        ("controls", "component_simulation_controls"),
        ("sources", "component_simulation_boundary_sources"),
    ):
        fallback = projected.get(output_key)
        fallback = deepcopy(dict(fallback)) if isinstance(fallback, Mapping) else {}
        explicit = bridge.get(bridge_key)
        if isinstance(explicit, Mapping):
            for component, values in explicit.items():
                if output_key in {"boundaries", "controls"}:
                    if isinstance(values, Mapping):
                        fallback[str(component)] = deepcopy(dict(values))
                elif isinstance(values, str) and values:
                    fallback[str(component)] = values
        result[output_key] = fallback
    return result


def simulation_requirement_lines(
    component: str,
    boundary: Mapping[str, Any],
    controls: Mapping[str, Any],
    source: str | None,
    language: str,
) -> list[str]:
    is_en = language == "en"
    lines = ["  - Simulation boundary conditions:" if is_en else "  - 仿真边界条件："]
    unavailable = "not available in the saved overall scheme" if is_en else "当前总体方案未提供"
    separator = ": " if is_en else "："
    for key, zh_label, en_label, unit in SIMULATION_BOUNDARY_FIELDS.get(component, ()):
        raw_value = boundary.get(key)
        value = unavailable if raw_value is None else f"{display_number(raw_value)} {unit}".strip()
        lines.append(f"    - {en_label if is_en else zh_label}{separator}{value}")
    control_fields = SIMULATION_CONTROL_FIELDS.get(component, ())
    if control_fields:
        lines.append("  - Solver controls:" if is_en else "  - 求解运行设置：")
        for key, zh_label, en_label, unit in control_fields:
            raw_value = controls.get(key)
            value = (
                unavailable if raw_value is None else f"{display_number(raw_value)} {unit}".strip()
            )
            lines.append(f"    - {en_label if is_en else zh_label}{separator}{value}")
    if source == "overall_thermodynamic_design_point":
        lines.append(
            "  - Boundary source: current overall thermodynamic design point."
            if is_en
            else "  - 边界来源：当前总体热力设计点。"
        )
    elif source == "fixed_component_design_point_with_overall_fuel_lhv":
        lines.append(
            "  - Boundary source: the overall full-annulus air flow is divided among five equal sectors; "
            "fuel LHV is inherited from the overall scheme."
            if is_en
            else "  - 边界来源：总体全环空气流量除以 5 后作为当前燃烧室扇区 CFD 输入，其中燃料低热值继承总体方案。"
        )
    return lines


def overall_component_requirement_lines(
    bridge: Mapping[str, Any],
    language: str,
    components: tuple[str, ...] | None = None,
) -> list[str]:
    simulation_requirements = bridge_simulation_requirements(bridge)
    boundaries = simulation_requirements["boundaries"]
    controls = simulation_requirements["controls"]
    sources = simulation_requirements["sources"]
    is_en = language == "en"
    lines = [
        (
            "\nDerived component design targets and solver input conditions:"
            if is_en
            else "\n由当前总体方案派生的部件设计目标与仿真输入条件："
        )
    ]
    definitions = (
        (
            "compressor",
            "Compressor" if is_en else "压气机",
            (
                ("MassOut", "mass flow", "流量", "kg/s", False),
                ("PressRatio", "total pressure ratio", "总压比", "", False),
                ("IsEff2", "isentropic efficiency", "等熵效率", "", True),
            ),
        ),
        (
            "turbine",
            "Turbine" if is_en else "涡轮",
            (
                ("mass_flow_kg_s", "mass flow", "流量", "kg/s", False),
                ("expansion_ratio", "expansion ratio", "总压膨胀比", "", False),
                ("isentropic_efficiency", "isentropic efficiency", "等熵效率", "", True),
            ),
        ),
        (
            "combustion",
            "Combustor" if is_en else "燃烧室",
            (
                ("efficiency_target", "combustion efficiency", "燃烧效率", "", True),
                ("pressure_loss_target_pct", "pressure-loss target", "总压损失目标", "%", False),
                ("temperature_rise_target_k", "temperature-rise target", "温升目标", "K", False),
                ("air_mass_flow_kg_s", "full-annulus air mass flow", "全环空气流量", "kg/s", False),
            ),
        ),
    )
    requested = set(components or ("compressor", "turbine", "combustion"))
    for component, display_name, fields in definitions:
        if component not in requested:
            continue
        target = bridge.get(component)
        target = target if isinstance(target, Mapping) else {}
        rendered_targets = []
        for key, en_label, zh_label, unit, percent in fields:
            if target.get(key) is None:
                continue
            value = (
                display_percent_fraction(target.get(key))
                if percent
                else f"{display_number(target.get(key))} {unit}".strip()
            )
            rendered_targets.append(f"{en_label if is_en else zh_label} {value}")
        lines.append(
            f"- {display_name} design target: {'; '.join(rendered_targets)}"
            if is_en
            else f"- {display_name}设计目标：{'；'.join(rendered_targets)}"
        )
        boundary = boundaries.get(component)
        boundary = boundary if isinstance(boundary, Mapping) else {}
        component_controls = controls.get(component)
        component_controls = component_controls if isinstance(component_controls, Mapping) else {}
        source = sources.get(component)
        source = source if isinstance(source, str) else None
        lines.extend(
            simulation_requirement_lines(
                component,
                boundary,
                component_controls,
                source,
                language,
            )
        )
    clipped = bridge.get("clipped_fields")
    if isinstance(clipped, list) and clipped:
        lines.append(
            "- Some downstream targets reached the component model training bounds: "
            + ", ".join(str(item) for item in clipped)
            if is_en
            else "- 以下下游目标触及部件模型训练边界：" + "、".join(str(item) for item in clipped)
        )
    return lines


def overall_candidate_summary_lines(result: Mapping[str, Any], language: str = "zh") -> list[str]:
    is_en = language == "en"
    candidates = result.get("candidates")
    if not isinstance(candidates, list):
        candidates = []
    valid = [
        item for item in candidates if isinstance(item, Mapping) and item.get("rank") is not None
    ]
    valid.sort(key=lambda item: int(item.get("rank") or 10**9))
    invalid = [
        item for item in candidates if isinstance(item, Mapping) and item.get("rank") is None
    ]
    invalid.sort(key=lambda item: int(item.get("candidate_id") or 10**9))
    report_only = bool(result.get("report_only"))
    reported = result.get("reported_candidates")
    if report_only and isinstance(reported, list) and reported:
        ordered = [item for item in reported if isinstance(item, Mapping)]
    else:
        ordered = [*valid, *invalid]
    selected_index = int(result.get("selected_scheme_index") or 1)
    mode = str(result.get("report_mode") or "performance")
    if is_en:
        if report_only:
            intro = {
                "select": f"Overall scheme {selected_index} is now the current scheme; no new design run was created.",
                "compare": "Here is the comparison of the requested saved overall schemes; no recalculation was performed.",
                "parameters": "Here are the saved design parameters for the requested overall scheme; no recalculation was performed.",
                "explain": "Here is the ranking explanation for the saved overall schemes; no recalculation was performed.",
            }.get(
                mode,
                f"Here is the saved design-point performance for overall scheme {selected_index}; no recalculation was performed.",
            )
        else:
            intro = (
                f"Target-driven overall design completed: {len(candidates)} candidates were generated "
                f"and {len(valid)} valid design points were obtained."
            )
        lines = [
            intro,
            "- Process: candidate generation → thermodynamic design-point calculation → thrust/actual-compressor-flow target ranking, with SFC as the secondary criterion.",
            "- No GA, PSO or other parameter optimizer was started.",
            "- The reported values are thermodynamic design-point calculations, not whole-engine CFD or test measurements.",
        ]
    else:
        if report_only:
            intro = {
                "select": f"已将总体方案{selected_index}设为当前方案；没有创建新的设计运行。",
                "compare": "以下比较来自本会话已保存的总体方案；没有重新计算。",
                "parameters": "以下是已保存总体方案的设计参数；没有重新计算。",
                "explain": "以下说明来自本会话已保存的总体方案排序；没有重新计算。",
            }.get(mode, f"以下是当前总体方案{selected_index}的设计点计算性能；没有重新运行。")
        else:
            intro = (
                f"总体目标驱动生成式设计完成，共生成 {len(candidates)} 个候选方案，"
                f"得到 {len(valid)} 个有效设计点。"
            )
        lines = [
            intro,
            "- 处理流程：生成候选 → 热力设计点计算 → 推力误差＋压气机进口实际流量误差主排序，SFC次级排序。",
            "- 本次未启动 GA、PSO 或其他参数优化器。",
            "- 下列性能属于总体热力设计点计算结果，不是整机 CFD 或试验测量值。",
        ]
    target = result.get("target")
    if isinstance(target, Mapping):
        fuel_type = str(target.get("fuel_type") or "RP3").upper()
        resolved_lhv = target.get("fuel_lower_heating_value_kj_kg")
        fuel_text_en = fuel_type
        fuel_text_zh = fuel_type
        if resolved_lhv is not None:
            fuel_text_en += f" (internally resolved to {display_number(resolved_lhv)} kJ/kg)"
            fuel_text_zh += f"（内部映射为 {display_number(resolved_lhv)} kJ/kg）"
        if is_en:
            lines.append(
                "- Target: altitude "
                f"{display_number(target.get('altitude_m'))} m; Mach "
                f"{display_number(target.get('mach'))}; fuel {fuel_text_en}; thrust "
                f"{display_number(target.get('target_thrust_n'))} N; compressor inlet actual flow "
                f"{display_number(target.get('compressor_inlet_actual_mass_flow_kg_s'))} kg/s."
            )
            lines.append(
                "- Combustor exit total temperature is generated per scheme; it is not a condition input."
            )
        else:
            lines.append(
                "- 设计目标：高度 "
                f"{display_number(target.get('altitude_m'))} m；马赫数 "
                f"{display_number(target.get('mach'))}；燃料 {fuel_text_zh}；推力 "
                f"{display_number(target.get('target_thrust_n'))} N；压气机进口实际流量 "
                f"{display_number(target.get('compressor_inlet_actual_mass_flow_kg_s'))} kg/s。"
            )
            lines.append("- 燃烧室出口总温由模型针对每个方案生成，不再作为条件输入。")
    bridge = result.get("target_bridge")
    if (
        isinstance(bridge, Mapping)
        and bridge
        and (not report_only or result.get("include_requirements"))
    ):
        lines.extend(overall_component_requirement_lines(bridge, language))
    if not ordered:
        lines.append(
            "- No scheme performance is available." if is_en else "- 当前没有可展示的方案性能。"
        )
        return lines

    lines.extend(
        [
            "",
            (
                "| Scheme | Source candidate | State | Calculated thrust (N) | Thrust error | Actual compressor inlet flow (kg/s) | Flow error | SFC (kg/(h·N)) | Specific thrust (N·s/kg) | Turbine expansion ratio |"
                if is_en
                else "| 方案 | 原始候选 | 状态 | 设计点计算推力 (N) | 推力偏差 | 压气机进口实际流量 (kg/s) | 流量偏差 | SFC (kg/(h·N)) | 单位流量推力 (N·s/kg) | 涡轮膨胀比 |"
            ),
            "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for item in ordered[:20]:
        rank = item.get("rank")
        if rank is not None:
            label = (
                f"Scheme {int(rank)}" + (" (best)" if int(rank) == 1 else "")
                if is_en
                else f"方案{int(rank)}" + ("（综合最优）" if int(rank) == 1 else "")
            )
            if int(rank) == selected_index:
                label += " (current)" if is_en else "（当前）"
        else:
            label = "Invalid candidate" if is_en else "未形成有效方案"
        performance = item.get("performance")
        performance = performance if isinstance(performance, Mapping) else {}
        relative_error = item.get("thrust_error_relative")
        error_text = (
            f"{display_number(relative_error * 100)}%"
            if isinstance(relative_error, (int, float)) and math.isfinite(float(relative_error))
            else "—"
        )
        flow_error = item.get("compressor_mass_flow_error_relative")
        flow_error_text = (
            f"{display_number(flow_error * 100)}%"
            if isinstance(flow_error, (int, float)) and math.isfinite(float(flow_error))
            else "—"
        )
        status = (
            ("Valid" if is_en else "有效") if rank is not None else ("Invalid" if is_en else "无效")
        )
        lines.append(
            "| "
            + " | ".join(
                (
                    label,
                    str(item.get("candidate_id") or "—"),
                    status,
                    display_number(performance.get("Actual_Thrust")),
                    error_text,
                    display_number(item.get("compressor_inlet_actual_mass_flow_kg_s")),
                    flow_error_text,
                    display_number(performance.get("SFC")),
                    display_number(performance.get("Thrust_Specific")),
                    display_number(performance.get("ExpanRatio_Turb")),
                )
            )
            + " |"
        )
    if len(ordered) > 20:
        lines.append(
            f"\nThe remaining {len(ordered) - 20} candidates are retained in the workspace preview."
            if is_en
            else f"\n其余 {len(ordered) - 20} 个候选已保留在总体方案预览中。"
        )
    if result.get("explain_ranking"):
        lines.extend(["", *overall_ranking_explanation_lines(ordered, language)])
    if result.get("include_parameters") or result.get("request_include_parameters"):
        lines.extend(["", *overall_parameter_lines(ordered, language)])
    if result.get("run_id"):
        lines.append(
            f"\n- Referenced design run: `{result['run_id']}`"
            if is_en
            else f"\n- 关联设计运行编号：`{result['run_id']}`"
        )
    return lines


__all__ = [
    "component_state_simulation_requirements",
    "requested_requirement_components",
    "SIMULATION_BOUNDARY_FIELDS",
    "SIMULATION_CONTROL_FIELDS",
    "bridge_simulation_requirements",
    "simulation_requirement_lines",
    "overall_component_requirement_lines",
    "overall_candidate_summary_lines",
]


def component_requirement_content(component, component_state, language):
    target = component_state.get("overall_design_requirements")
    target = target if isinstance(target, Mapping) else component_state.get("target")
    target = target if isinstance(target, Mapping) else {}
    boundary, controls, boundary_source = component_state_simulation_requirements(
        component,
        component_state,
    )
    source = component_state.get("overall_requirement_source")
    source = source if isinstance(source, Mapping) else {}
    display_name = {
        "compressor": ("压气机", "Compressor"),
        "turbine": ("涡轮", "Turbine"),
        "combustion": ("燃烧室", "Combustor"),
    }.get(component, (component, component))
    name = display_name[1] if language == "en" else display_name[0]
    target_definitions = {
        "compressor": (
            ("MassOut", "流量", "mass flow", "kg/s", False),
            ("PressRatio", "总压比", "total pressure ratio", "", False),
            ("IsEff2", "等熵效率", "isentropic efficiency", "", True),
        ),
        "turbine": (
            ("mass_flow_kg_s", "流量", "mass flow", "kg/s", False),
            ("expansion_ratio", "总压膨胀比", "expansion ratio", "", False),
            ("isentropic_efficiency", "等熵效率", "isentropic efficiency", "", True),
        ),
        "combustion": (
            ("efficiency_target", "燃烧效率", "combustion efficiency", "", True),
            ("pressure_loss_target_pct", "总压损失目标", "pressure-loss target", "%", False),
            ("temperature_rise_target_k", "温升目标", "temperature-rise target", "K", False),
            ("air_mass_flow_kg_s", "全环空气流量", "full-annulus air mass flow", "kg/s", False),
        ),
    }.get(component, ())
    lines = [
        (
            f"{name} requirements inherited from the current overall scheme (read-only; no redesign):"
            if language == "en"
            else f"{name}从当前总体方案继承的设计需求如下（只读查询，未重新设计）："
        )
    ]
    for key, zh_label, en_label, unit, percent in target_definitions:
        if target.get(key) is None:
            continue
        value = (
            display_percent_fraction(target.get(key))
            if percent
            else f"{display_number(target.get(key))} {unit}".strip()
        )
        lines.append(f"- {en_label if language == 'en' else zh_label}：{value}")
    lines.append(
        "\nSolver inputs required by this component:"
        if language == "en"
        else "\n该部件实际需要的仿真输入："
    )
    lines.extend(
        simulation_requirement_lines(
            component,
            boundary,
            controls,
            boundary_source,
            language,
        )
    )
    scheme = source.get("overall_scheme_index")
    run_id = source.get("overall_run_id")
    if scheme is not None:
        lines.append(
            f"\n- Source overall scheme: {scheme}"
            if language == "en"
            else f"\n- 来源总体方案：方案{scheme}"
        )
    if run_id:
        lines.append(
            f"- Source overall run: `{run_id}`"
            if language == "en"
            else f"- 来源总体运行：`{run_id}`"
        )
    lines.append(
        "- These are planned solver inputs, not component CFD validation results; "
        "no solver was started."
        if language == "en"
        else "- 以上是计划采用的求解输入，不是部件 CFD 校核结果；本次查询未启动求解器。"
    )
    return "\n".join(lines), target, name
