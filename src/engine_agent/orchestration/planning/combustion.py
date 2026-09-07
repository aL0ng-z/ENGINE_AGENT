"""燃烧室任务计划（PLAN.md Phase 7，从 component_expert 原样下移）。

``combustion_task_plan`` 构建确定性燃烧室任务序列；只读后续查询（report）、
停止、状态、云图后处理等分支按原优先级保留。``combustion_field_image_request``
经参数注入（纯解析函数位于 langgraph adapter），避免 planning 反向依赖 adapter。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from engine_agent.orchestration.parsing.common import negates


def combustion_task_plan(
    text: str,
    component_state: Mapping[str, Any] | None = None,
    *,
    combustion_field_image_request: Callable[[str], dict[str, str] | None],
) -> list[str]:
    """Build a deterministic combustor plan with read-only follow-up semantics."""

    normalized = text.casefold()
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return ["stop"]
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return ["status"]
    if combustion_field_image_request(text):
        return ["postprocess"]

    report_pattern = (
        r"设计参数|几何参数|参数(?:是多少|呢|列表|明细|详情)?|"
        r"实际性能|最终性能|性能结果|性能(?:是多少|呢|怎么样)|"
        r"燃烧效率|总压损失|温升|(?:空气|燃料|出口|质量)?流量|"
        r"(?:可以|能|可)?(?:看|查看|展示|输出).{0,8}(?:哪些|什么)?(?:流场)?变量|"
        r"(?:哪些|什么)(?:流场)?变量(?:可以|能|可)?.{0,6}(?:看|查看|展示|输出)|"
        r"可视化变量|云图变量|available variables?|what variables|"
        r"几(?:个|套|组)方案|多少(?:个|套|组)?方案|方案(?:数量|数)|"
        r"(?:选择|选中|切换|使用|采用).{0,8}方案|"
        r"方案.{0,8}(?:选择|选中|切换|使用|采用)|"
        r"区别|差异|对比|比较|which scheme|how many schemes|"
        r"design parameters?|actual performance|final performance|compare"
    )
    report_match = re.search(report_pattern, normalized, re.IGNORECASE)
    report_query = report_match is not None
    performance_report = bool(
        re.search(
            r"实际性能|最终性能|性能结果|性能(?:是多少|呢|怎么样)|"
            r"燃烧效率|总压损失|温升|(?:空气|燃料|出口|质量)?流量|"
            r"actual performance|final performance",
            normalized,
            re.IGNORECASE,
        )
    )
    selection_report = bool(
        re.search(
            r"(?:选择|选中|切换|使用|采用).{0,8}方案|" r"方案.{0,8}(?:选择|选中|切换|使用|采用)",
            normalized,
            re.IGNORECASE,
        )
    )
    explicit_design = bool(
        re.search(
            r"(?:生成|创建|给出|给我|提供|再生成|再给|再来|设计)"
            r".{0,18}?(?:燃烧室)?(?:候选|设计)?方案|"
            r"(?:生成|创建|设计)\s*(?:一个|一套|若干|几个|多(?:个|套))?\s*燃烧室",
            normalized,
            re.IGNORECASE,
        )
    ) and not bool(re.search(r"设计参数", normalized))
    visualize_match = re.search(
        r"几何|可视化|预览|三维|3d|visual|展示.{0,8}(?:几何|三维|模型|结构)",
        normalized,
        re.IGNORECASE,
    )
    simulate_match = re.search(
        r"全流程|仿真|模拟|求解|cfd|fluent",
        normalized,
        re.IGNORECASE,
    )
    if simulate_match is not None and negates(normalized, r"全流程|仿真|模拟|求解|cfd|fluent"):
        simulate_match = None

    positions: list[tuple[int, str]] = []
    if explicit_design:
        match = re.search(r"生成|创建|给出|给我|提供|再生成|再给|再来|设计", normalized)
        positions.append((match.start() if match is not None else 0, "design"))
    if report_query:
        report_position = report_match.start() if report_match is not None else 0
        if selection_report:
            report_position = -1
        elif simulate_match is not None and performance_report:
            report_position = len(normalized) + 1
        positions.append((report_position, "report"))
    if visualize_match is not None:
        positions.append((visualize_match.start(), "visualize"))
    if simulate_match is not None:
        positions.append((simulate_match.start(), "simulate"))
    if re.search(r"评估|evaluate", normalized, re.IGNORECASE) and not positions:
        return ["report"]
    if not positions:
        return (
            ["report"]
            if (component_state or {}).get("candidates")
            and re.search(r"方案|这个|当前|它|这些", normalized)
            else ["chat"]
        )
    positions.sort(key=lambda item: item[0])
    result: list[str] = []
    for _, action in positions:
        if action not in result:
            result.append(action)
    if "design" in result:
        result = ["design", *(item for item in result if item != "design")]
    return result


__all__ = ["combustion_task_plan"]
