"""跨部件流程计划编译（PLAN.md Phase 6A，纯函数提取）。

``_cross_component_stage_plan`` 从 ``agents/component_expert.py`` 原样下移：
从句切分、组件归属、部件任务计划委托（压气机/燃烧室/涡轮的 planner 在
迁移期作为可注入依赖传入，未迁移部分继续使用旧实现）、否定过滤。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from engine_agent.orchestration.parsing.common import negates

_ALLOWED_ACTIONS = {
    "design",
    "evaluate",
    "optimize",
    "visualize",
    "simulate",
    "structural",
    "characteristic",
    "postprocess",
    "report",
    "status",
    "stop",
}


def ordered_explicit_components(text: str) -> list[str]:
    """Return explicitly named business components in conversational order."""

    matches: list[tuple[int, str]] = []
    aliases = {
        "performance": r"总体|整机|航空发动机|发动机总体|whole[ -]?engine|overall engine",
        "compressor": r"压气机|压缩机|compressor",
        "combustion": r"燃烧室|燃烧器|combustor|combustion chamber",
        "turbine": r"涡轮|透平|turbine",
    }
    for component, pattern in aliases.items():
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            matches.append((match.start(), component))
    ordered: list[str] = []
    for _, component in sorted(matches):
        if component not in ordered:
            ordered.append(component)
    return ordered


def cross_component_stage_plan(
    text: str,
    *,
    compressor_plan: Callable[[str], list[str]],
    combustion_plan: Callable[[str, Mapping[str, Any]], list[str]],
    turbine_plan: Callable[[str], list[str]],
) -> list[dict[str, str]]:
    """Build an ordered chief-designer plan for explicitly named components."""

    raw_clauses = re.split(
        r"(?:然后|接着|随后|之后|最后|；|;|\bthen\b|\bnext\b|\bafterwards\b)",
        text,
        flags=re.IGNORECASE,
    )
    clauses = [clause.strip(" ，,。\t\r\n") for clause in raw_clauses if clause.strip()]
    stages: list[dict[str, str]] = []
    last_components: list[str] = []
    for clause in clauses:
        planning_clause = re.split(
            r"(?:不要|不做|不运行|不执行|不启动|无需|不需要|别|禁止|"
            r"\bdo\s+not\b|\bdon't\b|\bwithout\b)",
            clause,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" ，,。\t\r\n")
        if not planning_clause:
            continue
        components = [
            component
            for component in ordered_explicit_components(planning_clause)
            if component != "performance"
        ]
        if components:
            last_components = components
        elif last_components:
            components = list(last_components)
        else:
            continue
        for component in components:
            if component == "compressor":
                actions = compressor_plan(planning_clause)
            elif component == "combustion":
                actions = combustion_plan(planning_clause, {})
            else:
                actions = turbine_plan(planning_clause)
            for action in actions:
                if action in _ALLOWED_ACTIONS:
                    stages.append(
                        {
                            "component_id": component,
                            "action": action,
                            "request_text": planning_clause,
                        }
                    )

    normalized = text.casefold()
    filtered: list[dict[str, str]] = []
    for stage in stages:
        action = stage["action"]
        if action == "simulate" and (
            negates(normalized, r"仿真|模拟|求解|cfd|fluent|numeca|cfx|simulation|solve")
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:cfd|simulation|solve|fluent|numeca|cfx)",
                normalized,
            )
        ):
            continue
        if action == "structural" and (
            negates(normalized, r"结构(?:强度)?|强度|应力|structural|strength|stress")
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}" r"(?:structural|strength|stress)",
                normalized,
            )
        ):
            continue
        if action == "characteristic" and (
            negates(normalized, r"特性线|特性图|characteristic|performance\s+map")
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:characteristic|performance\s+map)",
                normalized,
            )
        ):
            continue
        if action == "visualize" and (
            negates(
                normalized,
                r"几何(?:可视化)?|可视化|预览|三维|3d|visual(?:ization|ize)?|geometry",
            )
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:geometry|visual(?:ization|ize)?|3d)",
                normalized,
            )
        ):
            continue
        filtered.append(stage)
    return filtered


__all__ = ["cross_component_stage_plan", "ordered_explicit_components"]
