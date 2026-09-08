"""B2B 后处理请求解析（PLAN.md Phase 11D，从 engineering/turbomachinery_postprocess 原样下移）。

纯文本 -> 请求解析：识别并归一化“二维叶高云图”自然语言请求。不接触 CFX-Post、
文件系统、PIL 或 CommandRunner；``B2BRequest``/``B2BVariable`` 数据合同与
``is_b2b_postprocess_request``/``parse_b2b_request``/``request_from_payload`` 逐字保留。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping, Sequence


@dataclass(frozen=True, slots=True)
class B2BVariable:
    """One natural-language field mapped to a native CFX result variable."""

    key: str
    expression: str
    label_zh: str
    label_en: str
    reference_frame: str
    aliases: tuple[str, ...]


_VARIABLES = (
    B2BVariable(
        "mach_stn",
        "Mach Number in Stn Frame",
        "静止坐标系马赫数",
        "Mach Number in Stationary Frame",
        "stationary",
        (
            "静止坐标系马赫数",
            "静止马赫数",
            "绝对马赫数",
            "stationary mach number",
            "absolute mach number",
            "mach number in stn frame",
        ),
    ),
    B2BVariable(
        "mach",
        "Mach Number",
        "马赫数",
        "Mach Number",
        "component-relative",
        ("相对马赫数", "马赫数", "mach number", "mach"),
    ),
    B2BVariable(
        "total_pressure_stn",
        "Total Pressure in Stn Frame",
        "静止坐标系总压",
        "Total Pressure in Stationary Frame",
        "stationary",
        (
            "静止坐标系总压",
            "静止总压",
            "绝对总压",
            "总压",
            "total pressure in stn frame",
            "stationary total pressure",
            "absolute total pressure",
            "total pressure",
        ),
    ),
    B2BVariable(
        "static_pressure",
        "Pressure",
        "静压",
        "Static Pressure",
        "scalar",
        ("静压力", "静压", "static pressure", "pressure"),
    ),
    B2BVariable(
        "total_temperature_stn",
        "Total Temperature in Stn Frame",
        "静止坐标系总温",
        "Total Temperature in Stationary Frame",
        "stationary",
        (
            "静止坐标系总温",
            "静止总温",
            "绝对总温",
            "总温",
            "total temperature in stn frame",
            "stationary total temperature",
            "absolute total temperature",
            "total temperature",
        ),
    ),
    B2BVariable(
        "static_temperature",
        "Temperature",
        "静温",
        "Static Temperature",
        "scalar",
        (
            "静温度",
            "静温",
            "温度场",
            "温度",
            "static temperature",
            "temperature field",
            "temperature",
        ),
    ),
    B2BVariable(
        "static_entropy",
        "Static Entropy",
        "静熵",
        "Static Entropy",
        "scalar",
        ("静态熵", "静熵", "熵", "static entropy", "entropy"),
    ),
    B2BVariable(
        "velocity_u",
        "Velocity u",
        "速度 u 分量",
        "Velocity u",
        "solver-coordinate",
        ("速度u分量", "速度 u 分量", "x速度分量", "velocity u"),
    ),
    B2BVariable(
        "velocity_v",
        "Velocity v",
        "速度 v 分量",
        "Velocity v",
        "solver-coordinate",
        ("速度v分量", "速度 v 分量", "y速度分量", "velocity v"),
    ),
    B2BVariable(
        "velocity_w",
        "Velocity w",
        "速度 w 分量",
        "Velocity w",
        "solver-coordinate",
        ("速度w分量", "速度 w 分量", "z速度分量", "velocity w"),
    ),
)


VARIABLES_BY_KEY: Mapping[str, B2BVariable] = {item.key: item for item in _VARIABLES}


_PLOT_NOUN = re.compile(
    r"叶高|\bspan\b|云图|等值(?:线|图)|分布(?:图)?|流场图|二维(?:图|云图)?|"
    r"blade\s*[- ]?to\s*[- ]?blade|\bb2b\b|\bcontours?\b",
    re.IGNORECASE,
)


_PLOT_COMMAND = re.compile(
    r"提取|绘制|画|生成|显示|展示|查看|看看|看一下|看下|导出|后处理|可视化|render|plot|draw|"
    r"extract|export|post[ -]?process|show|display",
    re.IGNORECASE,
)


_QUESTION_ONLY = re.compile(
    r"(?:是多少|有多大|怎么样|如何|多少|what\s+is|how\s+much)\s*[？?]?$",
    re.IGNORECASE,
)


_UNSUPPORTED_SCALARS = re.compile(
    r"等熵效率|效率|流量|质量流量|压比|膨胀比|推力|耗油率|"
    r"efficiency|mass\s*flow|pressure\s*ratio|expansion\s*ratio|thrust|\bsfc\b",
    re.IGNORECASE,
)


class UnsupportedB2BVariableError(ValueError):
    """Raised when a contour command asks for a scalar performance metric."""


@dataclass(frozen=True, slots=True)
class B2BRequest:
    """Normalized plot request; spans are fractions strictly between 0 and 1."""

    variables: tuple[B2BVariable, ...]
    spans: tuple[float, ...]
    source_text: str = ""

    def __post_init__(self) -> None:
        if not self.variables:
            raise ValueError("at least one B2B variable is required")
        if not self.spans:
            raise ValueError("at least one span is required")
        if len(self.variables) * len(self.spans) > 12:
            raise ValueError("单次最多生成 12 张叶高云图，请拆分请求")
        for span in self.spans:
            if not 0.0 < float(span) < 1.0:
                raise ValueError("叶高位置必须大于 0% 且小于 100%")


def supported_b2b_variables() -> tuple[dict[str, str], ...]:
    """Return the stable user-facing variable catalogue."""

    return tuple(
        {
            "key": item.key,
            "label_zh": item.label_zh,
            "label_en": item.label_en,
            "expression": item.expression,
            "reference_frame": item.reference_frame,
        }
        for item in _VARIABLES
    )


def _ascii_alias_pattern(alias: str) -> re.Pattern[str]:
    escaped = re.escape(alias)
    if any(character.isascii() and character.isalpha() for character in alias):
        return re.compile(rf"(?<![A-Za-z]){escaped}(?![A-Za-z])", re.IGNORECASE)
    return re.compile(escaped, re.IGNORECASE)


def _matched_variables(text: str) -> tuple[B2BVariable, ...]:
    candidates: list[tuple[int, int, int, B2BVariable]] = []
    for priority, variable in enumerate(_VARIABLES):
        for alias in variable.aliases:
            for match in _ascii_alias_pattern(alias).finditer(text):
                if (
                    variable.key == "static_pressure"
                    and alias.casefold() == "pressure"
                    and re.match(r"\s*ratio\b", text[match.end() :], re.IGNORECASE)
                ):
                    continue
                candidates.append((match.start(), match.end(), priority, variable))
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
    occupied: list[tuple[int, int]] = []
    selected: list[B2BVariable] = []
    for start, end, _priority, variable in candidates:
        if any(start < used_end and end > used_start for used_start, used_end in occupied):
            continue
        occupied.append((start, end))
        if variable not in selected:
            selected.append(variable)
    return tuple(selected)


def _parse_spans(text: str) -> tuple[float, ...]:
    normalized = text.casefold()
    named: list[float] = []
    for pattern, value in (
        (r"叶根|近轮毂|\bhub\b|\broot\b", 0.10),
        (r"中叶高|中径|中间叶高|\bmid(?:span)?\b", 0.50),
        (r"叶顶|近机匣|\btip\b|\bshroud\b", 0.90),
    ):
        if re.search(pattern, normalized, re.IGNORECASE):
            named.append(value)

    numeric: list[float] = []
    if re.search(r"叶高|\bspan\b", normalized, re.IGNORECASE):
        shorthand_groups = re.findall(
            r"(?<![\d.])((?:\d+(?:\.\d+)?\s*(?:[/、,，]|和|及)\s*)+"
            r"\d+(?:\.\d+)?)\s*%\s*(?:的\s*)?(?:叶高|\bspan\b)",
            normalized,
            re.IGNORECASE,
        )
        for group in shorthand_groups:
            for raw in re.split(r"\s*(?:[/、,，]|和|及)\s*", group):
                numeric.append(float(raw) / 100.0)
        for raw in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%", normalized):
            numeric.append(float(raw) / 100.0)
        for raw in re.findall(
            r"(?:叶高|\bspan\b)\s*(?:=|为|是|at)?\s*(0(?:\.\d+)?|1(?:\.0+)?)",
            normalized,
            re.IGNORECASE,
        ):
            numeric.append(float(raw))
        for raw in re.findall(
            r"(?<![\d.])(0(?:\.\d+)?|1(?:\.0+)?)\s*(?:叶高|\bspan\b)",
            normalized,
            re.IGNORECASE,
        ):
            numeric.append(float(raw))

    values = numeric or named or [0.50]
    unique: list[float] = []
    for value in values:
        rounded = round(float(value), 6)
        if rounded not in unique:
            unique.append(rounded)
    return tuple(unique)


def is_b2b_postprocess_request(text: str) -> bool:
    """Recognize an executable 2-D span contour request without using an LLM."""

    normalized = str(text or "").strip()
    if not normalized or not _PLOT_NOUN.search(normalized):
        return False
    if re.search(
        r"(?:不要|不用|无需|别|禁止).{0,10}(?:云图|等值线|后处理|提取|绘制|画|contour|plot)",
        normalized,
        re.IGNORECASE,
    ):
        return False
    if _QUESTION_ONLY.search(normalized) and not _PLOT_COMMAND.search(normalized):
        return False
    return bool(
        _PLOT_COMMAND.search(normalized)
        or re.search(r"云图|等值(?:线|图)|分布图|流场图|contours?", normalized, re.I)
    )


def parse_b2b_request(text: str) -> B2BRequest | None:
    """Parse one natural-language contour command, or return ``None``."""

    normalized = str(text or "").strip()
    if not is_b2b_postprocess_request(normalized):
        return None
    variables = _matched_variables(normalized)
    if not variables:
        if _UNSUPPORTED_SCALARS.search(normalized):
            raise UnsupportedB2BVariableError(
                "流量、压比、膨胀比和等熵效率是整体性能指标，不能直接绘制为叶高云图；"
                "可绘制马赫数、总压、静压、总温、静温、静熵或速度分量。"
            )
        variables = (VARIABLES_BY_KEY["mach"],)
    return B2BRequest(variables=variables, spans=_parse_spans(normalized), source_text=normalized)


def request_from_payload(
    *, variable_keys: Sequence[str], spans: Sequence[float], source_text: str = ""
) -> B2BRequest:
    """Rebuild the strict request at a component-operation boundary."""

    variables: list[B2BVariable] = []
    for key in variable_keys:
        variable = VARIABLES_BY_KEY.get(str(key))
        if variable is None:
            raise ValueError(f"不支持的叶高云图变量：{key}")
        if variable not in variables:
            variables.append(variable)
    return B2BRequest(tuple(variables), tuple(float(value) for value in spans), source_text)


__all__ = [
    "B2BVariable",
    "_VARIABLES",
    "VARIABLES_BY_KEY",
    "_PLOT_NOUN",
    "_PLOT_COMMAND",
    "_QUESTION_ONLY",
    "_UNSUPPORTED_SCALARS",
    "UnsupportedB2BVariableError",
    "B2BRequest",
    "supported_b2b_variables",
    "_ascii_alias_pattern",
    "_matched_variables",
    "_parse_spans",
    "is_b2b_postprocess_request",
    "parse_b2b_request",
    "request_from_payload",
]
