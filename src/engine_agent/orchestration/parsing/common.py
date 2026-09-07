"""跨部件共享的解析原语（从 ``agents/component_expert.py`` 原样下移）。

只移动代码，不改正则、默认值、匹配顺序或提示词。旧位置 re-export
同名函数，不形成第二套实现。禁止依赖 Flask/Web/工程 runtime。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

NUMBER = r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
CHINESE_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def is_scheme_reference_number(text: str, start: int, end: int) -> bool:
    """Reject numbers that identify a saved scheme rather than a target value."""

    prefix = text[max(0, start - 24) : start]
    suffix = text[end : end + 24]
    return bool(
        re.search(
            r"(?:方案|候选|设计)\s*(?:编号|序号|#)?\s*$|" r"\bscheme\s*#?\s*$|第\s*$",
            prefix,
            re.IGNORECASE,
        )
        or re.match(
            r"\s*号?\s*(?:总体|整机|压气机|涡轮|燃烧室)?\s*方案",
            suffix,
            re.IGNORECASE,
        )
    )


def extract_number(text: str, labels: tuple[str, ...]) -> float | None:
    alternation = "|".join(re.escape(label) for label in labels)
    patterns = (
        rf"(?:{alternation})\s*(?:目标)?\s*"
        rf"(?:为|是|=|:|：|改为|改成|调整为|调整到|设为|设置为|修改为|变为|到|至)?\s*({NUMBER})",
        rf"({NUMBER})\s*(?:{alternation})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is not None:
            if is_scheme_reference_number(text, match.start(1), match.end(1)):
                continue
            return float(match.group(1).replace(",", ""))
    return None


def extract_measurement(
    text: str,
    labels: tuple[str, ...],
    units: Mapping[str, float],
) -> float | None:
    """Extract one labelled value and normalize an explicitly supplied unit."""

    alternation = "|".join(re.escape(label) for label in labels)
    unit_pattern = "|".join(sorted((re.escape(unit) for unit in units), key=len, reverse=True))
    assignment = (
        r"(?:目标)?\s*(?:为|是|=|:|：|改为|改成|调整为|调整到|"
        r"设为|设置为|修改为|变为|到|至)?\s*"
    )
    patterns = (
        rf"(?:{alternation})\s*{assignment}(?P<value>{NUMBER})\s*(?P<unit>{unit_pattern})?",
        rf"(?P<value>{NUMBER})\s*(?P<unit>{unit_pattern})?\s*(?:的)?\s*(?:{alternation})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is None:
            continue
        if is_scheme_reference_number(text, match.start("value"), match.end("value")):
            continue
        value = float(match.group("value").replace(",", ""))
        unit = (match.group("unit") or "").casefold()
        normalized_units = {key.casefold(): factor for key, factor in units.items()}
        return value * normalized_units.get(unit, 1.0)
    return None


def is_rp3_lhv(value: Any) -> bool:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(numeric) and math.isclose(numeric, 43080.0, rel_tol=0.0, abs_tol=1e-6)


def percent_fraction(value: float | None) -> float | None:
    if value is None:
        return None
    return value / 100.0 if value > 1.0 else value


def parse_small_positive_integer(token: str) -> int | None:
    normalized = token.strip()
    if normalized.isdigit():
        value = int(normalized)
        return value if value > 0 else None
    if normalized == "十":
        return 10
    if "十" in normalized:
        left, right = normalized.split("十", 1)
        tens = CHINESE_DIGITS.get(left, 1 if left == "" else -1)
        ones = CHINESE_DIGITS.get(right, 0 if right == "" else -1)
        value = tens * 10 + ones
        return value if tens > 0 and ones >= 0 else None
    value = CHINESE_DIGITS.get(normalized)
    return value if value is not None and value > 0 else None


def parse_candidate_count_token(token: str) -> int | None:
    normalized = token.strip()
    if normalized.isdigit():
        return int(normalized)
    if normalized == "零":
        return 0
    return parse_small_positive_integer(normalized)


def negates(text: str, nouns: str) -> bool:
    normalized = text.casefold()
    direct = re.search(
        rf"(?:不(?:要|用|必|再)?|无需|别)\s*(?:重新|进行|执行|做|开始|启动|跑)?\s*(?:{nouns})",
        normalized,
    )
    if direct is not None:
        return True
    # Apply one leading negation to a coordinated list such as
    # “不要启动 NUMECA、CFX、仿真、后处理或结构分析”.  A full stop or an
    # explicit contrast/next-step marker ends the negative scope.
    return bool(
        re.search(
            rf"(?:不(?:要|用|必|再)?|无需|别)"
            rf"(?:(?![。；;\n]|然后|随后|接着|直接|但是|不过|而是|改为|改成).){{0,100}}"
            rf"(?:{nouns})",
            normalized,
        )
    )


__all__ = [
    "CHINESE_DIGITS",
    "NUMBER",
    "extract_measurement",
    "extract_number",
    "is_rp3_lhv",
    "is_scheme_reference_number",
    "negates",
    "parse_candidate_count_token",
    "parse_small_positive_integer",
    "percent_fraction",
]
