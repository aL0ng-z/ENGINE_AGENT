"""总体结果展示（PLAN.md Phase 7，从 component_expert 原样下移）。

把候选方案的设计参数、排序解释、综合汇总渲染为 Markdown 行；
不调用工具、不读 state。常量与渲染逻辑原样下移。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from engine_agent.engineering.performance.component import (
    project_component_simulation_requirements,
)

from engine_agent.orchestration.presentation.common import (
    display_number,
    display_percent_fraction,
)

_OVERALL_DESIGN_PARAM_LABELS: dict[str, tuple[str, str]] = {
    "Intake_mfr_cor_in": ("进气道修正流量", "Corrected intake mass flow"),
    "Intake_tprc": ("进气道总压恢复系数", "Intake total-pressure recovery"),
    "Compressor_pr": ("压气机总压比", "Compressor pressure ratio"),
    "Compressor_eff": ("压气机效率", "Compressor efficiency"),
    "Compressor_bleed_ratio": ("压气机引气比例", "Compressor bleed ratio"),
    "Burner_tt_ex": ("燃烧室出口总温", "Combustor exit total temperature"),
    "Burner_eff": ("燃烧效率", "Combustor efficiency"),
    "Burner_tprc": ("燃烧室总压恢复系数", "Combustor total-pressure recovery"),
    "Turbine_eff": ("涡轮效率", "Turbine efficiency"),
    "Nozzle_tprc": ("喷管总压恢复系数", "Nozzle total-pressure recovery"),
    "Shaft_eff": ("轴系效率", "Shaft efficiency"),
    "Shaft_offtake_ratio": ("轴功率提取比例", "Shaft offtake ratio"),
}
_OVERALL_DESIGN_PARAM_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("进气道", "Intake", ("Intake_mfr_cor_in", "Intake_tprc")),
    (
        "压气机",
        "Compressor",
        ("Compressor_pr", "Compressor_eff", "Compressor_bleed_ratio"),
    ),
    (
        "燃烧室",
        "Combustor",
        ("Burner_tt_ex", "Burner_eff", "Burner_tprc"),
    ),
    ("涡轮", "Turbine", ("Turbine_eff",)),
    ("喷管", "Nozzle", ("Nozzle_tprc",)),
    ("轴系", "Shaft", ("Shaft_eff", "Shaft_offtake_ratio")),
)

_EFFICIENCY_FIELDS = frozenset(
    {
        "Compressor_eff",
        "Compressor_bleed_ratio",
        "Burner_eff",
        "Turbine_eff",
        "Shaft_eff",
        "Shaft_offtake_ratio",
    }
)


def overall_parameter_lines(candidates: list[Mapping[str, Any]], language: str) -> list[str]:
    is_en = language == "en"
    lines: list[str] = []
    for candidate in candidates:
        rank = candidate.get("rank")
        params = candidate.get("design_params")
        if rank is None or not isinstance(params, Mapping):
            continue
        lines.append(
            f"Scheme {int(rank)} design parameters by component:"
            if is_en
            else f"方案{int(rank)}按部件划分的设计参数："
        )
        emitted: set[str] = set()
        for zh_group, en_group, fields in _OVERALL_DESIGN_PARAM_GROUPS:
            available = [key for key in fields if key in params]
            if not available:
                continue
            lines.append(f"- **{en_group if is_en else zh_group}**")
            for key in available:
                emitted.add(key)
                value = params[key]
                labels = _OVERALL_DESIGN_PARAM_LABELS.get(key, (key, key))
                label = labels[1] if is_en else labels[0]
                if key in _EFFICIENCY_FIELDS:
                    rendered = display_percent_fraction(value)
                elif key == "Burner_tt_ex":
                    rendered = f"{display_number(value)} K"
                else:
                    rendered = display_number(value)
                lines.append(
                    f"  - {label} (`{key}`): {rendered}"
                    if is_en
                    else f"  - {label} (`{key}`)：{rendered}"
                )
        for key, value in params.items():
            if key in emitted:
                continue
            labels = _OVERALL_DESIGN_PARAM_LABELS.get(key, (key, key))
            label = labels[1] if is_en else labels[0]
            rendered = display_number(value)
            lines.append(
                f"- Other — {label} (`{key}`): {rendered}"
                if is_en
                else f"- 其他 — {label} (`{key}`)：{rendered}"
            )
    return lines


def overall_ranking_explanation_lines(
    candidates: list[Mapping[str, Any]], language: str
) -> list[str]:
    valid = [item for item in candidates if item.get("rank") is not None]
    valid.sort(key=lambda item: int(item.get("rank") or 10**9))
    if not valid:
        return []
    if language == "en":
        lines = [
            "Ranking basis: the sum of relative thrust error and actual compressor inlet-flow error is the primary criterion; SFC breaks ties. Lower values rank first."
        ]
        for item in valid:
            performance = (
                item.get("performance") if isinstance(item.get("performance"), Mapping) else {}
            )
            flow_error = item.get(
                "compressor_mass_flow_error_relative",
                item.get("compressor_mfr_in_error_relative"),
            )
            lines.append(
                f"- Scheme {int(item['rank'])}: thrust error "
                f"{display_number(float(item.get('thrust_error_relative') or 0.0) * 100)}%; "
                f"actual compressor-flow error "
                f"{display_number(float(flow_error or 0.0) * 100)}%; "
                f"SFC {display_number(performance.get('SFC'))} kg/(h·N); "
                f"two-target error sum "
                f"{display_number(float(item.get('ranking_score') or 0.0) * 100)}%."
            )
        return lines
    lines = [
        "排序依据：相对推力误差与压气机进口实际流量相对误差之和为主排序指标，SFC 用于同分时的次级排序；数值越低，排名越靠前。"
    ]
    for item in valid:
        performance = (
            item.get("performance") if isinstance(item.get("performance"), Mapping) else {}
        )
        flow_error = item.get(
            "compressor_mass_flow_error_relative",
            item.get("compressor_mfr_in_error_relative"),
        )
        lines.append(
            f"- 方案{int(item['rank'])}：推力偏差 "
            f"{display_number(float(item.get('thrust_error_relative') or 0.0) * 100)}%；"
            f"压气机实际流量偏差 "
            f"{display_number(float(flow_error or 0.0) * 100)}%；"
            f"SFC {display_number(performance.get('SFC'))} kg/(h·N)；"
            f"双目标误差和 "
            f"{display_number(float(item.get('ranking_score') or 0.0) * 100)}%。"
        )
    return lines


__all__ = [
    "overall_parameter_lines",
    "overall_ranking_explanation_lines",
]
