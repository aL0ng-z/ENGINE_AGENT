"""压气机纯规划规则：参数解析、任务实例归一化与条件判断。"""

from __future__ import annotations
from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple
import re
import math
import json
from engine_agent.orchestration.parsing.b2b import is_b2b_postprocess_request
from engine_agent.orchestration.domain.characteristic import CHARACTERISTIC_CONFIG_DEFAULTS


def extract_json_from_text(text: str) -> Dict:
    """从LLM返回的文本中提取JSON（增强版：支持嵌套对象）"""
    # 方法1：尝试查找 ```json ... ``` 代码块
    json_block_match = re.search(r"```json\s*([\s\S]*?)\s*```", text)
    if json_block_match:
        try:
            return json.loads(json_block_match.group(1))
        except json.JSONDecodeError:
            pass

    # 方法2：尝试匹配平衡的大括号（支持嵌套）
    # 找到第一个 { 的位置
    start_idx = text.find("{")
    if start_idx != -1:
        # 计算平衡的大括号
        depth = 0
        end_idx = start_idx
        for i in range(start_idx, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    end_idx = i + 1
                    break

        json_str = text[start_idx:end_idx]
        try:
            return json.loads(json_str)
        except json.JSONDecodeError:
            pass

    # 方法3：Fallback - 简单正则（不推荐用于嵌套）
    json_match = re.search(r"\{.*\}", text, re.DOTALL)
    if json_match:
        try:
            return json.loads(json_match.group())
        except json.JSONDecodeError:
            pass

    return {}


_ALLOWED_TASK_TYPES = frozenset({"design", "evaluate", "visualize", "optimize", "simulate", "chat"})


_TASK_INSTANCE_SUFFIX_RE = re.compile(r"_\d+$")


_EXPLICIT_CONDITION_PATTERNS = (
    re.compile(r"(?:若|如果|假如|仅当|除非).+?(?:(?:，|,)?(?:则|就|才)|$)", re.IGNORECASE),
    re.compile(r"当.+?时", re.IGNORECASE),
    re.compile(r"\b(?:if|unless|only\s+if)\b[^,;.]*", re.IGNORECASE),
)


OPTIMIZATION_ALGORITHMS = ("ga", "de", "pso", "es", "isres", "llm")


_OPTIMIZATION_ALGORITHM_RE = re.compile(
    r"(?P<all>全部(?:优化)?算法|所有(?:优化)?算法|全算法|all\s+(?:optimization\s+)?algorithms?)"
    r"|(?P<isres>(?<![A-Za-z0-9_])isres(?![A-Za-z0-9_])|改进随机排序(?:进化策略)?)"
    r"|(?P<pso>(?<![A-Za-z0-9_])pso(?![A-Za-z0-9_])|粒子群(?:优化)?)"
    r"|(?P<ga>(?<![A-Za-z0-9_])ga(?![A-Za-z0-9_])|遗传算法)"
    r"|(?P<de>(?<![A-Za-z0-9_])de(?![A-Za-z0-9_])|差分进化)"
    r"|(?P<llm>(?<![A-Za-z0-9_])llm(?:[-\s_]*opt)?(?![A-Za-z0-9_])|"
    r"大语言模型(?:驱动)?(?:优化)?|LLM驱动)"
    r"|(?P<es>(?<![A-Za-z0-9_])es(?![A-Za-z0-9_])|进化策略)",
    re.IGNORECASE,
)


def normalize_optimization_algorithms(
    algorithms: Any,
    *,
    allow_all: bool = False,
) -> List[str]:
    """Validate an ordered algorithm selection and remove duplicates.

    ``all`` is accepted only for the legacy scalar contract.  A structured list
    always contains concrete algorithm names.
    """

    if algorithms is None:
        return []
    scalar = isinstance(algorithms, str)
    values = (
        [algorithms]
        if scalar
        else list(algorithms) if isinstance(algorithms, (list, tuple)) else []
    )
    if not values and algorithms not in (None, [], ()):
        raise ValueError("algorithms 必须是算法名称列表")
    if not scalar and len(values) > len(OPTIMIZATION_ALGORITHMS):
        raise ValueError("algorithms 最多允许六项")
    normalized: List[str] = []
    for value in values:
        name = str(value).strip().lower()
        if name == "all":
            if not (allow_all and scalar):
                raise ValueError("all 只允许用于旧标量 algorithm")
            candidates = OPTIMIZATION_ALGORITHMS
        elif name in OPTIMIZATION_ALGORITHMS:
            candidates = (name,)
        else:
            raise ValueError(
                f"不支持的优化算法 {value!r}；可选值为 {', '.join(OPTIMIZATION_ALGORITHMS)}"
            )
        for candidate in candidates:
            if candidate not in normalized:
                normalized.append(candidate)
    return normalized


def parse_optimization_algorithms(*texts: Any) -> List[str]:
    """Deterministically extract every requested algorithm in textual order."""

    result: List[str] = []
    for value in texts:
        if not isinstance(value, str) or not value.strip():
            continue
        for match in _OPTIMIZATION_ALGORITHM_RE.finditer(value):
            name = match.lastgroup
            candidates = OPTIMIZATION_ALGORITHMS if name == "all" else (str(name).lower(),)
            for candidate in candidates:
                if candidate not in result:
                    result.append(candidate)
    return result


CHARACTERISTIC_PARAMETER_FIELDS = tuple(CHARACTERISTIC_CONFIG_DEFAULTS)


_CHARACTERISTIC_PARAM_ALIASES = {
    "analysis_mode": "mode",
    "speed_fraction": "speed_fractions",
    "speeds": "speed_fractions",
    "design_angular_velocity": "design_speed_rpm",
    "initial_pressure": "initial_back_pressure",
    "min_pressure": "min_choke_pressure",
    "max_pressure": "max_stall_pressure",
    "tolerance": "binary_search_tolerance",
}


_CHARACTERISTIC_MAP_TOKENS = (
    "特性图",
    "多转速",
    "性能映射",
    "工况映射",
    "characteristic map",
    "performance map",
    "multi-speed",
    "multi speed",
)


_CHARACTERISTIC_LINE_TOKENS = (
    "特性线",
    "喘振",
    "characteristic line",
    "surge",
)


_PERCENT_RANGE_RE = re.compile(
    r"(?P<start>[+-]?\d+(?:\.\d+)?)\s*%\s*"
    r"(?:-|~|～|—|–|至|到|\bto\b)\s*"
    r"(?P<end>[+-]?\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)


_PERCENT_VALUE_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")


_PERCENT_ATOM_PATTERN = r"[+-]?\d+(?:\.\d+)?\s*%"


_PERCENT_CLUSTER_RE = re.compile(
    rf"{_PERCENT_ATOM_PATTERN}"
    rf"(?:\s*(?:[,，、;；/]|-|~|～|—|–|至|到|和|及|与|\bto\b)\s*"
    rf"{_PERCENT_ATOM_PATTERN})*",
    re.IGNORECASE,
)


_SPEED_PERCENT_CONTEXT_BEFORE_RE = re.compile(
    r"(?:多)?(?:转速|速度)(?:比例|百分比|范围|集合|工况|档位|水平)?"
    r"\s*(?:分别)?\s*(?:为|是|按|设为|设置为|取|从|提升|提高|增加|降低|下降|"
    r"=|:|：)?\s*$"
    r"|(?:multi[-\s]?speed|speed(?:\s+(?:fraction|fractions|range|levels?))?|rpm)"
    r"\s*(?:is|are|at|of|from|=|:)?\s*$",
    re.IGNORECASE,
)


_SPEED_PERCENT_CONTEXT_AFTER_RE = re.compile(
    r"^\s*(?:的\s*)?(?:(?:设计|额定|相对|多)\s*)?(?:转速|速度)"
    r"|^\s*(?:of\s+|at\s+)?(?:design\s+|rated\s+)?speed\b",
    re.IGNORECASE,
)


_NON_SPEED_PERCENT_CONTEXT_BEFORE_RE = re.compile(
    r"(?:效率|压比|压力比|质量流量|流量|喘振裕度|裕度|温度|背压|压力|功率|"
    r"损失|IsEff2|pressure\s+ratio|mass\s+flow|flow\s+rate|margin|"
    r"temperature|back\s+pressure|power|loss)"
    r"\s*(?:目标\s*(?:为|是|达到)?|提升|提高|增加|降低|下降|改善|达到|"
    r"需达到|要求达到|为|是|至|到|约)?\s*$",
    re.IGNORECASE,
)


_NON_SPEED_PERCENT_CONTEXT_AFTER_RE = re.compile(
    r"^\s*(?:的\s*)?(?:目标\s*)?"
    r"(?:效率|压比|压力比|质量流量|流量|喘振裕度|裕度|温度|背压|压力|功率|"
    r"损失|IsEff2|pressure\s+ratio|mass\s+flow|flow\s+rate|margin|"
    r"temperature|back\s+pressure|power|loss)",
    re.IGNORECASE,
)


_CHARACTERISTIC_PERCENT_CONTEXT_BEFORE_RE = re.compile(
    r"(?:特性线|特性图|多转速|性能映射|工况映射|characteristic\s+(?:line|map)|"
    r"performance\s+map|multi[-\s]?speed|surge)\s*$",
    re.IGNORECASE,
)


_CHARACTERISTIC_PERCENT_CONTEXT_AFTER_RE = re.compile(
    r"^\s*(?:的\s*)?(?:(?:设计|额定)\s*)?(?:转速\s*)?"
    r"(?:特性线|特性图|性能映射|工况映射|characteristic\s+(?:line|map)|"
    r"performance\s+map|surge)",
    re.IGNORECASE,
)


def _canonical_characteristic_updates(values: Any) -> Dict[str, Any]:
    if not isinstance(values, dict):
        return {}
    canonical: Dict[str, Any] = {}
    for key, value in values.items():
        resolved = _CHARACTERISTIC_PARAM_ALIASES.get(str(key))
        if value is not None and resolved and resolved not in values:
            canonical[resolved] = value
    for key in CHARACTERISTIC_PARAMETER_FIELDS:
        if key in values and values[key] is not None:
            canonical[key] = values[key]
    return canonical


def _finite_characteristic_number(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是有限数值")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须是有限数值") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field} 必须是有限数值")
    return number


def _expand_percentage_range(start: float, end: float) -> List[float]:
    if not math.isfinite(start) or not math.isfinite(end) or start <= 0 or end <= 0:
        raise ValueError("转速比例必须为有限正数")
    if start == end:
        return [round(start / 100.0, 12)]
    direction = 1.0 if end > start else -1.0
    increment = 10.0 * direction
    percentages = [start]
    current = start
    while len(percentages) < 100:
        candidate = current + increment
        if (direction > 0 and candidate >= end) or (direction < 0 and candidate <= end):
            break
        percentages.append(candidate)
        current = candidate
    if percentages[-1] != end:
        percentages.append(end)
    return [round(value / 100.0, 12) for value in percentages]


def _speed_percentage_spans(
    text: str,
    *,
    allow_unqualified: bool = False,
) -> List[Tuple[int, int]]:
    """Locate percentage groups that are actually expressed as speed fractions."""

    lowered = text.lower()
    characteristic_context = any(
        token in lowered for token in (*_CHARACTERISTIC_MAP_TOKENS, *_CHARACTERISTIC_LINE_TOKENS)
    )
    spans: List[Tuple[int, int]] = []
    for cluster in _PERCENT_CLUSTER_RE.finditer(text):
        before = text[max(0, cluster.start() - 80) : cluster.start()]
        after = text[cluster.end() : cluster.end() + 80]
        explicit_before = bool(_SPEED_PERCENT_CONTEXT_BEFORE_RE.search(before))
        if explicit_before:
            spans.append(cluster.span())
            continue

        if _NON_SPEED_PERCENT_CONTEXT_BEFORE_RE.search(
            before
        ) or _NON_SPEED_PERCENT_CONTEXT_AFTER_RE.search(after):
            continue

        explicit_after = bool(_SPEED_PERCENT_CONTEXT_AFTER_RE.search(after))
        adjacent_characteristic = bool(
            _CHARACTERISTIC_PERCENT_CONTEXT_BEFORE_RE.search(before)
            or _CHARACTERISTIC_PERCENT_CONTEXT_AFTER_RE.search(after)
        )
        percentage_count = len(_PERCENT_VALUE_RE.findall(cluster.group(0)))
        if (
            explicit_after
            or adjacent_characteristic
            or (characteristic_context and percentage_count >= 2)
            or allow_unqualified
        ):
            spans.append(cluster.span())
    return spans


def _speed_fractions_from_text(
    text: str,
    *,
    allow_unqualified: bool = False,
) -> List[float]:
    speed_spans = _speed_percentage_spans(
        text,
        allow_unqualified=allow_unqualified,
    )

    def is_speed_percentage(start: int, end: int) -> bool:
        return any(span_start <= start and end <= span_end for span_start, span_end in speed_spans)

    matches: List[Tuple[int, List[float]]] = []
    occupied: List[Tuple[int, int]] = []
    for match in _PERCENT_RANGE_RE.finditer(text):
        if not is_speed_percentage(*match.span()):
            continue
        values = _expand_percentage_range(
            float(match.group("start")),
            float(match.group("end")),
        )
        matches.append((match.start(), values))
        occupied.append(match.span())
    for match in _PERCENT_VALUE_RE.finditer(text):
        if not is_speed_percentage(*match.span()):
            continue
        if any(start <= match.start() < end for start, end in occupied):
            continue
        matches.append((match.start(), [float(match.group(1)) / 100.0]))
    values: List[float] = []
    for _position, group in sorted(matches, key=lambda item: item[0]):
        values.extend(group)
    return values


def _decimal_speed_fractions_from_text(text: str) -> List[float]:
    patterns = (
        r"(?:转速比例|转速集合|转速百分比|speed\s+fractions?)"
        r"\s*(?:为|是|=|:|：)?\s*"
        r"([+-]?\d+(?:\.\d+)?(?:\s*[,，、;/]\s*[+-]?\d+(?:\.\d+)?)+)",
        r"(?:按|以)?\s*转速\s*" r"([+-]?\d+\.\d+(?:\s*[,，、;/]\s*[+-]?\d+\.\d+)+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return [float(item) for item in re.split(r"\s*[,，、;/]\s*", match.group(1)) if item]
    return []


def normalize_speed_fractions(value: Any) -> List[float]:
    """Validate, deduplicate, and preserve the order of speed fractions."""

    if isinstance(value, str):
        # A value already assigned to ``speed_fractions`` carries explicit field
        # context, so a bare percentage list is valid here.
        parsed = _speed_fractions_from_text(value, allow_unqualified=True)
        if parsed:
            raw_values: List[Any] = parsed
        else:
            stripped = value.strip().strip("[]()")
            raw_values = [item for item in re.split(r"[\s,，、;/]+", stripped) if item]
    elif isinstance(value, (list, tuple)):
        raw_values = list(value)
    else:
        raw_values = [value]
    if not raw_values:
        raise ValueError("speed_fractions 不能为空")

    normalized: List[float] = []
    seen = set()
    for item in raw_values:
        number = _finite_characteristic_number(item, "speed_fractions")
        if number <= 0:
            raise ValueError("转速比例必须为有限正数")
        stable = round(number, 12)
        if stable not in seen:
            seen.add(stable)
            normalized.append(stable)
    if not normalized:
        raise ValueError("speed_fractions 不能为空")
    return normalized


def _characteristic_bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "y", "是", "开启", "生成"}:
            return True
        if normalized in {"false", "0", "no", "n", "否", "关闭", "不生成"}:
            return False
    raise ValueError(f"{field} 必须是布尔值")


def normalize_characteristic_parameters(
    updates: Any,
    *,
    base: Any = None,
    include_defaults: bool = False,
) -> Dict[str, Any]:
    """Return a detached canonical characteristic configuration.

    ``updates`` may be partial.  Passing ``include_defaults=True`` produces the
    complete immutable execution snapshot used by the simulation expert.
    """

    merged: Dict[str, Any] = {}
    if include_defaults:
        merged.update(_canonical_characteristic_updates(CHARACTERISTIC_CONFIG_DEFAULTS))
    merged.update(_canonical_characteristic_updates(base))
    merged.update(_canonical_characteristic_updates(updates))

    normalized: Dict[str, Any] = {}
    if "mode" in merged:
        mode = str(merged["mode"]).strip().lower()
        mode_aliases = {
            "line": "line",
            "single": "line",
            "特性线": "line",
            "map": "map",
            "multi": "map",
            "特性图": "map",
        }
        if mode not in mode_aliases:
            raise ValueError("mode 必须是 line 或 map")
        normalized["mode"] = mode_aliases[mode]
    if "speed_fractions" in merged:
        normalized["speed_fractions"] = normalize_speed_fractions(merged["speed_fractions"])

    if "design_speed_rpm" in merged:
        normalized["design_speed_rpm"] = _finite_characteristic_number(
            merged["design_speed_rpm"],
            "design_speed_rpm",
        )
    for field in (
        "initial_back_pressure",
        "pressure_step",
        "min_choke_pressure",
        "max_stall_pressure",
        "binary_search_tolerance",
    ):
        if field in merged:
            number = _finite_characteristic_number(merged[field], field)
            if not number.is_integer():
                raise ValueError(f"{field} 必须是有限整数")
            normalized[field] = int(number)
    if "max_iterations" in merged:
        iterations = _finite_characteristic_number(merged["max_iterations"], "max_iterations")
        if not iterations.is_integer():
            raise ValueError("max_iterations 必须是正整数")
        normalized["max_iterations"] = int(iterations)
    if "generate_plots" in merged:
        normalized["generate_plots"] = _characteristic_bool(
            merged["generate_plots"], "generate_plots"
        )

    if normalized.get("design_speed_rpm", 1.0) <= 0:
        raise ValueError("design_speed_rpm 必须为正数")
    if normalized.get("pressure_step", 1.0) <= 0:
        raise ValueError("pressure_step 必须为正数")
    if normalized.get("max_iterations", 1) <= 0:
        raise ValueError("max_iterations 必须为正整数")
    if normalized.get("binary_search_tolerance", 1.0) <= 0:
        raise ValueError("binary_search_tolerance 必须为正数")
    if (
        normalized.get("mode") == "map"
        and "speed_fractions" in normalized
        and len(normalized["speed_fractions"]) < 2
    ):
        raise ValueError("特性图至少需要两个不同的转速比例")
    if (
        normalized.get("mode") == "line"
        and "speed_fractions" in normalized
        and len(normalized["speed_fractions"]) != 1
    ):
        raise ValueError("特性线必须且只能指定一个转速比例")

    minimum = normalized.get("min_choke_pressure")
    initial = normalized.get("initial_back_pressure")
    maximum = normalized.get("max_stall_pressure")
    if minimum is not None and maximum is not None and minimum >= maximum:
        raise ValueError("背压边界必须满足 min_choke_pressure < max_stall_pressure")
    if minimum is not None and initial is not None and minimum >= initial:
        raise ValueError("背压参数必须满足 min_choke_pressure < initial_back_pressure")
    if initial is not None and maximum is not None and initial >= maximum:
        raise ValueError("背压参数必须满足 initial_back_pressure < max_stall_pressure")

    return {
        field: deepcopy(normalized[field])
        for field in CHARACTERISTIC_PARAMETER_FIELDS
        if field in normalized
    }


def _search_characteristic_number(text: str, patterns: Tuple[str, ...]) -> float | None:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def parse_characteristic_parameters(
    text: str,
    supplied: Any = None,
) -> Dict[str, Any]:
    """Extract explicit characteristic-line/map parameters from one request."""

    request = str(text or "")
    lowered = request.lower()
    parsed = normalize_characteristic_parameters(supplied)

    if any(token in lowered for token in _CHARACTERISTIC_MAP_TOKENS):
        parsed["mode"] = "map"
    elif any(token in lowered for token in _CHARACTERISTIC_LINE_TOKENS):
        parsed["mode"] = "line"

    bare_percentage_answer = bool(
        parsed.get("mode") and _PERCENT_CLUSTER_RE.fullmatch(request.strip().rstrip("。.!"))
    )
    speeds = _speed_fractions_from_text(
        request,
        allow_unqualified=bare_percentage_answer,
    )
    if not speeds:
        speeds = _decimal_speed_fractions_from_text(request)
    if speeds:
        parsed["speed_fractions"] = speeds
    elif re.search(r"(?:转速|speed)[^。；;\n]*(?:nan|inf(?:inity)?)", lowered):
        raise ValueError("转速比例必须为有限正数")

    numeric_patterns: Dict[str, Tuple[str, ...]] = {
        "design_speed_rpm": (
            r"(?:设计转速|额定转速|design\s+speed)[^0-9+\-]{0,16}"
            r"([+-]?\d+(?:\.\d+)?)\s*(?:rpm|r/min|转/分)",
            r"([+-]?\d+(?:\.\d+)?)\s*(?:rpm|r/min)(?![A-Za-z0-9_])",
        ),
        "initial_back_pressure": (
            r"(?:初始背压|起始背压|initial\s+back\s+pressure|initial\s+pressure)"
            r"[^0-9+\-]{0,16}([+-]?\d+(?:\.\d+)?)",
        ),
        "pressure_step": (
            r"(?:背压步长|压力步长|pressure\s+step|步长)" r"[^0-9+\-]{0,16}([+-]?\d+(?:\.\d+)?)",
        ),
        "min_choke_pressure": (
            r"(?:堵塞(?:端)?(?:压力|背压)?下界|最小堵塞压力|背压下界|"
            r"min(?:imum)?\s+choke\s+pressure)"
            r"[^0-9+\-]{0,16}([+-]?\d+(?:\.\d+)?)",
        ),
        "max_stall_pressure": (
            r"(?:失速(?:端)?(?:压力|背压)?上界|最大失速压力|背压上界|"
            r"max(?:imum)?\s+stall\s+pressure)"
            r"[^0-9+\-]{0,16}([+-]?\d+(?:\.\d+)?)",
        ),
        "max_iterations": (
            r"(?:最大迭代(?:次数)?|每方向最多|max(?:imum)?\s+iterations?)"
            r"[^0-9+\-]{0,16}([+-]?\d+(?:\.\d+)?)",
        ),
        "binary_search_tolerance": (
            r"(?:二分(?:搜索)?(?:精度|容差)|binary\s+search\s+tolerance)"
            r"[^0-9+\-]{0,16}([+-]?\d+(?:\.\d+)?)",
        ),
    }
    for field, patterns in numeric_patterns.items():
        value = _search_characteristic_number(request, patterns)
        if value is not None:
            parsed[field] = value

    if re.search(r"(?:不|无需|不要|关闭).{0,6}(?:生成图|绘图|图表|plots?)", lowered):
        parsed["generate_plots"] = False
    elif re.search(r"(?:生成图|绘图|图表|generate\s+plots?)", lowered):
        parsed["generate_plots"] = True

    if parsed.get("mode") == "line" and "speed_fractions" not in parsed:
        parsed["speed_fractions"] = [1.0]
    return normalize_characteristic_parameters(parsed)


def task_base_type(task_id: str) -> str:
    """Return the stable task type represented by one task-instance id."""

    return _TASK_INSTANCE_SUFFIX_RE.sub("", str(task_id or "").strip())


def _bounded_text(value: Any, limit: int = 4000) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def _extract_explicit_legacy_condition(context: str) -> str:
    """Extract only syntactically explicit conditions from legacy task text."""

    text = _bounded_text(context)
    for pattern in _EXPLICIT_CONDITION_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(0).strip(" ，,")
    return ""


def _normalize_task_subtype(task_type: str, subtype: Any, context: str) -> str:
    normalized = _bounded_text(subtype, 80).lower()
    aliases = {
        "cfd": "cfd",
        "fluid": "cfd",
        "flow": "cfd",
        "structural": "structural",
        "structure": "structural",
        "strength": "structural",
        "characteristic": "characteristic",
        "characteristic_line": "characteristic",
        "postprocess": "postprocess",
        "post_process": "postprocess",
        "b2b": "postprocess",
        "contour": "postprocess",
    }
    if normalized in aliases:
        return aliases[normalized]
    if task_type != "simulate":
        return normalized

    if is_b2b_postprocess_request(context):
        return "postprocess"

    lowered = context.lower()
    if any(
        token in lowered
        for token in (
            *_CHARACTERISTIC_LINE_TOKENS,
            *_CHARACTERISTIC_MAP_TOKENS,
            "characteristic",
        )
    ):
        return "characteristic"
    if any(
        token in lowered
        for token in ("结构强度", "结构校核", "应力", "变形", "structural", "strength")
    ):
        return "structural"
    return "cfd"


def _legacy_value_for_instance(
    values: Dict[str, Any], raw_task: str, task_type: str, task_id: str
) -> Any:
    for key in (task_id, raw_task, task_type):
        if key in values:
            return values[key]
    return None


def _is_optimization_configuration_fragment(text: str) -> bool:
    """Identify a split optimizer setting that is not a second optimization stage."""

    normalized = re.sub(r"[\s，,；;。.!！]+", "", str(text or "").casefold())
    return bool(
        re.fullmatch(
            r"(?:优化|迭代)?\d{1,6}(?:轮|代|次|次迭代|generations?)",
            normalized,
        )
    )


def normalize_task_plan(plan: Dict[str, Any], user_input: str = "") -> Dict[str, Any]:
    """Normalize new and legacy planner payloads into stable task instances.

    ``task_instances`` is preferred. Legacy ``tasks``/``task_contexts`` and
    checkpoint ``task_queue`` payloads remain accepted. Repeated task types are
    preserved and receive deterministic ids: ``simulate``, ``simulate_2``, ...
    """

    payload = plan if isinstance(plan, dict) else {}
    raw_instances = payload.get("task_instances")
    use_instances = isinstance(raw_instances, list) and bool(raw_instances)
    raw_contexts = payload.get("task_contexts")
    raw_subtypes = payload.get("task_subtypes")
    raw_conditions = payload.get("task_conditions")
    raw_parameters = payload.get("task_parameters")
    contexts = raw_contexts if isinstance(raw_contexts, dict) else {}
    subtypes = raw_subtypes if isinstance(raw_subtypes, dict) else {}
    conditions = raw_conditions if isinstance(raw_conditions, dict) else {}
    parameters = raw_parameters if isinstance(raw_parameters, dict) else {}

    if use_instances:
        candidates = raw_instances[:20]
    else:
        raw_tasks = payload.get("tasks", payload.get("task_queue", []))
        candidates = raw_tasks[:20] if isinstance(raw_tasks, list) else []

    # Punctuation splitting can turn "...优化，优化100轮" into two optimizer
    # instances.  Keep true repeated stages (for example GA then PSO), while
    # folding a generations-only fragment into the surrounding optimizer task.
    if use_instances:
        has_substantive_optimizer = any(
            isinstance(candidate, dict)
            and task_base_type(_bounded_text(candidate.get("type"), 80)) == "optimize"
            and not _is_optimization_configuration_fragment(_bounded_text(candidate.get("context")))
            for candidate in candidates
        )
        if has_substantive_optimizer:
            candidates = [
                candidate
                for candidate in candidates
                if not (
                    isinstance(candidate, dict)
                    and task_base_type(_bounded_text(candidate.get("type"), 80)) == "optimize"
                    and _is_optimization_configuration_fragment(
                        _bounded_text(candidate.get("context"))
                    )
                )
            ]

    counts: Dict[str, int] = {}
    task_queue: List[str] = []
    task_contexts: Dict[str, str] = {}
    task_subtypes: Dict[str, str] = {}
    task_conditions: Dict[str, str] = {}
    task_parameters: Dict[str, Dict[str, Any]] = {}
    optimize_candidate_count = sum(
        1
        for candidate in candidates
        if task_base_type(
            _bounded_text(candidate.get("type"), 80)
            if use_instances and isinstance(candidate, dict)
            else candidate.strip() if isinstance(candidate, str) else ""
        )
        == "optimize"
    )

    for candidate in candidates:
        if use_instances:
            if not isinstance(candidate, dict):
                continue
            raw_task = _bounded_text(candidate.get("type"), 80)
            task_type = task_base_type(raw_task)
        else:
            if not isinstance(candidate, str):
                continue
            raw_task = candidate.strip()
            task_type = task_base_type(raw_task)

        if task_type not in _ALLOWED_TASK_TYPES:
            continue

        occurrence = counts.get(task_type, 0) + 1
        counts[task_type] = occurrence
        task_id = task_type if occurrence == 1 else f"{task_type}_{occurrence}"

        if use_instances:
            candidate_context = _bounded_text(candidate.get("context"))
            context_is_task_specific = bool(candidate_context)
            context = candidate_context or _bounded_text(user_input)
            subtype = _normalize_task_subtype(task_type, candidate.get("subtype"), context)
            condition = _bounded_text(candidate.get("condition"))
            candidate_parameters = candidate.get(
                "parameters",
                candidate.get("task_parameters"),
            )
        else:
            candidate_context = _bounded_text(
                _legacy_value_for_instance(contexts, raw_task, task_type, task_id)
            )
            context_is_task_specific = bool(candidate_context)
            context = candidate_context or _bounded_text(user_input)
            subtype = _normalize_task_subtype(
                task_type,
                _legacy_value_for_instance(subtypes, raw_task, task_type, task_id),
                context,
            )
            condition = _bounded_text(
                _legacy_value_for_instance(conditions, raw_task, task_type, task_id)
            )
            if not condition:
                condition = _extract_explicit_legacy_condition(context)
            candidate_parameters = _legacy_value_for_instance(
                parameters,
                raw_task,
                task_type,
                task_id,
            )

        task_queue.append(task_id)
        task_contexts[task_id] = context
        if subtype:
            task_subtypes[task_id] = subtype
        if condition:
            task_conditions[task_id] = condition
        if task_type == "optimize":
            # The planner's JSON is advisory.  Algorithm identity and ordering
            # come from deterministic parsing.  For repeated optimize instances,
            # the task-specific context must remain isolated from sibling tasks.
            context_algorithms = (
                parse_optimization_algorithms(context)
                if context_is_task_specific or optimize_candidate_count == 1
                else []
            )
            request_algorithms = parse_optimization_algorithms(user_input)
            parsed_algorithms = (
                context_algorithms
                if optimize_candidate_count > 1
                else request_algorithms or context_algorithms
            )
            if not parsed_algorithms and isinstance(candidate_parameters, dict):
                supplied = candidate_parameters.get("algorithms")
                if supplied:
                    try:
                        parsed_algorithms = normalize_optimization_algorithms(supplied)
                    except ValueError:
                        parsed_algorithms = []
                elif candidate_parameters.get("algorithm"):
                    try:
                        parsed_algorithms = normalize_optimization_algorithms(
                            str(candidate_parameters["algorithm"]),
                            allow_all=True,
                        )
                    except ValueError:
                        parsed_algorithms = []
            if not parsed_algorithms and optimize_candidate_count > 1:
                parsed_algorithms = request_algorithms
            if parsed_algorithms:
                task_parameters[task_id] = {"algorithms": parsed_algorithms}
        elif task_type == "simulate" and subtype == "characteristic":
            parameters_for_request = candidate_parameters
            explicit_source = user_input or context
            if (
                isinstance(candidate_parameters, dict)
                and any(token in explicit_source.lower() for token in _CHARACTERISTIC_MAP_TOKENS)
                and not (
                    _speed_fractions_from_text(explicit_source)
                    or _decimal_speed_fractions_from_text(explicit_source)
                )
            ):
                # Planner output is an extraction of this turn, not authority to
                # invent an expensive multi-speed default that the user omitted.
                parameters_for_request = dict(candidate_parameters)
                for alias in ("speed_fractions", "speed_fraction", "speeds"):
                    parameters_for_request.pop(alias, None)
            normalized_parameters = parse_characteristic_parameters(
                context,
                parameters_for_request,
            )
            if any(
                token in explicit_source.lower() for token in _CHARACTERISTIC_MAP_TOKENS
            ) and not (
                _speed_fractions_from_text(explicit_source)
                or _decimal_speed_fractions_from_text(explicit_source)
            ):
                normalized_parameters.pop("speed_fractions", None)
            if (
                "speed_fractions" not in normalized_parameters
                and user_input
                and context != user_input
            ):
                full_request_parameters = parse_characteristic_parameters(
                    user_input,
                    parameters_for_request,
                )
                normalized_parameters = {
                    **full_request_parameters,
                    **normalized_parameters,
                }
            if normalized_parameters:
                task_parameters[task_id] = normalized_parameters

    thinking = _bounded_text(payload.get("thinking"))
    return {
        "mode": "sequential" if len(task_queue) > 1 else "single",
        "tasks": task_queue,
        "task_contexts": task_contexts,
        "task_subtypes": task_subtypes,
        "task_conditions": task_conditions,
        "task_parameters": task_parameters,
        "has_dependencies": len(task_queue) > 1,
        "has_conditional_logic": bool(task_conditions),
        "thinking": thinking,
    }


_SIMULATION_SUBTYPE_PATTERNS = {
    # Do not require a trailing word boundary: Chinese requests commonly use
    # compact forms such as "CFD仿真" where both sides are Unicode word chars.
    "cfd": re.compile(r"cfd|numeca|cfx|流场|气动仿真", re.IGNORECASE),
    "structural": re.compile(
        r"结构(?:强度|分析|校核)?|应力|变形|\bstructural\b|\bstrength\b",
        re.IGNORECASE,
    ),
    "characteristic": re.compile(
        r"特性线|特性图|多转速|性能映射|\bcharacteristic\b|performance\s+map",
        re.IGNORECASE,
    ),
}


_SIMULATION_NEGATION_PATTERN = re.compile(
    r"不做|不要|不进行|不执行|不启动|无需|不需要|跳过|别做|禁止|\bno\b|\bwithout\b|\bskip\b",
    re.IGNORECASE,
)


_GENERIC_SIMULATION_PATTERN = re.compile(
    r"仿真|求解|数值模拟|高保真|\bsimulat(?:e|ion)\b|\bsolver\b",
    re.IGNORECASE,
)


def _simulation_subtype_directives(user_input: str) -> tuple[list[str], set[str]]:
    """Extract authoritative positive/negative simulation requests from one turn."""

    requested: list[tuple[int, str]] = []
    negated: set[str] = set()
    raw_input = str(user_input or "")
    # Keep a negated Chinese list together.  Splitting ``不启动CFD、结构或特性线``
    # at punctuation used to make only CFD negative and accidentally treat the
    # following structural/characteristic items as positive requests.
    masked = list(raw_input)
    negative_clause_pattern = re.compile(
        r"(?:不做|不要|不进行|不执行|不启动|无需|不需要|跳过|别做|禁止)"
        r"\s*(?:启动|执行|进行|做)?\s*(?P<subjects>[^，,；;。\n]*)",
        re.IGNORECASE,
    )
    for negative_match in negative_clause_pattern.finditer(raw_input):
        subjects = negative_match.group("subjects")
        matched_subtypes = [
            subtype
            for subtype, pattern in _SIMULATION_SUBTYPE_PATTERNS.items()
            if pattern.search(subjects) is not None
        ]
        if not matched_subtypes:
            continue
        negated.update(matched_subtypes)
        for index in range(negative_match.start(), negative_match.end()):
            masked[index] = " "
    clauses = re.split(
        r"[，,；;。\n]+|(?:但是|不过|而是|改为|改做|然后|随后)|\b(?:but|instead|then)\b",
        "".join(masked),
        flags=re.IGNORECASE,
    )
    offset = 0
    for clause in clauses:
        text = clause.strip()
        if not text:
            offset += len(clause) + 1
            continue
        mentioned = [
            (match.start(), subtype)
            for subtype, pattern in _SIMULATION_SUBTYPE_PATTERNS.items()
            if (match := pattern.search(text)) is not None
        ]
        mentioned.sort()
        is_negative = _SIMULATION_NEGATION_PATTERN.search(text) is not None
        if is_negative:
            negated.update(subtype for _position, subtype in mentioned)
        else:
            for position, subtype in mentioned:
                requested.append((offset + position, subtype))
            if not mentioned and _GENERIC_SIMULATION_PATTERN.search(text):
                requested.append((offset, "cfd"))
        offset += len(clause) + 1

    ordered_requested: list[str] = []
    for _position, subtype in sorted(requested):
        if subtype not in ordered_requested:
            ordered_requested.append(subtype)
    # An explicit positive request in another clause wins, for example:
    # "不做结构，但是执行特性线".
    negated.difference_update(ordered_requested)
    return ordered_requested, negated


def _enforce_simulation_directives(plan: Dict[str, Any], user_input: str) -> Dict[str, Any]:
    """Prevent a planner result from contradicting explicit simulation wording."""

    requested, negated = _simulation_subtype_directives(user_input)
    if not requested and not negated:
        return plan

    task_contexts = plan.get("task_contexts") or {}
    task_subtypes = plan.get("task_subtypes") or {}
    task_conditions = plan.get("task_conditions") or {}
    task_parameters = plan.get("task_parameters") or {}
    instances: list[dict[str, Any]] = []
    retained_simulation_subtypes: set[str] = set()

    for task_id in plan.get("tasks") or []:
        task_type = task_base_type(task_id)
        subtype = task_subtypes.get(task_id)
        if task_type == "simulate":
            subtype = subtype or "cfd"
            if subtype in negated:
                continue
            # When the user names analyses explicitly, an unrelated subtype
            # invented by the LLM is outside the request.
            if requested and subtype not in requested:
                continue
            retained_simulation_subtypes.add(subtype)
        instance = {
            "type": task_type,
            "subtype": subtype,
            "context": task_contexts.get(task_id) or user_input,
            "condition": task_conditions.get(task_id),
        }
        if task_id in task_parameters:
            instance["parameters"] = task_parameters[task_id]
        instances.append(instance)

    for subtype in requested:
        if subtype not in retained_simulation_subtypes:
            instances.append(
                {
                    "type": "simulate",
                    "subtype": subtype,
                    "context": user_input,
                    "condition": None,
                }
            )

    thinking = str(plan.get("thinking") or "")
    if negated:
        labels = {
            "cfd": "CFD",
            "structural": "结构强度",
            "characteristic": "特性线",
        }
        excluded = "、".join(labels[subtype] for subtype in sorted(negated))
        thinking = f"{thinking}；已按用户要求排除{excluded}".strip("；")

    return normalize_task_plan(
        {"task_instances": instances, "thinking": thinking},
        user_input,
    )


_NON_SIMULATION_ACTION_PATTERNS = {
    "design": re.compile(
        r"生成\s*(?:\d+|[一二两三四五六七八九十]+)?\s*(?:个|套|组)?\s*"
        r"(?:压气机|叶片)?\s*(?:设计)?\s*(?:方案|候选)|"
        r"(?:重新设计|重新生成|创建新?方案|帮我设计|帮我生成)|"
        r"\b(?:design|generate|create)\b",
        re.IGNORECASE,
    ),
    "evaluate": re.compile(
        r"性能评估|代理模型评估|评估|预测性能|\bevaluat(?:e|ion)\b|\bpredict\b", re.IGNORECASE
    ),
    "visualize": re.compile(r"几何可视化|可视化|三维|3d|\bvisuali[sz]e\b", re.IGNORECASE),
    "optimize": re.compile(r"优化|改进|\boptimi[sz](?:e|ation)\b", re.IGNORECASE),
}


def _enforce_non_simulation_directives(plan: Dict[str, Any], user_input: str) -> Dict[str, Any]:
    """Honor explicit compressor action verbs and their Chinese negated list."""

    raw_input = str(user_input or "")
    masked = list(raw_input)
    negated: set[str] = set()
    negative_clause_pattern = re.compile(
        r"(?:不做|不要|不进行|不执行|不启动|无需|不需要|跳过|别做|禁止)"
        r"\s*(?:启动|执行|进行|做)?\s*(?P<subjects>[^；;。\n]*)",
        re.IGNORECASE,
    )
    for match in negative_clause_pattern.finditer(raw_input):
        subjects = match.group("subjects")
        negated.update(
            action
            for action, pattern in _NON_SIMULATION_ACTION_PATTERNS.items()
            if pattern.search(subjects)
        )
        for index in range(match.start(), match.end()):
            masked[index] = " "
    positive_text = "".join(masked)
    positive = {
        action
        for action, pattern in _NON_SIMULATION_ACTION_PATTERNS.items()
        if pattern.search(positive_text)
    }
    negated.difference_update(positive)
    existing_tasks = list(plan.get("tasks") or [])
    needs_design = "design" in positive and not any(
        task_base_type(task_id) == "design" for task_id in existing_tasks
    )
    simulation_exclusions = _simulation_subtype_directives(raw_input)[1]
    if not negated and not needs_design and not simulation_exclusions:
        return plan

    contexts = plan.get("task_contexts") or {}
    subtypes = plan.get("task_subtypes") or {}
    conditions = plan.get("task_conditions") or {}
    parameters = plan.get("task_parameters") or {}
    instances: list[dict[str, Any]] = []
    if needs_design:
        instances.append(
            {
                "type": "design",
                "subtype": None,
                "context": raw_input,
                "condition": None,
            }
        )
    for task_id in existing_tasks:
        task_type = task_base_type(task_id)
        if task_type in negated:
            continue
        instance = {
            "type": task_type,
            "subtype": subtypes.get(task_id),
            "context": contexts.get(task_id) or raw_input,
            "condition": conditions.get(task_id),
        }
        if task_id in parameters:
            instance["parameters"] = parameters[task_id]
        instances.append(instance)
    thinking = str(plan.get("thinking") or "")
    final_types = [str(instance["type"]) for instance in instances]
    if final_types == ["design", "evaluate"]:
        thinking = "用户需要设计并验证性能：先生成叶片几何，再用代理模型快速预测"
    excluded_labels: list[str] = []
    if negated or simulation_exclusions:
        action_labels = {
            "design": "设计",
            "evaluate": "性能评估",
            "visualize": "几何可视化",
            "optimize": "优化",
        }
        simulation_labels = {
            "cfd": "CFD",
            "structural": "结构强度",
            "characteristic": "特性线",
        }
        excluded_labels.extend(action_labels[action] for action in sorted(negated))
        excluded_labels.extend(
            simulation_labels[subtype] for subtype in sorted(simulation_exclusions)
        )
    if excluded_labels:
        thinking = (
            f"{thinking}；已按用户要求排除" + "、".join(dict.fromkeys(excluded_labels))
        ).strip("；")
    return normalize_task_plan(
        {"task_instances": instances, "thinking": thinking},
        raw_input,
    )


_CONDITION_METRICS = {
    "IsEff2": (
        r"(?:效率|IsEff2|efficiency)",
        "IsEff2",
    ),
    "MassOut": (
        r"(?:流量|flow(?:\s*rate)?)",
        "MassOut",
    ),
    "PressRatio": (
        r"(?:压比|pressure\s*ratio)",
        "PressRatio",
    ),
}


_CONDITION_OPERATOR_RE = (
    r"(不低于|不小于|至少|低于|小于|高于|大于|不高于|不大于|至多|达到|"
    r"not\s+less\s+than|not\s+greater\s+than|at\s+least|at\s+most|"
    r"less\s+than|greater\s+than|below|above|>=|<=|≥|≤|>|<|=)"
)


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    normalized = float(value)
    return normalized if math.isfinite(normalized) else None


def _performance_evidence(state: Dict[str, Any]) -> Dict[int, Dict[str, float]]:
    evidence: Dict[int, Dict[str, float]] = {}
    eval_results = state.get("evaluation_results", {}) or {}
    if isinstance(eval_results, dict):
        for scheme_index, item in enumerate(eval_results.get("predictions") or [], start=1):
            if not isinstance(item, dict):
                continue
            performance = item.get("performance")
            if not isinstance(performance, dict):
                continue
            metrics = evidence.setdefault(scheme_index, {})
            for metric, (_, field) in _CONDITION_METRICS.items():
                value = _finite_float(performance.get(field))
                if value is not None:
                    metrics[metric] = value

    projected = state.get("performance_by_scheme", {}) or {}
    if isinstance(projected, dict):
        for raw_index, item in projected.items():
            if not isinstance(item, dict):
                continue
            try:
                scheme_index = int(raw_index)
            except (TypeError, ValueError):
                continue
            metrics = evidence.setdefault(scheme_index, {})
            for metric in _CONDITION_METRICS:
                value = _finite_float(item.get(metric))
                if value is not None:
                    metrics[metric] = value
    return evidence


def _condition_comparisons(condition: str, state: Dict[str, Any]) -> List[Tuple[str, str, float]]:
    comparisons: List[Tuple[str, str, float]] = []
    for metric, (metric_pattern, _) in _CONDITION_METRICS.items():
        pattern = re.compile(
            rf"{metric_pattern}.{{0,24}}?{_CONDITION_OPERATOR_RE}\s*([+-]?\d+(?:\.\d+)?)",
            re.IGNORECASE,
        )
        for match in pattern.finditer(condition):
            comparisons.append((metric, match.group(1), float(match.group(2))))

    unmet_target = any(
        token in condition.lower()
        for token in ("未达到", "不达标", "不满足", "not meet", "below target", "falls short")
    )
    if not comparisons and unmet_target:
        targets = state.get("performance_targets", {}) or {}
        if isinstance(targets, dict):
            for metric in _CONDITION_METRICS:
                threshold = _finite_float(targets.get(metric))
                if threshold is not None:
                    comparisons.append((metric, ">=", threshold))
    return comparisons


def _compare_condition_value(actual: float, operator: str, threshold: float) -> bool:
    normalized_operator = operator.lower()
    if normalized_operator in {"低于", "小于", "<", "less than", "below"}:
        return actual < threshold
    if normalized_operator in {"高于", "大于", ">", "greater than", "above"}:
        return actual > threshold
    if normalized_operator in {
        "不低于",
        "不小于",
        "至少",
        "达到",
        ">=",
        "≥",
        "not less than",
        "at least",
    }:
        return actual >= threshold
    if normalized_operator in {
        "不高于",
        "不大于",
        "至多",
        "<=",
        "≤",
        "not greater than",
        "at most",
    }:
        return actual <= threshold
    return math.isclose(actual, threshold, rel_tol=1e-9, abs_tol=1e-12)


def evaluate_task_condition(condition: str, state: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate one explicit condition as execute/skip/unknown using numeric evidence."""

    comparisons = _condition_comparisons(condition, state)
    performance = _performance_evidence(state)
    if not comparisons or not performance:
        return {
            "decision": "unknown",
            "reason": "缺少可验证的数值条件或评估证据",
            "evidence": [],
        }

    scheme_match = re.search(r"(?:方案|scheme)\s*(\d+)", condition, re.IGNORECASE)
    selected = [int(scheme_match.group(1))] if scheme_match else []
    if not selected:
        selected = [
            int(value)
            for value in state.get("selected_scheme_indices", []) or []
            if isinstance(value, int) and value in performance
        ]
    scheme_indices = selected or sorted(performance)

    evidence = []
    predicate_values = []
    for metric, operator, threshold in comparisons:
        metric_values = []
        for scheme_index in scheme_indices:
            actual = performance.get(scheme_index, {}).get(metric)
            if actual is None:
                continue
            matched = _compare_condition_value(actual, operator, threshold)
            metric_values.append(matched)
            evidence.append(
                {
                    "scheme_index": scheme_index,
                    "metric": metric,
                    "actual": actual,
                    "operator": operator,
                    "threshold": threshold,
                    "matched": matched,
                }
            )
        if not metric_values:
            return {
                "decision": "unknown",
                "reason": f"缺少 {metric} 的明确数值证据",
                "evidence": evidence,
            }
        predicate_values.append(all(metric_values))

    lowered = condition.lower()
    unmet_target = any(
        token in lowered
        for token in ("未达到", "不达标", "不满足", "not meet", "below target", "falls short")
    )
    if unmet_target or re.search(r"\bunless\b", lowered):
        condition_met = not all(predicate_values)
    elif any(token in lowered for token in (" 或 ", "或者", " or ")):
        condition_met = any(predicate_values)
    else:
        condition_met = all(predicate_values)

    decision = "execute" if condition_met else "skip"
    reason = "条件成立，执行任务" if condition_met else "数值证据表明条件不成立，跳过任务"
    return {"decision": decision, "reason": reason, "evidence": evidence}


def parse_fast_task_sequence(user_input: str) -> Dict[str, Any]:
    user_lower = user_input.lower()

    # 1. 最高优先级：检测"分析评价"请求（所有任务类型通用）
    analysis_patterns = [
        # 主观评价词
        "你觉得",
        "你认为",
        "怎么样",
        "如何",
        "好不好",
        "行不行",
        # 询问评价
        "合格吗",
        "可以吗",
        "满意吗",
        "达标吗",
        "够不够",
        "理想吗",
        "正常吗",
        "准确吗",
        "对吗",
        # 询问差距/对比
        "差多少",
        "差别大吗",
        "相差",
        "对比",
        "相比",
        "接近吗",
        "偏差",
        # 分析请求
        "分析一下",
        "总结一下",
        "解释一下",
        "对比分析",
        # 询问建议
        "有什么建议",
        "应该怎么办",
        "还需要",
        "推荐哪个",
        "选择哪个",
        # 引用结果
        "这个结果",
        "刚才的",
        "上面的",
        "我的方案",
        "这个设计",
        "设计结果",
        "评估结果",
        "优化结果",
        "可视化结果",
        # 各任务类型的分析场景
        "设计参数.*问题",
        "评估.*正常",
        "优化效果",
        "优化前后",
        "还需要优化",
        "继续优化",
    ]

    # 2. 知识询问/闲聊模式
    knowledge_patterns = [
        "什么是",
        "什么叫",
        "怎么理解",
        "如何理解",
        "有哪些步骤",
        "分为哪",
        "包括什么",
        "包含什么",
        "为什么",
        "原理是什么",
        "有什么区别",
        "有什么不同",
        "是如何",
        "如何计算",
        "怎么计算",
        "天气",
        "笑话",
        "等于",
        "请问",
        "请教",
        "想问",
        "想了解",
        "介绍一下",
        "说明一下",
        "讲一下",
    ]

    # 3. 任务执行关键词（必须是明确的执行动词）
    action_patterns = [
        # 设计任务
        "帮我设计",
        "帮我生成",
        "帮我创建",
        "生成一个",
        "创建一个",
        "设计一个",
        "设计叶片",
        "设计压气机",
        "生成叶片",
        # 评估任务
        "帮我评估",
        "帮我计算",
        "评估一下",
        "计算一下",
        "测试一下",
        "对.*进行评估",
        "评估方案",
        # 可视化任务
        "帮我画",
        "画出来",
        "可视化",
        "展示3d",
        "画个",
        "对.*进行可视化",
        "看一下叶片",
        # 优化任务
        "帮我优化",
        "优化一下",
        "对.*进行优化",
        "优化到",
    ]

    # 检测各模式
    is_analysis_request = any(re.search(pattern, user_lower) for pattern in analysis_patterns)
    is_knowledge_query = any(re.search(pattern, user_lower) for pattern in knowledge_patterns)
    is_action_request = any(re.search(pattern, user_lower) for pattern in action_patterns)

    # 特殊检测：结合上下文的分析请求模式（正则匹配）
    analysis_regex_patterns = [
        r"方案\d*.*怎么样",
        r"方案\d*.*如何",
        r"方案\d*.*合格",
        r"结果.*怎么样",
        r"效果.*如何",
        r".*差.*多少",
        r"和目标.*比",
    ]
    is_regex_analysis = any(re.search(p, user_lower) for p in analysis_regex_patterns)

    # 优先级：分析评价 > 知识询问 > 任务执行
    if (is_analysis_request or is_regex_analysis) and not is_action_request:
        print(f"[TaskPlanner] 检测到分析评价请求，返回chat任务")
        return normalize_task_plan(
            {
                "tasks": ["chat"],
                "task_contexts": {"chat": user_input},
                "thinking": "Fallback: 分析评价类请求",
            },
            user_input,
        )

    if is_knowledge_query and not is_action_request:
        print(f"[TaskPlanner] 检测到知识询问/闲聊，返回chat任务")
        return normalize_task_plan(
            {
                "tasks": ["chat"],
                "task_contexts": {"chat": user_input},
                "thinking": "Fallback: 知识询问/闲聊",
            },
            user_input,
        )

    # ==================== 增强 Fallback 关键词引擎 ====================
    # 任务检测规则表：(任务类型, 关键词列表)
    TASK_KEYWORDS = [
        (
            "design",
            [
                "帮我设计",
                "生成设计",
                "创建",
                "设计一个",
                "设计一台",
                "设计压气机",
                "生成一个",
                "design",
                "generate",
            ],
        ),
        (
            "evaluate",
            [
                "评估",
                "计算性能",
                "测试性能",
                "评估一下",
                "性能评估",
                "预测性能",
                "evaluate",
                "predict",
            ],
        ),
        (
            "visualize",
            [
                "画",
                "可视化",
                "3d",
                "展示",
                "几何可视化",
                "看看叶片",
                "展示叶片",
                "visualize",
                "show blade",
            ],
        ),
        ("optimize", ["优化", "改进", "提升", "提高", "改善", "optimize", "improve"]),
        (
            "simulate",
            [
                "仿真",
                "cfd",
                "求解",
                "网格",
                "流场",
                "数值模拟",
                "高保真",
                "simulate",
                "solver",
                "结构强度",
                "结构校核",
                "应力",
                "变形",
                "structural",
                "strength",
            ],
        ),
        (
            "chat",
            [
                "最后讨论",
                "最后总结",
                "最后分析",
                "总结一下",
                "讨论一下",
                "知识问答",
                "then discuss",
                "finally discuss",
                "finally summarize",
            ],
        ),
    ]

    keyword_map = dict(TASK_KEYWORDS)
    cfd_tokens = ("cfd", "流场", "流动", "气动", "fluid")
    structural_tokens = ("结构强度", "结构校核", "应力", "变形", "structural", "strength")
    characteristic_tokens = (
        *_CHARACTERISTIC_LINE_TOKENS,
        *_CHARACTERISTIC_MAP_TOKENS,
        "characteristic",
    )
    generic_simulation_tokens = (
        "仿真",
        "求解",
        "网格",
        "数值模拟",
        "高保真",
        "simulate",
        "solver",
    )

    # 先按动作边界切片，再生成实例；不能先按 task type 聚合，否则会吞掉重复任务。
    segments = re.split(
        r"[，,；;。]+\s*(?:然后|接着|再|之后|并且|同时|以及|还要|还需要|顺便)?\s*"
        r"|(?=若[^，,；;。]*?则)"
        r"|(?=\bif\b[^,;.]*?\bthen\b)"
        r"|(?=(?:然后|接着|再|之后|并且|同时|以及|最后))"
        r"|(?=\b(?:then|next|afterwards|finally)\b)",
        user_input,
        flags=re.IGNORECASE,
    )
    segments = [segment.strip() for segment in segments if segment.strip()]

    def first_position(text: str, tokens) -> int | None:
        positions = [text.find(token) for token in tokens if token in text]
        return min(positions) if positions else None

    fallback_instances = []
    pending_context_segments: list[str] = []
    last_segment_instance_indices: list[int] = []
    for segment in segments:
        segment_lower = segment.lower()
        detected = []
        for task_order, (task_type, keywords) in enumerate(TASK_KEYWORDS):
            if task_type == "simulate":
                continue
            position = first_position(segment_lower, keywords)
            if position is not None:
                detected.append((position, task_order, task_type, None))

        cfd_position = first_position(segment_lower, cfd_tokens)
        structural_position = first_position(segment_lower, structural_tokens)
        characteristic_position = first_position(segment_lower, characteristic_tokens)
        generic_position = first_position(segment_lower, generic_simulation_tokens)
        simulation_order = list(keyword_map).index("simulate")
        if characteristic_position is not None:
            detected.append(
                (
                    characteristic_position,
                    simulation_order,
                    "simulate",
                    "characteristic",
                )
            )
        else:
            if cfd_position is not None:
                detected.append((cfd_position, simulation_order, "simulate", "cfd"))
            if structural_position is not None:
                detected.append((structural_position, simulation_order, "simulate", "structural"))
            if (
                cfd_position is None
                and structural_position is None
                and generic_position is not None
            ):
                detected.append((generic_position, simulation_order, "simulate", "cfd"))

        # Commas commonly separate an action from its parameters, for example
        # "设计压气机，三个方案，流量0.88，效率0.75，压比4.68".  Such
        # parameter-only clauses belong to the preceding action and must not be
        # discarded merely because they do not repeat the action keyword.
        if not detected:
            if last_segment_instance_indices:
                for instance_index in last_segment_instance_indices:
                    instance = fallback_instances[instance_index]
                    combined = f"{instance['context']}，{segment}"
                    instance["context"] = combined
                    if not instance.get("condition"):
                        instance["condition"] = _extract_explicit_legacy_condition(combined) or None
            else:
                pending_context_segments.append(segment)
            continue

        effective_segment = "，".join([*pending_context_segments, segment])
        pending_context_segments.clear()

        condition = _extract_explicit_legacy_condition(effective_segment) or None
        first_instance_index = len(fallback_instances)
        for _position, _order, task_type, subtype in sorted(detected):
            fallback_instances.append(
                {
                    "type": task_type,
                    "subtype": subtype,
                    "context": effective_segment,
                    "condition": condition,
                }
            )
        last_segment_instance_indices = list(range(first_instance_index, len(fallback_instances)))

    # 参数敏感性分析检测：如果用户提到"影响/敏感性/impact/investigate"但没有 design 任务，强制加入
    sensitivity_kws = [
        "影响",
        "敏感性",
        "参数扫描",
        "impact",
        "influence",
        "effect",
        "sensitivity",
        "investigate",
        "parametric",
        "sweep",
    ]
    is_sensitivity = any(kw in user_lower for kw in sensitivity_kws)
    if is_sensitivity and not any(instance["type"] == "design" for instance in fallback_instances):
        fallback_instances.insert(
            0,
            {
                "type": "design",
                "subtype": None,
                "context": user_input,
                "condition": None,
            },
        )
        # 如果有 chat，移除它（设计专家的扫描模式会处理一切）
        fallback_instances = [
            instance for instance in fallback_instances if instance["type"] != "chat"
        ]

    if not fallback_instances:
        fallback_instances = [
            {
                "type": "chat",
                "subtype": None,
                "context": user_input,
                "condition": None,
            }
        ]

    tasks = [instance["type"] for instance in fallback_instances]

    # ==================== 生成有意义的规划理由 ====================
    if len(tasks) == 1:
        thinking_map = {
            "design": "用户请求叶片设计，将调用条件扩散模型生成满足目标性能的几何参数",
            "evaluate": "用户请求性能评估，将使用ViT代理模型快速预测气动性能",
            "visualize": "用户请求几何可视化，将生成叶片三维渲染图",
            "optimize": "用户请求设计优化，将启动LLM驱动的进化优化引擎",
            "simulate": "用户请求CFD仿真，将执行网格生成→求解→后处理全流程",
            "chat": "用户进行知识咨询",
        }
        thinking = thinking_map.get(tasks[0], "Fallback: 关键词匹配")
    elif set(tasks) == {"design", "evaluate"}:
        thinking = "用户需要设计并验证性能：先生成叶片几何，再用代理模型快速预测"
    elif set(tasks) == {"design", "evaluate", "visualize"}:
        thinking = "用户需要完整的设计流程：几何生成 → 性能预测 → 三维可视化"
    elif "optimize" in tasks:
        thinking = "用户需要设计优化闭环：几何生成 → 性能评估 → 迭代优化"
    elif "simulate" in tasks:
        thinking = "用户需要高保真数值验证：几何设计 → CFD仿真求解"
    else:
        thinking = "多任务协作流程：" + " → ".join(tasks)

    normalized = normalize_task_plan(
        {
            "task_instances": fallback_instances,
            "thinking": thinking,
        },
        user_input,
    )
    normalized = _enforce_simulation_directives(normalized, user_input)
    return _enforce_non_simulation_directives(normalized, user_input)
