"""涡轮任务计划（PLAN.md Phase 7，从 component_expert 原样下移）。

``turbine_task_plan`` 构建确定性、否定感知的涡轮任务序列；只读查询、停止、
状态、b2b 后处理、特性线等分支按原优先级保留。
"""

from __future__ import annotations

import re

from engine_agent.engineering.turbomachinery_postprocess import is_b2b_postprocess_request
from engine_agent.orchestration.parsing.common import negates
from engine_agent.orchestration.parsing.quantities import requested_turbine_scheme_index


def turbine_task_plan(text: str) -> list[str]:
    """Build a deterministic, negation-aware turbine task sequence."""

    normalized = text.casefold()
    if (
        requested_turbine_scheme_index(text) is not None
        and re.search(r"选择|选中|切换|使用|采用|select|use", normalized)
        and not re.search(
            r"设计点|仿真|模拟|求解|cfd|numeca|cfx|评估|优化|几何|可视化|结构|特性线",
            normalized,
        )
    ):
        return ["report"]
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return ["stop"]
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return ["status"]
    if is_b2b_postprocess_request(text):
        return ["postprocess"]
    if re.search(r"特性线|特性图|characteristic|\bmap\b", normalized) and not negates(
        normalized, r"特性线|特性图|characteristic|\bmap\b"
    ):
        return ["characteristic"]

    report_query = bool(
        re.search(
            r"设计参数|66\s*维参数|实际性能|最终性能|性能结果|"
            r"预测性能|各个设计|各方案|全部方案|所有方案|表格|"
            r"(?:这个|该|当前|刚才|第.{0,4}个)?方案.{0,8}性能.{0,8}(?:多少|结果|怎么样)|"
            r"actual performance|final performance|design parameters?",
            normalized,
        )
    )
    positions: list[tuple[int, str]] = []

    def add(action: str, pattern: str, *, negated_by: str | None = None) -> None:
        if negated_by and negates(normalized, negated_by):
            return
        match = re.search(pattern, normalized)
        if match is not None:
            positions.append((match.start(), action))

    add("design", r"设计|生成|design|generate", negated_by=r"设计|生成(?:新)?方案|design")
    add("evaluate", r"评估|性能评估|重新预测|单独预测|evaluate|re-?predict")
    add("optimize", r"优化|optimization|optimize", negated_by=r"优化|optimization|optimize")
    add(
        "visualize",
        r"几何|可视化|预览|三维|3d|visual|展示.{0,6}(?:几何|三维|模型|叶片|叶型)",
    )
    add(
        "simulate",
        r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx",
        negated_by=r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx",
    )
    add(
        "structural",
        r"结构|强度|应力|structural|stress",
        negated_by=r"结构(?:分析)?|强度(?:分析)?|应力(?:分析)?|structural|stress",
    )

    planned_actions = {item for _, item in positions}
    if "simulate" in planned_actions and "design" in planned_actions:
        explicit_design = bool(
            re.search(
                r"重新设计|生成.{0,8}方案|" r"设计(?:一个|新的|涡轮|当前|第?\s*\d+个).{0,8}方案",
                normalized,
            )
        )
        if not explicit_design:
            positions = [(position, item) for position, item in positions if item != "design"]
    if "visualize" in planned_actions and "design" in planned_actions:
        explicit_design = bool(
            re.search(
                r"重新设计|设计.{0,6}(?:涡轮|方案|叶型)|生成.{0,8}(?:设计)?方案",
                normalized,
            )
        )
        if not explicit_design:
            positions = [(position, item) for position, item in positions if item != "design"]
    if "structural" in planned_actions and re.search(
        r"(?:刚才|已有|当前|上述|上次)?.{0,8}仿真(?:结果|任务)", normalized
    ):
        positions = [(position, item) for position, item in positions if item != "simulate"]

    if report_query and not any(action in {"evaluate", "simulate"} for _, action in positions):
        explicit_redesign = bool(
            re.search(
                r"重新设计|生成.{0,8}方案|" r"设计(?:一个|新的|涡轮|当前|第?\s*\d+个).{0,8}方案",
                normalized,
            )
        )
        if explicit_redesign and any(action == "design" for _, action in positions):
            # “生成方案并展示其预测性能/参数”描述的是设计输出，不是对
            # 尚不存在的历史结果发起只读查询。
            pass
        else:
            positions = [(position, item) for position, item in positions if item != "design"]
            positions.append((0, "report"))
    if not positions and re.search(r"方案|目标", normalized):
        positions.append((0, "design"))
    positions.sort(key=lambda item: item[0])
    result: list[str] = []
    for _, action in positions:
        if action not in result:
            result.append(action)
    if (
        "design" in result
        and any(action in result for action in ("visualize", "simulate", "structural"))
        and "evaluate" not in result
    ):
        result.insert(result.index("design") + 1, "evaluate")
    return result or ["chat"]


__all__ = ["turbine_task_plan"]
