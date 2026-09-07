"""总体五条件目标与候选数量解析（从 ``component_expert.py`` 原样下移）。

不改变正则、默认值、匹配顺序或提示词；旧位置 re-export。
"""

from __future__ import annotations

import math
import re
from typing import Any

from .common import (
    NUMBER,
    extract_measurement,
    extract_number,
    is_rp3_lhv,
    parse_candidate_count_token,
    parse_small_positive_integer,
)

_OVERALL_DEFAULT_TARGET = {
    "altitude_m": 10000.0,
    "mach": 0.8,
    "fuel_type": "RP3",
    "target_thrust_n": 413.10980797848873,
    "compressor_inlet_actual_mass_flow_kg_s": 0.88,
}
_OVERALL_TARGET_BOUNDS = {
    "altitude_m": (8000.0, 12000.0),
    "mach": (0.64, 0.96),
    "target_thrust_n": (176.51290893554688, 557.0430908203125),
    "compressor_inlet_actual_mass_flow_kg_s": (
        0.4739595651626587,
        0.8857882022857666,
    ),
}


def overall_fuel_type(text: str) -> str | None:
    if re.search(r"(?<![A-Z0-9])RP[\s-]?3(?![A-Z0-9])", text, re.IGNORECASE):
        return "RP3"
    legacy_lhv = extract_measurement(
        text,
        (
            "燃料低热值",
            "低热值",
            "热值",
            "fuel lower heating value",
            "lower heating value",
            "lhv",
        ),
        {
            "mj/kg": 1000.0,
            "mj·kg-1": 1000.0,
            "兆焦/千克": 1000.0,
            "kj/kg": 1.0,
            "kj·kg-1": 1.0,
            "千焦/千克": 1.0,
        },
    )
    if legacy_lhv is None:
        return None
    if is_rp3_lhv(legacy_lhv):
        return "RP3"
    return f"unsupported_lhv:{legacy_lhv:g}"


def overall_target_updates(text: str) -> dict[str, Any]:
    updates = {
        "altitude_m": extract_measurement(
            text,
            ("飞行高度", "高度", "海拔", "flight altitude", "altitude"),
            {"km": 1000.0, "千米": 1000.0, "公里": 1000.0, "m": 1.0, "米": 1.0},
        ),
        "mach": extract_number(text, ("马赫数", "马赫", "mach number", "mach")),
        "fuel_type": overall_fuel_type(text),
        "target_thrust_n": extract_measurement(
            text,
            ("目标推力", "推力", "target thrust", "thrust"),
            {"kn": 1000.0, "千牛": 1000.0, "n": 1.0, "牛": 1.0},
        ),
        "compressor_inlet_actual_mass_flow_kg_s": extract_measurement(
            text,
            (
                "压气机进口实际流量",
                "压气机进口目标流量",
                "压气机进口流量",
                "compressor inlet actual mass flow",
                "compressor inlet mass flow",
            ),
            {"kg/s": 1.0, "kg·s-1": 1.0, "千克/秒": 1.0},
        ),
    }
    return {key: value for key, value in updates.items() if value is not None}


def last_overall_target_field(text: str) -> str | None:
    labels = {
        "altitude_m": r"飞行高度|高度|海拔|flight altitude|altitude",
        "mach": r"马赫数|马赫|mach number|mach",
        "fuel_type": (
            r"燃料\s*RP[- ]?3|\bRP[- ]?3\b|燃料牌号|fuel type|fuel grade|"
            r"燃料低热值|低热值|热值|fuel lower heating value|lower heating value|lhv"
        ),
        "target_thrust_n": r"目标推力|推力|target thrust|thrust",
        "compressor_inlet_actual_mass_flow_kg_s": (
            r"压气机进口实际流量|压气机进口目标流量|压气机进口流量|"
            r"compressor inlet actual mass flow|"
            r"compressor inlet mass flow"
        ),
    }
    found: list[tuple[int, str]] = []
    for field, pattern in labels.items():
        found.extend((match.start(), field) for match in re.finditer(pattern, text, re.IGNORECASE))
    return max(found, default=(-1, None), key=lambda item: item[0])[1]


