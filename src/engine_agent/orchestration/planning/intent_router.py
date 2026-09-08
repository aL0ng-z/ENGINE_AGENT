"""意图路由：解析一个共享对话 turn 的部件数据范围（PLAN.md Phase 4）。

从 ``agents/component_expert.resolve_component_intent`` 原样下移；不改正则、
默认值或匹配优先级。``is_b2b_postprocess_request`` 作为可选依赖注入，避免
orchestration 静态依赖工程 postprocess；旧入口仍直接导入工程实现。
"""

from __future__ import annotations
from engine_agent.orchestration.parsing.b2b import is_b2b_postprocess_request
from engine_agent.orchestration.parsing.common import negates
from engine_agent.orchestration.planning.cross_component import ordered_explicit_components
from engine_agent.orchestration.planning.performance import (
    detect_overall_action as _detect_overall_action_impl,
)


import re
from collections.abc import Callable, Mapping
from typing import Any

from engine_agent.orchestration.domain.intent import (
    COMPONENT_INTENT_PATTERNS,
    KNOWN_COMPONENT_IDS,
)


def resolve_component_intent(
    text: str,
    *,
    workspace_component_id: str = "compressor",
    previous_component_id: str | None = None,
    previous_state: Mapping[str, Any] | None = None,
    is_b2b_postprocess_request: Callable[[str], bool] | None = None,
) -> str:
    """Resolve the data scope of one shared-chat turn.

    不决定哪个 chat agent 应回答；显式领域词优先，省略部件承接最近范围，
    手动切换工作区为领域中性请求提供提示。
    """

    normalized = str(text or "").strip().casefold()
    workspace = str(workspace_component_id or "").strip().lower()
    previous = str(previous_component_id or "").strip().lower()
    if workspace not in KNOWN_COMPONENT_IDS:
        workspace = "compressor"
    if previous not in KNOWN_COMPONENT_IDS:
        previous = workspace

    # A short answer to an outstanding question belongs to the agent that asked
    # it, even if the right-hand workspace selector was changed meanwhile.
    if isinstance(previous_state, Mapping) and previous_state.get("waiting_for_user"):
        if not any(
            re.search(pattern, normalized, re.IGNORECASE)
            for patterns in COMPONENT_INTENT_PATTERNS.values()
            for pattern in patterns
        ):
            return previous

    if is_b2b_postprocess_request is not None and is_b2b_postprocess_request(normalized):
        mentions_compressor = bool(re.search(r"压气机|压缩机|compressor", normalized, re.I))
        mentions_turbine = bool(re.search(r"涡轮|透平|turbine", normalized, re.I))
        mentions_combustion = bool(
            re.search(r"燃烧室|燃烧器|combustor|combustion chamber", normalized, re.I)
        )
        if mentions_combustion and not mentions_compressor and not mentions_turbine:
            return "combustion"
        if mentions_compressor and not mentions_turbine:
            return "compressor"
        if mentions_turbine and not mentions_compressor:
            return "turbine"
        if workspace in {"compressor", "turbine"}:
            return workspace
        if previous in {"compressor", "turbine"}:
            return previous

    matched: dict[str, int] = {}
    for component, patterns in COMPONENT_INTENT_PATTERNS.items():
        matched[component] = sum(
            1 for pattern in patterns if re.search(pattern, normalized, re.IGNORECASE)
        )
    explicit_components = {
        component for component in ("compressor", "turbine", "combustion") if matched[component]
    }
    overall_result_metric_query = bool(
        re.search(
            r"总体方案|整机方案|推力误差|推力偏差|实际推力|双目标误差|"
            r"综合排序|总体排名|\bsfc\b|耗油率",
            normalized,
        )
    )
    explicit_component_operation = bool(
        re.search(
            r"设计\s*(?:[一二两三四五六七八九十\d]+\s*(?:个|套|组|台)?)?\s*"
            r"(?:压气机|压缩机|涡轮|透平|燃烧室|燃烧器)|"
            r"(?:生成|重新设计|优化|仿真|求解|可视化|结构|特性线|特性图)"
            r".{0,12}(?:压气机|压缩机|涡轮|透平|燃烧室|燃烧器)|"
            r"(?:压气机|压缩机|涡轮|透平|燃烧室|燃烧器).{0,12}"
            r"(?:生成|优化|仿真|求解|可视化|结构|特性线|特性图|cfd)",
            normalized,
        )
    )
    explicit_overall_operation = bool(
        re.search(
            r"从总体(?:开始)?\s*(?:生成|设计|创建)|"
            r"(?:生成|设计|创建).{0,10}(?:总体|整机)(?:方案|设计)|"
            r"(?:总体|整机)(?:方案)?\s*(?:生成|设计|创建)|"
            r"设计.{0,6}(?:一台|一个|整台)?航空发动机",
            normalized,
        )
    )
    if explicit_overall_operation:
        return "performance"
    if overall_result_metric_query and not explicit_component_operation:
        return "performance"
    if len(explicit_components) > 1:
        return "performance"
    if len(explicit_components) == 1:
        return next(iter(explicit_components))
    if matched["performance"]:
        return "performance"

    # A manual selector change is intentional.  Otherwise retain conversational
    # continuity for pronouns such as “这个方案” and “它的性能”.
    if workspace != previous:
        return workspace
    return previous


