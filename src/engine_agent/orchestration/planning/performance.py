"""总体工作区动作检测（PLAN.md Phase 4，从 component_expert 原样下移）。

不改变正则、匹配顺序或返回值。依赖的跨部件检测函数
（``is_explicit_whole_engine_workflow``/``is_explicit_multi_component_workflow``）
留待 Phase 6 提取，本阶段由旧位置传入。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from engine_agent.orchestration.parsing.common import negates, is_rp3_lhv
from engine_agent.orchestration.parsing.quantities import overall_validation_error
from engine_agent.orchestration.parsing.quantities import requested_overall_candidate_count
from engine_agent.orchestration.parsing.quantities import (
    implicit_overall_target_update,
    overall_has_result_request,
    overall_target_updates,
)


def detect_overall_action(
    text: str,
    component_state: Mapping[str, Any] | None = None,
    *,
    is_explicit_whole_engine_workflow: Callable[[str], bool] | None = None,
    is_explicit_multi_component_workflow: Callable[[str], bool] | None = None,
) -> str:
    """Resolve one safe overall-workspace action with negation and context."""

    normalized = text.casefold()
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return "stop"
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return "status"
    if is_explicit_whole_engine_workflow is not None and is_explicit_whole_engine_workflow(text):
        return "integrated"
    if is_explicit_multi_component_workflow is not None and is_explicit_multi_component_workflow(
        text
    ):
        return "multi_component"
    if re.search(
        r"什么意思|是什么(?:指标|概念)?|如何定义|怎么定义|概念|含义|"
        r"what (?:is|does)|meaning|definition",
        normalized,
    ) and not re.search(
        r"这个方案|该方案|当前方案|设计方案|当前.{0,4}方案|"
        r"最优.{0,4}方案|最佳.{0,4}方案|方案\s*\d|结果|数值|多少|"
        r"设计需求|设计目标|部件目标|进出口|入口条件|出口条件|"
        r"接口条件|边界条件|"
        r"this scheme|current scheme|result|value",
        normalized,
    ):
        return "chat"
    if re.search(
        r"全流程|整机流程|串联|一键整机|whole[ -]?engine|end[ -]?to[ -]?end",
        normalized,
    ) and not negates(
        normalized,
        r"全流程|整机流程|串联|一键整机|whole[ -]?engine|end[ -]?to[ -]?end",
    ):
        return "integrated"

    if re.search(
        r"几何|可视化|预览|结构图|三维|3d|visual|展示.{0,6}(?:图片|结构图|几何|模型)",
        normalized,
    ):
        return "visualize"

    explicit_generation_requested = bool(
        re.search(
            r"生成|创建|再来|换一批|新一批|重新设计|重新生成|"
            r"(?:请|帮我|为我|给我|我要|我想|开始|进行)\s*(?:重新)?设计|"
            r"设计\s*(?:[一二两三四五六七八九十\d]+\s*(?:个|套|组)?|总体|整机|发动机)|"
            r"design\s+(?:an?|the|\d+)|generate|create|redesign",
            normalized,
        )
    ) and not negates(
        normalized,
        r"重新设计|设计|生成(?:新)?(?:方案)?|创建|" r"design|generate|create|redesign",
    )
    if explicit_generation_requested:
        return "design"
    if overall_target_updates(text) and re.search(
        r"改为|改成|调整|设为|设置|修改|变为|重新|再|目标|" r"change|set|update|target",
        normalized,
    ):
        return "design"
    if implicit_overall_target_update(text, component_state):
        return "design"

    if re.search(r"优化|optimization|optimize", normalized):
        if negates(normalized, r"优化|optimization|optimize"):
            return (
                "report"
                if re.search(r"结果|性能|当前|现在|result|performance", normalized)
                else "chat"
            )
        return "optimize"
    if overall_has_result_request(text) or re.search(
        r"评估|预测性能|性能预测|evaluate|predict", normalized
    ):
        return "report"
    if re.search(r"仿真|模拟|求解|cfd|fluent|numeca|cfx", normalized):
        return "simulate"
    if overall_target_updates(text):
        return "design"
    design_requested = bool(re.search(r"设计|design", normalized)) and not negates(
        normalized, r"设计|design"
    )
    if design_requested:
        return "design"
    return "chat"


def overall_plan_projection(
    action: str,
    text: str,
    *,
    candidate_count_default: int = 10,
) -> dict[str, Any] | None:
    """总体单动作 → 压气机任务实例合同投影（无副作用、无状态读取）。

    返回 ``planned`` 动作序列与执行所需数量/目标；不读 runtime、不发事件。
    """

    from engine_agent.orchestration.parsing.quantities import (
        requested_overall_candidate_count,
    )

    if action != "design":
        return None
    requested = requested_overall_candidate_count(text)
    count = candidate_count_default if requested is None else requested
    return {
        "actions": ["design"],
        "candidate_count": count,
    }


__all__ = ["detect_overall_action", "overall_plan_projection"]


def recover_overall_target_from_candidates(
    component_state: Mapping[str, Any], target: Mapping[str, Any]
) -> dict[str, Any]:
    """Repair the known legacy corruption caused by parsing a scheme number.

    A successful overall design stores its immutable request target on every
    candidate.  That record is the authoritative recovery source when a prior
    failed read-only turn left an out-of-range target in the workspace.
    """

    current = dict(target)
    if overall_validation_error(current, 1, "en") is None:
        return current
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return current
    selected = int(component_state.get("selected_scheme_index") or 1)
    ordered = sorted(
        (item for item in candidates if isinstance(item, Mapping)),
        key=lambda item: 0 if int(item.get("rank") or -1) == selected else 1,
    )
    aliases = {
        "altitude_m": ("altitude_m", "FlightInFlow_alt"),
        "mach": ("mach", "FlightInFlow_ma"),
        "target_thrust_n": ("target_thrust_n", "Thrust"),
        "compressor_inlet_actual_mass_flow_kg_s": (
            "compressor_inlet_actual_mass_flow_kg_s",
            "Compressor_mfr_in",
        ),
    }
    for candidate in ordered:
        saved = candidate.get("target")
        if not isinstance(saved, Mapping):
            continue
        recovered: dict[str, Any] = {}
        for canonical, names in aliases.items():
            value = next((saved[name] for name in names if saved.get(name) is not None), None)
            if value is not None:
                recovered[canonical] = value
        saved_fuel = str(saved.get("fuel_type") or "").upper()
        saved_lhv = saved.get("fuel_lower_heating_value_kj_kg", saved.get("Burner_fhv"))
        if saved_fuel == "RP3" or is_rp3_lhv(saved_lhv):
            recovered["fuel_type"] = "RP3"
        if overall_validation_error(recovered, 1, "en") is None:
            return recovered
    return current


def overall_design_parameters(text, target, component_state, language, *, candidate_count_default=10):
    """编译总体设计输入；保持候选数、校验及生成序列语义。"""
    requested = requested_overall_candidate_count(text)
    count = candidate_count_default if requested is None else requested
    error = overall_validation_error(target, count, language)
    if error:
        raise ValueError(error)
    return {
        **target,
        "candidate_count": count,
        "generation_sequence": int(component_state.get("generation_sequence") or 0) + 1,
        "request_include_parameters": bool(
            re.search(r"设计参数|循环参数|design parameters?|cycle parameters?", text, re.I)
        ),
    }
