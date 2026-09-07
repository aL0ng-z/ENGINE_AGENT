"""部件意图领域常量：显示名与意图关键词（PLAN.md Phase 4，原样下移）。"""

from __future__ import annotations

from typing import Mapping

DISPLAY_NAMES: Mapping[str, str] = {
    "performance": "总体",
    "compressor": "压气机",
    "turbine": "涡轮",
    "combustion": "燃烧室",
}

DISPLAY_NAMES_EN: Mapping[str, str] = {
    "performance": "overall engine",
    "compressor": "compressor",
    "turbine": "turbine",
    "combustion": "combustor",
}

COMPONENT_INTENT_PATTERNS: Mapping[str, tuple[str, ...]] = {
    "performance": (
        r"总体|整机|发动机总体|整机流程|总体性能|循环性能|"
        r"飞行高度|马赫数?|燃料(?:低)?热值|燃料\s*RP[- ]?3|\bRP[- ]?3\b|"
        r"目标推力|实际推力|耗油率|"
        r"\bsfc\b|whole[ -]?engine|overall engine|target thrust",
        r"部件(?:设计)?需求|各部件|全部件|跨部件|接口条件",
    ),
    "compressor": (
        r"压气机|压缩机|叶轮|分流叶片|主叶片|径向扩压器|轴向扩压器|"
        r"\b22\s*维\b|\bmassout\b|\bpressratio\b|\biseff2\b|compressor|impeller",
    ),
    "turbine": (r"涡轮|透平|涡轮叶片|涡轮叶型|\b66\s*维\b|膨胀比|turbine",),
    "combustion": (
        r"燃烧室|燃烧器|火焰筒|燃烧效率|燃烧温升|燃烧压损|combustor|combustion chamber",
    ),
}

KNOWN_COMPONENT_IDS = frozenset({"compressor", "performance", "turbine", "combustion"})


def component_name(component: str, language: str = "zh") -> str:
    if language == "en":
        return DISPLAY_NAMES_EN.get(component, component)
    return DISPLAY_NAMES.get(component, component)


__all__ = [
    "COMPONENT_INTENT_PATTERNS",
    "DISPLAY_NAMES",
    "DISPLAY_NAMES_EN",
    "KNOWN_COMPONENT_IDS",
    "component_name",
]
