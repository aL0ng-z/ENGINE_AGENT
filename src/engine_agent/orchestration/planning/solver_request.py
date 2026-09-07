"""求解器/优化请求解析（PLAN.md Phase 6B，从 component_expert 原样下移）。"""

from __future__ import annotations

import re
from typing import Any

from engine_agent.orchestration.parsing.common import NUMBER, parse_small_positive_integer


def requested_solver_iterations(text: str, *, default: int) -> int:
    """Read an explicit design-point iteration limit from user text."""

    patterns = (
        r"(?:最多|最大|上限|只跑|只算|运行|求解|仿真|迭代)\s*"
        r"(?P<count>\d{1,4})\s*(?:轮|步|次|个迭代|迭代)",
        r"(?P<count>\d{1,4})\s*(?:轮|步|次|个迭代|迭代)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue
        value = int(match.group("count"))
        if 1 <= value <= 10000:
            return value
    return default


def requested_solver_cores(text: str, *, default: int) -> int:
    """Read an explicit solver core count from user text."""

    patterns = (
        r"(?:使用|用|采用)?\s*(?P<count>\d{1,3})\s*(?:核|个核|cores?)",
        r"(?:核数|核心数)\s*(?:为|是|=|：|:)?\s*(?P<count>\d{1,3})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue
        value = int(match.group("count"))
        if 1 <= value <= 256:
            return value
    return default


def requested_optimization_tolerance(text: str) -> float | None:
    """Read a relative component-target error tolerance from whole-engine text."""

    patterns = (
        rf"(?:与总体目标|总体目标|目标)?(?:相对)?误差\s*(?:要求|控制|保持|需|要)?"
        rf"\s*(?:在|为|小于|不超过|低于|≤|<=)?\s*(?P<value>{NUMBER})\s*%",
        rf"(?P<value>{NUMBER})\s*%\s*(?:以内|以下|之内).{{0,8}}(?:误差|目标)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue
        value = float(match.group("value").replace(",", "")) / 100.0
        if 0.0 < value <= 1.0:
            return value
    return None


def requested_optimization_population(text: str, *, default: int = 50) -> int:
    match = re.search(
        r"(?:优化)?种群(?:规模|数量|数)?\s*(?:为|是|=|：|:)?\s*(?P<count>\d{1,4})",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return default
    value = int(match.group("count"))
    return value if 4 <= value <= 1000 else default


def requested_optimization_generations(text: str, *, default: int = 100) -> int:
    patterns = (
        r"(?:优化|迭代优化)\s*(?P<count>\d{1,4})\s*(?:轮|代|次|步)",
        r"(?P<count>\d{1,4})\s*(?:轮|代|次|步)\s*(?:优化|优化迭代)",
        r"优化(?:轮数|代数|迭代数)\s*(?:为|是|=|：|:)?\s*(?P<count>\d{1,4})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue
        value = int(match.group("count"))
        if 1 <= value <= 1000:
            return value
    return default


def turbine_optimization_options(text: str) -> dict[str, Any]:
    """Parse explicit turbine optimizer settings without relying on an LLM."""

    normalized = text.casefold()
    algorithm_patterns = (
        ("pattern_search", r"pattern[ _-]?search|模式搜索"),
        ("nelder_mead", r"nelder[ _-]?mead|单纯形"),
        ("cmaes", r"cma[ _-]?es|协方差矩阵"),
        ("isres", r"(?<![a-z0-9])isres(?![a-z0-9])"),
        ("g3pcx", r"(?<![a-z0-9])g3pcx(?![a-z0-9])"),
        ("sres", r"(?<![a-z0-9])sres(?![a-z0-9])"),
        ("pso", r"(?<![a-z0-9])pso(?![a-z0-9])|粒子群"),
        ("ga", r"(?<![a-z0-9])ga(?![a-z0-9])|遗传算法"),
        ("de", r"(?<![a-z0-9])de(?![a-z0-9])|差分进化"),
        ("es", r"(?<![a-z0-9])es(?![a-z0-9])|进化策略"),
    )
    options: dict[str, Any] = {
        "algorithm": next(
            (
                algorithm
                for algorithm, pattern in algorithm_patterns
                if re.search(pattern, normalized, re.IGNORECASE)
            ),
            "pso",
        ),
        "population_size": 40,
        "generations": 30,
    }
    count_token = r"(?P<count>\d{1,4}|[一二两三四五六七八九十]{1,3})"
    population_patterns = (
        rf"(?:种群(?:大小|规模)?|population(?:\s+size)?)\s*(?:为|是|=|:|：)?\s*{count_token}",
        rf"{count_token}\s*(?:个)?(?:个体|种群)",
    )
    generation_patterns = (
        rf"(?:迭代(?:次数|代数)?|代数|generations?)\s*(?:为|是|=|:|：)?\s*{count_token}",
        rf"{count_token}\s*(?:代|轮|次迭代|generations?)",
    )
    for field, patterns in (
        ("population_size", population_patterns),
        ("generations", generation_patterns),
    ):
        for pattern in patterns:
            match = re.search(pattern, normalized, re.IGNORECASE)
            if match is None:
                continue
            value = parse_small_positive_integer(match.group("count"))
            if value is not None:
                options[field] = value
            break
    return options


DEEP_COMPONENT_ACTIONS = {
    "performance": frozenset(
        {
            "design",
            "report",
            "integrated",
            "visualize",
            "status",
            "stop",
            "optimize",
            "simulate",
            "chat",
        }
    ),
    "turbine": frozenset(
        {
            "design",
            "evaluate",
            "report",
            "optimize",
            "visualize",
            "simulate",
            "characteristic",
            "structural",
            "postprocess",
            "status",
            "stop",
            "chat",
        }
    ),
    "combustion": frozenset(
        {
            "design",
            "report",
            "visualize",
            "simulate",
            "postprocess",
            "status",
            "stop",
            "chat",
        }
    ),
}

DEEP_COMPONENT_CAPABILITIES = {
    "performance": (
        "总体：design=生成并计算总体多方案；report=读取已有结果；"
        "integrated=总体到三个部件的串联流程；visualize=装配整机几何；"
        "status/stop=状态或停止；optimize/simulate=说明当前能力边界。"
    ),
    "turbine": (
        "涡轮：design=生成方案；evaluate=代理模型评估；report=读取已有结果；"
        "optimize=优化；visualize=几何；simulate=设计点CFD；"
        "characteristic=特性线；structural=结构强度；postprocess=读取已有结果后处理；"
        "status/stop=状态或停止。"
    ),
    "combustion": (
        "燃烧室：design=生成方案；report=读取已有参数或性能；"
        "visualize=几何；simulate=固定工况Fluent；postprocess=读取已有Fluent流场图；"
        "status/stop=状态或停止。"
    ),
}


__all__ = [
    "requested_optimization_generations",
    "requested_optimization_population",
    "requested_optimization_tolerance",
    "requested_solver_cores",
    "requested_solver_iterations",
    "DEEP_COMPONENT_ACTIONS",
    "DEEP_COMPONENT_CAPABILITIES",
    "turbine_optimization_options",
]
