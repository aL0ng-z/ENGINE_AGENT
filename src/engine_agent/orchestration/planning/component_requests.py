"""部件请求动作、目标更新及确认回复的纯规划规则。"""

from __future__ import annotations
import re
from collections.abc import Mapping
from typing import Any
from engine_agent.orchestration.parsing.common import (
    extract_number,
    is_rp3_lhv,
    negates,
    percent_fraction,
)
from engine_agent.orchestration.parsing.quantities import (
    _OVERALL_DEFAULT_TARGET,
    implicit_overall_target_update,
    overall_target_updates,
)
from engine_agent.orchestration.parsing.b2b import is_b2b_postprocess_request
from engine_agent.orchestration.parsing.field_images import (
    combustion_field_image_request as _combustion_field_image_request,
)
from engine_agent.orchestration.parsing.pending import classify_pending_reply
from engine_agent.orchestration.planning.performance import recover_overall_target_from_candidates
from engine_agent.orchestration.planning.intent_router import detect_overall_action
from engine_agent.orchestration.planning.combustion import combustion_task_plan
from engine_agent.orchestration.planning.turbine import turbine_task_plan


def _component_plan_needs_deep_reasoning(text: str, fallback_plan: list[str]) -> bool:
    """Use the LLM only when deterministic component intent remains ambiguous."""

    if fallback_plan == ["chat"]:
        return True
    return bool(
        re.search(
            r"如果|若(?:是|果)?|视.{0,8}(?:结果|情况)|根据.{0,16}(?:结果|性能).{0,16}"
            r"(?:决定|再|是否)|满足.{0,16}(?:才|则)|"
            r"\bif\b|depending on|only if|provided that",
            text,
            re.IGNORECASE,
        )
    )


def _updated_target(
    component: str,
    text: str,
    previous: Mapping[str, Any],
) -> dict[str, Any]:
    target = dict(previous.get("target") or {})
    if component == "performance":
        if "fuel_type" not in target and is_rp3_lhv(target.get("fuel_lower_heating_value_kj_kg")):
            target["fuel_type"] = "RP3"
        target = recover_overall_target_from_candidates(previous, target)
        overall_action = detect_overall_action(text, previous)
        fields = overall_target_updates(text) if overall_action in {"design", "integrated"} else {}
        if not fields and overall_action in {"design", "integrated"}:
            fields = implicit_overall_target_update(text, previous)
        defaults = _OVERALL_DEFAULT_TARGET
    elif component == "turbine":
        fields = {
            "mass_flow_kg_s": extract_number(text, ("质量流量", "流量", "mass flow", "massflow")),
            "expansion_ratio": extract_number(
                text, ("总压膨胀比", "膨胀比", "压比", "expansion ratio")
            ),
            "isentropic_efficiency": percent_fraction(
                extract_number(text, ("等熵效率", "效率", "efficiency"))
            ),
        }
        defaults = {
            "mass_flow_kg_s": 0.8628,
            "expansion_ratio": 2.073,
            "isentropic_efficiency": 0.8743,
        }
    else:
        fields = {
            "efficiency_target": percent_fraction(
                extract_number(text, ("燃烧效率", "效率", "efficiency"))
            ),
            "pressure_loss_target_pct": extract_number(
                text, ("总压损失", "压力损失", "压损", "pressure loss")
            ),
            "temperature_rise_target_k": extract_number(text, ("温升", "temperature rise")),
            "air_mass_flow_kg_s": extract_number(
                text, ("空气质量流量", "空气流量", "air mass flow")
            ),
        }
        defaults = {
            "efficiency_target": 0.98,
            "pressure_loss_target_pct": 5.0,
            "temperature_rise_target_k": 900.0,
            "air_mass_flow_kg_s": 0.17,
        }
    for key, default in defaults.items():
        value = fields.get(key)
        target[key] = value if value is not None else target.get(key, default)
    if component == "performance":
        target = {key: target[key] for key in defaults}
    return target


def _detect_action(
    component: str,
    text: str,
    component_state: Mapping[str, Any] | None = None,
) -> str:
    if component == "performance":
        return detect_overall_action(text, component_state)
    if component == "combustion":
        return combustion_task_plan(
            text, component_state, combustion_field_image_request=_combustion_field_image_request
        )[0]
    normalized = text.casefold()
    if component == "turbine" and is_b2b_postprocess_request(text):
        return "postprocess"
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return "stop"
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return "status"
    if (
        component == "turbine"
        and re.search(r"结构|强度|应力|structural|stress", normalized)
        and not negates(
            normalized,
            r"结构(?:分析)?|强度(?:分析)?|应力(?:分析)?|structural|stress",
        )
    ):
        return "structural"
    if (
        component == "turbine"
        and re.search(r"特性线|特性图|characteristic|map", normalized)
        and not negates(normalized, r"特性线|特性图|characteristic|map")
    ):
        return "characteristic"
    if re.search(r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx", normalized) and not negates(
        normalized, r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx"
    ):
        return "simulate"
    if re.search(r"优化|optimization|optimize", normalized) and not negates(
        normalized, r"优化|optimization|optimize"
    ):
        return "optimize"
    if re.search(
        r"几何|可视化|预览|三维|3d|visual|" r"展示.{0,6}(?:几何|三维|模型|图片|叶片|叶型|结构)",
        normalized,
    ):
        return "visualize"
    if re.search(r"评估|预测性能|性能预测|evaluate|predict", normalized):
        return "evaluate"
    if re.search(r"设计|生成|方案|目标|design|generate", normalized):
        return "design"
    return "chat"


def _is_affirmative_confirmation(text: str) -> bool:
    return classify_pending_reply(text) == "confirm" or text.strip().casefold() in {
        "确定",
        "正确",
        "y",
    }


def _is_negative_confirmation(text: str) -> bool:
    return classify_pending_reply(text) == "reject" or text.strip().casefold() in {
        "不正确",
        "不对",
        "n",
    }


def _unified_chat_report_action(
    component: str,
    text: str,
    component_state: Mapping[str, Any],
) -> str:
    """Choose a safe structured reader inside the single chat task."""

    normalized = text.casefold()
    if component == "performance":
        action = detect_overall_action(text, component_state)
        return action if action in {"report", "status"} else "chat"
    if component == "turbine":
        plan = turbine_task_plan(text)
        if "report" in plan or (
            component_state.get("candidates")
            and re.search(
                r"方案|参数|性能|结果|目标|比较|对比|哪个|多少|当前|这个|它|"
                r"scheme|parameters?|performance|results?|compare",
                normalized,
            )
        ):
            return "report"
        return "chat"
    if component == "combustion":
        plan = combustion_task_plan(
            text, component_state, combustion_field_image_request=_combustion_field_image_request
        )
        return "report" if "report" in plan else "chat"
    return "chat"