__all__ = ["resolve_component_intent"]


def is_explicit_component_execution_request(text: str) -> bool:
    """Recognize commands that create or control engineering work.

    Result questions such as ``方案2的CFD结果`` deliberately do not match.
    """

    normalized = str(text or "").strip().casefold()
    if not normalized:
        return False
    if is_b2b_postprocess_request(normalized):
        return True
    operation_nouns = (
        r"仿真|模拟|求解|cfd|fluent|numeca|cfx|结构(?:强度)?(?:分析)?|应力分析|"
        r"特性线|特性图|characteristic|performance\s+map|优化|optimization|optimize"
    )
    if re.search(operation_nouns, normalized) and not negates(normalized, operation_nouns):
        result_question = bool(
            re.search(
                r"结果|性能|数据|参数|误差|状态|进度|完成(?:了|没有|吗)?|"
                r"是多少|怎么样|如何|哪个|比较|对比|列出|读取|已有|上次|刚才|"
                r"results?|performance|status|progress|compare|read|existing",
                normalized,
            )
        )
        command = bool(
            re.search(
                r"执行|进行|启动|开始|提交|运行|跑|做|计算|求解|分析|"
                r"请.{0,8}(?:仿真|优化|求解|分析)|帮我.{0,8}(?:仿真|优化|求解|分析)|"
                r"(?:仿真|优化|求解|结构分析|特性线)\s*(?:方案\s*)?\d+|"
                r"run|start|launch|execute|simulate|solve",
                normalized,
            )
        )
        if command or not result_question:
            return True

    visualization_nouns = r"几何|可视化|三维|3d|结构图|示意图|图片|visual"
    if re.search(visualization_nouns, normalized) and not negates(normalized, visualization_nouns):
        if re.search(
            r"显示|展示|生成|打开|加载|绘制|渲染|预览|做|进行|执行|"
            r"对.{0,12}(?:几何|可视化|三维)|show|display|render|visualize",
            normalized,
        ):
            return True

    if re.search(
        r"生成|创建|重新设计|重新生成|再设计|再生成|再来一批|换一批|"
        r"(?:请|帮我|为我|给我|我要|我想|开始|进行|执行|按照|根据).{0,24}设计|"
        r"(?:给我|需要|要求|想要|要|做)\s*(?:一|两|二|三|四|五|六|七|八|九|十|\d+)\s*(?:个|套).{0,8}(?:设计)?方案|"
        r"设计\s*(?:一个|一套|一批|若干|几个|多个|\d+\s*个|压气机|涡轮|燃烧室|总体|整机)|"
        r"generate|create|redesign|design\s+(?:an?|the|\d+)",
        normalized,
    ) and not negates(normalized, r"设计|生成|创建|design|generate|create|redesign"):
        return True

    if re.search(r"评估|evaluate|重新预测|re-?predict", normalized) and not negates(
        normalized, r"评估|evaluate|预测|predict"
    ):
        return bool(
            re.search(
                r"执行|进行|开始|重新|请|帮我|对\s*方案\s*\d+|" r"evaluate|re-?predict",
                normalized,
            )
            and not re.search(r"是多少|怎么样|结果|表格|列出|哪个|比较|对比", normalized)
        )
    return False


def is_explicit_whole_engine_workflow(text: str) -> bool:
    """Recognize a cross-component workflow that must use the canonical pipeline."""

    normalized = text.casefold()
    if not re.search(
        r"总体|整机|航空发动机|发动机总体|whole[ -]?engine|overall engine",
        normalized,
    ):
        return False
    component_mentions = sum(
        bool(re.search(pattern, normalized, re.IGNORECASE))
        for pattern in (
            r"压气机|压缩机|compressor",
            r"燃烧室|燃烧器|combustor|combustion chamber",
            r"涡轮|透平|turbine",
        )
    )
    if component_mentions < 2:
        return False
    return bool(
        re.search(
            r"从总体开始|根据总体|总体结果|依次|连续执行|完整任务|完整流程|"
            r"全流程|串联|最后.{0,12}整机|"
            r"from overall|based on the overall|in sequence|continuously|"
            r"end[ -]?to[ -]?end|coupled",
            normalized,
        )
        and re.search(
            r"设计|生成|仿真|模拟|求解|几何|可视化|后处理|"
            r"design|generate|simulate|solve|geometry|visual|postprocess",
            normalized,
        )
    )


def is_explicit_multi_component_workflow(text: str) -> bool:
    """Recognize an engineering command spanning multiple named components."""

    components = [
        component for component in ordered_explicit_components(text) if component != "performance"
    ]
    return len(components) >= 2 and is_explicit_component_execution_request(text)


def detect_overall_action(text: str, component_state: Mapping[str, Any] | None = None) -> str:
    """Resolve one safe overall-workspace action (delegates to orchestration)."""

    return _detect_overall_action_impl(
        text,
        component_state,
        is_explicit_whole_engine_workflow=is_explicit_whole_engine_workflow,
        is_explicit_multi_component_workflow=is_explicit_multi_component_workflow,
    )