def implicit_overall_target_update(text: str, previous: Any) -> dict[str, float]:
    from collections.abc import Mapping

    if not isinstance(previous, Mapping):
        return {}
    field = previous.get("last_target_field")
    if field not in _OVERALL_DEFAULT_TARGET or field == "fuel_type":
        return {}
    matches = list(re.finditer(NUMBER, text))
    if len(matches) != 1 or not re.search(
        r"改为|改成|调整为|调整到|设为|设置为|修改为|变为|change to|set to",
        text,
        re.IGNORECASE,
    ):
        return {}
    value = float(matches[0].group(0).replace(",", ""))
    suffix = text[matches[0].end() :].strip().casefold()
    if field == "altitude_m" and re.match(r"(?:km|千米|公里)", suffix):
        value *= 1000.0
    elif field == "target_thrust_n" and re.match(r"(?:kn|千牛)", suffix):
        value *= 1000.0
    return {str(field): value}


def requested_overall_candidate_count(text: str) -> int | None:
    """Extract a requested batch size without confusing a scheme reference."""

    count_token = r"(?<!第)(?P<count>\d{1,3}|[零一二两三四五六七八九十]{1,3})"
    modifiers = r"(?:(?:全新|新的?|不同(?:的)?|备选|总体|整机|设计)\s*){0,5}"
    patterns = (
        rf"{count_token}\s*(?:个|套|组|种|版)?\s*{modifiers}(?:方案|候选|设计)",
        rf"(?:生成|设计|给出|给我|提供|列出|创建|再生成|再给|再来|来)"
        rf".{{0,12}}?{count_token}\s*(?:个|套|组|种|版)\s*"
        rf"(?:{modifiers}(?:方案|候选|设计))?",
        rf"(?:方案|候选)\s*(?:数量|数)\s*(?:为|=|:|：)?\s*{count_token}",
        r"(?P<count>\d{1,3})\s*(?:overall\s*)?(?:schemes?|designs?|candidates?)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is not None:
            return parse_candidate_count_token(match.group("count"))
    return None


def requested_overall_scheme_indices(text: str) -> list[int]:
    """Return explicit ranked scheme references in conversational order."""

    token = r"(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})"
    patterns = (
        rf"第\s*{token}\s*(?:个|套|组)?\s*(?:总体|整机)?\s*方案",
        rf"(?:总体|整机)?\s*方案\s*(?:编号|序号|#)?\s*{token}",
        rf"{token}\s*号\s*(?:总体|整机)?\s*方案",
        rf"\bscheme\s*#?\s*{token}\b",
    )
    matches: list[tuple[int, int]] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            value = parse_small_positive_integer(match.group("count"))
            if value is not None:
                matches.append((match.start(), value))
    for match in re.finditer(
        rf"(?:总体|整机)?\s*方案\s*(?P<first>\d{{1,3}}|[一二两三四五六七八九十]{{1,3}})"
        rf"(?P<rest>(?:\s*(?:和|与|及|、|,|，)\s*(?:\d{{1,3}}|[一二两三四五六七八九十]{{1,3}}))+)",
        text,
        re.IGNORECASE,
    ):
        first = parse_small_positive_integer(match.group("first"))
        if first is not None:
            matches.append((match.start(), first))
        for continuation in re.finditer(
            r"(?:和|与|及|、|,|，)\s*(\d{1,3}|[一二两三四五六七八九十]{1,3})",
            match.group("rest"),
        ):
            value = parse_small_positive_integer(continuation.group(1))
            if value is not None:
                matches.append((match.start() + continuation.start(), value))
    if re.search(r"最优方案|最佳方案|综合最优|best\s+scheme", text, re.IGNORECASE):
        matches.append((0, 1))
    matches.sort(key=lambda item: item[0])
    result: list[int] = []
    for _, value in matches:
        if value not in result:
            result.append(value)
    return result


def overall_report_mode(text: str) -> str:
    normalized = text.casefold()
    indices = requested_overall_scheme_indices(text)
    if indices and re.search(r"选择|选中|切换|使用|采用|设为当前|select|use", normalized):
        return "select"
    if len(indices) > 1 or re.search(
        r"比较|对比|区别|差异|哪个更好|孰优|compare|difference|better",
        normalized,
    ):
        return "compare"
    if re.search(
        r"设计参数|循环参数|参数值|(?:方案|它|其|当前|最优|最佳).{0,8}参数|"
        r"参数(?:呢|是多少|是什么|怎么样)|design parameters?|cycle parameters?",
        normalized,
    ):
        return "parameters"
    if re.search(r"为什么|原因|依据|排名|综合最优|更好|why|reason|rank", normalized):
        return "explain"
    return "performance"


def overall_has_result_request(text: str) -> bool:
    normalized = text.casefold()
    return bool(
        requested_overall_scheme_indices(text)
        or re.search(
            r"实际性能|最终性能|性能结果|设计点结果|设计参数|详细参数|循环参数|"
            r"推力偏差|实际推力|单位流量推力|耗油率|\bsfc\b|膨胀比|"
            r"设计需求|设计目标|部件目标|进出口|入口条件|出口条件|接口条件|边界条件|仿真边界|"
            r"有哪些方案|几个方案|多少个方案|方案数量|方案列表|"
            r"所有方案|全部方案|每个方案|各个方案|"
            r"(?:参数|性能)(?:呢|是多少|是什么|怎么样|如何|情况)|"
            r"比较|对比|哪个更好|为什么|排名|结果|"
            r"方案.{0,8}(?:怎么样|如何|好不好)|"
            r"actual performance|final performance|design[ -]?point results?|"
            r"design parameters?|component targets?|boundary conditions?|"
            r"specific thrust|thrust error|compare|better|why|rank",
            normalized,
        )
    )


def overall_validation_error(
    target: dict[str, Any], candidate_count: int, language: str
) -> str | None:
    import math

    labels = {
        "altitude_m": ("飞行高度", "flight altitude"),
        "mach": ("马赫数", "Mach number"),
        "target_thrust_n": ("目标推力", "target thrust"),
        "compressor_inlet_actual_mass_flow_kg_s": (
            "压气机进口实际流量",
            "compressor inlet actual mass flow",
        ),
    }
    units = {
        "altitude_m": "m",
        "mach": "",
        "target_thrust_n": "N",
        "compressor_inlet_actual_mass_flow_kg_s": "kg/s",
    }
    if str(target.get("fuel_type") or "").upper() != "RP3":
        return (
            "The current overall model supports fuel type RP3."
            if language == "en"
            else "当前总体生成模型仅支持燃料牌号 RP3。"
        )
    for key, (minimum, maximum) in _OVERALL_TARGET_BOUNDS.items():
        try:
            value = float(target[key])
        except (KeyError, TypeError, ValueError):
            return (
                f"{labels[key][1]} must be a finite number."
                if language == "en"
                else f"{labels[key][0]}必须是有效数字。"
            )
        if (
            not math.isfinite(value)
            or value < minimum
            or value > maximum
            or (key == "target_thrust_n" and value <= 0.0)
        ):
            if language == "en":
                if math.isinf(maximum):
                    return f"{labels[key][1]} must be greater than 0 {units[key]}."
                return (
                    f"{labels[key][1]} must be within {minimum:g}–{maximum:g} {units[key]}."
                ).strip()
            if math.isinf(maximum):
                return f"{labels[key][0]}必须大于 0 {units[key]}。"
            return (
                f"{labels[key][0]}必须在 {minimum:g}–{maximum:g} {units[key]} 范围内。"
            ).replace("  范围", " 范围")
    if candidate_count < 1 or candidate_count > 100:
        return (
            "The number of candidates must be between 1 and 100."
            if language == "en"
            else "总体候选方案数量必须在 1–100 之间。"
        )
    return None


def requested_turbine_candidate_count(text: str) -> int | None:
    """Extract an explicitly requested turbine candidate count."""

    count_token = r"(?<!第)(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})"
    patterns = (
        rf"{count_token}\s*(?:个|套|组)?\s*(?:涡轮)?\s*(?:设计)?\s*(?:方案|候选)",
        rf"(?:生成|设计|给出|提供|列出)\s*{count_token}\s*(?:个|套|组)\s*(?:涡轮)?\s*(?:设计)?\s*(?:方案|候选)?",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is not None:
            value = parse_small_positive_integer(match.group("count"))
            if value is not None:
                return min(value, 100)
    return None


def requested_turbine_scheme_index(text: str) -> int | None:
    match = re.search(
        r"第\s*(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})\s*(?:个|套|组)?\s*方案",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        match = re.search(
            r"方案\s*(?P<count>\d{1,3})",
            text,
            flags=re.IGNORECASE,
        )
    if match is None:
        return None
    return parse_small_positive_integer(match.group("count"))


def requested_combustion_candidate_count(text: str) -> int | None:
    """Extract the requested combustor batch size without treating a scheme index as a count."""

    count_token = r"(?<!第)(?P<count>\d{1,3}|[零一二两三四五六七八九十]{1,3})"
    patterns = (
        rf"{count_token}\s*(?:个|套|组|种)?\s*(?:燃烧室)?\s*(?:设计)?\s*(?:方案|候选)",
        rf"(?:生成|设计|给出|给我|提供|列出|创建|再生成|再给|再来)"
        rf".{{0,12}}?{count_token}\s*(?:个|套|组|种)\s*(?:燃烧室)?\s*(?:方案|候选)?",
        rf"(?:方案|候选)\s*(?:数量|数)\s*(?:为|=|:|：)?\s*{count_token}",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is not None:
            return parse_candidate_count_token(match.group("count"))
    return None


def requested_combustion_scheme_indices(text: str) -> list[int]:
    """Return user-facing combustor scheme numbers in conversational order."""

    token = r"(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})"
    matches: list[tuple[int, int]] = []
    for pattern in (
        rf"第\s*{token}\s*(?:个|套|组)?\s*方案",
        rf"方案\s*(?:编号|序号|#)?\s*{token}",
        rf"{token}\s*号\s*方案",
    ):
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            value = parse_small_positive_integer(match.group("count"))
            if value is not None:
                matches.append((match.start(), value))
    if matches:
        first_position = min(position for position, _ in matches)
        suffix = text[first_position:]
        for match in re.finditer(
            rf"(?:和|与|及|、|,|，)\s*(?:方案)?\s*{token}",
            suffix,
            flags=re.IGNORECASE,
        ):
            value = parse_small_positive_integer(match.group("count"))
            if value is not None:
                matches.append((first_position + match.start(), value))
    ordered: list[int] = []
    for _, value in sorted(matches):
        if value not in ordered:
            ordered.append(value)
    return ordered


def turbine_boundary_updates(text: str) -> dict[str, float]:
    definitions = {
        "inlet_total_temperature_k": ("入口总温", "K"),
        "inlet_total_pressure_pa": ("入口总压", "Pa"),
        "outlet_static_pressure_pa": ("出口静压|出口平均静压", "Pa"),
        "rotation_speed_rpm": ("转速", "rpm"),
    }
    updates: dict[str, float] = {}
    for field, (label, default_unit) in definitions.items():
        match = re.search(
            rf"(?:{label})\s*(?:改为|设为|设置为|是|=|:|：)?\s*({NUMBER})\s*(kpa|mpa|pa|atm|k|rpm|rev\s*min\^-1)?",
            text,
            flags=re.IGNORECASE,
        )
        if match is None:
            continue
        value = float(match.group(1))
        unit = str(match.group(2) or default_unit).lower().replace(" ", "")
        if field.endswith("pressure_pa"):
            value *= {"pa": 1.0, "kpa": 1000.0, "mpa": 1_000_000.0, "atm": 101325.0}.get(unit, 1.0)
        if value <= 0 or not math.isfinite(value):
            continue
        updates[field] = value
    return updates


__all__ = [
    "implicit_overall_target_update",
    "last_overall_target_field",
    "overall_fuel_type",
    "overall_has_result_request",
    "overall_report_mode",
    "overall_target_updates",
    "overall_validation_error",
    "requested_combustion_candidate_count",
    "requested_combustion_scheme_indices",
    "requested_overall_candidate_count",
    "requested_overall_scheme_indices",
    "requested_turbine_candidate_count",
    "requested_turbine_scheme_index",
    "turbine_boundary_updates",
]
