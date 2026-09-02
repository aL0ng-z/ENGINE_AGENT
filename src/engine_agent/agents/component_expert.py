"""Component-aware expert for overall, turbine and combustor workspaces."""

from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any, Mapping

from langchain_core.messages import HumanMessage

from engine_agent.engineering.combustion.common import COMBUSTION_SECTOR_COUNT
from engine_agent.engineering.performance.component import (
    project_component_simulation_requirements,
)
from engine_agent.engineering.turbomachinery_postprocess import (
    UnsupportedB2BVariableError,
    is_b2b_postprocess_request,
    parse_b2b_request,
)
from engine_agent.platform.design_identity import design_task_id_for_execution
from engine_agent.platform.settings import load_settings
from engine_agent.tooling.contracts import ExecutionCancelled

from .shared import callbacks
from .shared.callbacks import _send_task_result, _send_thinking
from .pending_actions import classify_pending_reply
from .state import (
    AgentNames,
    MultiAgentState,
    log_collaboration,
    normalize_planning_mode,
)
from .compressor.planning import (
    BLADE_22D_PARAMS_ORDER,
    create_llm,
    extract_json_from_text,
    parse_task_sequence,
    task_base_type,
    track_llm_call,
)
from .tool_execution import invoke_component_operation, invoke_registered_tool


_NUMBER = r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_RUN_ID = re.compile(r"\br_[0-9a-f]{16}\b")
_ARTIFACT_ID = re.compile(r"(?:/api/artifacts/)?(a_[0-9a-f]{16})\b")
_CHINESE_DIGITS = {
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
_DISPLAY_NAMES = {
    "performance": "总体",
    "compressor": "压气机",
    "turbine": "涡轮",
    "combustion": "燃烧室",
}
_DISPLAY_NAMES_EN = {
    "performance": "overall engine",
    "compressor": "compressor",
    "turbine": "turbine",
    "combustion": "combustor",
}

_ACTION_TASK_CONTRACT = {
    "design": ("design", None),
    "evaluate": ("evaluate", None),
    "report": ("evaluate", "report"),
    "optimize": ("optimize", None),
    "visualize": ("visualize", None),
    "simulate": ("simulate", "cfd"),
    "characteristic": ("simulate", "characteristic"),
    "weak_coupling": ("simulate", "weak_coupling"),
    "structural": ("simulate", "structural"),
    "postprocess": ("simulate", "postprocess"),
    "integrated": ("simulate", "integrated"),
    "multi_component": ("simulate", "multi_component"),
    "status": ("simulate", "status"),
    "stop": ("simulate", "stop"),
    "chat": ("chat", None),
}
_TASK_AGENT = {
    "design": AgentNames.DESIGN_EXPERT,
    "evaluate": AgentNames.EVALUATION_EXPERT,
    "optimize": AgentNames.OPTIMIZATION_EXPERT,
    "visualize": AgentNames.VISUALIZATION_EXPERT,
    "simulate": AgentNames.SIMULATION_EXPERT,
    "chat": AgentNames.CHAT_EXPERT,
}
_AGENT_ROLE_LABELS = {
    "zh": {
        AgentNames.COORDINATOR: "任务规划智能体",
        AgentNames.DESIGN_EXPERT: "设计专家",
        AgentNames.EVALUATION_EXPERT: "性能评估专家",
        AgentNames.OPTIMIZATION_EXPERT: "优化专家",
        AgentNames.VISUALIZATION_EXPERT: "可视化专家",
        AgentNames.SIMULATION_EXPERT: "物理验证专家",
        AgentNames.CHAT_EXPERT: "知识综合专家",
    },
    "en": {
        AgentNames.COORDINATOR: "planning agent",
        AgentNames.DESIGN_EXPERT: "design expert",
        AgentNames.EVALUATION_EXPERT: "evaluation expert",
        AgentNames.OPTIMIZATION_EXPERT: "optimization expert",
        AgentNames.VISUALIZATION_EXPERT: "visualization expert",
        AgentNames.SIMULATION_EXPERT: "physics-validation expert",
        AgentNames.CHAT_EXPERT: "knowledge expert",
    },
}
_ACTION_LABELS = {
    "performance": {
        "design": ("总体多方案设计", "overall multi-scheme design"),
        "report": ("查询已有总体结果", "read saved overall results"),
        "integrated": ("整机设计与验证", "whole-engine workflow"),
        "multi_component": ("跨部件动态任务编排", "cross-component dynamic workflow"),
        "visualize": ("整机三部件几何装配", "whole-engine geometry assembly"),
        "status": ("总体运行状态查询", "overall run status"),
        "stop": ("停止总体运行", "stop overall run"),
        "optimize": ("总体优化能力检查", "overall optimization capability check"),
        "simulate": ("总体仿真能力检查", "overall simulation capability check"),
        "weak_coupling": ("总体 0D 弱耦合", "whole-engine 0-D weak coupling"),
        "chat": ("总体知识问答", "overall-engine question"),
    },
    "compressor": {
        "design": ("目标驱动生成式设计", "target-driven generative design"),
        "evaluate": ("代理模型性能评估", "surrogate performance evaluation"),
        "visualize": ("完整离心压气机几何可视化", "complete compressor visualization"),
        "simulate": ("NUMECA/CFX设计点仿真与后处理", "NUMECA/CFX design-point simulation and post-processing"),
        "characteristic": ("100%转速特性计算", "100% speed characteristic calculation"),
        "structural": ("结构强度校核", "structural check"),
    },
    "turbine": {
        "design": ("目标驱动生成式设计", "target-driven generative design"),
        "evaluate": ("代理模型性能评估", "surrogate performance evaluation"),
        "optimize": ("66维方案优化", "66-D design optimization"),
        "visualize": ("完整两排全周几何可视化", "full-annulus two-row visualization"),
        "simulate": ("NUMECA/CFX设计点仿真", "NUMECA/CFX design-point simulation"),
        "characteristic": ("涡轮特性线", "turbine characteristic map"),
        "structural": ("转子结构强度分析", "rotor structural analysis"),
        "status": ("仿真状态查询", "simulation status"),
        "stop": ("停止仿真任务", "stop simulation"),
        "report": ("读取已有方案与性能", "read saved schemes and performance"),
        "postprocess": ("已有CFD结果二维叶高云图", "2-D span plot from saved CFD results"),
        "chat": ("涡轮知识问答", "turbine question"),
    },
    "combustion": {
        "design": ("目标驱动生成式设计", "target-driven generative design"),
        "report": ("读取已有方案参数与性能", "read saved schemes and performance"),
        "visualize": ("完整燃烧室几何可视化", "complete combustor visualization"),
        "simulate": ("设计点 Fluent 仿真", "design-point Fluent simulation"),
        "postprocess": ("读取已有 Fluent 流场图", "read saved Fluent field image"),
        "status": ("仿真状态查询", "simulation status"),
        "stop": ("停止仿真任务", "stop simulation"),
        "chat": ("燃烧室知识问答", "combustor question"),
    },
}

_COMPONENT_INTENT_PATTERNS = {
    "performance": (
        r"总体|整机|发动机总体|整机流程|总体性能|循环性能|"
        r"飞行高度|马赫数?|燃料(?:低)?热值|燃料\s*RP[- ]?3|\bRP[- ]?3\b|"
        r"目标推力|实际推力|耗油率|"
        r"\bsfc\b|whole[ -]?engine|overall engine|target thrust",
        r"部件(?:设计)?需求|各部件|全部件|跨部件|接口条件",
    ),
    "compressor": (
        r"压气机|压缩机|叶轮|分流叶片|主叶片|径向扩压器|轴向扩压器|"
        r"\b22\s*维\b|\bmassout\b|\bpressratio\b|\biseff2\b|compressor|impeller",
    ),
    "turbine": (
        r"涡轮|透平|涡轮叶片|涡轮叶型|\b66\s*维\b|膨胀比|turbine",
    ),
    "combustion": (
        r"燃烧室|燃烧器|火焰筒|燃烧效率|燃烧温升|燃烧压损|combustor|combustion chamber",
    ),
}


def _component_name(component: str, language: str = "zh") -> str:
    if language == "en":
        return _DISPLAY_NAMES_EN.get(component, component)
    return _DISPLAY_NAMES.get(component, component)


def _component_task_contract(action: str) -> tuple[str, str | None]:
    return _ACTION_TASK_CONTRACT.get(action, ("chat", None))


def _component_action_label(component: str, action: str, language: str = "zh") -> str:
    labels = _ACTION_LABELS.get(component, {}).get(action)
    if labels is None:
        return action
    return labels[1] if language == "en" else labels[0]


def _component_agent_for_action(action: str) -> str:
    task_type, _ = _component_task_contract(action)
    return _TASK_AGENT.get(task_type, AgentNames.CHAT_EXPERT)


def _component_agent_label(component: str, action: str, language: str = "zh") -> str:
    agent = _component_agent_for_action(action)
    role = _AGENT_ROLE_LABELS[language].get(agent, agent)
    separator = " · "
    return f"{_component_name(component, language)}{separator}{role}"


def _normalized_component_tasks(
    actions: list[str],
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Project component actions onto the compressor task-instance contract."""

    counts: dict[str, int] = {}
    task_ids: list[str] = []
    task_subtypes: dict[str, str] = {}
    actions_by_task_id: dict[str, str] = {}
    for action in actions:
        task_type, subtype = _component_task_contract(action)
        counts[task_type] = counts.get(task_type, 0) + 1
        count = counts[task_type]
        task_id = task_type if count == 1 else f"{task_type}_{count}"
        task_ids.append(task_id)
        actions_by_task_id[task_id] = action
        if subtype:
            task_subtypes[task_id] = subtype
    return task_ids, task_subtypes, actions_by_task_id


def _emit_component_task_plan_normalized(
    state: Mapping[str, Any],
    component: str,
    task_ids: list[str],
) -> None:
    """Emit the same normalized-plan event used by the compressor coordinator."""

    callback = callbacks.get_task_result_callback()
    if callback is None:
        return
    payload = {
        "stage": "task_plan_normalized",
        "message": "Task plan normalized"
        if state.get("language") == "en"
        else "任务计划已标准化",
        "task_count": len(task_ids),
        "task_ids": list(task_ids),
        "source": "component_planner",
        "component_id": component,
    }
    try:
        callback(payload)
    except Exception as exc:
        print(f"[ComponentPlanner] task_plan_normalized 推送失败: {type(exc).__name__}")


def _announce_component_intent(
    component: str,
    actions: list[str],
    language: str,
) -> None:
    """Use the compressor coordinator's three-step intent announcement format."""

    if component == "performance" and actions == ["integrated"]:
        if language == "en":
            _send_thinking("Analyzing your intent...", "info")
            _send_thinking("Parsing the cross-component task sequence...", "info")
            _send_thinking(
                "Detected a multi-agent workflow: overall → compressor → combustor → "
                "turbine → whole-engine assembly → report",
                "success",
            )
        else:
            _send_thinking("正在分析您的意图...", "info")
            _send_thinking("正在解析跨部件任务序列...", "info")
            _send_thinking(
                "识别到多智能体任务序列：总体 → 压气机 → 燃烧室 → 涡轮 → "
                "整机装配 → 设计报告",
                "success",
            )
        return

    if component == "performance" and actions == ["multi_component"]:
        if language == "en":
            _send_thinking("Analyzing your intent...", "info")
            _send_thinking("Parsing the requested component task sequence...", "info")
            _send_thinking(
                "Detected a chief-designer cross-component workflow; only the "
                "explicitly requested component stages will run.",
                "success",
            )
        else:
            _send_thinking("正在分析您的意图...", "info")
            _send_thinking("正在解析用户指定的跨部件任务序列...", "info")
            _send_thinking(
                "识别到总师跨部件任务：只调度用户明确点名的部件和阶段。",
                "success",
            )
        return

    if language == "en":
        _send_thinking("Analyzing your intent...", "info")
        _send_thinking("Parsing the task sequence...", "info")
        labels = [_component_action_label(component, action, language) for action in actions]
        if len(labels) == 1:
            _send_thinking(f"Detected one task: {labels[0]}", "success")
        else:
            _send_thinking(
                "Detected a multi-task sequence: " + " → ".join(labels),
                "success",
            )
        return

    _send_thinking("正在分析您的意图...", "info")
    _send_thinking("正在解析任务序列...", "info")
    labels = [_component_action_label(component, action, language) for action in actions]
    if len(labels) == 1:
        _send_thinking(f"识别到单任务：{labels[0]}", "success")
    else:
        _send_thinking(f"识别到多任务序列：{' → '.join(labels)}", "success")


def resolve_component_intent(
    text: str,
    *,
    workspace_component_id: str = "compressor",
    previous_component_id: str | None = None,
    previous_state: Mapping[str, Any] | None = None,
) -> str:
    """Resolve the data scope of one shared-chat turn.

    This function identifies which workspace owns the referenced data; it does
    not decide which chat agent should answer.  Explicit domain wording wins.
    Elliptical follow-ups keep the most recent scope, while manually changing
    the workspace supplies a useful hint for otherwise domain-neutral requests.
    """

    normalized = str(text or "").strip().casefold()
    workspace = str(workspace_component_id or "").strip().lower()
    previous = str(previous_component_id or "").strip().lower()
    if workspace not in {"compressor", "performance", "turbine", "combustion"}:
        workspace = "compressor"
    if previous not in {"compressor", "performance", "turbine", "combustion"}:
        previous = workspace

    # A short answer to an outstanding question belongs to the agent that asked
    # it, even if the right-hand workspace selector was changed meanwhile.
    if isinstance(previous_state, Mapping) and previous_state.get("waiting_for_user"):
        if not any(
            re.search(pattern, normalized, re.IGNORECASE)
            for patterns in _COMPONENT_INTENT_PATTERNS.values()
            for pattern in patterns
        ):
            return previous

    # “马赫数”本身也是总体飞行条件关键词，但“叶高/span 云图”明确属于
    # 叶轮机械已有 CFD 结果。显式部件优先；省略部件时承接当前工作区。
    if is_b2b_postprocess_request(normalized):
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
    for component, patterns in _COMPONENT_INTENT_PATTERNS.items():
        matched[component] = sum(
            1 for pattern in patterns if re.search(pattern, normalized, re.IGNORECASE)
        )
    explicit_components = {
        component
        for component in ("compressor", "turbine", "combustion")
        if matched[component]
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
_WHOLE_ENGINE_STAGE_ORDER = (
    "overall.design",
    "compressor.design",
    "compressor.evaluation",
    "compressor.optimization",
    "compressor.optimized_evaluation",
    "compressor.visualization",
    "compressor.cfd",
    "compressor.characteristic",
    "compressor.structural",
    "combustion.design",
    "combustion.visualization",
    "combustion.cfd",
    "turbine.design",
    "turbine.evaluation",
    "turbine.optimization",
    "turbine.optimized_evaluation",
    "turbine.visualization",
    "turbine.pipeline",
    "turbine.characteristic",
    "turbine.structural",
    "overall.weak_coupling",
    "overall.visualization",
    "overall.summary",
)

_WHOLE_ENGINE_STAGE_ACTIONS = {
    "overall.design": "design",
    "compressor.design": "design",
    "compressor.evaluation": "evaluate",
    "compressor.optimization": "optimize",
    "compressor.optimized_evaluation": "evaluate",
    "compressor.visualization": "visualize",
    "compressor.cfd": "simulate",
    "compressor.characteristic": "characteristic",
    "compressor.structural": "structural",
    "combustion.design": "design",
    "combustion.visualization": "visualize",
    "combustion.cfd": "simulate",
    "turbine.design": "design",
    "turbine.evaluation": "evaluate",
    "turbine.optimization": "optimize",
    "turbine.optimized_evaluation": "evaluate",
    "turbine.visualization": "visualize",
    "turbine.pipeline": "simulate",
    "turbine.characteristic": "characteristic",
    "turbine.structural": "structural",
    "overall.weak_coupling": "weak_coupling",
    "overall.visualization": "visualize",
    "overall.summary": "report",
}

_OVERALL_DEFAULT_TARGET = {
    "altitude_m": 10000.0,
    "mach": 0.8,
    "fuel_type": "RP3",
    "target_thrust_n": 413.10980797848873,
    "compressor_inlet_actual_mass_flow_kg_s": 0.88,
}
_OVERALL_TARGET_BOUNDS = {
    "altitude_m": (8000.0, 12000.0),
    "mach": (0.64, 0.96),
    "target_thrust_n": (176.51290893554688, 557.0430908203125),
    "compressor_inlet_actual_mass_flow_kg_s": (
        0.4739595651626587,
        0.8857882022857666,
    ),
}
_OVERALL_DESIGN_PARAM_LABELS = {
    "Intake_mfr_cor_in": ("进气道修正流量", "Corrected intake mass flow"),
    "Intake_tprc": ("进气道总压恢复系数", "Intake total-pressure recovery"),
    "Compressor_pr": ("压气机总压比", "Compressor pressure ratio"),
    "Compressor_eff": ("压气机效率", "Compressor efficiency"),
    "Compressor_bleed_ratio": ("压气机引气比例", "Compressor bleed ratio"),
    "Burner_tt_ex": ("燃烧室出口总温", "Combustor exit total temperature"),
    "Burner_eff": ("燃烧效率", "Combustion efficiency"),
    "Burner_tprc": ("燃烧室总压恢复系数", "Combustor total-pressure recovery"),
    "Turbine_eff": ("涡轮效率", "Turbine efficiency"),
    "Nozzle_tprc": ("喷管总压恢复系数", "Nozzle total-pressure recovery"),
    "Shaft_eff": ("轴系效率", "Shaft efficiency"),
    "Shaft_offtake_ratio": ("轴功率提取比例", "Shaft offtake ratio"),
}
_OVERALL_DESIGN_PARAM_GROUPS = (
    ("进气道", "Intake", ("Intake_mfr_cor_in", "Intake_tprc")),
    (
        "压气机",
        "Compressor",
        ("Compressor_pr", "Compressor_eff", "Compressor_bleed_ratio"),
    ),
    (
        "燃烧室",
        "Combustor",
        ("Burner_tt_ex", "Burner_eff", "Burner_tprc"),
    ),
    ("涡轮", "Turbine", ("Turbine_eff",)),
    ("喷管", "Nozzle", ("Nozzle_tprc",)),
    ("轴系", "Shaft", ("Shaft_eff", "Shaft_offtake_ratio")),
)


def _has_pending_engineering_interaction(state: Mapping[str, Any]) -> bool:
    """Return whether a short reply must resume an engineering workflow."""

    pending_agent = str(state.get("pending_agent") or "")
    if pending_agent and pending_agent != AgentNames.CHAT_EXPERT:
        return True
    if state.get("pending_cfd_acceptance") or state.get("pending_action"):
        return True
    component_state = state.get("component_state")
    return bool(
        isinstance(component_state, Mapping)
        and component_state.get("pending_simulation_confirmation")
    )


def _combustion_field_image_request(text: str) -> dict[str, str] | None:
    """Recognize read-only requests for an already exported combustor field image."""

    normalized = str(text or "").strip().casefold()
    if not normalized or not re.search(
        r"看看|查看|看一下|看下|展示|显示|打开|给我|云图|等值图|分布图|"
        r"show|display|open|contour|plot",
        normalized,
        re.IGNORECASE,
    ):
        return None
    if re.search(
        r"出口.{0,12}(?:流场|场分布|云图)|(?:流场|场分布|云图).{0,12}出口|"
        r"outlet.{0,20}(?:flow field|field|contour)",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "outlet_surface_fields",
            "artifact_name": "surface_fields.png",
            "label": "燃烧室出口表面流场（静温、表压、速度模和混合分数）",
        }
    if re.search(
        r"出口.{0,12}(?:静温|温度(?:场)?|表压|静压|速度模|速度大小|混合分数)|"
        r"(?:静温|温度(?:场)?|表压|静压|速度模|速度大小|混合分数).{0,12}出口|"
        r"outlet.{0,20}(?:static temperature|pressure|velocity|mixture fraction)",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "outlet_surface_fields",
            "artifact_name": "surface_fields.png",
            "label": "燃烧室出口表面流场（静温、表压、速度模和混合分数）",
        }
    if re.search(
        r"(?:mid|纵向|中间|中心).{0,12}(?:截面|切面)?.{0,12}总温|"
        r"总温.{0,12}(?:mid|纵向|中间|中心|截面|切面)|"
        r"mid.{0,20}total temperature",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "mid_total_temperature",
            "artifact_name": "mid_total_temperature.png",
            "label": "燃烧室纵向 mid 截面总温云图",
        }
    if re.search(r"残差|收敛曲线|residual", normalized, re.IGNORECASE):
        return {
            "key": "residuals",
            "artifact_name": "residuals.png",
            "label": "燃烧室 Fluent 残差历史",
        }
    if re.search(
        r"性能历史|性能曲线|燃烧效率.{0,8}(?:历史|变化|曲线)|performance history",
        normalized,
        re.IGNORECASE,
    ):
        return {
            "key": "performance_history",
            "artifact_name": "performance_history.png",
            "label": "燃烧室 Fluent 性能历史",
        }
    return None


def _combustion_field_artifact(
    component_state: Mapping[str, Any], artifact_name: str
) -> dict[str, str] | None:
    """Resolve one saved combustor image from the selected simulation result."""

    selected = int(component_state.get("selected_scheme_index") or 1)
    artifact_groups: list[Any] = []
    simulations = component_state.get("simulation_results")
    if isinstance(simulations, list):
        ordered = sorted(
            (item for item in simulations if isinstance(item, Mapping)),
            key=lambda item: int(item.get("scheme_index") or 0) != selected,
        )
        artifact_groups.extend(item.get("artifacts") for item in ordered)
    artifact_groups.append(component_state.get("artifacts"))
    expected = artifact_name.casefold()
    for artifacts in artifact_groups:
        if not isinstance(artifacts, list):
            continue
        for artifact in artifacts:
            if not isinstance(artifact, Mapping):
                continue
            if str(artifact.get("name") or "").casefold() != expected:
                continue
            match = _ARTIFACT_ID.search(
                str(artifact.get("url") or artifact.get("artifact_id") or "")
            )
            if match is None:
                continue
            artifact_id = match.group(1)
            return {
                "artifact_id": artifact_id,
                "image_path": f"/api/artifacts/{artifact_id}",
            }

    run_ids: list[str] = []
    if isinstance(simulations, list):
        for item in simulations:
            if not isinstance(item, Mapping):
                continue
            if int(item.get("scheme_index") or selected) != selected:
                continue
            run_id = item.get("run_id")
            if isinstance(run_id, str) and run_id not in run_ids:
                run_ids.append(run_id)
    current_run_id = component_state.get("simulation_run_id")
    if isinstance(current_run_id, str) and current_run_id not in run_ids:
        run_ids.append(current_run_id)
    for run_id in run_ids:
        try:
            artifact = invoke_component_operation(
                "combustion",
                "resolve_postprocess_artifact",
                run_id,
                artifact_name,
            )
        except (RuntimeError, TypeError, ValueError):
            continue
        if not isinstance(artifact, Mapping):
            continue
        artifact_id = str(artifact.get("artifact_id") or "")
        if _ARTIFACT_ID.fullmatch(artifact_id) is None:
            continue
        return {
            "artifact_id": artifact_id,
            "image_path": f"/api/artifacts/{artifact_id}",
        }
    return None


def _is_explicit_component_execution_request(text: str) -> bool:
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
    if re.search(operation_nouns, normalized) and not _negates(
        normalized, operation_nouns
    ):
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
    if re.search(visualization_nouns, normalized) and not _negates(
        normalized, visualization_nouns
    ):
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
    ) and not _negates(
        normalized, r"设计|生成|创建|design|generate|create|redesign"
    ):
        return True

    if re.search(r"评估|evaluate|重新预测|re-?predict", normalized) and not _negates(
        normalized, r"评估|evaluate|预测|predict"
    ):
        return bool(
            re.search(
                r"执行|进行|开始|重新|请|帮我|对\s*方案\s*\d+|"
                r"evaluate|re-?predict",
                normalized,
            )
            and not re.search(r"是多少|怎么样|结果|表格|列出|哪个|比较|对比", normalized)
        )
    return False


def is_unified_chat_query(state: Mapping[str, Any]) -> bool:
    """Classify all read-only/result/knowledge turns into one chat task."""

    text = str(state.get("user_input") or "")
    component = str(state.get("component_id") or "compressor")
    component_state = state.get("component_state")
    if component == "combustion" and _combustion_field_image_request(text):
        return False
    if _is_component_requirement_query(
        text, component_state if isinstance(component_state, Mapping) else None
    ):
        return True
    if str(state.get("pending_agent") or "") == AgentNames.CHAT_EXPERT:
        return True
    if _has_pending_engineering_interaction(state):
        return False
    if component == "performance":
        return _detect_overall_action(
            text, component_state if isinstance(component_state, Mapping) else None
        ) in {"chat", "report", "status"}
    return not _is_explicit_component_execution_request(text)


def component_entry_node(state: MultiAgentState) -> dict[str, Any]:
    """Let the chief designer resolve scope and route to overall/component agents."""

    component_id = resolve_component_intent(
        str(state.get("user_input") or ""),
        workspace_component_id=str(
            state.get("workspace_component_id") or state.get("component_id") or "compressor"
        ),
        previous_component_id=str(state.get("component_id") or "compressor"),
        previous_state=state,
    )
    requirement_query = _is_component_requirement_query(
        str(state.get("user_input") or ""), state.get("component_state")
    )
    routed_state = {
        **state,
        "component_id": component_id,
        "_component_requirement_query": requirement_query,
    }
    unified_chat = is_unified_chat_query(routed_state)
    component_name_en = {
        "compressor": "compressor",
        "performance": "overall engine",
        "turbine": "turbine",
        "combustion": "combustor",
    }[component_id]
    component_name_zh = {
        "compressor": "压气机",
        "performance": "总体",
        "turbine": "涡轮",
        "combustion": "燃烧室",
    }[component_id]
    planning_mode = normalize_planning_mode(state.get("planning_mode"))
    mode_name_en = "deep thinking" if planning_mode == "deep" else "fast"
    mode_name_zh = "深度思考" if planning_mode == "deep" else "快速"
    if state.get("language") == "en":
        routing_message = (
            f"Chief designer routing ({mode_name_en} mode): assigned to the unified chat assistant "
            f"(data scope: {component_name_en})"
            if unified_chat
            else f"Chief designer routing ({mode_name_en} mode): assigned to the "
            f"{component_name_en} agent for task planning"
        )
    else:
        routing_message = (
            f"总师智能体意图识别（{mode_name_zh}模式）：本轮交给统一聊天智能体"
            f"（数据范围：{component_name_zh}）"
            if unified_chat
            else f"总师智能体意图识别（{mode_name_zh}模式）：本轮工程任务路由至"
            f"{component_name_zh}智能体进行任务规划"
        )
    _send_thinking(routing_message, "dispatch")
    return {
        "component_id": component_id,
        "planning_mode": planning_mode,
        "_component_requirement_query": requirement_query,
        "_unified_chat_query": unified_chat,
        "current_agent": (
            AgentNames.CHAT_EXPERT
            if unified_chat
            else AgentNames.COORDINATOR
        )
    }


def route_from_component_entry(state: MultiAgentState) -> str:
    if state.get("_unified_chat_query"):
        return "chat"
    return (
        "compressor"
        if state.get("component_id", "compressor") == "compressor"
        else "component"
    )


def _is_component_requirement_query(
    text: str, component_state: Mapping[str, Any] | None
) -> bool:
    if not isinstance(component_state, Mapping) or not (
        component_state.get("overall_design_requirements")
        or component_state.get("overall_interface_conditions")
        or component_state.get("overall_simulation_boundaries")
    ):
        return False
    normalized = text.casefold()
    if re.search(r"仿真|求解|开始|执行|运行|cfd|fluent|numeca|cfx", normalized) and not _negates(
        normalized, r"仿真|求解|开始|执行|运行|cfd|fluent|numeca|cfx"
    ):
        return False
    if re.search(
        r"哪个设计|哪(?:个|一).*方案|最接近|设计参数|22\s*维|预测性能|"
        r"代理.*性能|实际性能|最终性能|性能结果|设计点结果|"
        r"误差|偏差|相比|比较|对比|排名|排序|表格|"
        r"actual performance|final performance|performance results?|errors?|deviation|compare",
        normalized,
    ):
        return False
    return bool(
        re.search(
            r"设计需求|设计目标|部件目标|进出口|入口条件|出口条件|"
            r"接口条件|边界条件|仿真边界|固定.{0,6}边界|overall requirements?|component targets?|"
            r"inlet|outlet|interface|boundary conditions?",
            normalized,
        )
        and re.search(
            r"什么|多少|如何|怎样|查看|显示|列出|告诉|给我|读取|呢|[？?]|"
            r"what|show|list|tell|read",
            normalized,
        )
    )


def _is_scheme_reference_number(text: str, start: int, end: int) -> bool:
    """Reject numbers that identify a saved scheme rather than a target value."""

    prefix = text[max(0, start - 24) : start]
    suffix = text[end : end + 24]
    return bool(
        re.search(
            r"(?:方案|候选|设计)\s*(?:编号|序号|#)?\s*$|"
            r"\bscheme\s*#?\s*$|第\s*$",
            prefix,
            re.IGNORECASE,
        )
        or re.match(
            r"\s*号?\s*(?:总体|整机|压气机|涡轮|燃烧室)?\s*方案",
            suffix,
            re.IGNORECASE,
        )
    )


def _extract_number(text: str, labels: tuple[str, ...]) -> float | None:
    alternation = "|".join(re.escape(label) for label in labels)
    patterns = (
        rf"(?:{alternation})\s*(?:目标)?\s*"
        rf"(?:为|是|=|:|：|改为|改成|调整为|调整到|设为|设置为|修改为|变为|到|至)?\s*({_NUMBER})",
        rf"({_NUMBER})\s*(?:{alternation})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is not None:
            if _is_scheme_reference_number(text, match.start(1), match.end(1)):
                continue
            return float(match.group(1).replace(",", ""))
    return None


def _extract_measurement(
    text: str,
    labels: tuple[str, ...],
    units: Mapping[str, float],
) -> float | None:
    """Extract one labelled value and normalize an explicitly supplied unit."""

    alternation = "|".join(re.escape(label) for label in labels)
    unit_pattern = "|".join(
        sorted((re.escape(unit) for unit in units), key=len, reverse=True)
    )
    assignment = (
        r"(?:目标)?\s*(?:为|是|=|:|：|改为|改成|调整为|调整到|"
        r"设为|设置为|修改为|变为|到|至)?\s*"
    )
    patterns = (
        rf"(?:{alternation})\s*{assignment}(?P<value>{_NUMBER})\s*(?P<unit>{unit_pattern})?",
        rf"(?P<value>{_NUMBER})\s*(?P<unit>{unit_pattern})?\s*(?:的)?\s*(?:{alternation})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is None:
            continue
        if _is_scheme_reference_number(
            text, match.start("value"), match.end("value")
        ):
            continue
        value = float(match.group("value").replace(",", ""))
        unit = (match.group("unit") or "").casefold()
        normalized_units = {key.casefold(): factor for key, factor in units.items()}
        return value * normalized_units.get(unit, 1.0)
    return None


def _is_rp3_lhv(value: Any) -> bool:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(numeric) and math.isclose(
        numeric, 43080.0, rel_tol=0.0, abs_tol=1e-6
    )


def _overall_fuel_type(text: str) -> str | None:
    if re.search(r"(?<![A-Z0-9])RP[\s-]?3(?![A-Z0-9])", text, re.IGNORECASE):
        return "RP3"
    legacy_lhv = _extract_measurement(
        text,
        (
            "燃料低热值",
            "低热值",
            "热值",
            "fuel lower heating value",
            "lower heating value",
            "lhv",
        ),
        {
            "mj/kg": 1000.0,
            "mj·kg-1": 1000.0,
            "兆焦/千克": 1000.0,
            "kj/kg": 1.0,
            "kj·kg-1": 1.0,
            "千焦/千克": 1.0,
        },
    )
    if legacy_lhv is None:
        return None
    if _is_rp3_lhv(legacy_lhv):
        return "RP3"
    return f"unsupported_lhv:{legacy_lhv:g}"


def _overall_target_updates(text: str) -> dict[str, Any]:
    updates = {
        "altitude_m": _extract_measurement(
            text,
            ("飞行高度", "高度", "海拔", "flight altitude", "altitude"),
            {"km": 1000.0, "千米": 1000.0, "公里": 1000.0, "m": 1.0, "米": 1.0},
        ),
        "mach": _extract_number(text, ("马赫数", "马赫", "mach number", "mach")),
        "fuel_type": _overall_fuel_type(text),
        "target_thrust_n": _extract_measurement(
            text,
            ("目标推力", "推力", "target thrust", "thrust"),
            {"kn": 1000.0, "千牛": 1000.0, "n": 1.0, "牛": 1.0},
        ),
        "compressor_inlet_actual_mass_flow_kg_s": _extract_measurement(
            text,
            (
                "压气机进口实际流量",
                "压气机进口目标流量",
                "压气机进口流量",
                "compressor inlet actual mass flow",
                "compressor inlet mass flow",
            ),
            {"kg/s": 1.0, "kg·s-1": 1.0, "千克/秒": 1.0},
        ),
    }
    return {key: value for key, value in updates.items() if value is not None}


def _last_overall_target_field(text: str) -> str | None:
    labels = {
        "altitude_m": r"飞行高度|高度|海拔|flight altitude|altitude",
        "mach": r"马赫数|马赫|mach number|mach",
        "fuel_type": (
            r"燃料\s*RP[- ]?3|\bRP[- ]?3\b|燃料牌号|fuel type|fuel grade|"
            r"燃料低热值|低热值|热值|fuel lower heating value|lower heating value|lhv"
        ),
        "target_thrust_n": r"目标推力|推力|target thrust|thrust",
        "compressor_inlet_actual_mass_flow_kg_s": (
            r"压气机进口实际流量|压气机进口目标流量|压气机进口流量|"
            r"compressor inlet actual mass flow|"
            r"compressor inlet mass flow"
        ),
    }
    found: list[tuple[int, str]] = []
    for field, pattern in labels.items():
        found.extend(
            (match.start(), field)
            for match in re.finditer(pattern, text, re.IGNORECASE)
        )
    return max(found, default=(-1, None), key=lambda item: item[0])[1]


def _implicit_overall_target_update(
    text: str, previous: Mapping[str, Any] | None
) -> dict[str, float]:
    if not isinstance(previous, Mapping):
        return {}
    field = previous.get("last_target_field")
    if field not in _OVERALL_DEFAULT_TARGET or field == "fuel_type":
        return {}
    matches = list(re.finditer(_NUMBER, text))
    if len(matches) != 1 or not re.search(
        r"改为|改成|调整为|调整到|设为|设置为|修改为|变为|change to|set to",
        text,
        re.IGNORECASE,
    ):
        return {}
    value = float(matches[0].group(0).replace(",", ""))
    suffix = text[matches[0].end() :].strip().casefold()
    if field == "altitude_m" and re.match(r"(?:km|千米|公里)", suffix):
        value *= 1000.0
    elif field == "target_thrust_n" and re.match(r"(?:kn|千牛)", suffix):
        value *= 1000.0
    return {str(field): value}


def _percent_fraction(value: float | None) -> float | None:
    if value is None:
        return None
    return value / 100.0 if value > 1.0 else value


def _parse_small_positive_integer(token: str) -> int | None:
    normalized = token.strip()
    if normalized.isdigit():
        value = int(normalized)
        return value if value > 0 else None
    if normalized == "十":
        return 10
    if "十" in normalized:
        left, right = normalized.split("十", 1)
        tens = _CHINESE_DIGITS.get(left, 1 if left == "" else -1)
        ones = _CHINESE_DIGITS.get(right, 0 if right == "" else -1)
        value = tens * 10 + ones
        return value if tens > 0 and ones >= 0 else None
    value = _CHINESE_DIGITS.get(normalized)
    return value if value is not None and value > 0 else None


def _parse_candidate_count_token(token: str) -> int | None:
    normalized = token.strip()
    if normalized.isdigit():
        return int(normalized)
    if normalized == "零":
        return 0
    return _parse_small_positive_integer(normalized)


def _requested_overall_candidate_count(text: str) -> int | None:
    """Extract a requested batch size without confusing a scheme reference."""

    count_token = r"(?<!第)(?P<count>\d{1,3}|[零一二两三四五六七八九十]{1,3})"
    modifiers = r"(?:(?:全新|新的?|不同(?:的)?|备选|总体|整机|设计)\s*){0,5}"
    patterns = (
        rf"{count_token}\s*(?:个|套|组|种|版)?\s*{modifiers}(?:方案|候选|设计)",
        rf"(?:生成|设计|给出|给我|提供|列出|创建|再生成|再给|再来|来)"
        rf".{{0,12}}?{count_token}\s*(?:个|套|组|种|版)\s*"
        rf"(?:{modifiers}(?:方案|候选|设计))?",
        rf"(?:方案|候选)\s*(?:数量|数)\s*(?:为|=|:|：)?\s*{count_token}",
        r"(?P<count>\d{1,3})\s*(?:overall\s*)?(?:schemes?|designs?|candidates?)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is not None:
            return _parse_candidate_count_token(match.group("count"))
    return None


def _requested_overall_scheme_indices(text: str) -> list[int]:
    """Return explicit ranked scheme references in conversational order."""

    token = r"(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})"
    patterns = (
        rf"第\s*{token}\s*(?:个|套|组)?\s*(?:总体|整机)?\s*方案",
        rf"(?:总体|整机)?\s*方案\s*(?:编号|序号|#)?\s*{token}",
        rf"{token}\s*号\s*(?:总体|整机)?\s*方案",
        rf"\bscheme\s*#?\s*{token}\b",
    )
    matches: list[tuple[int, int]] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            value = _parse_small_positive_integer(match.group("count"))
            if value is not None:
                matches.append((match.start(), value))
    for match in re.finditer(
        rf"(?:总体|整机)?\s*方案\s*(?P<first>\d{{1,3}}|[一二两三四五六七八九十]{{1,3}})"
        rf"(?P<rest>(?:\s*(?:和|与|及|、|,|，)\s*(?:\d{{1,3}}|[一二两三四五六七八九十]{{1,3}}))+)",
        text,
        re.IGNORECASE,
    ):
        first = _parse_small_positive_integer(match.group("first"))
        if first is not None:
            matches.append((match.start(), first))
        for continuation in re.finditer(
            r"(?:和|与|及|、|,|，)\s*(\d{1,3}|[一二两三四五六七八九十]{1,3})",
            match.group("rest"),
        ):
            value = _parse_small_positive_integer(continuation.group(1))
            if value is not None:
                matches.append((match.start() + continuation.start(), value))
    if re.search(r"最优方案|最佳方案|综合最优|best\s+scheme", text, re.IGNORECASE):
        matches.append((0, 1))
    matches.sort(key=lambda item: item[0])
    result: list[int] = []
    for _, value in matches:
        if value not in result:
            result.append(value)
    return result


def _overall_report_mode(text: str) -> str:
    normalized = text.casefold()
    indices = _requested_overall_scheme_indices(text)
    if indices and re.search(r"选择|选中|切换|使用|采用|设为当前|select|use", normalized):
        return "select"
    if len(indices) > 1 or re.search(
        r"比较|对比|区别|差异|哪个更好|孰优|compare|difference|better",
        normalized,
    ):
        return "compare"
    if re.search(
        r"设计参数|循环参数|参数值|(?:方案|它|其|当前|最优|最佳).{0,8}参数|"
        r"参数(?:呢|是多少|是什么|怎么样)|design parameters?|cycle parameters?",
        normalized,
    ):
        return "parameters"
    if re.search(r"为什么|原因|依据|排名|综合最优|更好|why|reason|rank", normalized):
        return "explain"
    return "performance"


def _overall_has_result_request(text: str) -> bool:
    normalized = text.casefold()
    return bool(
        _requested_overall_scheme_indices(text)
        or re.search(
            r"实际性能|最终性能|性能结果|设计点结果|设计参数|详细参数|循环参数|"
            r"推力偏差|实际推力|单位流量推力|耗油率|\bsfc\b|膨胀比|"
            r"设计需求|设计目标|部件目标|进出口|入口条件|出口条件|接口条件|边界条件|仿真边界|"
            r"有哪些方案|几个方案|多少个方案|方案数量|方案列表|"
            r"所有方案|全部方案|每个方案|各个方案|"
            r"(?:参数|性能)(?:呢|是多少|是什么|怎么样|如何|情况)|"
            r"比较|对比|哪个更好|为什么|排名|结果|"
            r"方案.{0,8}(?:怎么样|如何|好不好)|"
            r"actual performance|final performance|design[ -]?point results?|"
            r"design parameters?|component targets?|boundary conditions?|"
            r"specific thrust|thrust error|compare|better|why|rank",
            normalized,
        )
    )


def _is_explicit_whole_engine_workflow(text: str) -> bool:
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


def _ordered_explicit_components(text: str) -> list[str]:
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


def _is_explicit_multi_component_workflow(text: str) -> bool:
    """Recognize an engineering command spanning multiple named components."""

    components = [
        component
        for component in _ordered_explicit_components(text)
        if component != "performance"
    ]
    return len(components) >= 2 and _is_explicit_component_execution_request(text)


def _detect_overall_action(
    text: str, component_state: Mapping[str, Any] | None = None
) -> str:
    """Resolve one safe overall-workspace action with negation and context."""

    normalized = text.casefold()
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return "stop"
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return "status"
    if _is_explicit_whole_engine_workflow(text):
        return "integrated"
    if _is_explicit_multi_component_workflow(text):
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
    ) and not _negates(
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
    ) and not _negates(
        normalized,
        r"重新设计|设计|生成(?:新)?(?:方案)?|创建|"
        r"design|generate|create|redesign",
    )
    if explicit_generation_requested:
        return "design"
    if _overall_target_updates(text) and re.search(
        r"改为|改成|调整|设为|设置|修改|变为|重新|再|目标|"
        r"change|set|update|target",
        normalized,
    ):
        return "design"
    if _implicit_overall_target_update(text, component_state):
        return "design"

    if re.search(r"优化|optimization|optimize", normalized):
        if _negates(normalized, r"优化|optimization|optimize"):
            return "report" if re.search(r"结果|性能|当前|现在|result|performance", normalized) else "chat"
        return "optimize"
    if _overall_has_result_request(text) or re.search(
        r"评估|预测性能|性能预测|evaluate|predict", normalized
    ):
        return "report"
    if re.search(r"仿真|模拟|求解|cfd|fluent|numeca|cfx", normalized):
        return "simulate"
    if _overall_target_updates(text):
        return "design"
    design_requested = bool(
        re.search(r"设计|design", normalized)
    ) and not _negates(normalized, r"设计|design")
    if design_requested:
        return "design"
    return "chat"


def _overall_validation_error(
    target: Mapping[str, Any], candidate_count: int, language: str
) -> str | None:
    labels = {
        "altitude_m": ("飞行高度", "flight altitude"),
        "mach": ("马赫数", "Mach number"),
        "target_thrust_n": ("目标推力", "target thrust"),
        "compressor_inlet_actual_mass_flow_kg_s": (
            "压气机进口实际流量",
            "compressor inlet actual mass flow",
        ),
    }
    units = {
        "altitude_m": "m",
        "mach": "",
        "target_thrust_n": "N",
        "compressor_inlet_actual_mass_flow_kg_s": "kg/s",
    }
    if str(target.get("fuel_type") or "").upper() != "RP3":
        return (
            "The current overall model supports fuel type RP3."
            if language == "en"
            else "当前总体生成模型仅支持燃料牌号 RP3。"
        )
    for key, (minimum, maximum) in _OVERALL_TARGET_BOUNDS.items():
        try:
            value = float(target[key])
        except (KeyError, TypeError, ValueError):
            return (
                f"{labels[key][1]} must be a finite number."
                if language == "en"
                else f"{labels[key][0]}必须是有效数字。"
            )
        if not math.isfinite(value) or value < minimum or value > maximum or (
            key == "target_thrust_n" and value <= 0.0
        ):
            if language == "en":
                if math.isinf(maximum):
                    return f"{labels[key][1]} must be greater than 0 {units[key]}."
                return (
                    f"{labels[key][1]} must be within {minimum:g}–{maximum:g} {units[key]}."
                ).strip()
            if math.isinf(maximum):
                return f"{labels[key][0]}必须大于 0 {units[key]}。"
            return (
                f"{labels[key][0]}必须在 {minimum:g}–{maximum:g} {units[key]} 范围内。"
            ).replace("  范围", " 范围")
    if candidate_count < 1 or candidate_count > 100:
        return (
            "The number of candidates must be between 1 and 100."
            if language == "en"
            else "总体候选方案数量必须在 1–100 之间。"
        )
    return None


def _recover_overall_target_from_candidates(
    component_state: Mapping[str, Any], target: Mapping[str, Any]
) -> dict[str, Any]:
    """Repair the known legacy corruption caused by parsing a scheme number.

    A successful overall design stores its immutable request target on every
    candidate.  That record is the authoritative recovery source when a prior
    failed read-only turn left an out-of-range target in the workspace.
    """

    current = dict(target)
    if _overall_validation_error(current, 1, "en") is None:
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
        saved_lhv = saved.get(
            "fuel_lower_heating_value_kj_kg", saved.get("Burner_fhv")
        )
        if saved_fuel == "RP3" or _is_rp3_lhv(saved_lhv):
            recovered["fuel_type"] = "RP3"
        if _overall_validation_error(recovered, 1, "en") is None:
            return recovered
    return current


def _requested_turbine_candidate_count(text: str) -> int | None:
    """Extract an explicitly requested turbine candidate count."""

    count_token = r"(?<!第)(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})"
    patterns = (
        rf"{count_token}\s*(?:个|套|组)?\s*(?:涡轮)?\s*(?:设计)?\s*(?:方案|候选)",
        rf"(?:生成|设计|给出|提供|列出)\s*{count_token}\s*(?:个|套|组)\s*(?:涡轮)?\s*(?:设计)?\s*(?:方案|候选)?",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is not None:
            value = _parse_small_positive_integer(match.group("count"))
            if value is not None:
                return min(value, 100)
    return None


def _requested_solver_iterations(text: str, *, default: int) -> int:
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


def _requested_solver_cores(text: str, *, default: int) -> int:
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


def _requested_optimization_tolerance(text: str) -> float | None:
    """Read a relative component-target error tolerance from whole-engine text."""

    patterns = (
        rf"(?:与总体目标|总体目标|目标)?(?:相对)?误差\s*(?:要求|控制|保持|需|要)?"
        rf"\s*(?:在|为|小于|不超过|低于|≤|<=)?\s*(?P<value>{_NUMBER})\s*%",
        rf"(?P<value>{_NUMBER})\s*%\s*(?:以内|以下|之内).{{0,8}}(?:误差|目标)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue
        value = float(match.group("value").replace(",", "")) / 100.0
        if 0.0 < value <= 1.0:
            return value
    return None


def _requested_optimization_population(text: str, *, default: int = 50) -> int:
    match = re.search(
        r"(?:优化)?种群(?:规模|数量|数)?\s*(?:为|是|=|：|:)?\s*(?P<count>\d{1,4})",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return default
    value = int(match.group("count"))
    return value if 4 <= value <= 1000 else default


def _requested_optimization_generations(text: str, *, default: int = 100) -> int:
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


def _whole_engine_execution_options(text: str) -> dict[str, Any]:
    """Extract bounded execution controls for the canonical whole-engine run."""

    requested_overall_count = _requested_overall_candidate_count(text)
    overall_candidate_count = requested_overall_count or 10
    requests_multi_component_design = bool(
        re.search(
            r"(?:压气机|压缩机|燃烧室|燃烧器|涡轮|透平).{0,24}多方案|"
            r"多方案.{0,24}(?:压气机|压缩机|燃烧室|燃烧器|涡轮|透平)|"
            r"component.{0,16}(?:multiple|several).{0,16}(?:schemes?|designs?)",
            text,
            re.IGNORECASE,
        )
    )
    component_candidate_count = (
        min(requested_overall_count or 3, 10)
        if requests_multi_component_design
        else 1
    )
    requested_cores = _requested_solver_cores(text, default=0)
    requested_iterations = _requested_solver_iterations(text, default=0)
    normalized = text.casefold()
    optimization_tolerance = _requested_optimization_tolerance(text)
    optimization_enabled = optimization_tolerance is not None or bool(
        re.search(r"优化|optimization|optimise|optimize", normalized, re.IGNORECASE)
        and not _negates(
            normalized, r"优化|optimization|optimise|optimize"
        )
    )
    structural_pattern = r"结构(?:强度)?|强度|structure|structural|strength"
    structural_enabled = bool(
        re.search(structural_pattern, normalized, re.IGNORECASE)
    ) and not _negates(normalized, structural_pattern)
    weak_coupling_enabled = bool(
        re.search(r"弱耦合|weak[ -]?coupling", normalized, re.IGNORECASE)
    ) and not _negates(
        normalized,
        r"弱耦合|weak[ -]?coupling",
    )
    characteristic_enabled = weak_coupling_enabled or bool(
        re.search(r"特性线|特性图|characteristic(?: line| map)?", normalized)
    ) and not _negates(
        normalized,
        r"特性线|特性图|characteristic(?: line| map)?",
    )
    return {
        "overall_candidate_count": min(max(overall_candidate_count, 1), 100),
        "component_candidate_count": component_candidate_count,
        "requested_cores": requested_cores or None,
        "requested_iterations": requested_iterations or None,
        "optimization_enabled": optimization_enabled,
        "optimization_tolerance": optimization_tolerance or 0.03,
        "optimization_population_size": _requested_optimization_population(text),
        "optimization_generations": _requested_optimization_generations(text),
        "structural_enabled": structural_enabled,
        "characteristic_enabled": characteristic_enabled,
        "weak_coupling_enabled": weak_coupling_enabled,
    }


def _requested_turbine_scheme_index(text: str) -> int | None:
    match = re.search(
        r"第\s*(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})\s*(?:个|套|组)?\s*方案",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        match = re.search(
            r"方案\s*(?P<count>\d{1,3})",
            text,
            flags=re.IGNORECASE,
        )
    if match is None:
        return None
    return _parse_small_positive_integer(match.group("count"))


def _requested_combustion_candidate_count(text: str) -> int | None:
    """Extract the requested combustor batch size without treating a scheme index as a count."""

    count_token = r"(?<!第)(?P<count>\d{1,3}|[零一二两三四五六七八九十]{1,3})"
    patterns = (
        rf"{count_token}\s*(?:个|套|组|种)?\s*(?:燃烧室)?\s*(?:设计)?\s*(?:方案|候选)",
        rf"(?:生成|设计|给出|给我|提供|列出|创建|再生成|再给|再来)"
        rf".{{0,12}}?{count_token}\s*(?:个|套|组|种)\s*(?:燃烧室)?\s*(?:方案|候选)?",
        rf"(?:方案|候选)\s*(?:数量|数)\s*(?:为|=|:|：)?\s*{count_token}",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is not None:
            return _parse_candidate_count_token(match.group("count"))
    return None


def _requested_combustion_scheme_indices(text: str) -> list[int]:
    """Return user-facing combustor scheme numbers in conversational order."""

    token = r"(?P<count>\d{1,3}|[一二两三四五六七八九十]{1,3})"
    matches: list[tuple[int, int]] = []
    for pattern in (
        rf"第\s*{token}\s*(?:个|套|组)?\s*方案",
        rf"方案\s*(?:编号|序号|#)?\s*{token}",
        rf"{token}\s*号\s*方案",
    ):
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            value = _parse_small_positive_integer(match.group("count"))
            if value is not None:
                matches.append((match.start(), value))
    if matches:
        first_position = min(position for position, _ in matches)
        suffix = text[first_position:]
        for match in re.finditer(
            rf"(?:和|与|及|、|,|，)\s*(?:方案)?\s*{token}",
            suffix,
            flags=re.IGNORECASE,
        ):
            value = _parse_small_positive_integer(match.group("count"))
            if value is not None:
                matches.append((first_position + match.start(), value))
    ordered: list[int] = []
    for _, value in sorted(matches):
        if value not in ordered:
            ordered.append(value)
    return ordered


def _turbine_optimization_options(text: str) -> dict[str, Any]:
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
            value = _parse_small_positive_integer(match.group("count"))
            if value is not None:
                options[field] = value
            break
    return options


def _negates(text: str, nouns: str) -> bool:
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


_DEEP_COMPONENT_ACTIONS = {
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

_DEEP_COMPONENT_CAPABILITIES = {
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


def _deep_component_task_plan(
    component: str,
    text: str,
    component_state: Mapping[str, Any],
    fallback_plan: list[str],
) -> list[str]:
    """Plan one non-compressor engineering turn with one validated LLM call."""

    allowed = _DEEP_COMPONENT_ACTIONS[component]
    candidates = component_state.get("candidates")
    candidate_count = len(candidates) if isinstance(candidates, list) else 0
    prompt = f"""你是 EngineAgent 的统一任务规划器。四个部件使用相同的规划合同，
当前数据范围为 {component}。只规划用户明确要求的动作，不执行工具。

部件能力：{_DEEP_COMPONENT_CAPABILITIES[component]}
允许动作：{', '.join(sorted(allowed))}

当前状态：已有方案数={candidate_count}；当前方案={component_state.get('selected_scheme_index') or 1}；
已有设计={bool(component_state.get('design_params') or candidates)}；
已有CFD={bool(component_state.get('cfd_performance') or component_state.get('cfd_performance_by_scheme'))}。

用户输入：{text}

返回 JSON：
{{"actions": ["按用户要求顺序排列的允许动作"], "reasoning_summary": "一句话规划理由"}}

规则：
1. 多步骤必须全部保留并保持顺序；不要因为动作类型相同而合并不同步骤。
2. “不要/不启动/无需”否定的动作不得进入 actions。
3. 查询已有参数、性能、比较或表格用 report，不得重新设计或评估。
4. 只有用户明确要求仿真、求解或全流程时才可使用 simulate/integrated。
5. 无法可靠判断时返回 chat，不要猜测启动工程任务。"""
    try:
        llm = create_llm(
            temperature=0.1,
            timeout_seconds=120.0,
            max_retries=0,
            max_tokens=1024,
        )
        response = track_llm_call(
            llm,
            [HumanMessage(content=prompt)],
            caller="component_coordinator",
            task_label=f"{component}_task_planning",
        )
        parsed = extract_json_from_text(str(getattr(response, "content", "")))
    except Exception as exc:
        print(f"[ComponentPlanner] 深度规划失败，回退快速规划: {type(exc).__name__}")
        return fallback_plan
    raw_actions = parsed.get("actions") if isinstance(parsed, Mapping) else None
    if not isinstance(raw_actions, list):
        return fallback_plan
    actions: list[str] = []
    for raw_action in raw_actions:
        action = str(raw_action).strip().lower()
        if action in allowed and action not in actions:
            actions.append(action)
    if not actions:
        return fallback_plan
    if len(actions) > 8:
        return fallback_plan
    if any(action in {"stop", "status"} for action in actions):
        return [next(action for action in actions if action in {"stop", "status"})]
    normalized = text.casefold()
    if _negates(normalized, r"仿真|模拟|求解|cfd|fluent|numeca|cfx|全流程"):
        actions = [action for action in actions if action not in {"simulate", "integrated"}]
    if _negates(normalized, r"优化|optimization|optimize"):
        actions = [action for action in actions if action != "optimize"]
    if _negates(normalized, r"设计|生成(?:新)?方案|design"):
        actions = [action for action in actions if action != "design"]
    required_actions = [
        action for action in fallback_plan if action not in {"chat", "report"}
    ]
    if required_actions and any(action not in actions for action in required_actions):
        return fallback_plan
    if fallback_plan != ["chat"] and actions == ["chat"]:
        return fallback_plan
    if fallback_plan != ["chat"] and any(
        action not in fallback_plan for action in actions
    ):
        return fallback_plan
    return actions or fallback_plan


def _component_plan_needs_deep_reasoning(
    text: str, fallback_plan: list[str]
) -> bool:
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


def _turbine_task_plan(text: str) -> list[str]:
    """Build a deterministic, negation-aware turbine task sequence."""

    normalized = text.casefold()
    if (
        _requested_turbine_scheme_index(text) is not None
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
    if re.search(
        r"特性线|特性图|characteristic|\bmap\b", normalized
    ) and not _negates(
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
        if negated_by and _negates(normalized, negated_by):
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
                r"重新设计|生成.{0,8}方案|"
                r"设计(?:一个|新的|涡轮|当前|第?\s*\d+个).{0,8}方案",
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
                r"重新设计|生成.{0,8}方案|"
                r"设计(?:一个|新的|涡轮|当前|第?\s*\d+个).{0,8}方案",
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
    if "design" in result and any(
        action in result for action in ("visualize", "simulate", "structural")
    ) and "evaluate" not in result:
        result.insert(result.index("design") + 1, "evaluate")
    return result or ["chat"]


def _combustion_task_plan(
    text: str, component_state: Mapping[str, Any] | None = None
) -> list[str]:
    """Build a deterministic combustor plan with read-only follow-up semantics."""

    normalized = text.casefold()
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return ["stop"]
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return ["status"]
    if _combustion_field_image_request(text):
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
            r"(?:选择|选中|切换|使用|采用).{0,8}方案|"
            r"方案.{0,8}(?:选择|选中|切换|使用|采用)",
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
    if simulate_match is not None and _negates(
        normalized, r"全流程|仿真|模拟|求解|cfd|fluent"
    ):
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
        return ["report"] if (component_state or {}).get("candidates") and re.search(
            r"方案|这个|当前|它|这些", normalized
        ) else ["chat"]
    positions.sort(key=lambda item: item[0])
    result: list[str] = []
    for _, action in positions:
        if action not in result:
            result.append(action)
    if "design" in result:
        result = ["design", *(item for item in result if item != "design")]
    return result


def _compressor_cross_component_plan(text: str) -> list[str]:
    """Project the canonical compressor planner into cross-component actions."""

    normalized = parse_task_sequence(text, None, None)
    tasks = list(normalized.get("tasks") or [])
    subtypes = normalized.get("task_subtypes")
    subtypes = subtypes if isinstance(subtypes, Mapping) else {}
    actions: list[str] = []
    for task_id in tasks:
        task_id = str(task_id)
        task_type = task_base_type(task_id)
        subtype = str(subtypes.get(task_id) or "")
        action = (
            subtype
            if task_type == "simulate"
            and subtype in {"structural", "characteristic", "postprocess"}
            else "simulate"
            if task_type == "simulate"
            else task_type
        )
        if action != "chat" and action not in actions:
            actions.append(action)
    return actions


def _cross_component_stage_plan(text: str) -> list[dict[str, str]]:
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
            for component in _ordered_explicit_components(planning_clause)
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
                actions = _compressor_cross_component_plan(planning_clause)
            elif component == "combustion":
                actions = _combustion_task_plan(planning_clause, {})
            else:
                actions = _turbine_task_plan(planning_clause)
            for action in actions:
                if action in {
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
                }:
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
            _negates(
                normalized, r"仿真|模拟|求解|cfd|fluent|numeca|cfx|simulation|solve"
            )
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:cfd|simulation|solve|fluent|numeca|cfx)",
                normalized,
            )
        ):
            continue
        if action == "structural" and (
            _negates(
                normalized, r"结构(?:强度)?|强度|应力|structural|strength|stress"
            )
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:structural|strength|stress)",
                normalized,
            )
        ):
            continue
        if action == "characteristic" and (
            _negates(
                normalized, r"特性线|特性图|characteristic|performance\s+map"
            )
            or re.search(
                r"(?:do\s+not|don't|without|no)\b[^.;。]{0,80}"
                r"(?:characteristic|performance\s+map)",
                normalized,
            )
        ):
            continue
        if action == "visualize" and (
            _negates(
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


_TURBINE_BOUNDARY_FIELDS = (
    "inlet_total_temperature_k",
    "inlet_total_pressure_pa",
    "outlet_static_pressure_pa",
    "rotation_speed_rpm",
)


def _turbine_boundary_updates(text: str) -> dict[str, float]:
    definitions = {
        "inlet_total_temperature_k": ("入口总温", "K"),
        "inlet_total_pressure_pa": ("入口总压", "Pa"),
        "outlet_static_pressure_pa": ("出口静压|出口平均静压", "Pa"),
        "rotation_speed_rpm": ("转速", "rpm"),
    }
    updates: dict[str, float] = {}
    for field, (label, default_unit) in definitions.items():
        match = re.search(
            rf"(?:{label})\s*(?:改为|设为|设置为|是|=|:|：)?\s*({_NUMBER})\s*(kpa|mpa|pa|atm|k|rpm|rev\s*min\^-1)?",
            text,
            flags=re.IGNORECASE,
        )
        if match is None:
            continue
        value = float(match.group(1))
        unit = str(match.group(2) or default_unit).lower().replace(" ", "")
        if field.endswith("pressure_pa"):
            value *= {"pa": 1.0, "kpa": 1000.0, "mpa": 1_000_000.0, "atm": 101325.0}.get(
                unit, 1.0
            )
        if value <= 0 or not math.isfinite(value):
            continue
        updates[field] = value
    return updates


def _turbine_boundary_confirmation_message(
    target: Mapping[str, Any],
    boundaries: Mapping[str, Any],
    component_state: Mapping[str, Any],
    task_plan: list[str],
    controls: Mapping[str, Any] | None = None,
) -> str:
    scheme = int(component_state.get("selected_scheme_index") or 1)
    optimization = "是" if "optimize" in task_plan else "否"
    cores = int((controls or {}).get("cores") or 40)
    return (
        "⚠️ **涡轮设计点仿真边界条件确认**\n\n"
        f"当前方案：方案{scheme}\n\n"
        "设计目标（用于方案生成与性能校核）：\n"
        f"- 流量：{float(target['mass_flow_kg_s']):.6g} kg/s\n"
        f"- 总压膨胀比：{float(target['expansion_ratio']):.6g}\n"
        f"- 等熵效率：{float(target['isentropic_efficiency']) * 100:.4f}%\n\n"
        "CFX设计点求解边界：\n"
        f"- 入口总温：{float(boundaries['inlet_total_temperature_k']):.6f} K\n"
        f"- 入口总压：{float(boundaries['inlet_total_pressure_pa']):.6f} Pa\n"
        f"- 出口平均静压：{float(boundaries['outlet_static_pressure_pa']):.6f} Pa\n"
        f"- 转速：{float(boundaries['rotation_speed_rpm']):.6f} rpm\n"
        f"- 求解配置：{cores}核\n"
        f"- 本次是否先优化：{optimization}\n"
        "- 特性线：不执行\n\n"
        "请回复“确认”开始；如需修改，请按 K、Pa、rpm 给出，例如："
        "“入口总温改为1130 K，出口静压改为73500 Pa”。回复“取消”则不启动仿真。"
    )


_COMBUSTION_FIXED_CONDITION_DEFAULTS = {
    "air_mass_flow_kg_s": 0.17,
    "fuel_mass_flow_kg_s": 0.0032,
    "operating_pressure_pa": 183559.0,
    "fuel_temperature_k": 700.0,
    "air_temperature_k": 424.0,
    "fuel_lower_heating_value_j_kg": 43_200_000.0,
}


def _combustion_simulation_conditions(
    component_state: Mapping[str, Any], text: str
) -> dict[str, Any]:
    """Build the fixed combustor design-point inputs without discarding overall LHV."""

    inherited = component_state.get("overall_fixed_cfd")
    conditions = dict(inherited) if isinstance(inherited, Mapping) else {}
    for key, value in _COMBUSTION_FIXED_CONDITION_DEFAULTS.items():
        conditions.setdefault(key, value)
    confirmed = component_state.get("confirmed_simulation_boundaries")
    if isinstance(confirmed, Mapping):
        for key in _COMBUSTION_FIXED_CONDITION_DEFAULTS:
            if confirmed.get(key) is not None:
                conditions[key] = float(confirmed[key])
    default_iterations = int(conditions.get("iterations") or 10)
    default_cores = int(conditions.get("cores") or 24)
    confirmed_controls = component_state.get("confirmed_simulation_controls")
    controls = confirmed_controls if isinstance(confirmed_controls, Mapping) else {}
    conditions["iterations"] = int(
        controls.get("iterations")
        or _requested_solver_iterations(text, default=default_iterations)
    )
    conditions["cores"] = int(
        controls.get("cores")
        or _requested_solver_cores(text, default=default_cores)
    )
    return conditions


def _combustion_boundary_confirmation_message(
    target: Mapping[str, Any],
    conditions: Mapping[str, Any],
    component_state: Mapping[str, Any],
) -> str:
    scheme = int(component_state.get("selected_scheme_index") or 1)
    return (
        "⚠️ **燃烧室固定设计点仿真边界条件确认**\n\n"
        f"当前方案：方案{scheme}\n\n"
        "设计目标（用于方案生成与结果校核）：\n"
        f"- 燃烧效率：{float(target['efficiency_target']) * 100:.4f}%\n"
        f"- 总压损失目标：{float(target['pressure_loss_target_pct']):.6g}%\n"
        f"- 温升目标：{float(target['temperature_rise_target_k']):.6g} K\n"
        f"- 全环空气流量目标：{float(target['air_mass_flow_kg_s']):.6g} kg/s\n\n"
        "Fluent 固定设计点求解边界：\n"
        f"- 1/5 扇区空气质量流量：{float(conditions['air_mass_flow_kg_s']):.6g} kg/s\n"
        f"- 1/5 扇区燃料质量流量：{float(conditions['fuel_mass_flow_kg_s']):.6g} kg/s\n"
        f"- 折算全环空气质量流量：{float(conditions['air_mass_flow_kg_s']) * COMBUSTION_SECTOR_COUNT:.6g} kg/s\n"
        f"- 折算全环燃料质量流量：{float(conditions['fuel_mass_flow_kg_s']) * COMBUSTION_SECTOR_COUNT:.6g} kg/s\n"
        f"- 操作压力：{float(conditions['operating_pressure_pa']):.6f} Pa\n"
        f"- 燃料入口温度：{float(conditions['fuel_temperature_k']):.6f} K\n"
        f"- 空气入口温度：{float(conditions['air_temperature_k']):.6f} K\n"
        f"- 燃料低热值：{float(conditions['fuel_lower_heating_value_j_kg']):.6g} J/kg\n"
        f"- 求解配置：{int(conditions['cores'])}核\n"
        "- 边界来源：总体全环空气流量按 5 个相同扇区分配后送入 Fluent；燃料低热值继承当前总体方案。\n\n"
        "请回复“确认”开始；回复“取消”则不启动 Fluent。"
    )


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


def _updated_target(
    component: str,
    text: str,
    previous: Mapping[str, Any],
) -> dict[str, Any]:
    target = dict(previous.get("target") or {})
    if component == "performance":
        if "fuel_type" not in target and _is_rp3_lhv(
            target.get("fuel_lower_heating_value_kj_kg")
        ):
            target["fuel_type"] = "RP3"
        target = _recover_overall_target_from_candidates(previous, target)
        overall_action = _detect_overall_action(text, previous)
        fields = (
            _overall_target_updates(text)
            if overall_action in {"design", "integrated"}
            else {}
        )
        if not fields and overall_action in {"design", "integrated"}:
            fields = _implicit_overall_target_update(text, previous)
        defaults = _OVERALL_DEFAULT_TARGET
    elif component == "turbine":
        fields = {
            "mass_flow_kg_s": _extract_number(
                text, ("质量流量", "流量", "mass flow", "massflow")
            ),
            "expansion_ratio": _extract_number(
                text, ("总压膨胀比", "膨胀比", "压比", "expansion ratio")
            ),
            "isentropic_efficiency": _percent_fraction(
                _extract_number(text, ("等熵效率", "效率", "efficiency"))
            ),
        }
        defaults = {
            "mass_flow_kg_s": 0.8628,
            "expansion_ratio": 2.073,
            "isentropic_efficiency": 0.8743,
        }
    else:
        fields = {
            "efficiency_target": _percent_fraction(
                _extract_number(text, ("燃烧效率", "效率", "efficiency"))
            ),
            "pressure_loss_target_pct": _extract_number(
                text, ("总压损失", "压力损失", "压损", "pressure loss")
            ),
            "temperature_rise_target_k": _extract_number(
                text, ("温升", "temperature rise")
            ),
            "air_mass_flow_kg_s": _extract_number(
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
        return _detect_overall_action(text, component_state)
    if component == "combustion":
        return _combustion_task_plan(text, component_state)[0]
    normalized = text.casefold()
    if component == "turbine" and is_b2b_postprocess_request(text):
        return "postprocess"
    if re.search(r"停止|终止|取消|\bstop\b|\bcancel\b", normalized):
        return "stop"
    if re.search(r"状态|进度|怎么样了|\bstatus\b|\bprogress\b", normalized):
        return "status"
    if component == "turbine" and re.search(
        r"结构|强度|应力|structural|stress", normalized
    ) and not _negates(
        normalized,
        r"结构(?:分析)?|强度(?:分析)?|应力(?:分析)?|structural|stress",
    ):
        return "structural"
    if component == "turbine" and re.search(
        r"特性线|特性图|characteristic|map", normalized
    ) and not _negates(
        normalized, r"特性线|特性图|characteristic|map"
    ):
        return "characteristic"
    if re.search(
        r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx", normalized
    ) and not _negates(
        normalized, r"全流程|仿真|模拟|求解|cfd|fluent|numeca|cfx"
    ):
        return "simulate"
    if re.search(r"优化|optimization|optimize", normalized) and not _negates(
        normalized, r"优化|optimization|optimize"
    ):
        return "optimize"
    if re.search(
        r"几何|可视化|预览|三维|3d|visual|"
        r"展示.{0,6}(?:几何|三维|模型|图片|叶片|叶型|结构)",
        normalized,
    ):
        return "visualize"
    if re.search(r"评估|预测性能|性能预测|evaluate|predict", normalized):
        return "evaluate"
    if re.search(r"设计|生成|方案|目标|design|generate", normalized):
        return "design"
    return "chat"


def _overall_plan_message(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    language: str = "zh",
) -> str | None:
    is_en = language == "en"
    if action == "design":
        requested_count = _requested_overall_candidate_count(text)
        count = 10 if requested_count is None else requested_count
        if is_en:
            return (
                "📋 **Task plan — Overall multi-scheme design**\n\n"
                f"1. **Generate {count} candidates** → "
                "2. **Calculate every design point** → "
                "3. **Rank by thrust error + actual compressor-flow error, then SFC** → "
                "4. **Publish all schemes, performance and design parameters**\n\n"
                "> This process does not start GA, PSO or another optimizer."
            )
        return (
            "📋 **任务规划** — 总体多方案设计\n\n"
            f"① **生成 {count} 个总体候选方案** → "
            "② **逐方案计算设计点性能** → "
            "③ **按推力误差＋压气机实际流量误差主排序，SFC 次级排序** → "
            "④ **发布全部方案、设计点性能及设计参数**\n\n"
            "> 本流程执行候选生成、热力设计点求解和排序，不启动 GA/PSO 优化器。"
        )
    if action == "report":
        count = len(component_state.get("candidates") or [])
        mode = _overall_report_mode(text)
        if is_en:
            purpose = {
                "select": "select and load the requested scheme",
                "compare": "compare the requested schemes and explain their ranking",
                "parameters": "show the requested design parameters",
                "explain": "explain the ranking of the existing schemes",
            }.get(mode, "show existing design-point performance")
            suffix = f" ({count} candidates)" if count else ""
            return (
                "📋 **Task plan — Read existing overall results**\n\n"
                f"1. **Load the latest overall design{suffix}** → 2. **{purpose.capitalize()}**\n\n"
                "> This request does not regenerate candidates or create an engineering run."
            )
        purpose = {
            "select": "切换当前总体方案并发布其参数与性能",
            "compare": "比较指定方案并解释综合排序",
            "parameters": "发布指定方案的设计参数",
            "explain": "解释现有方案的综合排序",
        }.get(mode, "汇总指定方案的设计点计算性能")
        suffix = f"（共 {count} 个候选）" if count else ""
        return (
            "📋 **任务规划** — 查询已有总体结果\n\n"
            f"① **读取本会话最近一次总体设计{suffix}** → "
            f"② **{purpose}**\n\n"
            "> 该查询不会重新生成方案，也不会创建新的工程运行。"
        )
    if action == "multi_component":
        stages = _cross_component_stage_plan(text)
        if not stages:
            return None
        route = " → ".join(
            f"{_component_name(stage['component_id'], language)} · "
            f"{_component_action_label(stage['component_id'], stage['action'], language)}"
            for stage in stages
        )
        if is_en:
            return (
                "📋 **Chief designer plan — Requested cross-component workflow**\n\n"
                f"{route}\n\n"
                "> Each result returns to the chief designer before the next stage. "
                "Only explicitly requested stages are executed."
            )
        return (
            "📋 **总师任务规划** — 用户指定的跨部件流程\n\n"
            f"{route}\n\n"
            "> 每个阶段完成后先返回总师决策，再调度下一阶段；"
            "只执行用户明确要求的步骤。"
        )
    if action == "integrated":
        options = _whole_engine_execution_options(text)
        overall_count = int(options["overall_candidate_count"])
        component_count = int(options["component_candidate_count"])
        cores = options["requested_cores"]
        optimization_enabled = bool(options["optimization_enabled"])
        optimization_tolerance_pct = float(options["optimization_tolerance"]) * 100.0
        optimization_population = int(options["optimization_population_size"])
        optimization_generations = int(options["optimization_generations"])
        controls = (
            f"{cores} cores" if is_en and cores
            else f"{cores} 核" if cores
            else "component defaults" if is_en
            else "各部件默认求解设置"
        )
        exclusions_en: list[str] = []
        exclusions_zh: list[str] = []
        if not options["characteristic_enabled"]:
            exclusions_en.append("characteristic maps")
            exclusions_zh.append("特性线")
        if not options["structural_enabled"]:
            exclusions_en.append("structural analysis")
            exclusions_zh.append("结构强度")
        compressor_structural_en = (
            ", then run the structural check"
            if options["structural_enabled"]
            else ""
        )
        turbine_structural_en = (
            ", then run the rotor structural check"
            if options["structural_enabled"]
            else ""
        )
        compressor_structural_zh = (
            "、结构强度校核" if options["structural_enabled"] else ""
        )
        turbine_structural_zh = (
            "、转子结构强度校核" if options["structural_enabled"] else ""
        )
        compressor_characteristic_en = (
            ", then calculate the 100% speed characteristic"
            if options["characteristic_enabled"]
            else ""
        )
        turbine_characteristic_en = compressor_characteristic_en
        compressor_characteristic_zh = (
            "、100%转速特性计算" if options["characteristic_enabled"] else ""
        )
        turbine_characteristic_zh = compressor_characteristic_zh
        weak_coupling_en = (
            "5. **Overall agent:** run the 0-D weak-coupling match → "
            if options["weak_coupling_enabled"]
            else ""
        )
        weak_coupling_zh = (
            "⑤ **总体智能体：**执行 0D 弱耦合匹配 → "
            if options["weak_coupling_enabled"]
            else ""
        )
        final_assembly_en = "6" if options["weak_coupling_enabled"] else "5"
        final_assembly_zh = "⑥" if options["weak_coupling_enabled"] else "⑤"
        if is_en:
            exclusions = ", ".join(exclusions_en) or "none"
            optimization_note = (
                f"; after surrogate evaluation, optimize only an over-tolerance compressor or "
                f"turbine best scheme against the overall targets (tolerance "
                f"{optimization_tolerance_pct:g}%, population {optimization_population}, "
                f"{optimization_generations} generations)"
                if optimization_enabled
                else "; conditional component optimization is not requested"
            )
            return (
                "📋 **Chief designer plan — Coupled whole-engine workflow**\n\n"
                f"1. **Overall agent:** generate and rank {overall_count} schemes → "
                f"2. **Compressor agent:** generate {component_count} schemes, select the best, "
                "build geometry, run the design point and postprocess"
                f"{compressor_characteristic_en}{compressor_structural_en} → "
                f"3. **Combustor agent:** generate {component_count} schemes, select the best, "
                "build geometry, run the design point and postprocess → "
                f"4. **Turbine agent:** generate {component_count} aerodynamic schemes, evaluate "
                "their surrogate performance, select the best, build geometry, run the design "
                f"point and postprocess{turbine_characteristic_en}{turbine_structural_en} → "
                f"{weak_coupling_en}"
                f"{final_assembly_en}. **Overall agent:** assemble whole-engine geometry and summarize targets, "
                "parameters and actual performance\n\n"
                f"> Solver controls: {controls}{optimization_note}; excluded: {exclusions}."
            )
        exclusions = "、".join(exclusions_zh) or "无"
        optimization_note = (
            f"；压气机和涡轮在代理模型评估后按总体目标校核，最大相对误差超过 "
            f"{optimization_tolerance_pct:g}% 时仅优化当前最佳方案，种群 "
            f"{optimization_population}、优化 {optimization_generations} 轮，随后重新评估"
            if optimization_enabled
            else "；本次未要求误差驱动的部件优化"
        )
        return (
            "📋 **总师任务规划** — 整机流程\n\n"
            f"① **总体智能体：**生成并排序 {overall_count} 个总体方案 → "
            f"② **压气机智能体：**生成 {component_count} 个方案、选择最优、几何造型、"
            f"设计点仿真与后处理{compressor_characteristic_zh}{compressor_structural_zh} → "
            f"③ **燃烧室智能体：**生成 {component_count} 个方案、选择最优、几何造型、"
            "设计点仿真与后处理 → "
            f"④ **涡轮智能体：**生成 {component_count} 个气动方案、代理模型性能评估、"
            f"选择最优、几何造型、设计点仿真与后处理{turbine_characteristic_zh}{turbine_structural_zh} → "
            f"{weak_coupling_zh}"
            f"{final_assembly_zh} **总体智能体：**装配整机几何并汇总各部件目标、参数和实际性能\n\n"
            f"> 求解设置：{controls}{optimization_note}；跳过：{exclusions}。"
        )
    if action == "visualize":
        return (
            "📋 **Task plan**\n\n1. **Validate the compressor, combustor and turbine geometry** → "
            "2. **Assemble the whole-engine 3-D scene** → 3. **Publish it to the workspace**"
            if is_en
            else (
                "📋 **任务规划**\n\n① **校验压气机、燃烧室和涡轮几何** → "
                "② **装配整机三维场景** → ③ **发布到总体工作区**"
            )
        )
    if action == "status":
        return (
            "📋 **Task plan**\n\n1. **Read the latest overall run** → 2. **Report its saved state without recalculation**"
            if is_en
            else "📋 **任务规划**\n\n① **读取最近总体运行** → ② **汇报已保存状态，不重新计算**"
        )
    if action == "stop":
        return (
            "📋 **Task plan**\n\n1. **Check for an active overall task** → 2. **Return the stop result without starting a new run**"
            if is_en
            else "📋 **任务规划**\n\n① **检查是否存在运行中的总体任务** → ② **返回停止结果，不启动新运行**"
        )
    if action in {"optimize", "simulate"}:
        capability = "optimizer" if action == "optimize" else "standalone overall CFD solver"
        return (
            f"📋 **Task plan**\n\n1. **Check the requested capability** → 2. **Explain that no {capability} will be started**"
            if is_en
            else "📋 **任务规划**\n\n① **检查总体工作区能力** → ② **说明当前不会启动对应工程程序**"
        )
    if action == "chat":
        return (
            "📋 **Task plan — Overall knowledge query**\n\n"
            "1. **Read the current conversation context** → "
            "2. **Answer the requested concept without creating an engineering run**"
            if is_en
            else "📋 **任务规划** — 总体知识问答\n\n"
            "① **读取当前会话上下文** → ② **解释用户询问的概念，不创建工程运行**"
        )
    return None


def _announce_component_plan(
    component: str,
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    *,
    task_plan: list[str] | None = None,
    language: str = "zh",
    planning_mode: str = "deep",
) -> None:
    tasks = list(task_plan or [action])
    if not tasks:
        return

    if component == "performance" and tasks in (["integrated"], ["multi_component"]):
        message = _overall_plan_message(
            tasks[0],
            text,
            component_state,
            language,
        )
        if message:
            mode_label = (
                "Deep thinking" if planning_mode == "deep" else "Fast"
            ) if language == "en" else (
                "深度思考" if planning_mode == "deep" else "快速"
            )
            message += (
                f"\n\n> Planning mode: **{mode_label}**"
                if language == "en"
                else f"\n\n> 规划模式：**{mode_label}**"
            )
            _send_thinking(message, "plan")
        return

    notes: list[str] = []
    if component == "performance" and "design" in tasks:
        count = _requested_overall_candidate_count(text)
        notes.append(
            (
                f"Generate {10 if count is None else count} overall candidates, calculate every "
                "design point and rank them; no GA/PSO optimizer is started"
            )
            if language == "en"
            else (
                f"生成 {10 if count is None else count} 个总体候选方案，逐方案计算设计点性能并排序；"
                "不启动 GA、PSO 优化器"
            )
        )
    if component == "performance" and "report" in tasks:
        notes.append(
            "Read saved results only; do not regenerate candidates or create an engineering run"
            if language == "en"
            else "只读取已有总体结果，不重新生成方案或创建工程运行"
        )
    if component == "performance" and "integrated" in tasks:
        notes.append(
            "Overall → compressor → combustor → turbine → whole-engine summary"
            if language == "en"
            else "总体 → 压气机 → 燃烧室 → 涡轮 → 整机性能汇总"
        )
    if component == "turbine" and "simulate" in tasks:
        notes.extend(
            [
                (
                    f"CFD uses {_requested_solver_cores(text, default=40)} cores"
                    if language == "en"
                    else f"CFD 使用{_requested_solver_cores(text, default=40)}核"
                ),
                (
                    "Optimization runs only when it is explicitly included in this plan"
                    if "optimize" in tasks
                    else "The current scheme is used directly; optimization is not started automatically"
                )
                if language == "en"
                else (
                    "仅在本计划明确包含优化时执行优化"
                    if "optimize" in tasks
                    else "直接使用当前方案，不自动优化"
                ),
            ]
        )
    if component == "turbine" and "postprocess" in tasks:
        notes.append(
            "Read the saved .res only; do not start NUMECA or CFX"
            if language == "en"
            else "只读取已有 .res，不启动 NUMECA 或 CFX 求解器"
        )
    if component == "combustion" and "design" in tasks:
        requested_count = _requested_combustion_candidate_count(text)
        notes.append(
            f"Generate {requested_count or 1} distinct candidate schemes"
            if language == "en"
            else f"本次生成 {requested_count or 1} 个互不重复候选方案"
        )
    if component == "combustion" and "simulate" in tasks:
        notes.append(
            (
                "Use the fixed design point with "
                f"{_requested_solver_cores(text, default=24)} cores"
            )
            if language == "en"
            else (
                "仿真采用固定设计点，"
                f"{_requested_solver_cores(text, default=24)}核"
            )
        )

    if len(tasks) == 1:
        task = tasks[0]
        agent_label = _component_agent_label(component, task, language)
        task_label = _component_action_label(component, task, language)
        if language == "en":
            message = (
                "📋 **Task plan**\n\n"
                f"I will use the **{agent_label}** to complete the “{task_label}” task."
            )
        else:
            message = (
                "📋 **任务规划**\n\n"
                f"我将使用 **{agent_label}** 完成「{task_label}」任务。"
            )
    else:
        circled_digits = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
        workflow = []
        for index, task in enumerate(tasks):
            number = circled_digits[index] if index < len(circled_digits) else str(index + 1)
            workflow.append(
                f"{number} **{_component_agent_label(component, task, language)}**"
                f"（{_component_action_label(component, task, language)}）"
            )
        if language == "en":
            message = (
                "📋 **Task plan — Multi-step workflow detected**\n\n"
                "**Execution route:**\n" + "  →  ".join(workflow)
            )
        else:
            message = (
                "📋 **任务规划** — 检测到多步骤工作流\n\n"
                "**执行路线：**\n" + "  →  ".join(workflow)
            )
    if notes:
        separator = "; " if language == "en" else "；"
        message += "\n\n> " + separator.join(notes) + "." if language == "en" else "\n\n> " + separator.join(notes) + "。"
    mode_label = (
        "Deep thinking" if planning_mode == "deep" else "Fast"
    ) if language == "en" else (
        "深度思考" if planning_mode == "deep" else "快速"
    )
    message += (
        f"\n\n> Planning mode: **{mode_label}**"
        if language == "en"
        else f"\n\n> 规划模式：**{mode_label}**"
    )
    _send_thinking(message, "plan")


def _run_id(text: str, state: Mapping[str, Any]) -> str | None:
    match = _RUN_ID.search(text)
    if match is not None:
        return match.group(0)
    return state.get("simulation_run_id") or state.get("last_run_id")


def _invoke(
    component: str,
    tool: str,
    payload: Mapping[str, Any],
    state: MultiAgentState,
) -> dict[str, Any]:
    result = invoke_registered_tool(component, tool, payload, state=state)
    if not isinstance(result, Mapping):
        return {"result": result}
    return dict(result)


def _stage_status(result: Mapping[str, Any]) -> str:
    if result.get("skipped"):
        return "success"
    if result.get("error"):
        return "failed"
    raw_status = str(result.get("status") or result.get("pipeline_status") or "").casefold()
    if raw_status in {"error", "failed", "failure", "cancelled", "stopped"}:
        return "failed"
    if result.get("results_usable") is False:
        return "failed"
    if result.get("publish_partial") or raw_status in {
        "partial",
        "not_converged",
        "completed_with_warnings",
    }:
        return "partial"
    return "success"


def _checkpoint_pipeline(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
    pipeline: Mapping[str, Any],
) -> None:
    state["component_state"] = {
        **deepcopy(dict(component_state)),
        "whole_engine_pipeline": deepcopy(dict(pipeline)),
        "last_action": "integrated",
    }


def _completed_pipeline_state_projection(
    pipeline: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep completed pipeline continuity without duplicating full tool payloads."""

    projected = {
        key: deepcopy(pipeline[key])
        for key in (
            "pipeline_version",
            "pipeline_status",
            "stage_order",
            "stage_task_ids",
            "task_subtypes",
            "current_stage_index",
            "target",
            "target_bridge",
            "solver_policy",
            "component_statuses",
            "component_runs",
            "component_performance",
            "characteristic_executed",
            "weak_coupling_executed",
            "summary_run_id",
            "summary_path",
            "design_report_path",
            "intermediate_results",
        )
        if pipeline.get(key) is not None
    }
    stages = pipeline.get("stages")
    if isinstance(stages, Mapping):
        projected["stages"] = {
            str(stage): {
                key: deepcopy(value)
                for key, value in record.items()
                if key in {"component_id", "tool", "status"}
            }
            | (
                {"run_id": record["result"].get("run_id")}
                if isinstance(record, Mapping)
                and isinstance(record.get("result"), Mapping)
                and record["result"].get("run_id")
                else {}
            )
            for stage, record in stages.items()
            if isinstance(record, Mapping)
        }
    return projected


def _completed_integrated_result_projection(
    result: Mapping[str, Any],
) -> dict[str, Any]:
    """Project one finished whole-engine result into resumable session state."""

    projected = {
        key: deepcopy(result[key])
        for key in (
            "component_id",
            "run_id",
            "overall_run_id",
            "pipeline_version",
            "pipeline_status",
            "target",
            "target_bridge",
            "best_design",
            "candidates",
            "candidate_count",
            "valid_candidate_count",
            "design_params",
            "component_statuses",
            "component_runs",
            "component_performance",
            "summary_path",
            "design_report_path",
            "visualization_path",
            "visualization_json_path",
            "results_usable",
            "publish_partial",
            "characteristic_executed",
            "characteristic_results",
            "weak_coupling_executed",
            "weak_coupling",
            "solver_policy",
            "error",
        )
        if result.get(key) is not None
    }
    pipeline = result.get("whole_engine_pipeline")
    if isinstance(pipeline, Mapping):
        projected["whole_engine_pipeline"] = _completed_pipeline_state_projection(
            pipeline
        )
    return projected


def _component_stage_workspace_update(
    state: MultiAgentState,
    component: str,
    component_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Publish one ordinary component stage to its shared Web workspace."""

    workspaces = deepcopy(state.get("component_workspaces") or {})
    workspace = deepcopy(workspaces.get(component) or {})
    snapshot = deepcopy(dict(component_state))
    workspace["component_state"] = snapshot
    design_params = snapshot.get("design_params")
    if isinstance(design_params, Mapping):
        workspace["design_params"] = deepcopy(dict(design_params))
    target = snapshot.get("target")
    if isinstance(target, Mapping):
        workspace["performance_targets"] = deepcopy(dict(target))
    workspaces[component] = workspace
    state["component_workspaces"] = workspaces
    return {
        "component_id": component,
        "component_state": snapshot,
        "design_params": deepcopy(workspace.get("design_params")),
    }


def _pipeline_stage_workspace_update(
    state: MultiAgentState,
    pipeline: Mapping[str, Any],
    *,
    stage: str,
    component: str,
    result: Mapping[str, Any],
) -> dict[str, Any]:
    """Project a completed whole-engine stage into its right-hand workspace."""

    workspaces = deepcopy(state.get("component_workspaces") or {})
    workspace = deepcopy(workspaces.get(component) or {})
    child_state = deepcopy(workspace.get("component_state") or {})
    action = _WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    bridge = pipeline.get("target_bridge")
    bridge = bridge if isinstance(bridge, Mapping) else {}

    if component == "performance":
        target = pipeline.get("target")
    else:
        target = bridge.get(component)
    if isinstance(target, Mapping):
        child_state["target"] = deepcopy(dict(target))

    run_id = result.get("run_id")
    if isinstance(run_id, str) and run_id:
        child_state["last_run_id"] = run_id
        if action == "design":
            child_state["last_design_run_id"] = run_id
        if action == "simulate":
            child_state["simulation_run_id"] = run_id
            child_state["cfd_simulation_run_id"] = run_id
        elif action == "characteristic":
            child_state["characteristic_run_id"] = run_id
        elif action == "weak_coupling":
            child_state["weak_coupling_run_id"] = run_id
        elif action == "structural":
            child_state["structural_run_id"] = run_id
        elif action == "optimize":
            child_state["last_optimization_run_id"] = run_id

    if action == "design":
        if result.get("task_id"):
            child_state["design_task_id"] = result["task_id"]
            if component == "compressor":
                workspace["active_design_ref"] = {
                    "design_task_id": result["task_id"],
                    "schemes": [
                        {
                            "scheme_index": 1,
                            "design_version": 1,
                            "version": 1,
                        }
                    ],
                }
                workspace["selected_scheme_indices"] = [1]
        candidates = result.get("candidates")
        selected: Mapping[str, Any] | None = None
        if component == "compressor":
            designs = result.get("designs")
            if isinstance(designs, list):
                candidates = designs
        if isinstance(candidates, list) and candidates:
            selected = next(
                (
                    item
                    for item in candidates
                    if isinstance(item, Mapping) and item.get("selected")
                ),
                None,
            )
            if selected is None:
                selected = next(
                    (item for item in candidates if isinstance(item, Mapping)),
                    None,
                )
            child_state["candidates"] = deepcopy(candidates)
            child_state["candidate_count"] = len(candidates)
        if component == "performance":
            best = result.get("best_design")
            if isinstance(best, Mapping):
                selected = best
                child_state["best_design"] = deepcopy(dict(best))
            child_state["overall_run_id"] = run_id
        if selected is not None:
            selected_index = int(
                selected.get("rank")
                or selected.get("scheme_index")
                or selected.get("candidate_id")
                or 1
            )
            child_state["selected_scheme_index"] = selected_index
            params = selected.get("params_by_name") or selected.get("design_params")
            if isinstance(params, Mapping):
                child_state["design_params"] = deepcopy(dict(params))
                workspace["design_params"] = deepcopy(dict(params))
            for key in ("params_22d", "params_66d", "geometry_id"):
                if selected.get(key) is not None:
                    child_state[key] = deepcopy(selected[key])
        direct_params = result.get("design_params")
        if isinstance(direct_params, Mapping) and direct_params:
            child_state["design_params"] = deepcopy(dict(direct_params))
            workspace["design_params"] = deepcopy(dict(direct_params))
        for key in ("params_66d", "geometry_id"):
            if result.get(key) is not None:
                child_state[key] = deepcopy(result[key])

    if action == "optimize" and not result.get("skipped"):
        optimization_plot_path = (
            result.get("plot_path")
            or result.get("visualization_path")
            or result.get("image_path")
        )
        if optimization_plot_path:
            child_state["optimization_plot_path"] = optimization_plot_path
            workspace["optimization_plot_path"] = optimization_plot_path
        direct_params = result.get("design_params")
        if isinstance(direct_params, Mapping) and direct_params:
            child_state["design_params"] = deepcopy(dict(direct_params))
            workspace["design_params"] = deepcopy(dict(direct_params))
        optimized_params = result.get("params_22d") or result.get("optimized_design")
        if isinstance(optimized_params, list) and len(optimized_params) == 22:
            child_state["params_22d"] = deepcopy(optimized_params)
            compressor_params = dict(
                zip(BLADE_22D_PARAMS_ORDER, optimized_params, strict=True)
            )
            child_state["design_params"] = deepcopy(compressor_params)
            workspace["design_params"] = deepcopy(compressor_params)
        turbine_params = result.get("params_66d")
        if isinstance(turbine_params, list) and len(turbine_params) == 66:
            child_state["params_66d"] = deepcopy(turbine_params)
        active_params = optimized_params if component == "compressor" else turbine_params
        if isinstance(active_params, list):
            updated_candidates = deepcopy(child_state.get("candidates") or [])
            selected_index = int(child_state.get("selected_scheme_index") or 1)
            for index, candidate in enumerate(updated_candidates, start=1):
                if not isinstance(candidate, dict):
                    continue
                scheme_index = int(
                    candidate.get("rank")
                    or candidate.get("scheme_index")
                    or candidate.get("candidate_id")
                    or index
                )
                if scheme_index != selected_index:
                    continue
                parameter_key = "params_22d" if component == "compressor" else "params_66d"
                candidate[parameter_key] = deepcopy(active_params)
                if isinstance(child_state.get("design_params"), Mapping):
                    candidate["design_params"] = deepcopy(child_state["design_params"])
                    if component == "compressor":
                        candidate["params_by_name"] = deepcopy(child_state["design_params"])
                optimized_performance = _result_performance(result)
                if optimized_performance:
                    candidate["performance"] = deepcopy(optimized_performance)
                    candidate["predicted_performance"] = deepcopy(optimized_performance)
                candidate["optimized"] = True
                break
            if updated_candidates:
                child_state["candidates"] = updated_candidates
        design_version = result.get("design_version")
        if component == "compressor" and isinstance(design_version, int):
            child_state["design_version"] = design_version
            active_ref = deepcopy(workspace.get("active_design_ref") or {})
            active_ref["design_task_id"] = child_state.get("design_task_id")
            active_ref["schemes"] = [
                {
                    "scheme_index": int(result.get("scheme_index") or 1),
                    "design_version": design_version,
                    "version": design_version,
                }
            ]
            workspace["active_design_ref"] = active_ref
        child_state["optimization_result"] = {
            key: deepcopy(result[key])
            for key in (
                "run_id",
                "algorithm",
                "optimization_triggered",
                "target_assessment_before",
                "target_assessment_after",
                "population_size",
                "generations",
                "plot_path",
                "visualization_path",
            )
            if result.get(key) is not None
        }

    metrics = (
        _compressor_evaluation_performance(result)
        if component == "compressor" and action == "evaluate"
        else _result_performance(result)
    )
    if metrics:
        metric_key = (
            "cfd_performance"
            if action in {"simulate", "structural"}
            else "predicted_performance"
        )
        child_state[metric_key] = deepcopy(dict(metrics))
        child_state["performance"] = deepcopy(dict(metrics))
        workspace["evaluation_results"] = deepcopy(dict(metrics))

    if action == "visualize":
        for key in ("visualization_path", "visualization_json_path", "json_path"):
            if result.get(key):
                child_state[key] = result[key]
                workspace[key] = result[key]
        image_path = result.get("visualization_path") or result.get("image_path")
        if image_path:
            child_state["visualization_path"] = image_path
            workspace["visualization_path"] = image_path
        source = child_state.get("overall_requirement_source")
        json_path = result.get("visualization_json_path") or result.get("json_path")
        if (
            component in {"compressor", "combustion", "turbine"}
            and isinstance(source, Mapping)
            and _artifact_id_from_url(json_path) is not None
        ):
            provenance = {
                "component_id": component,
                "overall_run_id": source.get("overall_run_id"),
                "overall_scheme_index": int(source.get("overall_scheme_index") or 1),
                "component_design_run_id": child_state.get("last_design_run_id"),
                "component_scheme_index": int(
                    child_state.get("selected_scheme_index") or 1
                ),
                "geometry_run_id": result.get("run_id"),
                "visualization_path": image_path,
                "visualization_json_path": json_path,
            }
            if component == "compressor":
                provenance.update(
                    {
                        "design_task_id": child_state.get("design_task_id"),
                        "design_version": int(child_state.get("design_version") or 1),
                    }
                )
            if component == "combustion":
                provenance["geometry_id"] = child_state.get("geometry_id")
            child_state["geometry_provenance"] = provenance
            workspace["geometry_provenance"] = deepcopy(provenance)
    if action == "characteristic":
        characteristic_plot = (
            result.get("visualization_path")
            or result.get("image_path")
            or result.get("multi_speed_plot")
        )
        if characteristic_plot:
            child_state["characteristic_plot_path"] = characteristic_plot
            workspace["characteristic_plot_path"] = characteristic_plot
        child_state["characteristic_result"] = deepcopy(dict(result))
        workspace["characteristic_result"] = deepcopy(dict(result))
    if action == "weak_coupling":
        child_state["weak_coupling_result"] = deepcopy(dict(result))
        workspace["weak_coupling_result"] = deepcopy(dict(result))
    if action == "structural":
        structural_result = {
            key: deepcopy(result[key])
            for key in (
                "run_id",
                "status",
                "results_usable",
                "performance",
                "stress",
                "conditions",
            )
            if result.get(key) is not None
        }
        nested_results = result.get("results")
        structural_solve = (
            nested_results.get("structural_solve")
            if isinstance(nested_results, Mapping)
            else None
        )
        if isinstance(structural_solve, Mapping):
            for key in ("stress", "conditions", "stress_result_file", "plt_files"):
                if structural_solve.get(key) is not None:
                    structural_result[key] = deepcopy(structural_solve[key])
        child_state["structural_result"] = structural_result
    if stage == "overall.summary":
        for key in ("summary_path", "design_report_path", "visualization_path"):
            if result.get(key):
                child_state[key] = result[key]
                workspace[key] = result[key]

    child_state["last_action"] = action
    workspace["component_state"] = child_state
    if isinstance(target, Mapping):
        workspace["performance_targets"] = deepcopy(dict(target))
    workspaces[component] = workspace
    state["component_workspaces"] = workspaces
    return {
        "component_id": component,
        "component_state": deepcopy(child_state),
        "design_params": deepcopy(workspace.get("design_params")),
    }


def _pipeline_stage_summary(
    stage: str,
    component: str,
    result: Mapping[str, Any],
) -> str:
    action = _WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    if result.get("skipped"):
        return f"{_component_action_label(component, action)}已跳过：{result.get('error') or '无需执行'}"
    if stage == "overall.summary":
        if result.get("error"):
            return f"完整设计报告生成失败：{result['error']}"
        lines = ["整机结果汇总与 Markdown 设计报告已生成。"]
        report_path = result.get("design_report_path")
        if isinstance(report_path, str) and report_path:
            lines.append(f"- [打开/下载完整设计报告]({report_path})")
        if result.get("run_id"):
            lines.append(f"- 汇总运行编号：`{result['run_id']}`")
        return "\n".join(lines)
    if stage == "overall.weak_coupling":
        if result.get("error"):
            return f"总体 0D 弱耦合失败：{result['error']}"
        performance = result.get("performance")
        performance = performance if isinstance(performance, Mapping) else {}
        condition = result.get("condition")
        condition = condition if isinstance(condition, Mapping) else {}
        lines = [
            "总体 0D 弱耦合计算完成。",
            "",
            "| 工况/性能 | 数值 |",
            "|---|---:|",
            f"| 飞行高度 | {_display_number(condition.get('altitude_m'))} m |",
            f"| 马赫数 | {_display_number(condition.get('mach'))} |",
            f"| 轴转速 | {_display_number(condition.get('shaft_speed_rpm'))} rpm |",
            f"| 压气机进口实际流量 | {_display_number(result.get('compressor_inlet_mass_flow_kg_s'))} kg/s |",
            f"| 涡轮膨胀比 | {_display_number(performance.get('ExpanRatio_Turb'))} |",
            f"| 实际推力 | {_display_number(performance.get('Actual_Thrust'))} N |",
            f"| SFC | {_display_number(performance.get('SFC'))} kg/(h·N) |",
            f"| 单位流量推力 | {_display_number(performance.get('Thrust_Specific'))} N·s/kg |",
            f"| 平衡残差 | {_display_number(result.get('error_total'))} |",
        ]
        if result.get("run_id"):
            lines.append(f"\n- 弱耦合运行编号：`{result['run_id']}`")
        return "\n".join(lines)
    return _summary_message(component, action, result)


def _record_pipeline_stage(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
    pipeline: dict[str, Any],
    *,
    stage: str,
    component: str,
    tool: str,
    result: Mapping[str, Any],
) -> dict[str, Any]:
    normalized = dict(result)
    pipeline.setdefault("stages", {})[stage] = {
        "component_id": component,
        "tool": tool,
        "status": _stage_status(normalized),
        "result": normalized,
    }
    workspace_update = _pipeline_stage_workspace_update(
        state,
        pipeline,
        stage=stage,
        component=component,
        result=normalized,
    )
    _checkpoint_pipeline(state, component_state, pipeline)
    stage_order = list(pipeline.get("stage_order") or _WHOLE_ENGINE_STAGE_ORDER)
    stage_index = stage_order.index(stage) + 1 if stage in stage_order else len(stage_order)
    task_ids = pipeline.get("stage_task_ids")
    task_ids = task_ids if isinstance(task_ids, Mapping) else {}
    task_subtypes = pipeline.get("task_subtypes")
    task_subtypes = task_subtypes if isinstance(task_subtypes, Mapping) else {}
    task_id = str(task_ids.get(stage) or stage.replace(".", "_"))
    action = _WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    task_type, subtype = _component_task_contract(action)
    phase = (
        "skipped"
        if normalized.get("skipped")
        else _component_task_result_phase(normalized)
    )
    summary_result = normalized
    if stage == "compressor.evaluation":
        design_record = pipeline.get("stages", {}).get("compressor.design")
        design_result = (
            design_record.get("result")
            if isinstance(design_record, Mapping)
            and isinstance(design_record.get("result"), Mapping)
            else {}
        )
        summary_result = dict(normalized)
        if isinstance(design_result.get("target_performance"), Mapping):
            summary_result.setdefault(
                "target_performance", design_result["target_performance"]
            )
        designs = design_result.get("designs")
        if isinstance(designs, list) and designs and isinstance(designs[0], Mapping):
            selected_design = designs[0]
            predictions = summary_result.get("predictions")
            if isinstance(predictions, list) and predictions:
                enriched_predictions: list[Any] = []
                for index, prediction in enumerate(predictions):
                    if not isinstance(prediction, Mapping):
                        enriched_predictions.append(prediction)
                        continue
                    row = dict(prediction)
                    source = designs[index] if index < len(designs) else selected_design
                    if isinstance(source, Mapping):
                        for key in (
                            "rank",
                            "feasible",
                            "MassOut_relative_error",
                            "PressRatio_relative_error",
                            "IsEff2_target_met",
                        ):
                            if source.get(key) is not None:
                                row.setdefault(key, source[key])
                    enriched_predictions.append(row)
                summary_result["predictions"] = enriched_predictions
            summary_result.setdefault(
                "scheme_index", int(selected_design.get("rank") or 1)
            )
    stage_summary = _pipeline_stage_summary(stage, component, summary_result)
    pipeline.setdefault("intermediate_results", []).append(
        {
            "task": action if action in {"structural", "report"} else task_type,
            "task_id": task_id,
            "task_type": task_type,
            "subtype": str(task_subtypes.get(task_id) or subtype or "") or None,
            "component_id": component,
            "component_action": action,
            "result": stage_summary,
            "phase": phase,
            "run_id": normalized.get("run_id"),
        }
    )
    _send_task_result(
        task=action if action in {"structural", "report"} else task_type,
        result=stage_summary,
        task_index=stage_index,
        total_tasks=len(stage_order),
        image_path=(
            normalized.get("visualization_path")
            or normalized.get("image_path")
            or normalized.get("result_image_path")
            or normalized.get("plot_path")
        ),
        json_path=(
            normalized.get("visualization_json_path")
            or normalized.get("json_path")
        ),
        phase=phase,
        task_id=task_id,
        task_type=task_type,
        subtype=str(task_subtypes.get(task_id) or subtype or "") or None,
        run_id=normalized.get("run_id"),
        component_id=component,
        workspace_update=workspace_update,
    )
    next_stage = stage_order[stage_index] if stage_index < len(stage_order) else None
    component_label = _component_name(component)
    if phase in {"completed", "partial"}:
        decision = (
            f"总师决策：{component_label}当前阶段结果已接收并同步到工作区；"
            + (
                f"继续调度下一阶段 `{next_stage}`。"
                if next_stage
                else "全部计划阶段已执行完毕。"
            )
        )
        _send_thinking(decision, "success" if phase == "completed" else "warning")
    else:
        decision = (
            f"总师决策：{component_label}当前阶段{('已跳过' if phase == 'skipped' else '失败')}，"
            "已保留诊断并按依赖关系继续处理剩余流程。"
        )
        _send_thinking(decision, "warning")
    return normalized


def _pipeline_call(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
    pipeline: dict[str, Any],
    *,
    stage: str,
    component: str,
    tool: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    stage_order = list(pipeline.get("stage_order") or _WHOLE_ENGINE_STAGE_ORDER)
    stage_index = stage_order.index(stage) + 1 if stage in stage_order else len(stage_order)
    action = _WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    expert_agent = _component_agent_for_action(action)
    original_component = state.get("component_id")
    state["component_id"] = component
    state["current_task_index"] = max(stage_index - 1, 0)
    label = _component_action_label(component, action)
    log_collaboration(
        state,
        AgentNames.COORDINATOR,
        expert_agent,
        f"分派阶段 {stage_index}/{len(stage_order)}：{label}",
        {"component_id": component, "pipeline_stage": stage},
    )
    _send_thinking(
        f"正在执行阶段 {stage_index}/{len(stage_order)}："
        f"{_component_agent_label(component, action)} · {label}",
        "dispatch",
    )
    try:
        result = _invoke(component, tool, payload, state)
    except ExecutionCancelled:
        raise
    except Exception as exc:
        result = {"error": str(exc), "exception_type": type(exc).__name__}
    try:
        recorded = _record_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage=stage,
            component=component,
            tool=tool,
            result=result,
        )
        log_collaboration(
            state,
            expert_agent,
            AgentNames.COORDINATOR,
            f"返回阶段 {stage_index}/{len(stage_order)}：{label}",
            {
                "component_id": component,
                "pipeline_stage": stage,
                "status": _stage_status(recorded),
                "run_id": recorded.get("run_id"),
            },
        )
        return recorded
    finally:
        state["component_id"] = original_component


def _skipped_pipeline_stage(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
    pipeline: dict[str, Any],
    *,
    stage: str,
    component: str,
    tool: str,
    reason: str,
) -> dict[str, Any]:
    return _record_pipeline_stage(
        state,
        component_state,
        pipeline,
        stage=stage,
        component=component,
        tool=tool,
        result={"error": reason, "skipped": True},
    )


def _result_performance(result: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(result, Mapping):
        return {}
    for key in ("performance", "predicted_performance"):
        value = result.get(key)
        if isinstance(value, Mapping):
            return dict(value)
    nested = result.get("results")
    if isinstance(nested, Mapping):
        post = nested.get("post")
        if isinstance(post, Mapping) and isinstance(post.get("performance"), Mapping):
            return dict(post["performance"])
    return {}


def _compressor_evaluation_performance(
    result: Mapping[str, Any] | None,
    fallback: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    performance = _result_performance(result)
    if performance:
        return performance
    predictions = result.get("predictions") if isinstance(result, Mapping) else None
    if isinstance(predictions, list) and predictions:
        first = predictions[0]
        if isinstance(first, Mapping) and isinstance(first.get("performance"), Mapping):
            return dict(first["performance"])
    return dict(fallback or {})


def _component_target_assessment(
    component: str,
    performance: Mapping[str, Any] | None,
    target: Mapping[str, Any],
    tolerance: float,
) -> dict[str, Any]:
    """Compare one surrogate result with the overall-derived component target."""

    contracts = {
        "compressor": (
            ("MassOut", "MassOut"),
            ("PressRatio", "PressRatio"),
            ("IsEff2", "IsEff2"),
        ),
        "turbine": (
            ("mass_flow_kg_s", "mass_flow"),
            ("expansion_ratio", "expansion_ratio"),
            ("isentropic_efficiency", "efficiency"),
        ),
    }
    metrics: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for target_key, performance_key in contracts[component]:
        try:
            target_value = float(target[target_key])
            actual_value = float((performance or {})[performance_key])
        except (KeyError, TypeError, ValueError):
            missing.append(performance_key)
            continue
        if not math.isfinite(target_value) or not math.isfinite(actual_value) or target_value == 0:
            missing.append(performance_key)
            continue
        relative_error = abs(actual_value - target_value) / abs(target_value)
        metrics[target_key] = {
            "target": target_value,
            "predicted": actual_value,
            "relative_error": relative_error,
            "relative_error_pct": relative_error * 100.0,
            "within_tolerance": relative_error <= tolerance,
        }
    available = not missing and len(metrics) == len(contracts[component])
    maximum_error = (
        max(float(item["relative_error"]) for item in metrics.values())
        if metrics
        else None
    )
    return {
        "component_id": component,
        "tolerance": tolerance,
        "tolerance_pct": tolerance * 100.0,
        "available": available,
        "within_tolerance": bool(available and maximum_error is not None and maximum_error <= tolerance),
        "maximum_relative_error": maximum_error,
        "maximum_relative_error_pct": (
            maximum_error * 100.0 if maximum_error is not None else None
        ),
        "metrics": metrics,
        "missing_fields": missing,
    }


def _report_artifact_links(*results: Mapping[str, Any] | None) -> dict[str, str]:
    """Collect public result links without copying bulky solver payloads into reports."""

    links: dict[str, str] = {}
    for result in results:
        if not isinstance(result, Mapping):
            continue
        artifacts = result.get("artifacts")
        if isinstance(artifacts, Mapping):
            for name, url in artifacts.items():
                if isinstance(url, str) and url.startswith("/api/artifacts/"):
                    links.setdefault(str(name), url)
        elif isinstance(artifacts, list):
            for item in artifacts:
                if not isinstance(item, Mapping):
                    continue
                url = item.get("url")
                if isinstance(url, str) and url.startswith("/api/artifacts/"):
                    name = str(item.get("name") or item.get("kind") or "artifact")
                    links.setdefault(name, url)
        for key in (
            "visualization_path",
            "visualization_json_path",
            "json_path",
            "image_path",
            "report_path",
            "summary_path",
        ):
            url = result.get(key)
            if isinstance(url, str) and url.startswith("/api/artifacts/"):
                links.setdefault(key, url)
    return links


def _pipeline_component_runs(pipeline: Mapping[str, Any], component: str) -> list[str]:
    run_ids: list[str] = []
    stages = pipeline.get("stages")
    if not isinstance(stages, Mapping):
        return run_ids
    for stage in _WHOLE_ENGINE_STAGE_ORDER:
        record = stages.get(stage)
        if not isinstance(record, Mapping) or record.get("component_id") != component:
            continue
        result = record.get("result")
        run_id = result.get("run_id") if isinstance(result, Mapping) else None
        if isinstance(run_id, str) and run_id not in run_ids:
            run_ids.append(run_id)
    return run_ids


def _component_pipeline_status(pipeline: Mapping[str, Any], component: str) -> str:
    core_stage = {
        "compressor": "compressor.cfd",
        "turbine": "turbine.pipeline",
        "combustion": "combustion.cfd",
    }[component]
    stages = pipeline.get("stages")
    if not isinstance(stages, Mapping):
        return "failed"
    core = stages.get(core_stage)
    if not isinstance(core, Mapping) or core.get("status") == "failed":
        return "failed"
    statuses = [
        str(record.get("status"))
        for name, record in stages.items()
        if str(name).startswith(f"{component}.") and isinstance(record, Mapping)
    ]
    return "success" if statuses and all(value == "success" for value in statuses) else "partial"


def _whole_pipeline_status(component_statuses: Mapping[str, str]) -> str:
    values = tuple(component_statuses.values())
    if values and all(value == "success" for value in values):
        return "success"
    if any(value != "failed" for value in values):
        return "partial"
    return "failed"


def _run_whole_engine_pipeline(
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    request_text: str = "",
) -> dict[str, Any]:
    options = _whole_engine_execution_options(request_text)
    requested_cores = options["requested_cores"]
    requested_iterations = options["requested_iterations"]
    structural_enabled = bool(options["structural_enabled"])
    optimization_enabled = bool(options["optimization_enabled"])
    characteristic_enabled = bool(options["characteristic_enabled"])
    weak_coupling_enabled = bool(options["weak_coupling_enabled"])
    stage_order = [
        stage
        for stage in _WHOLE_ENGINE_STAGE_ORDER
        if (structural_enabled or not stage.endswith(".structural"))
        and (characteristic_enabled or not stage.endswith(".characteristic"))
        and (weak_coupling_enabled or stage != "overall.weak_coupling")
        and (
            optimization_enabled
            or stage
            not in {
                "compressor.optimization",
                "compressor.optimized_evaluation",
                "turbine.optimization",
                "turbine.optimized_evaluation",
            }
        )
    ]
    stage_actions = [_WHOLE_ENGINE_STAGE_ACTIONS[stage] for stage in stage_order]
    stage_task_ids, stage_task_subtypes, _ = _normalized_component_tasks(
        stage_actions
    )
    stage_task_id_map = dict(zip(stage_order, stage_task_ids, strict=True))
    state["task_queue"] = list(stage_task_ids)
    state["task_subtypes"] = dict(stage_task_subtypes)
    state["current_task_index"] = 0
    _emit_component_task_plan_normalized(
        state,
        "performance",
        stage_task_ids,
    )
    compressor_default_iterations = load_settings().cfx_max_iterations
    pipeline: dict[str, Any] = {
        "pipeline_version": "whole-engine-pipeline-v1",
        "stage_order": stage_order,
        "stage_task_ids": stage_task_id_map,
        "task_subtypes": dict(stage_task_subtypes),
        "target": dict(target),
        "stages": {},
        "characteristic_executed": False,
        "weak_coupling_executed": False,
        "solver_policy": {
            "overall_candidate_count": options["overall_candidate_count"],
            "component_candidate_count": options["component_candidate_count"],
            "compressor": {
                "cores": requested_cores or 20,
                "maximum_iterations": (
                    requested_iterations or compressor_default_iterations
                ),
            },
            "turbine": {
                "cores": requested_cores or 40,
                "maximum_iterations": requested_iterations or 30,
            },
            "combustion": {
                "cores": requested_cores or 24,
                "iterations": requested_iterations or 50,
            },
            "conditional_optimization": {
                "enabled": optimization_enabled,
                "target_source": "overall_selected_design",
                "relative_error_tolerance": options["optimization_tolerance"],
                "population_size": options["optimization_population_size"],
                "generations": options["optimization_generations"],
                "compressor_algorithm": "ga",
                "turbine_algorithm": "pso",
            },
            "structural_enabled": structural_enabled,
            "characteristic_requested": characteristic_enabled,
            "characteristic_speed_fraction": 1.0,
            "characteristic_source": "precomputed_cfd_characteristic_map",
            "weak_coupling_requested": weak_coupling_enabled,
            "commercial_solver_license_precheck": False,
            "real_characteristic_line": False,
        },
    }
    overall = _pipeline_call(
        state,
        component_state,
        pipeline,
        stage="overall.design",
        component="performance",
        tool="overall_design_tool",
        payload={
            **target,
            "candidate_count": options["overall_candidate_count"],
            "top_k": min(int(options["overall_candidate_count"]), 20),
            "batch_size": 200,
            "sampling_steps": 200,
            "seed": 20260830,
        },
    )
    best = overall.get("best_design")
    if overall.get("error") or not isinstance(best, Mapping):
        return {
            "component_id": "performance",
            "pipeline_version": pipeline["pipeline_version"],
            "pipeline_status": "failed",
            "error": overall.get("error") or "总体设计没有形成可传递的最佳方案。",
            "whole_engine_pipeline": pipeline,
            "results_usable": False,
            "characteristic_executed": False,
        }

    try:
        bridge = invoke_component_operation(
            "performance", "derive_component_targets", best
        )
    except Exception as exc:
        return {
            "component_id": "performance",
            "pipeline_version": pipeline["pipeline_version"],
            "pipeline_status": "failed",
            "error": f"总体—部件目标桥接失败：{exc}",
            "whole_engine_pipeline": pipeline,
            "results_usable": False,
            "characteristic_executed": False,
        }
    pipeline["target_bridge"] = bridge
    performance_workspace = (
        (state.get("component_workspaces") or {}).get("performance") or {}
    )
    performance_child = (
        performance_workspace.get("component_state")
        if isinstance(performance_workspace, Mapping)
        else {}
    )
    propagated_overall_state = {
        **(
            deepcopy(dict(performance_child))
            if isinstance(performance_child, Mapping)
            else {}
        ),
        "target_bridge": deepcopy(dict(bridge)),
        "last_design_run_id": overall.get("run_id"),
        "overall_run_id": overall.get("run_id"),
        "selected_scheme_index": int(best.get("rank") or 1),
    }
    state["component_workspaces"] = _propagate_overall_requirements(
        state,
        propagated_overall_state,
    )
    _checkpoint_pipeline(state, component_state, pipeline)
    simulation_boundaries = bridge.get("component_simulation_boundaries")
    simulation_boundaries = (
        simulation_boundaries
        if isinstance(simulation_boundaries, Mapping)
        else {}
    )
    compressor_boundaries = simulation_boundaries.get("compressor")
    compressor_boundaries = (
        compressor_boundaries
        if isinstance(compressor_boundaries, Mapping)
        else {}
    )
    turbine_boundaries = simulation_boundaries.get("turbine")
    turbine_boundaries = (
        turbine_boundaries
        if isinstance(turbine_boundaries, Mapping)
        else {}
    )

    compressor_target = dict(bridge["compressor"])
    compressor_design_task_id = design_task_id_for_execution(
        str(state.get("execution_id") or ""),
        1,
    )
    compressor_design = _pipeline_call(
        state,
        component_state,
        pipeline,
        stage="compressor.design",
        component="compressor",
        tool="blade_design_tool",
        payload={
            **compressor_target,
            "top_k": options["component_candidate_count"],
            "batch_size": 200,
            "timesteps": 200,
            "design_task_id": compressor_design_task_id,
            "random_seed": 42,
        },
    )
    compressor_designs = compressor_design.get("designs")
    active_compressor_task_id = (
        compressor_design.get("task_id") or compressor_design_task_id
    )
    selected_compressor = (
        compressor_designs[0]
        if isinstance(compressor_designs, list)
        and compressor_designs
        and isinstance(compressor_designs[0], Mapping)
        else None
    )
    compressor_design_version = 1
    compressor_optimization: dict[str, Any] = {}
    compressor_optimized_evaluation: dict[str, Any] = {}
    compressor_characteristic: dict[str, Any] = {}
    if selected_compressor is None or compressor_design.get("error"):
        reason = compressor_design.get("error") or "压气机设计未返回 22 维方案。"
        compressor_evaluation = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="compressor.evaluation",
            component="compressor",
            tool="blade_performance_evaluation_tool",
            reason=reason,
        )
        if optimization_enabled:
            compressor_optimization = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="compressor.optimization",
                component="compressor",
                tool="blade_optimization_tool",
                reason=reason,
            )
            compressor_optimized_evaluation = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="compressor.optimized_evaluation",
                component="compressor",
                tool="blade_performance_evaluation_tool",
                reason=reason,
            )
        compressor_visualization = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="compressor.visualization",
            component="compressor",
            tool="blade_visualization_tool",
            reason=reason,
        )
        compressor_cfd = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="compressor.cfd",
            component="compressor",
            tool="cfd_simulation_tool",
            reason=reason,
        )
        if characteristic_enabled:
            compressor_characteristic = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="compressor.characteristic",
                component="compressor",
                tool="characteristic_line_tool",
                reason=reason,
            )
        if structural_enabled:
            _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="compressor.structural",
                component="compressor",
                tool="structural_simulation_tool",
                reason=reason,
            )
    else:
        params_22d = list(selected_compressor["params_22d"])
        compressor_evaluation = _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="compressor.evaluation",
            component="compressor",
            tool="blade_performance_evaluation_tool",
            payload={"params_22d": [params_22d]},
        )
        initial_compressor_performance = _compressor_evaluation_performance(
            compressor_evaluation,
            selected_compressor.get("predicted_performance")
            if isinstance(selected_compressor, Mapping)
            else None,
        )
        compressor_assessment = _component_target_assessment(
            "compressor",
            initial_compressor_performance,
            compressor_target,
            float(options["optimization_tolerance"]),
        )
        if optimization_enabled:
            if not compressor_assessment["available"]:
                reason = "压气机代理性能字段不完整，无法执行总体目标误差门控。"
                compressor_optimization = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.optimization",
                    component="compressor",
                    tool="blade_optimization_tool",
                    reason=reason,
                )
                compressor_optimized_evaluation = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.optimized_evaluation",
                    component="compressor",
                    tool="blade_performance_evaluation_tool",
                    reason=reason,
                )
            elif compressor_assessment["within_tolerance"]:
                reason = (
                    "压气机当前最佳方案已满足总体目标 "
                    f"{float(options['optimization_tolerance']) * 100:g}% 误差要求，无需优化。"
                )
                compressor_optimization = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.optimization",
                    component="compressor",
                    tool="blade_optimization_tool",
                    reason=reason,
                )
                compressor_optimized_evaluation = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.optimized_evaluation",
                    component="compressor",
                    tool="blade_performance_evaluation_tool",
                    reason=reason,
                )
            else:
                compressor_optimization = _pipeline_call(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.optimization",
                    component="compressor",
                    tool="blade_optimization_tool",
                    payload={
                        "params_22d": params_22d,
                        "initial_performance": initial_compressor_performance,
                        "optimization_config": {
                            "constraint_mode": "soft",
                            "MassOut_target": "equal",
                            "MassOut_value": compressor_target["MassOut"],
                            "MassOut_tolerance": options["optimization_tolerance"],
                            "PressRatio_target": "equal",
                            "PressRatio_value": compressor_target["PressRatio"],
                            "PressRatio_tolerance": options["optimization_tolerance"],
                            "IsEff2_target": "equal",
                            "IsEff2_value": compressor_target["IsEff2"],
                            "IsEff2_tolerance": options["optimization_tolerance"],
                            "primary_objective": "IsEff2",
                        },
                        "max_generations": options["optimization_generations"],
                        "population_size": options["optimization_population_size"],
                        "algorithm": "ga",
                        "design_task_id": active_compressor_task_id,
                        "scheme_index": 1,
                        "design_version": 1,
                        "task_id": active_compressor_task_id,
                    },
                )
                optimized_params = compressor_optimization.get("optimized_design")
                if (
                    not compressor_optimization.get("error")
                    and isinstance(optimized_params, list)
                    and len(optimized_params) == 22
                ):
                    try:
                        invoke_component_operation(
                            "compressor",
                            "write_versioned_scheme_csv",
                            active_compressor_task_id,
                            1,
                            2,
                            optimized_params,
                        )
                        compressor_design_version = 2
                        params_22d = list(optimized_params)
                        compressor_optimization.update(
                            {
                                "params_22d": list(optimized_params),
                                "predicted_performance": deepcopy(
                                    compressor_optimization.get("optimized_performance") or {}
                                ),
                                "design_version": 2,
                                "scheme_index": 1,
                                "optimization_triggered": True,
                                "target_assessment_before": compressor_assessment,
                                "population_size": options["optimization_population_size"],
                                "generations": options["optimization_generations"],
                            }
                        )
                        pipeline["stages"]["compressor.optimization"]["result"] = deepcopy(
                            compressor_optimization
                        )
                        _pipeline_stage_workspace_update(
                            state,
                            pipeline,
                            stage="compressor.optimization",
                            component="compressor",
                            result=compressor_optimization,
                        )
                    except Exception as exc:
                        compressor_optimization = {
                            **compressor_optimization,
                            "error": f"压气机优化版本保存失败：{exc}",
                        }
                        pipeline["stages"]["compressor.optimization"] = {
                            **pipeline["stages"]["compressor.optimization"],
                            "status": "failed",
                            "result": deepcopy(compressor_optimization),
                        }
                        _checkpoint_pipeline(state, component_state, pipeline)
                if compressor_design_version == 2:
                    compressor_optimized_evaluation = _pipeline_call(
                        state,
                        component_state,
                        pipeline,
                        stage="compressor.optimized_evaluation",
                        component="compressor",
                        tool="blade_performance_evaluation_tool",
                        payload={"params_22d": [params_22d]},
                    )
                    optimized_performance = _compressor_evaluation_performance(
                        compressor_optimized_evaluation,
                        compressor_optimization.get("optimized_performance"),
                    )
                    compressor_optimization["target_assessment_after"] = (
                        _component_target_assessment(
                            "compressor",
                            optimized_performance,
                            compressor_target,
                            float(options["optimization_tolerance"]),
                        )
                    )
                    compressor_after = compressor_optimization[
                        "target_assessment_after"
                    ]
                    if not compressor_after.get("within_tolerance"):
                        compressor_optimization["publish_partial"] = True
                        compressor_optimization["warning"] = (
                            "压气机优化已完成，但代理模型结果仍未满足总体目标误差要求。"
                        )
                    pipeline["stages"]["compressor.optimization"]["result"] = deepcopy(
                        compressor_optimization
                    )
                    pipeline["stages"]["compressor.optimization"]["status"] = (
                        _stage_status(compressor_optimization)
                    )
                    _pipeline_stage_workspace_update(
                        state,
                        pipeline,
                        stage="compressor.optimization",
                        component="compressor",
                        result=compressor_optimization,
                    )
                else:
                    compressor_optimized_evaluation = _skipped_pipeline_stage(
                        state,
                        component_state,
                        pipeline,
                        stage="compressor.optimized_evaluation",
                        component="compressor",
                        tool="blade_performance_evaluation_tool",
                        reason=compressor_optimization.get("error")
                        or "压气机优化未形成可用设计。",
                    )
        compressor_visualization = _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="compressor.visualization",
            component="compressor",
            tool="blade_visualization_tool",
            payload={"params_22d": params_22d},
        )
        design_task_id = active_compressor_task_id
        try:
            if not isinstance(design_task_id, str):
                raise ValueError("压气机设计任务 ID 缺失")
            design_csv = invoke_component_operation(
                "compressor",
                "resolve_design_version_csv",
                design_task_id,
                1,
                compressor_design_version,
            )
            compressor_cfd = _pipeline_call(
                state,
                component_state,
                pipeline,
                stage="compressor.cfd",
                component="compressor",
                tool="cfd_simulation_tool",
                payload={
                    "csv_path": str(design_csv),
                    "scheme_index": 1,
                    "target_task": "cfd_visualization",
                    "task_id": design_task_id,
                    "version": compressor_design_version,
                    "outlet_pressure": (
                        float(compressor_boundaries["outlet_static_pressure_pa"])
                        / 101325.0
                        if compressor_boundaries.get("outlet_static_pressure_pa")
                        is not None
                        else 1.8010919
                    ),
                    "partition": requested_cores,
                    "max_iterations": requested_iterations,
                    "enable_web_monitor": True,
                    "force_recalculate": False,
                    "web_port": 5001,
                    "target_mass_flow": compressor_target.get("MassOut"),
                    "target_pressure_ratio": compressor_target.get("PressRatio"),
                    "target_efficiency": compressor_target.get("IsEff2"),
                    "performance_projection_seed": (
                        f"{design_task_id}:1:{compressor_design_version}"
                    ),
                },
            )
            if characteristic_enabled:
                if _stage_status(compressor_cfd) != "failed":
                    compressor_characteristic = _pipeline_call(
                        state,
                        component_state,
                        pipeline,
                        stage="compressor.characteristic",
                        component="compressor",
                        tool="characteristic_line_tool",
                        payload={
                            "scheme_index": 1,
                            "task_id": design_task_id,
                            "version": compressor_design_version,
                            "speed_fractions": [1.0],
                            "design_speed_rpm": 61000.0,
                            "generate_plots": True,
                            "reference_map_only": True,
                        },
                    )
                else:
                    compressor_characteristic = _skipped_pipeline_stage(
                        state,
                        component_state,
                        pipeline,
                        stage="compressor.characteristic",
                        component="compressor",
                        tool="characteristic_line_tool",
                        reason="压气机设计点 CFD 未形成可用结果。",
                    )
            if structural_enabled:
                _pipeline_call(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.structural",
                    component="compressor",
                    tool="structural_simulation_tool",
                    payload={
                        "csv_path": str(design_csv),
                        "scheme_index": 1,
                        "target_task": "structural_visualization",
                        "task_id": design_task_id,
                        "version": compressor_design_version,
                        "rotation_speed": 61000.0,
                        "force_recalculate": False,
                    },
                )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            compressor_cfd = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="compressor.cfd",
                component="compressor",
                tool="cfd_simulation_tool",
                reason=f"压气机版本化设计解析失败：{exc}",
            )
            if characteristic_enabled:
                compressor_characteristic = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.characteristic",
                    component="compressor",
                    tool="characteristic_line_tool",
                    reason=f"压气机版本化设计解析失败：{exc}",
                )
            if structural_enabled:
                _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="compressor.structural",
                    component="compressor",
                    tool="structural_simulation_tool",
                    reason=f"压气机版本化设计解析失败：{exc}",
                )

    combustion_target = dict(bridge["combustion"])
    combustion_design = _pipeline_call(
        state,
        component_state,
        pipeline,
        stage="combustion.design",
        component="combustion",
        tool="combustion_design_tool",
        payload={
            **combustion_target,
            "candidate_count": options["component_candidate_count"],
            "seed": 42,
        },
    )
    geometry_id = combustion_design.get("geometry_id")
    if isinstance(geometry_id, str) and not combustion_design.get("error"):
        combustion_visualization = _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="combustion.visualization",
            component="combustion",
            tool="combustion_visualization_tool",
            payload={"geometry_id": geometry_id, "scheme_index": 1},
        )
        combustion_cfd = _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="combustion.cfd",
            component="combustion",
            tool="combustion_simulation_tool",
            payload={
                "geometry_id": geometry_id,
                **dict(bridge["combustion_fixed_cfd"]),
                "cores": requested_cores
                or int(bridge["combustion_fixed_cfd"].get("cores") or 24),
                "iterations": requested_iterations
                or int(bridge["combustion_fixed_cfd"].get("iterations") or 10),
            },
        )
    else:
        combustion_visualization = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="combustion.visualization",
            component="combustion",
            tool="combustion_visualization_tool",
            reason=combustion_design.get("error") or "燃烧室设计未返回几何方案。",
        )
        combustion_cfd = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="combustion.cfd",
            component="combustion",
            tool="combustion_simulation_tool",
            reason=combustion_design.get("error") or "燃烧室设计未返回几何方案。",
        )

    turbine_target = dict(bridge["turbine"])
    turbine_design = _pipeline_call(
        state,
        component_state,
        pipeline,
        stage="turbine.design",
        component="turbine",
        tool="turbine_design_tool",
        payload={
            **turbine_target,
            "candidate_count": options["component_candidate_count"],
            "batch_size": 200,
            "sampling_steps": 200,
            "seed": 42,
        },
    )
    turbine_params = turbine_design.get("params_66d")
    turbine_optimization: dict[str, Any] = {}
    turbine_optimized_evaluation: dict[str, Any] = {}
    turbine_characteristic: dict[str, Any] = {}
    if isinstance(turbine_params, list) and len(turbine_params) == 66:
        turbine_evaluation = _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="turbine.evaluation",
            component="turbine",
            tool="turbine_performance_evaluation_tool",
            payload={"params_66d": turbine_params},
        )
        initial_turbine_performance = _result_performance(turbine_evaluation)
        if not initial_turbine_performance:
            initial_turbine_performance = dict(
                turbine_design.get("predicted_performance") or {}
            )
        turbine_assessment = _component_target_assessment(
            "turbine",
            initial_turbine_performance,
            turbine_target,
            float(options["optimization_tolerance"]),
        )
        if optimization_enabled:
            if not turbine_assessment["available"]:
                reason = "涡轮代理性能字段不完整，无法执行总体目标误差门控。"
                turbine_optimization = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="turbine.optimization",
                    component="turbine",
                    tool="turbine_optimization_tool",
                    reason=reason,
                )
                turbine_optimized_evaluation = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="turbine.optimized_evaluation",
                    component="turbine",
                    tool="turbine_performance_evaluation_tool",
                    reason=reason,
                )
            elif turbine_assessment["within_tolerance"]:
                reason = (
                    "涡轮当前最佳方案已满足总体目标 "
                    f"{float(options['optimization_tolerance']) * 100:g}% 误差要求，无需优化。"
                )
                turbine_optimization = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="turbine.optimization",
                    component="turbine",
                    tool="turbine_optimization_tool",
                    reason=reason,
                )
                turbine_optimized_evaluation = _skipped_pipeline_stage(
                    state,
                    component_state,
                    pipeline,
                    stage="turbine.optimized_evaluation",
                    component="turbine",
                    tool="turbine_performance_evaluation_tool",
                    reason=reason,
                )
            else:
                turbine_optimization = _pipeline_call(
                    state,
                    component_state,
                    pipeline,
                    stage="turbine.optimization",
                    component="turbine",
                    tool="turbine_optimization_tool",
                    payload={
                        **turbine_target,
                        "params_66d": turbine_params,
                        "algorithm": "pso",
                        "population_size": options["optimization_population_size"],
                        "generations": options["optimization_generations"],
                        "relative_error_tolerance": options[
                            "optimization_tolerance"
                        ],
                        "seed": 42,
                    },
                )
                optimized_turbine_params = turbine_optimization.get("params_66d")
                if (
                    not turbine_optimization.get("error")
                    and isinstance(optimized_turbine_params, list)
                    and len(optimized_turbine_params) == 66
                ):
                    turbine_params = list(optimized_turbine_params)
                    turbine_optimization.update(
                        {
                            "optimization_triggered": True,
                            "target_assessment_before": turbine_assessment,
                            "population_size": options["optimization_population_size"],
                            "generations": options["optimization_generations"],
                        }
                    )
                    pipeline["stages"]["turbine.optimization"]["result"] = deepcopy(
                        turbine_optimization
                    )
                    _pipeline_stage_workspace_update(
                        state,
                        pipeline,
                        stage="turbine.optimization",
                        component="turbine",
                        result=turbine_optimization,
                    )
                    turbine_optimized_evaluation = _pipeline_call(
                        state,
                        component_state,
                        pipeline,
                        stage="turbine.optimized_evaluation",
                        component="turbine",
                        tool="turbine_performance_evaluation_tool",
                        payload={"params_66d": turbine_params},
                    )
                    optimized_turbine_performance = _result_performance(
                        turbine_optimized_evaluation
                    ) or _result_performance(turbine_optimization)
                    turbine_optimization["target_assessment_after"] = (
                        _component_target_assessment(
                            "turbine",
                            optimized_turbine_performance,
                            turbine_target,
                            float(options["optimization_tolerance"]),
                        )
                    )
                    turbine_after = turbine_optimization["target_assessment_after"]
                    if not turbine_after.get("within_tolerance"):
                        turbine_optimization["publish_partial"] = True
                        turbine_optimization["warning"] = (
                            "涡轮优化已完成，但代理模型结果仍未满足总体目标误差要求。"
                        )
                    pipeline["stages"]["turbine.optimization"]["result"] = deepcopy(
                        turbine_optimization
                    )
                    pipeline["stages"]["turbine.optimization"]["status"] = (
                        _stage_status(turbine_optimization)
                    )
                    _pipeline_stage_workspace_update(
                        state,
                        pipeline,
                        stage="turbine.optimization",
                        component="turbine",
                        result=turbine_optimization,
                    )
                else:
                    turbine_optimized_evaluation = _skipped_pipeline_stage(
                        state,
                        component_state,
                        pipeline,
                        stage="turbine.optimized_evaluation",
                        component="turbine",
                        tool="turbine_performance_evaluation_tool",
                        reason=turbine_optimization.get("error")
                        or "涡轮优化未形成可用设计。",
                    )
        turbine_visualization = _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="turbine.visualization",
            component="turbine",
            tool="turbine_visualization_tool",
            payload={
                **turbine_target,
                "params_66d": turbine_params,
                "scheme_index": 1,
                "seed": 42,
            },
        )
    else:
        turbine_evaluation = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="turbine.evaluation",
            component="turbine",
            tool="turbine_performance_evaluation_tool",
            reason=turbine_design.get("error") or "涡轮设计未返回 66 维方案。",
        )
        if optimization_enabled:
            reason = turbine_design.get("error") or "涡轮设计未返回 66 维方案。"
            turbine_optimization = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="turbine.optimization",
                component="turbine",
                tool="turbine_optimization_tool",
                reason=reason,
            )
            turbine_optimized_evaluation = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="turbine.optimized_evaluation",
                component="turbine",
                tool="turbine_performance_evaluation_tool",
                reason=reason,
            )
        turbine_visualization = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="turbine.visualization",
            component="turbine",
            tool="turbine_visualization_tool",
            reason=turbine_design.get("error") or "涡轮设计未返回 66 维方案。",
        )
    turbine_pipeline = _pipeline_call(
        state,
        component_state,
        pipeline,
        stage="turbine.pipeline",
        component="turbine",
        tool="turbine_simulation_tool",
        payload={
            **turbine_target,
            **dict(turbine_boundaries),
            "seed": 42,
            "run_optimization": False,
            "optimization_algorithm": "pso",
            "optimization_population_size": options["optimization_population_size"],
            "optimization_generations": options["optimization_generations"],
            "params_66d": turbine_params
            if isinstance(turbine_params, list) and len(turbine_params) == 66
            else None,
            "cores": requested_cores or 40,
            "maximum_iterations": requested_iterations or 30,
        },
    )
    turbine_run_id = turbine_pipeline.get("run_id")
    if characteristic_enabled:
        if _stage_status(turbine_pipeline) != "failed":
            turbine_characteristic = _pipeline_call(
                state,
                component_state,
                pipeline,
                stage="turbine.characteristic",
                component="turbine",
                tool="turbine_characteristic_line_tool",
                payload={
                    **turbine_target,
                    "params_66d": turbine_params
                    if isinstance(turbine_params, list) and len(turbine_params) == 66
                    else None,
                    "cores": requested_cores or 40,
                    "maximum_iterations": requested_iterations or 30,
                    "rotation_speed_rpm": 61000.0,
                    "reference_map_only": True,
                },
            )
        else:
            turbine_characteristic = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="turbine.characteristic",
                component="turbine",
                tool="turbine_characteristic_line_tool",
                reason=turbine_pipeline.get("error")
                or "涡轮设计点 CFD 未形成可用结果。",
            )
    if (
        structural_enabled
        and isinstance(turbine_run_id, str)
        and _stage_status(turbine_pipeline) != "failed"
    ):
        _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="turbine.structural",
            component="turbine",
            tool="turbine_structural_simulation_tool",
            payload={"run_id": turbine_run_id},
        )
    elif structural_enabled:
        _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="turbine.structural",
            component="turbine",
            tool="turbine_structural_simulation_tool",
            reason=turbine_pipeline.get("error") or "涡轮 CFD 未形成可用于结构求解的结果。",
        )

    weak_coupling: dict[str, Any] = {}
    if weak_coupling_enabled:
        characteristic_ready = all(
            bool(result.get("characteristic_executed"))
            and _stage_status(result) == "success"
            for result in (compressor_characteristic, turbine_characteristic)
        )
        if characteristic_ready:
            weak_coupling = _pipeline_call(
                state,
                component_state,
                pipeline,
                stage="overall.weak_coupling",
                component="performance",
                tool="overall_weak_coupling_tool",
                payload={
                    "overall_run_id": overall["run_id"],
                    "candidate_id": int(best.get("candidate_id") or 1),
                    "altitude_m": float(target["altitude_m"]),
                    "mach": float(target["mach"]),
                    "shaft_speed_rpm": float(
                        turbine_boundaries.get("rotation_speed_rpm") or 61000.0
                    ),
                    "control_steps": 5,
                },
            )
        else:
            weak_coupling = _skipped_pipeline_stage(
                state,
                component_state,
                pipeline,
                stage="overall.weak_coupling",
                component="performance",
                tool="overall_weak_coupling_tool",
                reason="压气机或涡轮 100% 转速特性阶段未形成可用结果。",
            )
        pipeline["weak_coupling_executed"] = bool(
            weak_coupling.get("weak_coupling_executed")
            and _stage_status(weak_coupling) == "success"
        )

    pipeline["characteristic_executed"] = bool(
        characteristic_enabled
        and all(
            bool(result.get("characteristic_executed"))
            and _stage_status(result) == "success"
            for result in (compressor_characteristic, turbine_characteristic)
        )
    )

    geometry_results = {
        "compressor": compressor_visualization,
        "combustion": combustion_visualization,
        "turbine": turbine_visualization,
    }
    geometry_artifact_ids = {
        component: _artifact_id_from_url(
            result.get("visualization_json_path") or result.get("json_path")
        )
        for component, result in geometry_results.items()
    }
    geometry_image_artifact_ids = {
        component: _artifact_id_from_url(
            result.get("visualization_path") or result.get("image_path")
        )
        for component, result in geometry_results.items()
    }
    if all(isinstance(value, str) for value in geometry_artifact_ids.values()) and all(
        isinstance(value, str) for value in geometry_image_artifact_ids.values()
    ):
        overall_visualization = _pipeline_call(
            state,
            component_state,
            pipeline,
            stage="overall.visualization",
            component="performance",
            tool="overall_visualization_tool",
            payload={
                "overall_run_id": overall["run_id"],
                "overall_scheme_index": 1,
                "compressor_json_artifact_id": geometry_artifact_ids["compressor"],
                "combustion_json_artifact_id": geometry_artifact_ids["combustion"],
                "turbine_json_artifact_id": geometry_artifact_ids["turbine"],
                "compressor_image_artifact_id": geometry_image_artifact_ids["compressor"],
                "combustion_image_artifact_id": geometry_image_artifact_ids["combustion"],
                "turbine_image_artifact_id": geometry_image_artifact_ids["turbine"],
                "component_provenance": {
                    component: {
                        "geometry_run_id": result.get("run_id"),
                        "visualization_json_path": result.get(
                            "visualization_json_path"
                        ),
                    }
                    for component, result in geometry_results.items()
                },
            },
        )
    else:
        missing_geometry = "、".join(
            component
            for component in geometry_results
            if not isinstance(geometry_artifact_ids[component], str)
            or not isinstance(geometry_image_artifact_ids[component], str)
        )
        overall_visualization = _skipped_pipeline_stage(
            state,
            component_state,
            pipeline,
            stage="overall.visualization",
            component="performance",
            tool="overall_visualization_tool",
            reason=f"部件交互几何未全部就绪：{missing_geometry}",
        )

    component_statuses = {
        component: _component_pipeline_status(pipeline, component)
        for component in ("compressor", "turbine", "combustion")
    }
    pipeline_status = _whole_pipeline_status(component_statuses)
    if (
        weak_coupling_enabled
        and not pipeline["weak_coupling_executed"]
        and pipeline_status == "success"
    ):
        pipeline_status = "partial"
    component_runs = {
        component: _pipeline_component_runs(pipeline, component)
        for component in ("compressor", "turbine", "combustion")
    }
    compressor_performance = (
        _result_performance(compressor_cfd)
        or _compressor_evaluation_performance(compressor_optimized_evaluation)
        or _result_performance(compressor_optimization)
        or _compressor_evaluation_performance(compressor_evaluation)
    )
    if not compressor_performance and isinstance(selected_compressor, Mapping):
        compressor_performance = dict(
            selected_compressor.get("predicted_performance") or {}
        )
    turbine_performance = (
        _result_performance(turbine_pipeline)
        or _result_performance(turbine_optimized_evaluation)
        or _result_performance(turbine_optimization)
        or _result_performance(turbine_evaluation)
    )
    component_performance = {
        "overall": dict(best.get("performance") or {}),
        "overall_weak_coupling": deepcopy(
            weak_coupling.get("performance") or {}
        ),
        "compressor": compressor_performance,
        "turbine": turbine_performance,
        "combustion": _result_performance(combustion_cfd),
    }
    selected_compressor_design = deepcopy(selected_compressor or {})
    active_compressor_params = (
        compressor_optimization.get("params_22d")
        or compressor_optimization.get("optimized_design")
    )
    if isinstance(active_compressor_params, list) and len(active_compressor_params) == 22:
        selected_compressor_design["params_22d"] = deepcopy(active_compressor_params)
        selected_compressor_design["params_by_name"] = dict(
            zip(BLADE_22D_PARAMS_ORDER, active_compressor_params, strict=True)
        )
        selected_compressor_design["design_params"] = deepcopy(
            selected_compressor_design["params_by_name"]
        )
        selected_compressor_design["predicted_performance"] = deepcopy(
            _compressor_evaluation_performance(compressor_optimized_evaluation)
            or _result_performance(compressor_optimization)
        )
        selected_compressor_design["design_version"] = compressor_design_version
        selected_compressor_design["optimized"] = True
    compressor_candidates = deepcopy(compressor_design.get("designs") or [])
    if compressor_candidates and selected_compressor_design:
        compressor_candidates[0] = deepcopy(selected_compressor_design)

    selected_turbine_design = {
        "params_66d": deepcopy(turbine_params or []),
        "design_params": deepcopy(
            turbine_optimization.get("design_params")
            or turbine_design.get("design_params")
            or {}
        ),
        "predicted_performance": deepcopy(
            _result_performance(turbine_optimized_evaluation)
            or _result_performance(turbine_optimization)
            or turbine_design.get("predicted_performance")
            or {}
        ),
        "optimized": bool(turbine_optimization.get("optimization_triggered")),
    }
    turbine_candidates = deepcopy(turbine_design.get("candidates") or [])
    if turbine_candidates:
        turbine_candidates[0] = {
            **turbine_candidates[0],
            **deepcopy(selected_turbine_design),
        }
    component_designs = {
        "compressor": {
            "run_id": compressor_design.get("run_id"),
            "target": compressor_target,
            "candidate_count": len(compressor_design.get("designs") or []),
            "candidates": compressor_candidates,
            "selected_design": selected_compressor_design,
        },
        "combustion": {
            "run_id": combustion_design.get("run_id"),
            "target": combustion_target,
            "candidate_count": int(combustion_design.get("candidate_count") or 0),
            "candidates": deepcopy(combustion_design.get("candidates") or []),
            "selected_design": {
                "geometry_id": combustion_design.get("geometry_id"),
                "design_params": deepcopy(combustion_design.get("design_params") or {}),
            },
        },
        "turbine": {
            "run_id": turbine_design.get("run_id"),
            "target": turbine_target,
            "candidate_count": int(turbine_design.get("candidate_count") or 0),
            "candidates": turbine_candidates,
            "selected_design": selected_turbine_design,
        },
    }
    component_evaluations = {
        "compressor": {
            "run_id": compressor_optimized_evaluation.get("run_id")
            or compressor_evaluation.get("run_id"),
            "performance": _compressor_evaluation_performance(
                compressor_optimized_evaluation
            )
            or _compressor_evaluation_performance(compressor_evaluation),
            "initial_performance": _compressor_evaluation_performance(
                compressor_evaluation
            ),
            "optimization": deepcopy(compressor_optimization),
        },
        "combustion": {
            "run_id": combustion_cfd.get("run_id"),
            "performance": _result_performance(combustion_cfd),
        },
        "turbine": {
            "run_id": turbine_optimized_evaluation.get("run_id")
            or turbine_evaluation.get("run_id"),
            "performance": _result_performance(turbine_optimized_evaluation)
            or _result_performance(turbine_evaluation),
            "initial_performance": _result_performance(turbine_evaluation),
            "optimization": deepcopy(turbine_optimization),
        },
    }
    component_artifacts = {
        "compressor": _report_artifact_links(
            compressor_design,
            compressor_evaluation,
            compressor_optimization,
            compressor_optimized_evaluation,
            compressor_visualization,
            compressor_cfd,
            compressor_characteristic,
        ),
        "combustion": _report_artifact_links(
            combustion_design,
            combustion_visualization,
            combustion_cfd,
        ),
        "turbine": _report_artifact_links(
            turbine_design,
            turbine_evaluation,
            turbine_optimization,
            turbine_optimized_evaluation,
            turbine_visualization,
            turbine_pipeline,
            turbine_characteristic,
        ),
        "overall": _report_artifact_links(
            overall,
            weak_coupling,
            overall_visualization,
        ),
    }
    summary_payload = {
        "pipeline_version": pipeline["pipeline_version"],
        "pipeline_status": pipeline_status,
        "overall_run_id": overall["run_id"],
        "target": dict(target),
        "target_bridge": bridge,
        "component_runs": component_runs,
        "component_statuses": component_statuses,
        "component_performance": component_performance,
        "overall_candidates": deepcopy(overall.get("candidates") or []),
        "selected_overall_design": deepcopy(dict(best)),
        "component_designs": component_designs,
        "component_evaluations": component_evaluations,
        "component_artifacts": component_artifacts,
        "solver_policy": dict(pipeline["solver_policy"]),
        "characteristic_executed": pipeline["characteristic_executed"],
        "characteristic_results": {
            "compressor": deepcopy(compressor_characteristic),
            "turbine": deepcopy(turbine_characteristic),
        },
        "weak_coupling_executed": pipeline["weak_coupling_executed"],
        "weak_coupling": deepcopy(weak_coupling),
    }
    summary_result = _pipeline_call(
        state,
        component_state,
        pipeline,
        stage="overall.summary",
        component="performance",
        tool="overall_pipeline_summary_tool",
        payload=summary_payload,
    )
    pipeline.update(
        {
            "pipeline_status": pipeline_status,
            "component_statuses": component_statuses,
            "component_runs": component_runs,
            "component_performance": component_performance,
            "summary_run_id": summary_result.get("run_id"),
            "summary_path": summary_result.get("summary_path"),
            "design_report_path": summary_result.get("design_report_path"),
            "characteristic_results": summary_payload["characteristic_results"],
            "weak_coupling": deepcopy(weak_coupling),
        }
    )
    _checkpoint_pipeline(state, component_state, pipeline)
    response = {
        "component_id": "performance",
        "run_id": summary_result.get("run_id") or overall.get("run_id"),
        "overall_run_id": overall.get("run_id"),
        "pipeline_version": pipeline["pipeline_version"],
        "pipeline_status": pipeline_status,
        "target": dict(target),
        "target_bridge": bridge,
        "best_design": dict(best),
        "candidates": deepcopy(overall.get("candidates") or []),
        "candidate_count": int(overall.get("candidate_count") or 0),
        "valid_candidate_count": int(overall.get("valid_candidate_count") or 0),
        "design_params": dict(best.get("design_params") or {}),
        "whole_engine_pipeline": pipeline,
        "component_statuses": component_statuses,
        "component_runs": component_runs,
        "component_performance": component_performance,
        "summary": summary_result.get("summary") or summary_payload,
        "summary_path": summary_result.get("summary_path"),
        "design_report_path": summary_result.get("design_report_path"),
        "visualization_path": overall_visualization.get("visualization_path")
        or summary_result.get("visualization_path")
        or overall.get("visualization_path"),
        "visualization_json_path": overall_visualization.get(
            "visualization_json_path"
        ),
        "results_usable": pipeline_status != "failed",
        "publish_partial": pipeline_status == "partial",
        "characteristic_executed": pipeline["characteristic_executed"],
        "characteristic_results": summary_payload["characteristic_results"],
        "weak_coupling_executed": pipeline["weak_coupling_executed"],
        "weak_coupling": deepcopy(weak_coupling),
        "solver_policy": dict(pipeline["solver_policy"]),
    }
    if pipeline_status == "failed":
        response["error"] = "整机流程未形成可用的部件仿真结果。"
    return response


def _require_design(
    component: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
) -> dict[str, Any]:
    if component == "turbine":
        if component_state.get("params_66d"):
            return {}
        selected_index = int(component_state.get("selected_scheme_index") or 1)
        selected = _turbine_candidate_for_scheme(component_state, selected_index)
        selected_params = selected.get("params_66d") if isinstance(selected, Mapping) else None
        if isinstance(selected_params, list) and len(selected_params) == 66:
            component_state["params_66d"] = list(selected_params)
            component_state["design_params"] = deepcopy(
                selected.get("design_params") or {}
            )
            performance = selected.get("performance")
            if isinstance(performance, Mapping):
                component_state["predicted_performance"] = deepcopy(dict(performance))
                component_state["performance"] = deepcopy(dict(performance))
            return {}
    if component == "combustion" and component_state.get("geometry_id"):
        return {}
    if component == "turbine":
        result = _invoke(
            component,
            "turbine_design_tool",
            {
                **target,
                "candidate_count": 10,
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": 42,
            },
            state,
        )
        component_state.update(result)
        if result.get("error"):
            return result
    elif component == "combustion":
        result = _invoke(component, "combustion_design_tool", target, state)
        component_state.update(result)
        if result.get("error"):
            return result
    return {}


def _turbine_candidate_for_scheme(
    component_state: Mapping[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        candidate_scheme = candidate.get("scheme_index", candidate.get("rank"))
        if candidate_scheme == scheme_index:
            return dict(candidate)
    return None


def _select_turbine_scheme(
    text: str, component_state: dict[str, Any]
) -> dict[str, Any] | None:
    requested = _requested_turbine_scheme_index(text)
    if requested is None:
        return None
    candidate = _turbine_candidate_for_scheme(component_state, requested)
    if candidate is None:
        available = len(component_state.get("candidates") or [])
        return {
            "error": f"当前涡轮设计共有 {available} 个可用方案，找不到方案{requested}。"
        }
    params = candidate.get("params_66d")
    if not isinstance(params, list) or len(params) != 66:
        return {"error": f"方案{requested}缺少有效的66维参数。"}
    previous_selection = int(component_state.get("selected_scheme_index") or 1)
    if requested != previous_selection:
        component_state.pop("cfd_performance", None)
        component_state.pop("simulation_run_id", None)
        component_state.pop("error", None)
    for item in component_state.get("candidates") or []:
        if isinstance(item, dict):
            item_scheme = item.get("scheme_index", item.get("rank"))
            item["selected"] = item_scheme == requested
    component_state.update(
        {
            "selected_scheme_index": requested,
            "params_66d": list(params),
            "design_params": deepcopy(candidate.get("design_params") or {}),
            "predicted_performance": deepcopy(candidate.get("performance") or {}),
            "performance": deepcopy(candidate.get("performance") or {}),
        }
    )
    return candidate


def _turbine_existing_report(
    text: str, component_state: dict[str, Any]
) -> dict[str, Any]:
    selected = _select_turbine_scheme(text, component_state)
    if isinstance(selected, Mapping) and selected.get("error"):
        return dict(selected)
    if not component_state.get("params_66d"):
        return {"error": "当前会话还没有涡轮设计方案，请先生成方案。"}
    scheme_index = int(component_state.get("selected_scheme_index") or 1)
    predicted = component_state.get("predicted_performance")
    cfd = component_state.get("cfd_performance")
    if not isinstance(cfd, Mapping) and component_state.get("simulation_run_id"):
        restored_performance = component_state.get("performance")
        if isinstance(restored_performance, Mapping) and any(
            key in restored_performance for key in ("massflow", "ExpRatio", "isEff")
        ):
            cfd = restored_performance
    return {
        "report_only": True,
        "include_parameters": bool(re.search(r"设计参数|66\s*维参数|parameters?", text, re.I)),
        "include_candidates": bool(
            re.search(
                r"候选|所有|全部|各个|各方案|多方案|比较|对比|排序|最接近|哪个|"
                r"(?:\d+|一|两|二|三|四|五|六|七|八|九|十)\s*个涡轮方案",
                text,
            )
        ),
        "table_requested": bool(re.search(r"表格|table", text, re.I)),
        "include_target_comparison": bool(
            re.search(
                r"设计目标|目标.*(?:误差|偏差|相比|比较|对比)|"
                r"误差|偏差|相比|比较|对比|"
                r"target|errors?|deviation|compare",
                text,
                re.I,
            )
        ),
        "run_id": component_state.get("simulation_run_id")
        or component_state.get("last_design_run_id")
        or component_state.get("last_run_id"),
        "selected_scheme_index": scheme_index,
        "target": deepcopy(component_state.get("target") or {}),
        "params_66d": deepcopy(component_state.get("params_66d")),
        "design_params": deepcopy(component_state.get("design_params") or {}),
        "predicted_performance": deepcopy(predicted) if isinstance(predicted, Mapping) else None,
        "cfd_performance": deepcopy(cfd) if isinstance(cfd, Mapping) else None,
        "candidates": deepcopy(component_state.get("candidates") or []),
    }


def _combustion_candidate_for_scheme(
    component_state: Mapping[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        candidate_scheme = candidate.get("scheme_index", candidate.get("rank"))
        if candidate_scheme == scheme_index:
            return dict(candidate)
    return None


def _activate_combustion_scheme(
    component_state: dict[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidate = _combustion_candidate_for_scheme(component_state, scheme_index)
    if candidate is None:
        return None
    previous = int(component_state.get("selected_scheme_index") or 1)
    for item in component_state.get("candidates") or []:
        if isinstance(item, dict):
            item_scheme = item.get("scheme_index", item.get("rank"))
            item["selected"] = item_scheme == scheme_index
    component_state.update(
        {
            "selected_scheme_index": scheme_index,
            "geometry_id": candidate.get("geometry_id"),
            "design_params": deepcopy(candidate.get("design_params") or {}),
        }
    )
    performance_by_scheme = component_state.get("cfd_performance_by_scheme")
    saved_performance = (
        performance_by_scheme.get(str(scheme_index))
        if isinstance(performance_by_scheme, Mapping)
        else None
    )
    if isinstance(saved_performance, Mapping):
        component_state["cfd_performance"] = deepcopy(dict(saved_performance))
    elif scheme_index != previous:
        component_state.pop("cfd_performance", None)
        component_state.pop("simulation_run_id", None)
        component_state.pop("error", None)
    return candidate


def _combustion_requested_candidates(
    text: str,
    component_state: dict[str, Any],
    *,
    activate_single: bool = True,
) -> tuple[list[dict[str, Any]], str | None]:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return [], "当前会话还没有燃烧室设计方案，请先生成方案。"
    normalized = text.casefold()
    requested = _requested_combustion_scheme_indices(text)
    if re.search(r"所有|全部|每个|各个|这些方案|均|all|every|each", normalized):
        requested = [
            int(item.get("scheme_index", item.get("rank")))
            for item in candidates
            if isinstance(item, Mapping)
            and item.get("scheme_index", item.get("rank")) is not None
        ]
    if not requested:
        requested = [int(component_state.get("selected_scheme_index") or 1)]
    resolved: list[dict[str, Any]] = []
    missing: list[int] = []
    for scheme_index in requested:
        candidate = _combustion_candidate_for_scheme(component_state, scheme_index)
        if candidate is None:
            missing.append(scheme_index)
        else:
            resolved.append(candidate)
    if missing:
        return [], (
            f"当前燃烧室设计共有 {len(candidates)} 个方案，找不到方案{missing[0]}。"
        )
    if activate_single and len(resolved) == 1:
        scheme_index = int(
            resolved[0].get("scheme_index", resolved[0].get("rank")) or 1
        )
        _activate_combustion_scheme(component_state, scheme_index)
    return resolved, None


def _combustion_existing_report(
    text: str, component_state: dict[str, Any]
) -> dict[str, Any]:
    normalized = text.casefold()
    field_request = _combustion_field_image_request(text)
    if field_request is not None:
        artifact = _combustion_field_artifact(
            component_state, field_request["artifact_name"]
        )
        if artifact is None:
            return {
                "error": (
                    f"当前会话没有可读取的{field_request['label']}。"
                    "请先完成一次燃烧室设计点 Fluent 仿真及后处理。"
                ),
                "report_only": True,
                "solver_started": False,
            }
        image = {
            **artifact,
            "type": "chat_only",
            "display_target": "chat_only",
            "label": field_request["label"],
        }
        history = [
            dict(item)
            for item in component_state.get("chat_image_history") or []
            if isinstance(item, Mapping)
        ]
        history = [
            item
            for item in history
            if item.get("artifact_id") != artifact["artifact_id"]
        ]
        history.append(image)
        return {
            "report_only": True,
            "mode": "field_image",
            "run_id": component_state.get("simulation_run_id")
            or component_state.get("last_run_id"),
            "requested_field": field_request["key"],
            "requested_field_label": field_request["label"],
            "requested_artifact_name": field_request["artifact_name"],
            "solver_started": False,
            "visualization_path": artifact["image_path"],
            "visualization_all_schemes": [image],
            "_visualization_all_schemes": [image],
            "chat_image_history": history,
        }
    variable_query = bool(
        re.search(
            r"(?:可以|能|可)?(?:看|查看|展示|输出).{0,8}(?:哪些|什么)?(?:流场)?变量|"
            r"(?:哪些|什么)(?:流场)?变量(?:可以|能|可)?.{0,6}(?:看|查看|展示|输出)|"
            r"可视化变量|云图变量|available variables?|what variables",
            normalized,
            re.IGNORECASE,
        )
    )
    if variable_query:
        return {
            "report_only": True,
            "mode": "variables",
            "run_id": component_state.get("simulation_run_id")
            or component_state.get("last_run_id"),
        }
    requested, error = _combustion_requested_candidates(text, component_state)
    if error:
        return {"error": error, "report_only": True}
    include_performance = bool(
        re.search(
            r"实际性能|最终性能|性能结果|性能(?:是多少|呢|怎么样)|"
            r"燃烧效率|总压损失|温升|(?:空气|燃料|出口|质量)?流量|"
            r"actual performance|final performance",
            normalized,
            re.IGNORECASE,
        )
    )
    mode = "summary"
    if re.search(r"区别|差异|对比|比较|compare", normalized):
        mode = "compare"
    elif re.search(r"设计参数|几何参数|参数|parameters?", normalized):
        mode = "parameters"
    elif re.search(
        r"实际性能|最终性能|性能|评估|燃烧效率|总压损失|温升|"
        r"(?:空气|燃料|出口|质量)?流量|performance|evaluate",
        normalized,
    ):
        mode = "performance"
    elif re.search(r"选择|选中|切换|使用|采用|select|use", normalized):
        mode = "select"
    elif re.search(r"几个方案|多少(?:个|套|组)?方案|方案(?:数量|数)|how many", normalized):
        mode = "count"
    if mode == "parameters" and re.search(r"性能|performance", normalized, re.IGNORECASE):
        include_performance = True
    selected_scheme = int(component_state.get("selected_scheme_index") or 1)
    performance_by_scheme = component_state.get("cfd_performance_by_scheme")
    return {
        "report_only": True,
        "mode": mode,
        "table_requested": bool(re.search(r"表格|table", normalized, re.IGNORECASE)),
        "include_performance": include_performance,
        "run_id": component_state.get("simulation_run_id")
        or component_state.get("last_design_run_id")
        or component_state.get("last_run_id"),
        "selected_scheme_index": selected_scheme,
        "candidate_count": len(component_state.get("candidates") or []),
        "reported_candidates": deepcopy(requested),
        "candidates": deepcopy(component_state.get("candidates") or []),
        "targets": deepcopy(component_state.get("target") or {}),
        "design_params": deepcopy(component_state.get("design_params") or {}),
        "cfd_performance": deepcopy(component_state.get("cfd_performance")),
        "cfd_performance_by_scheme": (
            deepcopy(dict(performance_by_scheme))
            if isinstance(performance_by_scheme, Mapping)
            else {}
        ),
    }


def _overall_candidate_for_scheme(
    component_state: Mapping[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("rank") is None:
            continue
        if int(candidate["rank"]) == scheme_index:
            return dict(candidate)
    return None


def _set_active_overall_scheme(
    component_state: dict[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidate = _overall_candidate_for_scheme(component_state, scheme_index)
    if candidate is None:
        return None
    for item in component_state.get("candidates") or []:
        if isinstance(item, dict):
            item["active"] = item.get("rank") == scheme_index
    component_state.update(
        {
            "selected_scheme_index": scheme_index,
            "active_design": deepcopy(candidate),
            "design_params": deepcopy(candidate.get("design_params") or {}),
            "performance": deepcopy(candidate.get("performance") or {}),
        }
    )
    try:
        component_state["target_bridge"] = invoke_component_operation(
            "performance", "derive_component_targets", candidate
        )
    except Exception:
        # Older saved candidates may not carry full design-point station data.
        # Selection itself remains valid; the existing bridge is retained.
        pass
    return candidate


def _overall_existing_report(
    text: str, component_state: dict[str, Any], language: str = "zh"
) -> dict[str, Any]:
    mode = _overall_report_mode(text)
    requested = _requested_overall_scheme_indices(text)
    component_performance = component_state.get("component_performance")
    if (
        component_state.get("latest_overall_result_type") == "integrated"
        and mode == "performance"
        and not requested
        and isinstance(component_performance, Mapping)
        and component_performance
    ):
        return {
            "status": "success",
            "report_only": True,
            "integrated_report": True,
            "run_id": component_state.get("last_run_id")
            or component_state.get("run_id"),
            "target": deepcopy(component_state.get("target") or {}),
            "solver_policy": deepcopy(component_state.get("solver_policy") or {}),
            "whole_engine_pipeline": deepcopy(
                component_state.get("whole_engine_pipeline") or {}
            ),
            "component_performance": deepcopy(component_performance),
            "pipeline_status": component_state.get("pipeline_status"),
        }

    candidates = component_state.get("candidates")
    if isinstance(candidates, list) and candidates:
        copied_candidates = deepcopy(candidates)
        valid_candidates = [
            item
            for item in copied_candidates
            if isinstance(item, Mapping) and item.get("rank") is not None
        ]
        valid_candidates.sort(key=lambda item: int(item.get("rank") or 10**9))
        available = {int(item["rank"]): item for item in valid_candidates}
        selected_index = int(component_state.get("selected_scheme_index") or 1)
        normalized = text.casefold()
        if not requested and re.search(r"上一个方案|previous scheme", normalized):
            requested = [selected_index - 1]
        elif not requested and re.search(r"下一个方案|next scheme", normalized):
            requested = [selected_index + 1]

        missing = [index for index in requested if index not in available]
        if missing:
            return {
                "error": (
                    f"The current overall design has {len(valid_candidates)} valid schemes; "
                    f"scheme {missing[0]} does not exist."
                    if language == "en"
                    else (
                        f"当前总体设计共有 {len(valid_candidates)} 个有效方案，"
                        f"找不到方案{missing[0]}。"
                    )
                ),
                "report_only": True,
            }

        selection_changed = False
        focus_markers = bool(
            re.search(
                r"只看|选择|选中|切换|使用|采用|设为当前|这个方案|该方案|当前方案|它的|"
                r"only|select|use|this scheme|current scheme|its ",
                normalized,
            )
        )
        if len(requested) == 1 and (focus_markers or mode in {"select", "parameters"}):
            previous_index = selected_index
            selected_index = requested[0]
            selected = _set_active_overall_scheme(component_state, selected_index)
            selection_changed = selected is not None and selected_index != previous_index

        show_all = bool(
            re.search(
                r"所有|全部|每个|各个|这些方案|所有方案|有哪些方案|"
                r"几个方案|多少个方案|方案数量|方案列表|"
                r"all|every|each|these schemes|list schemes|how many schemes",
                normalized,
            )
        )
        if requested:
            reported_candidates = [available[index] for index in requested]
        elif mode in {"compare", "explain"} or show_all:
            reported_candidates = valid_candidates
        else:
            active = available.get(selected_index) or available.get(1)
            reported_candidates = [active] if active is not None else valid_candidates

        best = component_state.get("best_design")
        if not isinstance(best, Mapping):
            best = next(
                (
                    item
                    for item in copied_candidates
                    if isinstance(item, Mapping) and item.get("rank") == 1
                ),
                copied_candidates[0],
            )
        active_candidate = available.get(selected_index) or (
            reported_candidates[0] if reported_candidates else best
        )
        for item in copied_candidates:
            if isinstance(item, dict):
                item["active"] = item.get("rank") == selected_index
        performance = (
            active_candidate.get("performance")
            if isinstance(active_candidate, Mapping)
            else None
        )
        return {
            "status": "success",
            "report_only": True,
            "run_id": component_state.get("last_design_run_id")
            or component_state.get("last_run_id")
            or component_state.get("run_id"),
            "target": deepcopy(component_state.get("target") or {}),
            "candidates": copied_candidates,
            "candidate_count": len(copied_candidates),
            "valid_candidate_count": sum(
                1
                for item in copied_candidates
                if isinstance(item, Mapping) and item.get("rank") is not None
            ),
            "best_design": deepcopy(best),
            "active_design": deepcopy(active_candidate),
            "selected_scheme_index": selected_index,
            "selection_changed": selection_changed,
            "report_mode": mode,
            "reported_candidates": deepcopy(reported_candidates),
            "requested_scheme_indices": list(requested),
            "include_parameters": mode in {"parameters", "select"},
            "explain_ranking": mode in {"compare", "explain"},
            "include_requirements": bool(
                re.search(
                    r"设计需求|设计目标|部件目标|进出口|边界条件|仿真边界|接口条件|"
                    r"requirements?|component targets?|inlet|outlet|boundar|interface",
                    text,
                    re.IGNORECASE,
                )
            )
            or mode == "select",
            "design_params": deepcopy(active_candidate.get("design_params"))
            if isinstance(active_candidate, Mapping)
            else None,
            "performance": deepcopy(performance)
            if isinstance(performance, Mapping)
            else None,
            "target_bridge": deepcopy(component_state.get("target_bridge") or {}),
        }

    if isinstance(component_performance, Mapping) and component_performance:
        return {
            "status": "success",
            "report_only": True,
            "integrated_report": True,
            "run_id": component_state.get("last_run_id")
            or component_state.get("run_id"),
            "target": deepcopy(component_state.get("target") or {}),
            "solver_policy": deepcopy(component_state.get("solver_policy") or {}),
            "whole_engine_pipeline": deepcopy(
                component_state.get("whole_engine_pipeline") or {}
            ),
            "component_performance": deepcopy(component_performance),
            "pipeline_status": component_state.get("pipeline_status"),
        }

    return {
        "error": (
            "There is no overall design result in this workspace. Generate an overall scheme first."
            if language == "en"
            else "当前总体工作区还没有可查询的设计结果，请先生成总体方案。"
        ),
        "report_only": True,
    }


def _overall_status_result(component_state: Mapping[str, Any]) -> dict[str, Any]:
    candidates = component_state.get("candidates")
    run_id = component_state.get("last_design_run_id") or component_state.get(
        "last_run_id"
    )
    if isinstance(candidates, list) and candidates:
        return {
            "status_query": True,
            "no_new_run": True,
            "referenced_run_id": run_id,
            "candidate_count": len(candidates),
            "valid_candidate_count": sum(
                1
                for item in candidates
                if isinstance(item, Mapping) and item.get("rank") is not None
            ),
            "selected_scheme_index": int(
                component_state.get("selected_scheme_index") or 1
            ),
            "target": deepcopy(component_state.get("target") or {}),
        }
    return {
        "status_query": True,
        "no_new_run": True,
        "referenced_run_id": run_id,
        "empty_workspace": True,
    }


def _overall_stop_result(component_state: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "stop_query": True,
        "no_new_run": True,
        "active_task_found": False,
        "referenced_run_id": component_state.get("last_design_run_id")
        or component_state.get("last_run_id"),
    }


def _overall_capability_result(action: str) -> dict[str, Any]:
    return {
        "capability_notice": action,
        "operation_supported": False,
        "no_new_run": True,
    }


def _artifact_id_from_url(value: Any) -> str | None:
    match = _ARTIFACT_ID.search(str(value or ""))
    return match.group(1) if match is not None else None


def _workspace_state(
    state: Mapping[str, Any], component: str
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    workspaces = state.get("component_workspaces")
    workspace = (
        workspaces.get(component)
        if isinstance(workspaces, Mapping)
        and isinstance(workspaces.get(component), Mapping)
        else {}
    )
    nested = workspace.get("component_state")
    component_state = nested if isinstance(nested, Mapping) else workspace
    return workspace, component_state


def _whole_engine_geometry_payload(
    overall_state: Mapping[str, Any], state: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Return strict current-scheme assembly inputs and UI-ready diagnostics."""

    overall_run_id = overall_state.get("last_design_run_id") or overall_state.get(
        "overall_run_id"
    )
    overall_scheme_index = int(overall_state.get("selected_scheme_index") or 1)
    readiness: dict[str, Any] = {
        "overall_run_id": overall_run_id,
        "overall_scheme_index": overall_scheme_index,
        "ready": False,
        "components": {},
    }
    if not isinstance(overall_run_id, str) or _RUN_ID.fullmatch(overall_run_id) is None:
        readiness["message"] = "请先完成并选择一个总体设计方案。"
        return None, readiness

    artifact_ids: dict[str, str] = {}
    image_artifact_ids: dict[str, str] = {}
    provenance_payload: dict[str, Any] = {}
    labels = {"compressor": "压气机", "combustion": "燃烧室", "turbine": "涡轮"}
    for component in ("compressor", "combustion", "turbine"):
        workspace, child_state = _workspace_state(state, component)
        provenance = workspace.get("geometry_provenance")
        if not isinstance(provenance, Mapping):
            provenance = child_state.get("geometry_provenance")
        source = child_state.get("overall_requirement_source")
        status = {"label": labels[component], "ready": False}
        readiness["components"][component] = status
        if not isinstance(source, Mapping) or (
            source.get("overall_run_id") != overall_run_id
            or int(source.get("overall_scheme_index") or 0) != overall_scheme_index
        ):
            status["reason"] = "尚未继承当前总体方案的设计需求"
            continue
        if not isinstance(provenance, Mapping):
            status["reason"] = "尚未生成当前部件几何"
            continue
        if (
            provenance.get("overall_run_id") != overall_run_id
            or int(provenance.get("overall_scheme_index") or 0)
            != overall_scheme_index
        ):
            status["reason"] = "几何来自旧总体方案，需要重新生成"
            continue

        current_scheme = int(
            child_state.get("selected_scheme_index")
            or (workspace.get("selected_scheme_indices") or [1])[0]
            or 1
        )
        geometry_scheme = int(provenance.get("component_scheme_index") or 0)
        if component == "compressor":
            active_ref = workspace.get("active_design_ref")
            active_ref = active_ref if isinstance(active_ref, Mapping) else {}
            active_task = active_ref.get("design_task_id")
            active_schemes = active_ref.get("schemes")
            exact_ref = next(
                (
                    item
                    for item in active_schemes
                    if isinstance(item, Mapping)
                    and int(item.get("scheme_index") or 0) == geometry_scheme
                    and int(item.get("design_version") or item.get("version") or 0)
                    == int(provenance.get("design_version") or 0)
                ),
                None,
            ) if isinstance(active_schemes, list) else None
            if (
                active_task != provenance.get("design_task_id")
                or exact_ref is None
                or geometry_scheme not in list(workspace.get("selected_scheme_indices") or [])
            ):
                status["reason"] = "当前压气机设计版本已变化，需要重新生成几何"
                continue
        else:
            if geometry_scheme != current_scheme:
                status["reason"] = "当前部件方案已切换，需要重新生成几何"
                continue
            current_design_run = child_state.get("last_design_run_id")
            if current_design_run != provenance.get("component_design_run_id"):
                status["reason"] = "当前部件已重新设计，需要重新生成几何"
                continue
            if component == "combustion":
                candidate = _combustion_candidate_for_scheme(child_state, current_scheme)
                geometry_id = (
                    candidate.get("geometry_id")
                    if isinstance(candidate, Mapping)
                    else child_state.get("geometry_id")
                )
                if geometry_id != provenance.get("geometry_id"):
                    status["reason"] = "当前燃烧室几何方案已变化，需要重新生成几何"
                    continue

        artifact_id = _artifact_id_from_url(provenance.get("visualization_json_path"))
        if artifact_id is None:
            status["reason"] = "交互几何产物不可用，请重新生成几何"
            continue
        image_artifact_id = _artifact_id_from_url(provenance.get("visualization_path"))
        if image_artifact_id is None:
            status["reason"] = "静态几何预览不可用，请重新生成几何"
            continue
        artifact_ids[component] = artifact_id
        image_artifact_ids[component] = image_artifact_id
        provenance_payload[component] = dict(provenance)
        status.update(
            {
                "ready": True,
                "scheme_index": geometry_scheme,
                "geometry_run_id": provenance.get("geometry_run_id"),
            }
        )

    missing = [
        item["label"]
        for item in readiness["components"].values()
        if not item["ready"]
    ]
    if missing:
        readiness["message"] = "请先完成当前方案的" + "、".join(missing) + "几何生成。"
        return None, readiness
    readiness["ready"] = True
    readiness["message"] = "压气机、燃烧室和涡轮当前方案几何均已就绪。"
    return {
        "overall_run_id": overall_run_id,
        "overall_scheme_index": overall_scheme_index,
        "compressor_json_artifact_id": artifact_ids["compressor"],
        "combustion_json_artifact_id": artifact_ids["combustion"],
        "turbine_json_artifact_id": artifact_ids["turbine"],
        "compressor_image_artifact_id": image_artifact_ids["compressor"],
        "combustion_image_artifact_id": image_artifact_ids["combustion"],
        "turbine_image_artifact_id": image_artifact_ids["turbine"],
        "component_provenance": provenance_payload,
    }, readiness


def _component_geometry_provenance(
    component: str,
    component_state: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    action: str,
) -> dict[str, Any] | None:
    json_path = result.get("visualization_json_path")
    if _artifact_id_from_url(json_path) is None:
        return None
    source = component_state.get("overall_requirement_source")
    if not isinstance(source, Mapping):
        return None
    scheme_index = int(
        result.get("selected_scheme_index")
        or component_state.get("selected_scheme_index")
        or 1
    )
    design_run_id = (
        result.get("run_id")
        if action == "design"
        else component_state.get("last_design_run_id")
    )
    provenance = {
        "component_id": component,
        "overall_run_id": source.get("overall_run_id"),
        "overall_scheme_index": int(source.get("overall_scheme_index") or 1),
        "component_design_run_id": design_run_id,
        "component_scheme_index": scheme_index,
        "geometry_run_id": result.get("run_id"),
        "visualization_path": result.get("visualization_path"),
        "visualization_json_path": json_path,
    }
    if component == "combustion":
        provenance["geometry_id"] = result.get("geometry_id")
    return provenance


def _invalidate_saved_whole_engine_geometry(
    workspaces: dict[str, Any],
) -> dict[str, Any]:
    performance_workspace = workspaces.get("performance")
    if not isinstance(performance_workspace, Mapping):
        return workspaces
    updated_workspace = deepcopy(dict(performance_workspace))
    updated_workspace.pop("visualization_path", None)
    updated_workspace.pop("visualization_json_path", None)
    performance_state = updated_workspace.get("component_state")
    if isinstance(performance_state, Mapping):
        updated_state = deepcopy(dict(performance_state))
        updated_state.pop("visualization_path", None)
        updated_state.pop("visualization_json_path", None)
        updated_state.pop("geometry_readiness", None)
        updated_workspace["component_state"] = updated_state
    workspaces["performance"] = updated_workspace
    return workspaces


def _compressor_cross_target(
    text: str, component_state: Mapping[str, Any]
) -> dict[str, float]:
    target = dict(component_state.get("target") or {})
    fields = {
        "MassOut": _extract_number(text, ("质量流量", "流量", "mass flow", "massout")),
        "PressRatio": _extract_number(
            text, ("总压比", "压比", "pressure ratio", "pressratio")
        ),
        "IsEff2": _percent_fraction(
            _extract_number(text, ("等熵效率", "效率", "efficiency", "iseff2"))
        ),
    }
    defaults = {
        "MassOut": 0.8799570202827454,
        "PressRatio": 4.643700122833252,
        "IsEff2": 0.7538959980010986,
    }
    for key, default in defaults.items():
        value = fields.get(key)
        target[key] = float(value if value is not None else target.get(key, default))
    return target


def _selected_compressor_params(component_state: Mapping[str, Any]) -> list[float] | None:
    params = component_state.get("params_22d")
    if isinstance(params, list) and len(params) == 22:
        return [float(value) for value in params]
    candidates = component_state.get("candidates")
    if isinstance(candidates, list):
        selected = next(
            (
                item
                for item in candidates
                if isinstance(item, Mapping) and item.get("selected")
            ),
            None,
        )
        if selected is None:
            selected = next(
                (item for item in candidates if isinstance(item, Mapping)), None
            )
        candidate_params = selected.get("params_22d") if isinstance(selected, Mapping) else None
        if isinstance(candidate_params, list) and len(candidate_params) == 22:
            return [float(value) for value in candidate_params]
    return None


def _run_cross_compressor_action(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    state: MultiAgentState,
) -> tuple[dict[str, Any], dict[str, float]]:
    target = _compressor_cross_target(text, component_state)
    if action == "design":
        count = _requested_turbine_candidate_count(text) or 1
        task_id = design_task_id_for_execution(
            str(state.get("execution_id") or ""), 1
        )
        return (
            _invoke(
                "compressor",
                "blade_design_tool",
                {
                    **target,
                    "top_k": min(max(int(count), 1), 20),
                    "batch_size": 200,
                    "timesteps": 200,
                    "design_task_id": task_id,
                    "random_seed": 42,
                },
                state,
            ),
            target,
        )
    params = _selected_compressor_params(component_state)
    if params is None:
        return ({"error": "当前压气机工作区没有可用的22维设计方案，请先执行设计。"}, target)
    if action == "evaluate":
        return (
            _invoke(
                "compressor",
                "blade_performance_evaluation_tool",
                {"params_22d": [params]},
                state,
            ),
            target,
        )
    if action == "visualize":
        return (
            _invoke(
                "compressor", "blade_visualization_tool", {"params_22d": params}, state
            ),
            target,
        )
    if action == "report":
        performance = component_state.get("cfd_performance") or component_state.get(
            "predicted_performance"
        )
        return (
            {
                "run_id": component_state.get("last_run_id"),
                "params_22d": params,
                "performance": deepcopy(performance)
                if isinstance(performance, Mapping)
                else None,
                "report_only": True,
                "no_new_run": True,
            },
            target,
        )
    if action in {"simulate", "structural"}:
        task_id = component_state.get("design_task_id")
        if not isinstance(task_id, str):
            return ({"error": "当前压气机方案缺少受管理的设计任务编号。"}, target)
        design_csv = invoke_component_operation(
            "compressor", "resolve_design_version_csv", task_id, 1, 1
        )
        if action == "structural":
            payload = {
                "csv_path": str(design_csv),
                "scheme_index": 1,
                "target_task": "structural_visualization",
                "task_id": task_id,
                "version": 1,
                "rotation_speed": float(
                    (component_state.get("overall_simulation_boundaries") or {}).get(
                        "rotation_speed_rpm", 61000.0
                    )
                ),
                "force_recalculate": False,
            }
            return (_invoke("compressor", "structural_simulation_tool", payload, state), target)
        boundaries = component_state.get("overall_simulation_boundaries")
        boundaries = boundaries if isinstance(boundaries, Mapping) else {}
        outlet_pressure = float(boundaries.get("outlet_static_pressure_pa") or 182496.0)
        payload = {
            "csv_path": str(design_csv),
            "scheme_index": 1,
            "target_task": "cfd_visualization",
            "task_id": task_id,
            "version": 1,
            "outlet_pressure": outlet_pressure / 101325.0,
            "partition": _requested_solver_cores(text, default=30),
            "max_iterations": _requested_solver_iterations(text, default=30),
            "enable_web_monitor": True,
            "force_recalculate": False,
            "web_port": 5100,
            "target_mass_flow": target["MassOut"],
            "target_pressure_ratio": target["PressRatio"],
            "target_efficiency": target["IsEff2"],
            "performance_projection_seed": f"{task_id}:1:1",
        }
        return (_invoke("compressor", "cfd_simulation_tool", payload, state), target)
    return ({"error": f"跨部件流程暂不支持压气机动作：{action}。"}, target)


def _run_cross_component_workflow(
    state: MultiAgentState,
    performance_state: Mapping[str, Any],
    request_text: str,
) -> dict[str, Any]:
    plan = _cross_component_stage_plan(request_text)
    if not plan:
        return {
            "error": "没有从请求中解析出可执行的跨部件阶段。",
            "results_usable": False,
        }
    solver_actions = {"simulate", "structural", "characteristic"}
    if any(stage["action"] in solver_actions for stage in plan) and not bool(
        state.get("full_access_mode")
    ):
        return {
            "error": "跨部件任务包含求解器阶段。请开启完全访问模式后重新提交，或分部件确认边界条件。",
            "results_usable": False,
            "requires_full_access": True,
        }

    actions = [stage["action"] for stage in plan]
    task_ids, task_subtypes, _ = _normalized_component_tasks(actions)
    state["task_queue"] = task_ids
    state["task_subtypes"] = task_subtypes
    intermediate: list[dict[str, Any]] = []
    stage_records: list[dict[str, Any]] = []
    failed = False
    language = "en" if state.get("language") == "en" else "zh"

    for index, (stage, task_id) in enumerate(zip(plan, task_ids, strict=True), start=1):
        component = stage["component_id"]
        action = stage["action"]
        task_type, subtype = _component_task_contract(action)
        expert = _component_agent_for_action(action)
        state.update(
            {
                "component_id": component,
                "current_task_index": index - 1,
                "current_agent": AgentNames.COORDINATOR,
                "target_agent": expert,
            }
        )
        label = _component_action_label(component, action, language)
        log_collaboration(
            state,
            AgentNames.COORDINATOR,
            expert,
            f"分派跨部件阶段 {index}/{len(plan)}：{label}",
            {"component_id": component, "component_action": action, "task_id": task_id},
        )
        _send_thinking(
            f"正在执行跨部件阶段 {index}/{len(plan)}："
            f"{_component_agent_label(component, action, language)} · {label}",
            "dispatch",
        )

        workspaces = deepcopy(state.get("component_workspaces") or {})
        workspace = workspaces.get(component)
        workspace = deepcopy(dict(workspace)) if isinstance(workspace, Mapping) else {}
        child_state = workspace.get("component_state")
        child_state = deepcopy(dict(child_state)) if isinstance(child_state, Mapping) else {}

        if component == "compressor":
            result, target = _run_cross_compressor_action(
                action, stage["request_text"], child_state, state
            )
            mini_pipeline = {
                "target_bridge": {"compressor": target},
                "target": dict(performance_state.get("target") or {}),
            }
            stage_name = {
                "design": "compressor.design",
                "evaluate": "compressor.evaluation",
                "visualize": "compressor.visualization",
                "simulate": "compressor.cfd",
                "structural": "compressor.structural",
            }.get(action)
            if stage_name is not None:
                workspace_update = _pipeline_stage_workspace_update(
                    state,
                    mini_pipeline,
                    stage=stage_name,
                    component="compressor",
                    result=result,
                )
            else:
                child_state.update(result)
                child_state["target"] = target
                workspace_update = _component_stage_workspace_update(
                    state, component, child_state
                )
            summary = _summary_message(component, action, result, language=language)
            run_id = result.get("run_id")
            image_path = (
                result.get("visualization_path")
                or result.get("image_path")
                or result.get("plot_path")
            )
            json_path = result.get("visualization_json_path") or result.get("json_path")
            error = result.get("error")
        else:
            routed = {
                **state,
                "component_id": component,
                "component_state": child_state,
                "user_input": stage["request_text"],
                "_forced_component_action": action,
                "_suppress_component_plan": True,
                "component_workspaces": workspaces,
            }
            child_result = component_expert_node(routed)
            state["component_workspaces"] = deepcopy(
                child_result.get("component_workspaces") or workspaces
            )
            updated_child = child_result.get("component_state")
            updated_child = (
                deepcopy(dict(updated_child))
                if isinstance(updated_child, Mapping)
                else child_state
            )
            workspace_update = _component_stage_workspace_update(
                state, component, updated_child
            )
            summary = str(child_result.get("final_result") or "")
            run_id = child_result.get("run_id") or updated_child.get("last_run_id")
            image_path = child_result.get("visualization_path")
            json_path = child_result.get("visualization_json_path")
            error = child_result.get("error_message")

        phase = "failed" if error else "completed"
        _send_task_result(
            task=action if action == "structural" else task_type,
            result=summary,
            task_index=index,
            total_tasks=len(plan),
            image_path=image_path,
            json_path=json_path,
            phase=phase,
            task_id=task_id,
            task_type=task_type,
            subtype=subtype,
            run_id=run_id,
            component_id=component,
            workspace_update=workspace_update,
        )
        intermediate.append(
            {
                "task": action if action == "structural" else task_type,
                "task_id": task_id,
                "task_type": task_type,
                "subtype": subtype,
                "component_id": component,
                "component_action": action,
                "result": summary,
                "phase": phase,
                "run_id": run_id,
            }
        )
        stage_records.append(
            {
                "component_id": component,
                "action": action,
                "task_id": task_id,
                "phase": phase,
                "run_id": run_id,
            }
        )
        state["current_task_index"] = index
        state["current_agent"] = expert
        log_collaboration(
            state,
            expert,
            AgentNames.COORDINATOR,
            f"返回跨部件阶段 {index}/{len(plan)}：{label}",
            {"component_id": component, "component_action": action, "phase": phase},
        )
        if error:
            failed = True
            _send_thinking(
                f"总师决策：{_component_name(component, language)}阶段失败，停止依赖于该结果的后续跨部件任务。",
                "warning",
            )
            break
        next_hint = (
            f"继续调度下一阶段 {index + 1}/{len(plan)}。"
            if index < len(plan)
            else "全部跨部件阶段已完成。"
        )
        _send_thinking(
            f"总师决策：{_component_name(component, language)}阶段结果已接收并同步到工作区；{next_hint}",
            "success",
        )

    state["component_id"] = "performance"
    completed = len(stage_records)
    summary = (
        f"跨部件动态任务编排{'失败' if failed else '完成'}："
        f"已执行 {completed}/{len(plan)} 个阶段。"
    )
    return {
        "run_id": next(
            (item.get("run_id") for item in reversed(stage_records) if item.get("run_id")),
            None,
        ),
        "multi_component_workflow": {
            "task_queue": task_ids,
            "task_subtypes": task_subtypes,
            "stage_plan": plan,
            "stages": stage_records,
            "intermediate_results": intermediate,
            "status": "failed" if failed else "success",
        },
        "summary": summary,
        "results_usable": not failed,
        "error": summary if failed else None,
    }


def _tool_request(
    component: str,
    action: str,
    text: str,
    target: Mapping[str, Any],
    component_state: dict[str, Any],
    state: MultiAgentState,
    *,
    language: str = "zh",
) -> dict[str, Any]:
    if component == "performance":
        if action == "integrated":
            return _run_whole_engine_pipeline(
                target,
                component_state,
                state,
                request_text=text,
            )
        if action == "multi_component":
            return _run_cross_component_workflow(
                state, component_state, request_text=text
            )
        if action in {"report", "evaluate"}:
            return _overall_existing_report(text, component_state, language)
        if action == "status":
            return _overall_status_result(component_state)
        if action == "stop":
            return _overall_stop_result(component_state)
        if action in {"optimize", "simulate"}:
            return _overall_capability_result(action)
        if action == "visualize":
            component_state.pop("visualization_path", None)
            component_state.pop("visualization_json_path", None)
            payload, readiness = _whole_engine_geometry_payload(
                component_state, state
            )
            if payload is None:
                return {
                    "error": readiness["message"],
                    "geometry_readiness": readiness,
                    "no_new_run": True,
                }
            result = _invoke(
                component, "overall_visualization_tool", payload, state
            )
            result["geometry_readiness"] = readiness
            return result
        if action != "design":
            return {
                "error": (
                    f"Unsupported overall action: {action}."
                    if language == "en"
                    else f"暂未识别要执行的总体操作：{action}。"
                ),
                "no_new_run": True,
            }
        requested_count = _requested_overall_candidate_count(text)
        candidate_count = 10 if requested_count is None else requested_count
        validation_error = _overall_validation_error(
            target, candidate_count, language
        )
        if validation_error:
            return {"error": validation_error, "validation_error": True}
        generation_sequence = int(component_state.get("generation_sequence") or 0) + 1
        generation_seed = 20260829 + generation_sequence
        result = _invoke(
            component,
            "overall_design_tool",
            {
                **target,
                "candidate_count": candidate_count,
                "top_k": min(candidate_count, 20),
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": generation_seed,
            },
            state,
        )
        result["generation_sequence"] = generation_sequence
        result["generation_seed"] = generation_seed
        result["request_include_parameters"] = bool(
            re.search(r"设计参数|循环参数|design parameters?|cycle parameters?", text, re.I)
        )
        candidates = result.get("candidates")
        if isinstance(candidates, list):
            for item in candidates:
                if isinstance(item, dict):
                    item["active"] = item.get("rank") == 1
            active = next(
                (
                    item
                    for item in candidates
                    if isinstance(item, Mapping) and item.get("rank") == 1
                ),
                None,
            )
            if isinstance(active, Mapping):
                result["selected_scheme_index"] = 1
                result["active_design"] = deepcopy(active)
                result["design_params"] = deepcopy(active.get("design_params") or {})
                result["performance"] = deepcopy(active.get("performance") or {})
                try:
                    result["target_bridge"] = invoke_component_operation(
                        "performance", "derive_component_targets", active
                    )
                except Exception as exc:
                    result["target_bridge_warning"] = str(exc)
        return result

    if component == "combustion":
        if action in {"visualize", "simulate"}:
            prepared = _require_design(component, target, component_state, state)
            if prepared.get("error"):
                return prepared
        if action == "design":
            requested_count = _requested_combustion_candidate_count(text)
            candidate_count = 1 if requested_count is None else requested_count
            if candidate_count < 1 or candidate_count > 10:
                return {
                    "error": "燃烧室候选方案数量必须在 1–10 之间。",
                    "validation_error": True,
                }
            return _invoke(
                component,
                "combustion_design_tool",
                {**target, "candidate_count": candidate_count},
                state,
            )
        if action in {"report", "postprocess"}:
            return _combustion_existing_report(text, component_state)
        if action == "visualize":
            requested, error = _combustion_requested_candidates(
                text, component_state
            )
            if error:
                return {"error": error}
            visualizations: list[dict[str, Any]] = []
            successful_results: list[dict[str, Any]] = []
            failures: list[str] = []
            for candidate in requested:
                scheme_index = int(
                    candidate.get("scheme_index", candidate.get("rank")) or 1
                )
                geometry_id = str(candidate.get("geometry_id") or "")
                rendered = _invoke(
                    component,
                    "combustion_visualization_tool",
                    {
                        "geometry_id": geometry_id,
                        "scheme_index": scheme_index,
                    },
                    state,
                )
                if rendered.get("error"):
                    failures.append(f"方案{scheme_index}：{rendered['error']}")
                    continue
                rendered["scheme_index"] = scheme_index
                successful_results.append(rendered)
                visualizations.append(
                    {
                        "scheme": scheme_index,
                        "type": "visualization",
                        "image_path": rendered.get("visualization_path"),
                        "json_path": rendered.get("visualization_json_path"),
                        "run_id": rendered.get("run_id"),
                    }
                )
            if not successful_results:
                return {"error": "；".join(failures) or "燃烧室几何可视化失败。"}
            selected_scheme = int(component_state.get("selected_scheme_index") or 1)
            selected_result = next(
                (
                    item
                    for item in successful_results
                    if int(item.get("scheme_index") or 0) == selected_scheme
                ),
                successful_results[0],
            )
            active_candidate = _combustion_candidate_for_scheme(
                component_state, selected_scheme
            )
            return {
                **selected_result,
                "geometry_id": (
                    active_candidate.get("geometry_id")
                    if isinstance(active_candidate, Mapping)
                    else component_state.get("geometry_id")
                ),
                "selected_scheme_index": selected_scheme,
                "visualized_scheme_indices": [item["scheme"] for item in visualizations],
                "visualization_all_schemes": visualizations,
                "_visualization_all_schemes": visualizations,
                "visualization_failures": failures,
                "run_ids": [item.get("run_id") for item in successful_results],
            }
        if action == "simulate":
            confirmed_indices = component_state.pop(
                "confirmed_simulation_scheme_indices", None
            )
            if isinstance(confirmed_indices, list) and confirmed_indices:
                requested = []
                for scheme_index in confirmed_indices:
                    candidate = _combustion_candidate_for_scheme(
                        component_state, int(scheme_index)
                    )
                    if candidate is None:
                        return {"error": f"找不到燃烧室方案{scheme_index}。"}
                    requested.append(candidate)
            else:
                requested, error = _combustion_requested_candidates(
                    text, component_state
                )
                if error:
                    return {"error": error}
            fixed_conditions = _combustion_simulation_conditions(
                component_state, text
            )
            simulation_results: list[dict[str, Any]] = []
            performance_by_scheme: dict[str, Any] = {}
            for candidate in requested:
                scheme_index = int(
                    candidate.get("scheme_index", candidate.get("rank")) or 1
                )
                simulation = {
                    **fixed_conditions,
                    "geometry_id": str(candidate.get("geometry_id") or ""),
                    "scheme_index": scheme_index,
                    "iterations": int(fixed_conditions["iterations"]),
                    "cores": int(fixed_conditions["cores"]),
                }
                simulated = _invoke(
                    component, "combustion_simulation_tool", simulation, state
                )
                simulated["scheme_index"] = scheme_index
                simulation_results.append(simulated)
                performance = simulated.get("performance")
                if isinstance(performance, Mapping):
                    performance_by_scheme[str(scheme_index)] = deepcopy(
                        dict(performance)
                    )
            successful = [item for item in simulation_results if not item.get("error")]
            if not successful:
                return {
                    "error": "所有燃烧室设计点仿真均失败。",
                    "simulation_results": simulation_results,
                }
            selected_scheme = int(component_state.get("selected_scheme_index") or 1)
            selected_result = next(
                (
                    item
                    for item in successful
                    if int(item.get("scheme_index") or 0) == selected_scheme
                ),
                successful[0],
            )
            selected_was_simulated = any(
                int(item.get("scheme_index") or 0) == selected_scheme
                for item in successful
            )
            active_candidate = _combustion_candidate_for_scheme(
                component_state, selected_scheme
            )
            response = {
                **selected_result,
                "geometry_id": (
                    active_candidate.get("geometry_id")
                    if isinstance(active_candidate, Mapping)
                    else component_state.get("geometry_id")
                ),
                "selected_scheme_index": selected_scheme,
                "simulation_results": simulation_results,
                "simulated_scheme_indices": [
                    int(item.get("scheme_index") or 0) for item in successful
                ],
                "cfd_performance_by_scheme": performance_by_scheme,
                "fixed_design_point": fixed_conditions,
                "run_ids": [item.get("run_id") for item in successful],
            }
            if not selected_was_simulated:
                response.pop("performance", None)
                response.pop("summary", None)
            return response
        if action in {"stop", "status"}:
            selected_run = _run_id(text, component_state)
            if selected_run is None:
                return {"error": "当前工作区还没有可查询的燃烧室仿真任务。"}
            tool = (
                "combustion_solve_stop_tool"
                if action == "stop"
                else "combustion_status_check_tool"
            )
            return _invoke(component, tool, {"run_id": selected_run}, state)
        return {"error": "燃烧室当前不提供结构强度或独立优化工具。"}

    # Turbine
    if action == "postprocess":
        try:
            request = parse_b2b_request(text)
        except UnsupportedB2BVariableError as exc:
            return {"error": str(exc), "solver_started": False}
        except ValueError as exc:
            return {"error": str(exc), "solver_started": False}
        if request is None:
            return {"error": "未识别要绘制的叶高云图变量。", "solver_started": False}
        explicit_run = _RUN_ID.search(text)
        source_run_id = (
            explicit_run.group(0)
            if explicit_run is not None
            else component_state.get("simulation_run_id")
        )
        if not isinstance(source_run_id, str):
            return {
                "error": "当前涡轮工作区没有可用的设计点CFD结果，请先完成一次涡轮仿真。",
                "solver_started": False,
            }
        postprocess_result = dict(
            invoke_component_operation(
                "turbine",
                "render_b2b_contour",
                source_run_id=source_run_id,
                variable_keys=[item.key for item in request.variables],
                spans=list(request.spans),
                source_text=text,
            )
        )
        images = postprocess_result.get("images")
        if isinstance(images, list):
            presentations = [
                {
                    **dict(image),
                    "type": "b2b_contour",
                    "display_target": "chat_only",
                }
                for image in images
                if isinstance(image, Mapping) and image.get("image_path")
            ]
            if presentations:
                postprocess_result["visualization_all_schemes"] = presentations
                postprocess_result["_visualization_all_schemes"] = presentations
        return postprocess_result
    if action == "design":
        candidate_count = _requested_turbine_candidate_count(text) or 10
        return _invoke(
            component,
            "turbine_design_tool",
            {
                **target,
                "candidate_count": candidate_count,
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": 42,
            },
            state,
        )
    if action == "report":
        return _turbine_existing_report(text, component_state)
    if action in {"evaluate", "optimize", "visualize"}:
        prepared = _require_design(component, target, component_state, state)
        if prepared.get("error"):
            return prepared
        selected = _select_turbine_scheme(text, component_state)
        if isinstance(selected, Mapping) and selected.get("error"):
            return dict(selected)
        params = component_state["params_66d"]
        if action == "evaluate":
            return _invoke(
                component,
                "turbine_performance_evaluation_tool",
                {"params_66d": params},
                state,
            )
        if action == "optimize":
            optimization_options = _turbine_optimization_options(text)
            return _invoke(
                component,
                "turbine_optimization_tool",
                {
                    **target,
                    "params_66d": params,
                    **optimization_options,
                    "seed": 42,
                },
                state,
            )
        selected_scheme = int(component_state.get("selected_scheme_index") or 1)
        explicit_scheme = _requested_turbine_scheme_index(text)
        requested_count = _requested_turbine_candidate_count(text)
        candidates = component_state.get("candidates")
        visualize_all = explicit_scheme is None and (
            requested_count is not None
            or bool(re.search(r"全部|所有|每个|各个|各方案", text))
        )
        requested_candidates: list[Mapping[str, Any]] = []
        if visualize_all and isinstance(candidates, list):
            limit = requested_count or len(candidates)
            requested_candidates = [
                candidate
                for candidate in candidates[:limit]
                if isinstance(candidate, Mapping)
            ]
        if not requested_candidates:
            candidate = _turbine_candidate_for_scheme(
                component_state, explicit_scheme or selected_scheme
            )
            requested_candidates = [
                candidate
                if isinstance(candidate, Mapping)
                else {
                    "scheme_index": selected_scheme,
                    "params_66d": params,
                }
            ]

        rendered_results: list[dict[str, Any]] = []
        visualization_entries: list[dict[str, Any]] = []
        failures: list[str] = []
        for candidate in requested_candidates:
            scheme_index = int(
                candidate.get("scheme_index", candidate.get("rank"))
                or selected_scheme
            )
            candidate_params = candidate.get("params_66d")
            if not isinstance(candidate_params, list) or len(candidate_params) != 66:
                failures.append(f"方案{scheme_index}：缺少有效的66维参数")
                continue
            rendered = _invoke(
                component,
                "turbine_visualization_tool",
                {
                    **target,
                    "params_66d": candidate_params,
                    "scheme_index": scheme_index,
                    "seed": 42,
                },
                state,
            )
            if rendered.get("error"):
                failures.append(f"方案{scheme_index}：{rendered['error']}")
                continue
            rendered["scheme_index"] = scheme_index
            rendered_results.append(rendered)
            entries = rendered.get("visualization_all_schemes")
            if isinstance(entries, list):
                visualization_entries.extend(
                    deepcopy(entry)
                    for entry in entries
                    if isinstance(entry, Mapping)
                )
            else:
                visualization_entries.append(
                    {
                        "scheme": scheme_index,
                        "type": "visualization",
                        "image_path": rendered.get("visualization_path"),
                        "json_path": rendered.get("visualization_json_path"),
                        "run_id": rendered.get("run_id"),
                    }
                )
        if not rendered_results:
            return {"error": "；".join(failures) or "涡轮几何可视化失败。"}
        selected_result = next(
            (
                rendered
                for rendered in rendered_results
                if int(rendered.get("scheme_index") or 0) == selected_scheme
            ),
            rendered_results[0],
        )
        return {
            **selected_result,
            "selected_scheme_index": selected_scheme,
            "visualized_scheme_indices": [
                int(rendered.get("scheme_index") or 0)
                for rendered in rendered_results
            ],
            "visualization_all_schemes": visualization_entries,
            "_visualization_all_schemes": visualization_entries,
            "visualization_failures": failures,
            "run_ids": [rendered.get("run_id") for rendered in rendered_results],
        }
    if action in {"simulate", "characteristic"}:
        prepared = _require_design(component, target, component_state, state)
        if prepared.get("error"):
            return prepared
        selected = _select_turbine_scheme(text, component_state)
        if isinstance(selected, Mapping) and selected.get("error"):
            return dict(selected)
        tool = (
            "turbine_characteristic_line_tool"
            if action == "characteristic"
            else "turbine_simulation_tool"
        )
        payload = {
            **target,
            "seed": 42,
            "run_optimization": False,
            "optimization_algorithm": "pso",
            "optimization_population_size": 40,
            "optimization_generations": 30,
            "cores": int(
                (
                    component_state.get("confirmed_simulation_controls")
                    if isinstance(
                        component_state.get("confirmed_simulation_controls"), Mapping
                    )
                    else {}
                ).get("cores")
                or _requested_solver_cores(text, default=40)
            ),
            "maximum_iterations": int(
                (
                    component_state.get("confirmed_simulation_controls")
                    if isinstance(
                        component_state.get("confirmed_simulation_controls"), Mapping
                    )
                    else {}
                ).get("maximum_iterations")
                or _requested_solver_iterations(text, default=30)
            ),
        }
        if component_state.get("params_66d"):
            payload["params_66d"] = component_state["params_66d"]
        confirmed_boundaries = component_state.get("confirmed_simulation_boundaries")
        if isinstance(confirmed_boundaries, Mapping):
            payload.update(
                {
                    key: float(confirmed_boundaries[key])
                    for key in _TURBINE_BOUNDARY_FIELDS
                    if confirmed_boundaries.get(key) is not None
                }
            )
        return _invoke(
            component,
            tool,
            payload,
            state,
        )
    if action in {"stop", "status", "structural"}:
        explicit_run = _RUN_ID.search(text)
        selected_run = (
            explicit_run.group(0)
            if explicit_run is not None
            else component_state.get("simulation_run_id")
        )
        if selected_run is None:
            return {"error": "当前工作区还没有可用于该操作的涡轮仿真任务。"}
        tool = {
            "stop": "turbine_solve_stop_tool",
            "status": "turbine_status_check_tool",
            "structural": "turbine_structural_simulation_tool",
        }[action]
        return _invoke(component, tool, {"run_id": selected_run}, state)
    return {"error": "暂未识别要执行的涡轮工程操作。"}


def _metrics_lines(performance: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(performance, Mapping):
        return []
    aliases = (
        ("Actual_Thrust", "实际推力"),
        ("SFC", "耗油率"),
        ("Thrust_Specific", "单位流量推力"),
        ("ExpanRatio_Turb", "涡轮膨胀比"),
        ("mass_flow", "流量"),
        ("mass_flow_kg_s", "流量"),
        ("massflow", "流量"),
        ("MassOut", "流量"),
        ("expansion_ratio", "总压膨胀比"),
        ("ExpRatio", "总压膨胀比"),
        ("PressRatio", "总压比"),
        ("efficiency", "等熵效率"),
        ("isentropic_efficiency", "等熵效率"),
        ("isEff", "等熵效率"),
        ("IsEff2", "等熵效率"),
    )
    emitted: set[str] = set()
    lines: list[str] = []
    for key, label in aliases:
        value = performance.get(key)
        if value is None or label in emitted:
            continue
        emitted.add(label)
        number = float(value)
        if label == "等熵效率":
            percent = number * 100.0 if abs(number) <= 1.0 else number
            lines.append(f"- {label}：{percent:.4f}%")
        else:
            lines.append(f"- {label}：{number:.6g}")
    return lines


_COMPRESSOR_PARAMETER_LABELS = {
    "angle_in_metal": "进口金属角",
    "angle_out_metal": "出口金属角",
    "stack_offset_y": "周向叠加偏移",
    "thickness.max_thickness": "最大厚度",
    "thickness.max_thick_pos": "最大厚度位置",
    "thickness.rcir_LE": "前缘圆角系数",
    "thickness.rcir_TE": "尾缘圆角系数",
    "camber.coefficient[1]": "中弧线系数 1",
    "camber.coefficient[2]": "中弧线系数 2",
    "camber.coefficient[3]": "中弧线系数 3",
    "camber.coefficient[4]": "中弧线系数 4",
}


def _compressor_target(result: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for key in ("target_performance", "target", "targets"):
        target = result.get(key)
        if isinstance(target, Mapping):
            return target
    return None


def _compressor_target_lines(target: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(target, Mapping):
        return []
    return [
        "设计目标：",
        "",
        "| 流量 MassOut (kg/s) | 总压比 PressRatio | 等熵效率 IsEff2 |",
        "|---:|---:|---:|",
        f"| {_display_number(target.get('MassOut'))} | "
        f"{_display_number(target.get('PressRatio'))} | "
        f"{_display_percent_fraction(target.get('IsEff2'))} |",
    ]


def _compressor_parameter_mapping(entry: Mapping[str, Any]) -> dict[str, Any]:
    by_name = entry.get("params_by_name")
    if isinstance(by_name, Mapping):
        return {
            name: by_name[name]
            for name in BLADE_22D_PARAMS_ORDER
            if by_name.get(name) is not None
        }
    values = entry.get("params_22d")
    if isinstance(values, (list, tuple)) and len(values) == len(
        BLADE_22D_PARAMS_ORDER
    ):
        return dict(zip(BLADE_22D_PARAMS_ORDER, values, strict=True))
    return {}


def _compressor_parameter_table_lines(
    entries: list[Mapping[str, Any]],
) -> list[str]:
    lines: list[str] = []
    for fallback_rank, entry in enumerate(entries, start=1):
        parameters = _compressor_parameter_mapping(entry)
        if not parameters:
            continue
        rank = int(entry.get("rank") or entry.get("scheme_index") or fallback_rank)
        lines.extend(
            [
                "",
                f"方案{rank}的完整 22 维设计参数（按模型输入顺序）：",
                "",
                "| 参数 | 叶根 span=0 | 叶尖 span=1 |",
                "|---|---:|---:|",
            ]
        )
        for root_name, tip_name in zip(
            BLADE_22D_PARAMS_ORDER[:11],
            BLADE_22D_PARAMS_ORDER[11:],
            strict=True,
        ):
            short_name = root_name.removeprefix("span=0.")
            label = _COMPRESSOR_PARAMETER_LABELS.get(short_name, short_name)
            lines.append(
                f"| {label} (`{short_name}`) | "
                f"{_display_number(parameters.get(root_name), precision=8)} | "
                f"{_display_number(parameters.get(tip_name), precision=8)} |"
            )
    if lines:
        lines.extend(
            [
                "",
                "- 参数值采用离心压气机 `centrifugal-22d-v1` 模型输入口径；"
                "当前参数化截面为叶根和叶尖。",
            ]
        )
    return lines


def _compressor_relative_error(value: Any, target: Any) -> float | None:
    try:
        value_number = float(value)
        target_number = float(target)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value_number) or not math.isfinite(target_number) or not target_number:
        return None
    return abs(value_number - target_number) / abs(target_number)


def _compressor_performance_table_lines(
    entries: list[Mapping[str, Any]],
    target: Mapping[str, Any] | None,
    *,
    selected_rank: int | None = None,
    evaluated: bool = False,
) -> list[str]:
    if not entries:
        return []
    lines = [
        (
            "代理模型性能评估结果："
            if evaluated
            else "候选方案排序及代理模型预测性能："
        ),
        "",
        "| 方案/排名 | 流量 (kg/s) | 流量偏差 | 总压比 | 压比偏差 | 等熵效率 | 效率目标 | 流量/压比约束 |",
        "|---|---:|---:|---:|---:|---:|---|---|",
    ]
    target = target if isinstance(target, Mapping) else {}
    for fallback_rank, entry in enumerate(entries, start=1):
        performance = entry.get("performance") or entry.get("predicted_performance")
        if not isinstance(performance, Mapping):
            continue
        rank = int(entry.get("rank") or entry.get("scheme_index") or fallback_rank)
        mass_error = entry.get("MassOut_relative_error")
        if mass_error is None:
            mass_error = _compressor_relative_error(
                performance.get("MassOut"), target.get("MassOut")
            )
        ratio_error = entry.get("PressRatio_relative_error")
        if ratio_error is None:
            ratio_error = _compressor_relative_error(
                performance.get("PressRatio"), target.get("PressRatio")
            )
        efficiency_met = entry.get("IsEff2_target_met")
        if efficiency_met is None and target.get("IsEff2") is not None:
            try:
                efficiency_met = float(performance.get("IsEff2")) >= float(
                    target["IsEff2"]
                )
            except (TypeError, ValueError):
                efficiency_met = None
        feasible = entry.get("feasible")
        label = f"方案{rank}"
        if selected_rank == rank:
            label += "（后续采用）"
        lines.append(
            f"| {label} | {_display_number(performance.get('MassOut'), precision=8)} | "
            f"{_display_percent_fraction(mass_error)} | "
            f"{_display_number(performance.get('PressRatio'), precision=8)} | "
            f"{_display_percent_fraction(ratio_error)} | "
            f"{_display_percent_fraction(performance.get('IsEff2'))} | "
            f"{'达标' if efficiency_met is True else '未达标' if efficiency_met is False else '—'} | "
            f"{'满足' if feasible is True else '不满足' if feasible is False else '—'} |"
        )
    return lines if len(lines) > 4 else []


def _compressor_design_summary(result: Mapping[str, Any]) -> str:
    raw_designs = result.get("designs")
    designs = [
        item for item in raw_designs if isinstance(item, Mapping)
    ] if isinstance(raw_designs, list) else []
    if not designs and isinstance(result.get("params_22d"), (list, tuple)):
        designs = [result]
    count = int(result.get("scheme_count") or len(designs) or 1)
    selected_rank = int(
        result.get("selected_scheme_index")
        or (designs[0].get("rank") if designs else 1)
        or 1
    )
    lines = [f"压气机目标驱动生成式设计完成，共生成并保留 {count} 个候选方案。"]
    target = _compressor_target(result)
    lines.extend(_compressor_target_lines(target))
    lines.extend(
        _compressor_performance_table_lines(
            designs,
            target,
            selected_rank=selected_rank,
        )
    )
    if designs:
        lines.extend(
            [
                "",
                f"当前选择：**方案{selected_rank}**。后续性能复核、几何造型和工程仿真均使用该排名方案。",
                "- 排序先区分是否满足流量与总压比容差，再以等熵效率为主、"
                "流量和压比误差为修正进行排序。",
            ]
        )
        lines.extend(_compressor_parameter_table_lines(designs))
    lines.append("- 上述性能为 ViT 代理模型预测值，不是 CFD 实际求解性能。")
    if result.get("run_id"):
        lines.append(f"- 设计运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _compressor_evaluation_summary(result: Mapping[str, Any]) -> str:
    raw_predictions = result.get("predictions")
    predictions = [
        item for item in raw_predictions if isinstance(item, Mapping)
    ] if isinstance(raw_predictions, list) else []
    if not predictions:
        performance = result.get("performance") or result.get("predicted_performance")
        if isinstance(performance, Mapping):
            predictions = [
                {
                    "scheme_index": int(result.get("scheme_index") or 1),
                    "performance": performance,
                    "params_22d": result.get("params_22d"),
                }
            ]
    first_scheme = int(result.get("scheme_index") or 1)
    normalized: list[Mapping[str, Any]] = []
    for offset, prediction in enumerate(predictions):
        row = dict(prediction)
        row.setdefault("scheme_index", first_scheme + offset)
        normalized.append(row)
    lines = [
        f"压气机性能评估完成，共复核 {len(normalized) or 1} 个方案。",
        f"- 本阶段评估对象：方案{first_scheme}的 22 维离心压气机设计参数。",
    ]
    target = _compressor_target(result)
    lines.extend(_compressor_target_lines(target))
    lines.extend(
        _compressor_performance_table_lines(
            normalized,
            target,
            selected_rank=first_scheme,
            evaluated=True,
        )
    )
    lines.extend(
        [
            "- 评估输出字段固定为 `MassOut`、`PressRatio` 和 `IsEff2`。",
            "- 该结果来自 ViT 代理模型，是对当前设计方案的独立复核，不是 CFD 实际性能。",
        ]
    )
    if result.get("run_id"):
        lines.append(f"- 评估运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _compressor_visualization_summary(result: Mapping[str, Any]) -> str:
    scheme = int(result.get("scheme_index") or 1)
    lines = [f"压气机方案{scheme}的完整几何已加载到工作区。"]
    views = result.get("views")
    if isinstance(views, list) and views:
        lines.append("生成视图：")
        for view in views:
            if not isinstance(view, Mapping):
                continue
            label = view.get("label") or view.get("view")
            if label:
                lines.append(f"- {label}")
    else:
        lines.extend(
            [
                "- 二维：叶型截面平面图与完整子午面图。",
                "- 三维：完整全周离心压气机交互式装配。",
            ]
        )

    component_labels = {
        "imp_main": "叶轮主叶片",
        "imp_spl": "叶轮分流叶片",
        "diff_rad": "径向扩压器",
        "diff_ax": "轴向扩压器",
        "hub": "轮毂流道",
        "shroud": "机匣流道",
    }
    counts = result.get("instance_counts")
    diagnostic = result.get("diagnostic_summary")
    displayed_sections = (
        diagnostic.get("displayed_sections")
        if isinstance(diagnostic, Mapping)
        and isinstance(diagnostic.get("displayed_sections"), Mapping)
        else {}
    )
    components = result.get("components")
    component_ids = (
        [str(item) for item in components]
        if isinstance(components, list)
        else list(counts) if isinstance(counts, Mapping) else []
    )
    if component_ids:
        lines.extend(
            [
                "",
                "几何组成与实际全周实例数：",
                "",
                "| 部件 | 已绘制截面 | 全周实例数 |",
                "|---|---|---:|",
            ]
        )
        for component_id in component_ids:
            sections = displayed_sections.get(component_id)
            section_text = (
                "、".join(str(item) for item in sections)
                if isinstance(sections, list) and sections
                else "完整流道" if component_id in {"hub", "shroud"} else "—"
            )
            instance_count = counts.get(component_id) if isinstance(counts, Mapping) else None
            lines.append(
                f"| {component_labels.get(component_id, component_id)} (`{component_id}`) | "
                f"{section_text} | {_display_number(instance_count)} |"
            )
    lines.append(
        "- 三维造型以最终 `geomTurbo` 为唯一来源；叶片采用基础网格加周期实例，"
        "不会在交互 JSON 中重复展开全周顶点。"
    )
    if result.get("schema_version"):
        lines.append(f"- 几何数据版本：`{result['schema_version']}`")
    if result.get("run_id"):
        lines.append(f"- 可视化运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _compressor_simulation_summary(result: Mapping[str, Any]) -> str:
    scheme = int(result.get("scheme_index") or 1)
    lines = [f"压气机方案{scheme}设计点仿真与后处理完成。"]
    nested = result.get("results")
    nested = nested if isinstance(nested, Mapping) else {}
    mesh = nested.get("mesh_pre")
    if isinstance(mesh, Mapping):
        domains = mesh.get("domains")
        if isinstance(domains, list) and domains:
            lines.append("- 计算域：" + "、".join(str(item) for item in domains))
    performance = _result_performance(result)
    if performance:
        lines.extend(["CFD 后处理性能：", *_metrics_lines(performance)])
    solve = nested.get("solve")
    solve = solve if isinstance(solve, Mapping) else {}
    assessment = solve.get("convergence_assessment")
    if isinstance(assessment, Mapping):
        converged = assessment.get("converged")
        convergence_label = (
            "已收敛"
            if converged is True
            else "未收敛"
            if converged is False
            else assessment.get("status", "未返回")
        )
        lines.append(
            f"- 收敛判定：{convergence_label}；"
            f"最差 RMS 残差 {_display_number(assessment.get('worst_rms'))}，"
            f"最差最大残差 {_display_number(assessment.get('worst_max'))}。"
        )
    usable = result.get("results_usable")
    if usable is None:
        usable = solve.get("usable")
    if usable is not None:
        lines.append(f"- 求解结果可用性：{'可用' if usable else '不可用'}。")
    if result.get("run_id"):
        lines.append(f"- CFD 运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _stress_extrema_table(stress: Mapping[str, Any]) -> list[str]:
    unit = str(stress.get("unit") or "solver_raw")
    rows: list[tuple[str, Any, Any]] = []
    components = stress.get("components")
    if isinstance(components, Mapping):
        for name in ("Sx", "Sy", "Sz", "Sxy", "Syz", "Sxz", "Seq"):
            values = components.get(name)
            if not isinstance(values, Mapping):
                continue
            rows.append((name, values.get("maximum"), values.get("minimum")))
    if not rows:
        rows.append(
            (
                "等效应力",
                stress.get("max_equivalent"),
                stress.get("min_equivalent"),
            )
        )
    lines = [
        "",
        "| 应力分量 | 最大值 | 最小值 | 单位 |",
        "|---|---:|---:|---|",
    ]
    lines.extend(
        f"| {name} | {_display_number(maximum)} | {_display_number(minimum)} | {unit} |"
        for name, maximum, minimum in rows
    )
    return lines


def _compressor_structural_summary(result: Mapping[str, Any]) -> str:
    scheme = int(result.get("scheme_index") or 1)
    lines = [f"压气机方案{scheme}结构强度任务完成。"]
    nested = result.get("results")
    nested = nested if isinstance(nested, Mapping) else {}
    solve = nested.get("structural_solve")
    if isinstance(solve, Mapping):
        if solve.get("message"):
            lines.append(f"- 结构求解：{solve['message']}")
        plot_files = solve.get("plt_files")
        if isinstance(plot_files, list):
            lines.append(f"- 结构场结果文件：{len(plot_files)} 个。")
        if solve.get("stress_result_file"):
            lines.append("- 应力结果文件：已生成并登记为运行产物。")
        stress = solve.get("stress")
        if isinstance(stress, Mapping) and stress:
            lines.extend(_stress_extrema_table(stress))
            lines.append("- 求解器未声明应力单位，尚未评估安全裕度。")
        conditions = solve.get("conditions")
        if isinstance(conditions, Mapping) and conditions:
            lines.append(
                "- 结构输入："
                f"转速 {_display_number(conditions.get('rotation_speed_rpm'))} rpm / "
                f"{_display_number(conditions.get('rotation_speed_rad_s'))} rad/s；"
                f"密度 {_display_number(conditions.get('density_kg_m3'))} kg/m³；"
                f"杨氏模量 {_display_number(conditions.get('youngs_modulus_pa'))} Pa；"
                f"泊松比 {_display_number(conditions.get('poisson_ratio'))}。"
            )
    performance = _result_performance(result)
    lines.extend(_metrics_lines(performance or None))
    has_stress = isinstance(solve, Mapping) and isinstance(solve.get("stress"), Mapping)
    if not performance and not has_stress:
        lines.append(
            "- 当前工具结果未返回可可靠展示的应力数值、单位或安全裕度，"
            "阶段卡不作推断。"
        )
    if result.get("run_id"):
        lines.append(f"- 结构运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _characteristic_summary_message(
    component: str, result: Mapping[str, Any]
) -> str:
    name = "压气机" if component == "compressor" else "涡轮"
    points = result.get("characteristic_points")
    points = points if isinstance(points, list) else []
    lines = [
        f"{name} 100% 转速特性计算完成。",
        f"- 转速：{_display_number(result.get('rotation_speed_rpm') or 61000.0)} rpm",
        f"- 有效工况点：{len(points)} 个",
    ]
    if component == "compressor":
        lines.extend(
            [
                "",
                "| 工况点 | 修正流量 (kg/s) | 总压比 | 等熵效率 |",
                "|---:|---:|---:|---:|",
            ]
        )
        for point in points:
            if not isinstance(point, Mapping):
                continue
            lines.append(
                f"| {int(point.get('point_index') or 0)} | "
                f"{_display_number(point.get('corrected_mass_flow_kg_s'), precision=8)} | "
                f"{_display_number(point.get('pressure_ratio'), precision=8)} | "
                f"{_display_percent_fraction(point.get('isentropic_efficiency'))} |"
            )
    else:
        lines.extend(
            [
                "",
                "| 工况点 | 修正流量 (kg/s) | 总压膨胀比 | 等熵效率 |",
                "|---:|---:|---:|---:|",
            ]
        )
        for point in points:
            if not isinstance(point, Mapping):
                continue
            lines.append(
                f"| {int(point.get('point_index') or 0)} | "
                f"{_display_number(point.get('corrected_mass_flow_kg_s'), precision=8)} | "
                f"{_display_number(point.get('expansion_ratio'), precision=8)} | "
                f"{_display_percent_fraction(point.get('isentropic_efficiency'))} |"
            )
    if result.get("run_id"):
        lines.append(f"\n- 特性计算运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _compressor_summary_message(
    action: str, result: Mapping[str, Any]
) -> str | None:
    if result.get("error"):
        return f"压气机任务失败：{result['error']}"
    if action == "design":
        return _compressor_design_summary(result)
    if action == "evaluate":
        return _compressor_evaluation_summary(result)
    if action == "visualize":
        return _compressor_visualization_summary(result)
    if action == "simulate":
        return _compressor_simulation_summary(result)
    if action == "characteristic":
        return _characteristic_summary_message("compressor", result)
    if action == "structural":
        return _compressor_structural_summary(result)
    return None


def _turbine_target_lines(target: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(target, Mapping):
        return []
    efficiency = target.get("isentropic_efficiency", target.get("efficiency"))
    return [
        "设计目标：",
        f"- 流量：{_display_number(target.get('mass_flow_kg_s', target.get('mass_flow')))} kg/s",
        f"- 总压膨胀比：{_display_number(target.get('expansion_ratio'))}",
        f"- 等熵效率：{_display_percent_fraction(efficiency)}",
    ]


def _turbine_performance_lines(
    title: str, performance: Mapping[str, Any] | None
) -> list[str]:
    if not isinstance(performance, Mapping):
        return []
    return [title, *_metrics_lines(performance)]


def _turbine_target_comparison_lines(
    performance: Mapping[str, Any] | None,
    target: Mapping[str, Any] | None,
) -> list[str]:
    if not isinstance(performance, Mapping) or not isinstance(target, Mapping):
        return []

    definitions = (
        (
            "流量",
            performance.get("massflow", performance.get("mass_flow", performance.get("mass_flow_kg_s"))),
            target.get("mass_flow_kg_s", target.get("mass_flow")),
            " kg/s",
            False,
        ),
        (
            "总压膨胀比",
            performance.get("ExpRatio", performance.get("expansion_ratio")),
            target.get("expansion_ratio"),
            "",
            False,
        ),
        (
            "等熵效率",
            performance.get(
                "isEff", performance.get("efficiency", performance.get("isentropic_efficiency"))
            ),
            target.get("isentropic_efficiency", target.get("efficiency")),
            "",
            True,
        ),
    )
    lines = ["与设计目标的误差（实际值 - 目标值）："]
    for label, actual_raw, target_raw, unit, efficiency in definitions:
        if actual_raw is None or target_raw is None:
            continue
        try:
            actual = float(actual_raw)
            expected = float(target_raw)
        except (TypeError, ValueError):
            continue
        if efficiency:
            if abs(actual) > 1.0:
                actual /= 100.0
            if abs(expected) > 1.0:
                expected /= 100.0
        delta = actual - expected
        relative = abs(delta) / abs(expected) * 100.0 if expected else None
        if efficiency:
            detail = f"{delta * 100.0:+.4f} 个百分点"
        else:
            detail = f"{delta:+.6g}{unit}"
        if relative is not None:
            detail += f"；相对误差 {relative:.4f}%"
        lines.append(f"- {label}：{detail}")
    return lines if len(lines) > 1 else []


def _turbine_candidate_performance_lines(
    candidates: Any, target: Mapping[str, Any] | None = None
) -> list[str]:
    if not isinstance(candidates, list) or len(candidates) <= 1:
        return []
    lines = ["候选方案按目标综合误差的当前排名及代理模型预测性能："]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        scheme = int(candidate.get("scheme_index") or candidate.get("rank") or 0)
        performance = candidate.get("performance") or candidate.get(
            "predicted_performance"
        )
        if not isinstance(performance, Mapping):
            continue
        efficiency = performance.get(
            "efficiency",
            performance.get("isEff", performance.get("isentropic_efficiency")),
        )
        predicted_mass_flow = performance.get(
            "mass_flow",
            performance.get("massflow", performance.get("mass_flow_kg_s")),
        )
        line = (
            f"- 方案{scheme}：流量 "
            f"{_display_number(predicted_mass_flow)} "
            "kg/s；"
            f"总压膨胀比 "
            f"{_display_number(performance.get('expansion_ratio', performance.get('ExpRatio')))}；"
            f"等熵效率 {_display_percent_fraction(efficiency)}"
        )
        if isinstance(target, Mapping):
            target_mass_flow = target.get("mass_flow_kg_s", target.get("mass_flow"))
            predicted_ratio = performance.get(
                "expansion_ratio", performance.get("ExpRatio")
            )
            target_ratio = target.get("expansion_ratio")
            target_efficiency = target.get(
                "isentropic_efficiency", target.get("efficiency")
            )
            try:
                efficiency_value = float(efficiency)
                target_efficiency_value = float(target_efficiency)
                if abs(efficiency_value) > 1.0:
                    efficiency_value /= 100.0
                if abs(target_efficiency_value) > 1.0:
                    target_efficiency_value /= 100.0
                line += (
                    f"；相对目标误差：流量 "
                    f"{float(predicted_mass_flow) - float(target_mass_flow):+.6g} kg/s，"
                    f"总压膨胀比 {float(predicted_ratio) - float(target_ratio):+.6g}，"
                    f"等熵效率 "
                    f"{(efficiency_value - target_efficiency_value) * 100.0:+.4f} 个百分点"
                )
            except (TypeError, ValueError):
                pass
        lines.append(line)
    return lines


def _turbine_candidate_performance_table(candidates: Any) -> list[str]:
    if not isinstance(candidates, list) or not candidates:
        return []
    rows = [
        "各候选方案的代理模型预测性能：",
        "| 方案 | 流量 (kg/s) | 总压膨胀比 | 等熵效率 |",
        "|---:|---:|---:|---:|",
    ]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        performance = candidate.get("performance") or candidate.get(
            "predicted_performance"
        )
        if not isinstance(performance, Mapping):
            continue
        scheme = int(candidate.get("scheme_index") or candidate.get("rank") or 0)
        efficiency = performance.get(
            "efficiency",
            performance.get("isEff", performance.get("isentropic_efficiency")),
        )
        mass_flow = performance.get(
            "mass_flow",
            performance.get("massflow", performance.get("mass_flow_kg_s")),
        )
        rows.append(
            f"| {scheme} | "
            f"{_display_number(mass_flow)} "
            "| "
            f"{_display_number(performance.get('expansion_ratio', performance.get('ExpRatio')))} | "
            f"{_display_percent_fraction(efficiency)} |"
        )
    return rows


def _turbine_selected_parameter_lines(
    result: Mapping[str, Any], selected_scheme: int
) -> list[str]:
    parameter_sets: list[tuple[int, list[Any]]] = []
    candidates = result.get("candidates")
    if isinstance(candidates, list):
        for fallback_scheme, candidate in enumerate(candidates, start=1):
            if not isinstance(candidate, Mapping):
                continue
            params = candidate.get("params_66d")
            if not isinstance(params, list):
                continue
            scheme = int(
                candidate.get("scheme_index")
                or candidate.get("rank")
                or fallback_scheme
            )
            parameter_sets.append((scheme, params))
    if not parameter_sets and isinstance(result.get("params_66d"), list):
        parameter_sets.append((selected_scheme, result["params_66d"]))
    if not parameter_sets:
        return []
    lines = [
        f"完整 {len(parameter_sets[0][1])} 维气动设计参数（按模型输入顺序；"
        f"方案{selected_scheme}为后续采用方案）：",
        "",
    ]
    for group_start in range(0, len(parameter_sets), 4):
        group = parameter_sets[group_start : group_start + 4]
        if group_start:
            lines.append("")
        lines.append(
            "| 参数 | "
            + " | ".join(f"方案{scheme}" for scheme, _params in group)
            + " |"
        )
        lines.append("|---|" + "---:|" * len(group))
        parameter_count = min(len(params) for _scheme, params in group)
        for index in range(parameter_count):
            lines.append(
                f"| `p{index + 1}` | "
                + " | ".join(
                    _display_number(params[index], precision=8)
                    for _scheme, params in group
                )
                + " |"
            )
    return lines


def _turbine_summary_message(action: str, result: Mapping[str, Any]) -> str:
    if result.get("error"):
        return f"涡轮任务失败：{result['error']}"
    scheme_index = int(result.get("selected_scheme_index") or 1)
    if action == "design":
        candidates = result.get("candidates")
        count = len(candidates) if isinstance(candidates, list) else int(
            result.get("generated_count") or result.get("candidate_count") or 1
        )
        lines = [f"涡轮目标驱动生成式设计完成，共生成 {count} 个候选方案。"]
        lines.extend(_turbine_target_lines(result.get("target")))
        lines.extend(
            _turbine_performance_lines(
                f"方案{scheme_index}代理模型预测性能：",
                result.get("predicted_performance") or result.get("performance"),
            )
        )
        lines.extend(
            _turbine_candidate_performance_lines(candidates, result.get("target"))
        )
        lines.extend(_turbine_selected_parameter_lines(result, scheme_index))
        lines.append("- 尚未执行CFD，以上不是最终CFD实际性能。")
    elif action == "report":
        lines = [f"以下是当前涡轮方案{scheme_index}的已有结果；没有重新设计。"]
        lines.extend(_turbine_target_lines(result.get("target")))
        lines.extend(
            _turbine_performance_lines(
                "代理模型预测性能：", result.get("predicted_performance")
            )
        )
        cfd = result.get("cfd_performance")
        if isinstance(cfd, Mapping):
            lines.extend(_turbine_performance_lines("CFD实际性能：", cfd))
            if result.get("include_target_comparison"):
                lines.extend(
                    _turbine_target_comparison_lines(cfd, result.get("target"))
                )
        else:
            lines.append("CFD实际性能：尚未执行设计点CFD，当前没有实际求解性能。")
        if result.get("include_candidates"):
            if result.get("table_requested"):
                lines.extend(
                    _turbine_candidate_performance_table(result.get("candidates"))
                )
            else:
                lines.extend(
                    _turbine_candidate_performance_lines(
                        result.get("candidates"), result.get("target")
                    )
                )
        if result.get("include_parameters"):
            params = result.get("params_66d")
            if isinstance(params, list):
                lines.append("66维设计参数：")
                for start in range(0, len(params), 6):
                    chunk = ", ".join(
                        f"p{index + 1}={float(params[index]):.6g}"
                        for index in range(start, min(start + 6, len(params)))
                    )
                    lines.append(f"- {chunk}")
    elif action == "evaluate":
        lines = [f"涡轮方案{scheme_index}代理模型性能评估完成。"]
        lines.extend(
            _turbine_performance_lines(
                "预测性能：",
                result.get("performance") or result.get("predicted_performance"),
            )
        )
        lines.append("- 该结果来自代理模型，不是CFD实际性能。")
    elif action == "simulate":
        lines = [f"涡轮方案{scheme_index}设计点仿真任务完成。"]
        lines.extend(_turbine_target_lines(result.get("target")))
        source = str(result.get("performance_source") or "cfd")
        title = "CFD实际性能：" if source == "cfd" else "代理模型预测性能："
        lines.extend(_turbine_performance_lines(title, result.get("performance")))
        solver = result.get("solver")
        if isinstance(solver, Mapping):
            lines.append(
                f"- 求解配置：{solver.get('name') or 'ANSYS CFX'} "
                f"{solver.get('version') or ''}，{_display_number(solver.get('cores'))} 核。"
            )
        condition = result.get("cfd_design_point")
        if isinstance(condition, Mapping):
            convergence = condition.get("convergence")
            if isinstance(convergence, Mapping):
                lines.append(
                    f"- CFD验收：{'通过' if convergence.get('passed') else '未通过'}；"
                    f"最终最大 RMS {_display_number(convergence.get('final_max_rms'))}，"
                    f"质量不平衡率 "
                    f"{_display_percent_fraction(convergence.get('mass_imbalance_rel'))}。"
                )
                if convergence.get("failure_reason"):
                    lines.append(f"- 收敛诊断：{convergence['failure_reason']}")
        if source != "cfd":
            lines.append("- 当前未取得可用CFD性能，以上为代理模型预测值。")
    elif action == "characteristic":
        return _characteristic_summary_message("turbine", result)
    elif action == "visualize":
        schemes = result.get("visualized_scheme_indices")
        if isinstance(schemes, list) and schemes:
            labels = "、".join(str(int(scheme)) for scheme in schemes)
            lines = [
                f"涡轮方案{labels}的完整两排全周几何已加载到工作区，"
                f"共 {len(schemes)} 个方案。"
            ]
        else:
            lines = [f"涡轮方案{scheme_index}的完整两排全周几何已加载到工作区。"]
        failures = result.get("visualization_failures")
        if isinstance(failures, list) and failures:
            lines.append("- 未完成：" + "；".join(str(item) for item in failures))
        views = result.get("visualization_all_schemes")
        if isinstance(views, list) and views:
            lines.append("生成视图：")
            for view in views:
                if isinstance(view, Mapping) and view.get("label"):
                    lines.append(f"- {view['label']}")
    elif action == "structural":
        lines = [f"涡轮方案{scheme_index}热—离心结构强度计算完成。"]
        summary = result.get("summary")
        summary = summary if isinstance(summary, Mapping) else {}
        mesh = summary.get("mesh")
        if isinstance(mesh, Mapping):
            lines.append(
                f"- 结构网格：{_display_number(mesh.get('nodes'))} 个节点，"
                f"{_display_number(mesh.get('elements'))} 个单元。"
            )
        loads = summary.get("loads")
        if isinstance(loads, Mapping):
            active_loads = [
                label
                for key, label in (
                    ("rotation", "离心载荷"),
                    ("temperature", "温度载荷"),
                    ("pressure", "压力载荷"),
                )
                if loads.get(key)
            ]
            lines.append("- 已施加载荷：" + ("、".join(active_loads) or "未返回"))
        stress = result.get("stress") or summary.get("stress")
        if isinstance(stress, Mapping):
            lines.extend(_stress_extrema_table(stress))
            lines.append(
                "- 强度结论："
                + (
                    "尚未评估安全裕度"
                    if stress.get("verdict") in {None, "not_evaluated"}
                    else str(stress.get("verdict"))
                )
            )
        else:
            lines.append("- 当前结果未返回可展示的应力数值，不推断单位或安全裕度。")
        if result.get("source_cfd_run_id"):
            lines.append(f"- 来源气动仿真：`{result['source_cfd_run_id']}`")
    elif action == "postprocess":
        images = result.get("images")
        count = len(images) if isinstance(images, list) else 1
        lines = [f"涡轮已有CFD结果的二维叶高云图已生成，共 {count} 张。"]
        if isinstance(images, list):
            for image in images:
                if not isinstance(image, Mapping):
                    continue
                lines.append(
                    f"- {float(image.get('span') or 0.5) * 100:g}%叶高："
                    f"{image.get('label_zh') or image.get('variable_key')}"
                )
        lines.append("- 本次只运行CFX-Post，没有启动NUMECA、CFX-Pre或CFX求解器。")
        if result.get("source_run_id"):
            lines.append(f"- 来源仿真运行：`{result['source_run_id']}`")
    else:
        return _summary_message("turbine", action, result, _skip_turbine=True)
    if result.get("run_id"):
        lines.append(f"- 运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _display_number(value: Any, *, precision: int = 6) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    return f"{number:.{precision}g}"


def _overall_parameter_lines(
    candidates: list[Mapping[str, Any]], language: str
) -> list[str]:
    is_en = language == "en"
    lines: list[str] = []
    efficiency_fields = {
        "Compressor_eff",
        "Compressor_bleed_ratio",
        "Burner_eff",
        "Turbine_eff",
        "Shaft_eff",
        "Shaft_offtake_ratio",
    }
    for candidate in candidates:
        rank = candidate.get("rank")
        params = candidate.get("design_params")
        if rank is None or not isinstance(params, Mapping):
            continue
        lines.append(
            f"Scheme {int(rank)} design parameters by component:"
            if is_en
            else f"方案{int(rank)}按部件划分的设计参数："
        )
        emitted: set[str] = set()
        for zh_group, en_group, fields in _OVERALL_DESIGN_PARAM_GROUPS:
            available = [key for key in fields if key in params]
            if not available:
                continue
            lines.append(f"- **{en_group if is_en else zh_group}**")
            for key in available:
                emitted.add(key)
                value = params[key]
                labels = _OVERALL_DESIGN_PARAM_LABELS.get(key, (key, key))
                label = labels[1] if is_en else labels[0]
                if key in efficiency_fields:
                    rendered = _display_percent_fraction(value)
                elif key == "Burner_tt_ex":
                    rendered = f"{_display_number(value)} K"
                else:
                    rendered = _display_number(value)
                lines.append(
                    f"  - {label} (`{key}`): {rendered}"
                    if is_en
                    else f"  - {label} (`{key}`)：{rendered}"
                )
        for key, value in params.items():
            if key in emitted:
                continue
            labels = _OVERALL_DESIGN_PARAM_LABELS.get(key, (key, key))
            label = labels[1] if is_en else labels[0]
            rendered = _display_number(value)
            lines.append(
                f"- Other — {label} (`{key}`): {rendered}"
                if is_en
                else f"- 其他 — {label} (`{key}`)：{rendered}"
            )
    return lines


def _overall_ranking_explanation_lines(
    candidates: list[Mapping[str, Any]], language: str
) -> list[str]:
    valid = [item for item in candidates if item.get("rank") is not None]
    valid.sort(key=lambda item: int(item.get("rank") or 10**9))
    if not valid:
        return []
    if language == "en":
        lines = [
            "Ranking basis: the sum of relative thrust error and actual compressor inlet-flow error is the primary criterion; SFC breaks ties. Lower values rank first."
        ]
        for item in valid:
            performance = item.get("performance") if isinstance(item.get("performance"), Mapping) else {}
            flow_error = item.get(
                "compressor_mass_flow_error_relative",
                item.get("compressor_mfr_in_error_relative"),
            )
            lines.append(
                f"- Scheme {int(item['rank'])}: thrust error "
                f"{_display_number(float(item.get('thrust_error_relative') or 0.0) * 100)}%; "
                f"actual compressor-flow error "
                f"{_display_number(float(flow_error or 0.0) * 100)}%; "
                f"SFC {_display_number(performance.get('SFC'))} kg/(h·N); "
                f"two-target error sum "
                f"{_display_number(float(item.get('ranking_score') or 0.0) * 100)}%."
            )
        return lines
    lines = [
        "排序依据：相对推力误差与压气机进口实际流量相对误差之和为主排序指标，SFC 用于同分时的次级排序；数值越低，排名越靠前。"
    ]
    for item in valid:
        performance = item.get("performance") if isinstance(item.get("performance"), Mapping) else {}
        flow_error = item.get(
            "compressor_mass_flow_error_relative",
            item.get("compressor_mfr_in_error_relative"),
        )
        lines.append(
            f"- 方案{int(item['rank'])}：推力偏差 "
            f"{_display_number(float(item.get('thrust_error_relative') or 0.0) * 100)}%；"
            f"压气机实际流量偏差 "
            f"{_display_number(float(flow_error or 0.0) * 100)}%；"
            f"SFC {_display_number(performance.get('SFC'))} kg/(h·N)；"
            f"双目标误差和 "
            f"{_display_number(float(item.get('ranking_score') or 0.0) * 100)}%。"
        )
    return lines


_SIMULATION_BOUNDARY_FIELDS = {
    "compressor": (
        ("inlet_total_temperature_k", "进口总温", "inlet total temperature", "K"),
        ("inlet_total_pressure_pa", "进口总压", "inlet total pressure", "Pa"),
        ("outlet_static_pressure_pa", "出口静压", "outlet static pressure", "Pa"),
        ("rotation_speed_rpm", "转速", "rotation speed", "rpm"),
    ),
    "turbine": (
        ("inlet_total_temperature_k", "进口总温", "inlet total temperature", "K"),
        ("inlet_total_pressure_pa", "进口总压", "inlet total pressure", "Pa"),
        ("outlet_static_pressure_pa", "出口静压", "outlet static pressure", "Pa"),
        ("rotation_speed_rpm", "转速", "rotation speed", "rpm"),
    ),
    "combustion": (
        ("air_mass_flow_kg_s", "1/5扇区空气质量流量", "one-fifth-sector air mass flow", "kg/s"),
        ("fuel_mass_flow_kg_s", "1/5扇区燃料质量流量", "one-fifth-sector fuel mass flow", "kg/s"),
        ("operating_pressure_pa", "操作压力", "operating pressure", "Pa"),
        ("fuel_temperature_k", "燃料入口温度", "fuel inlet temperature", "K"),
        ("air_temperature_k", "空气入口温度", "air inlet temperature", "K"),
        (
            "fuel_lower_heating_value_j_kg",
            "燃料低热值",
            "fuel lower heating value",
            "J/kg",
        ),
    ),
}
_SIMULATION_CONTROL_FIELDS = {
    "combustion": (
        ("cores", "并行核数", "parallel cores", ""),
    ),
}


def _bridge_simulation_requirements(bridge: Mapping[str, Any]) -> dict[str, Any]:
    """Return explicit solver inputs, upgrading a legacy target bridge if needed."""

    projected = project_component_simulation_requirements(
        bridge.get("component_interfaces"),
        bridge.get("combustion_fixed_cfd"),
    )
    result: dict[str, Any] = {}
    for output_key, bridge_key in (
        ("boundaries", "component_simulation_boundaries"),
        ("controls", "component_simulation_controls"),
        ("sources", "component_simulation_boundary_sources"),
    ):
        fallback = projected.get(output_key)
        fallback = deepcopy(dict(fallback)) if isinstance(fallback, Mapping) else {}
        explicit = bridge.get(bridge_key)
        if isinstance(explicit, Mapping):
            for component, values in explicit.items():
                if output_key in {"boundaries", "controls"}:
                    if isinstance(values, Mapping):
                        fallback[str(component)] = deepcopy(dict(values))
                elif isinstance(values, str) and values:
                    fallback[str(component)] = values
        result[output_key] = fallback
    return result


def _component_state_simulation_requirements(
    component: str,
    component_state: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """Read current fields or project the raw stations of a saved old session."""

    interface = component_state.get("overall_interface_conditions")
    fixed_cfd = component_state.get("overall_fixed_cfd")
    projected = project_component_simulation_requirements(
        {component: interface} if isinstance(interface, Mapping) else {},
        fixed_cfd if isinstance(fixed_cfd, Mapping) else {},
    )
    explicit_boundary = component_state.get("overall_simulation_boundaries")
    boundary = (
        deepcopy(dict(explicit_boundary))
        if isinstance(explicit_boundary, Mapping)
        else deepcopy(dict(projected["boundaries"].get(component) or {}))
    )
    explicit_controls = component_state.get("overall_simulation_controls")
    controls = (
        deepcopy(dict(explicit_controls))
        if isinstance(explicit_controls, Mapping)
        else deepcopy(dict(projected["controls"].get(component) or {}))
    )
    source = component_state.get("overall_simulation_boundary_source")
    if not isinstance(source, str) or not source:
        projected_source = projected["sources"].get(component)
        source = projected_source if isinstance(projected_source, str) else None
    return boundary, controls, source


def _simulation_requirement_lines(
    component: str,
    boundary: Mapping[str, Any],
    controls: Mapping[str, Any],
    source: str | None,
    language: str,
) -> list[str]:
    is_en = language == "en"
    lines = [
        "  - Simulation boundary conditions:"
        if is_en
        else "  - 仿真边界条件："
    ]
    unavailable = "not available in the saved overall scheme" if is_en else "当前总体方案未提供"
    separator = ": " if is_en else "："
    for key, zh_label, en_label, unit in _SIMULATION_BOUNDARY_FIELDS.get(component, ()):
        raw_value = boundary.get(key)
        value = (
            unavailable
            if raw_value is None
            else f"{_display_number(raw_value)} {unit}".strip()
        )
        lines.append(f"    - {en_label if is_en else zh_label}{separator}{value}")
    control_fields = _SIMULATION_CONTROL_FIELDS.get(component, ())
    if control_fields:
        lines.append("  - Solver controls:" if is_en else "  - 求解运行设置：")
        for key, zh_label, en_label, unit in control_fields:
            raw_value = controls.get(key)
            value = unavailable if raw_value is None else f"{_display_number(raw_value)} {unit}".strip()
            lines.append(f"    - {en_label if is_en else zh_label}{separator}{value}")
    if source == "overall_thermodynamic_design_point":
        lines.append(
            "  - Boundary source: current overall thermodynamic design point."
            if is_en
            else "  - 边界来源：当前总体热力设计点。"
        )
    elif source == "fixed_component_design_point_with_overall_fuel_lhv":
        lines.append(
            "  - Boundary source: the overall full-annulus air flow is divided among five equal sectors; "
            "fuel LHV is inherited from the overall scheme."
            if is_en
            else "  - 边界来源：总体全环空气流量除以 5 后作为当前燃烧室扇区 CFD 输入，其中燃料低热值继承总体方案。"
        )
    return lines


def _requested_requirement_components(text: str) -> tuple[str, ...]:
    """Return the explicitly requested component subset in display order."""

    normalized = text.casefold()
    patterns = {
        "compressor": r"压气机|压缩机|compressor",
        "turbine": r"涡轮|透平|turbine",
        "combustion": r"燃烧室|燃烧器|combustor|combustion",
    }
    requested = tuple(
        component
        for component in ("compressor", "turbine", "combustion")
        if re.search(patterns[component], normalized)
    )
    return requested or ("compressor", "turbine", "combustion")


def _overall_component_requirement_lines(
    bridge: Mapping[str, Any],
    language: str,
    components: tuple[str, ...] | None = None,
) -> list[str]:
    simulation_requirements = _bridge_simulation_requirements(bridge)
    boundaries = simulation_requirements["boundaries"]
    controls = simulation_requirements["controls"]
    sources = simulation_requirements["sources"]
    is_en = language == "en"
    lines = [
        (
            "\nDerived component design targets and solver input conditions:"
            if is_en
            else "\n由当前总体方案派生的部件设计目标与仿真输入条件："
        )
    ]
    definitions = (
        (
            "compressor",
            "Compressor" if is_en else "压气机",
            (
                ("MassOut", "mass flow", "流量", "kg/s", False),
                ("PressRatio", "total pressure ratio", "总压比", "", False),
                ("IsEff2", "isentropic efficiency", "等熵效率", "", True),
            ),
        ),
        (
            "turbine",
            "Turbine" if is_en else "涡轮",
            (
                ("mass_flow_kg_s", "mass flow", "流量", "kg/s", False),
                ("expansion_ratio", "expansion ratio", "总压膨胀比", "", False),
                ("isentropic_efficiency", "isentropic efficiency", "等熵效率", "", True),
            ),
        ),
        (
            "combustion",
            "Combustor" if is_en else "燃烧室",
            (
                ("efficiency_target", "combustion efficiency", "燃烧效率", "", True),
                ("pressure_loss_target_pct", "pressure-loss target", "总压损失目标", "%", False),
                ("temperature_rise_target_k", "temperature-rise target", "温升目标", "K", False),
                ("air_mass_flow_kg_s", "full-annulus air mass flow", "全环空气流量", "kg/s", False),
            ),
        ),
    )
    requested = set(components or ("compressor", "turbine", "combustion"))
    for component, display_name, fields in definitions:
        if component not in requested:
            continue
        target = bridge.get(component)
        target = target if isinstance(target, Mapping) else {}
        rendered_targets = []
        for key, en_label, zh_label, unit, percent in fields:
            if target.get(key) is None:
                continue
            value = (
                _display_percent_fraction(target.get(key))
                if percent
                else f"{_display_number(target.get(key))} {unit}".strip()
            )
            rendered_targets.append(
                f"{en_label if is_en else zh_label} {value}"
            )
        lines.append(
            f"- {display_name} design target: {'; '.join(rendered_targets)}"
            if is_en
            else f"- {display_name}设计目标：{'；'.join(rendered_targets)}"
        )
        boundary = boundaries.get(component)
        boundary = boundary if isinstance(boundary, Mapping) else {}
        component_controls = controls.get(component)
        component_controls = (
            component_controls if isinstance(component_controls, Mapping) else {}
        )
        source = sources.get(component)
        source = source if isinstance(source, str) else None
        lines.extend(
            _simulation_requirement_lines(
                component,
                boundary,
                component_controls,
                source,
                language,
            )
        )
    clipped = bridge.get("clipped_fields")
    if isinstance(clipped, list) and clipped:
        lines.append(
            "- Some downstream targets reached the component model training bounds: "
            + ", ".join(str(item) for item in clipped)
            if is_en
            else "- 以下下游目标触及部件模型训练边界："
            + "、".join(str(item) for item in clipped)
        )
    return lines


def _overall_candidate_summary_lines(
    result: Mapping[str, Any], language: str = "zh"
) -> list[str]:
    is_en = language == "en"
    candidates = result.get("candidates")
    if not isinstance(candidates, list):
        candidates = []
    valid = [
        item
        for item in candidates
        if isinstance(item, Mapping) and item.get("rank") is not None
    ]
    valid.sort(key=lambda item: int(item.get("rank") or 10**9))
    invalid = [
        item
        for item in candidates
        if isinstance(item, Mapping) and item.get("rank") is None
    ]
    invalid.sort(key=lambda item: int(item.get("candidate_id") or 10**9))
    report_only = bool(result.get("report_only"))
    reported = result.get("reported_candidates")
    if report_only and isinstance(reported, list) and reported:
        ordered = [item for item in reported if isinstance(item, Mapping)]
    else:
        ordered = [*valid, *invalid]
    selected_index = int(result.get("selected_scheme_index") or 1)
    mode = str(result.get("report_mode") or "performance")
    if is_en:
        if report_only:
            intro = {
                "select": f"Overall scheme {selected_index} is now the current scheme; no new design run was created.",
                "compare": "Here is the comparison of the requested saved overall schemes; no recalculation was performed.",
                "parameters": "Here are the saved design parameters for the requested overall scheme; no recalculation was performed.",
                "explain": "Here is the ranking explanation for the saved overall schemes; no recalculation was performed.",
            }.get(mode, f"Here is the saved design-point performance for overall scheme {selected_index}; no recalculation was performed.")
        else:
            intro = (
                f"Target-driven overall design completed: {len(candidates)} candidates were generated "
                f"and {len(valid)} valid design points were obtained."
            )
        lines = [
            intro,
            "- Process: candidate generation → thermodynamic design-point calculation → thrust/actual-compressor-flow target ranking, with SFC as the secondary criterion.",
            "- No GA, PSO or other parameter optimizer was started.",
            "- The reported values are thermodynamic design-point calculations, not whole-engine CFD or test measurements.",
        ]
    else:
        if report_only:
            intro = {
                "select": f"已将总体方案{selected_index}设为当前方案；没有创建新的设计运行。",
                "compare": "以下比较来自本会话已保存的总体方案；没有重新计算。",
                "parameters": "以下是已保存总体方案的设计参数；没有重新计算。",
                "explain": "以下说明来自本会话已保存的总体方案排序；没有重新计算。",
            }.get(mode, f"以下是当前总体方案{selected_index}的设计点计算性能；没有重新运行。")
        else:
            intro = (
                f"总体目标驱动生成式设计完成，共生成 {len(candidates)} 个候选方案，"
                f"得到 {len(valid)} 个有效设计点。"
            )
        lines = [
            intro,
            "- 处理流程：生成候选 → 热力设计点计算 → 推力误差＋压气机进口实际流量误差主排序，SFC次级排序。",
            "- 本次未启动 GA、PSO 或其他参数优化器。",
            "- 下列性能属于总体热力设计点计算结果，不是整机 CFD 或试验测量值。",
        ]
    target = result.get("target")
    if isinstance(target, Mapping):
        fuel_type = str(target.get("fuel_type") or "RP3").upper()
        resolved_lhv = target.get("fuel_lower_heating_value_kj_kg")
        fuel_text_en = fuel_type
        fuel_text_zh = fuel_type
        if resolved_lhv is not None:
            fuel_text_en += (
                f" (internally resolved to {_display_number(resolved_lhv)} kJ/kg)"
            )
            fuel_text_zh += f"（内部映射为 {_display_number(resolved_lhv)} kJ/kg）"
        if is_en:
            lines.append(
                "- Target: altitude "
                f"{_display_number(target.get('altitude_m'))} m; Mach "
                f"{_display_number(target.get('mach'))}; fuel {fuel_text_en}; thrust "
                f"{_display_number(target.get('target_thrust_n'))} N; compressor inlet actual flow "
                f"{_display_number(target.get('compressor_inlet_actual_mass_flow_kg_s'))} kg/s."
            )
            lines.append(
                "- Combustor exit total temperature is generated per scheme; it is not a condition input."
            )
        else:
            lines.append(
                "- 设计目标：高度 "
                f"{_display_number(target.get('altitude_m'))} m；马赫数 "
                f"{_display_number(target.get('mach'))}；燃料 {fuel_text_zh}；推力 "
                f"{_display_number(target.get('target_thrust_n'))} N；压气机进口实际流量 "
                f"{_display_number(target.get('compressor_inlet_actual_mass_flow_kg_s'))} kg/s。"
            )
            lines.append("- 燃烧室出口总温由模型针对每个方案生成，不再作为条件输入。")
    bridge = result.get("target_bridge")
    if (
        isinstance(bridge, Mapping)
        and bridge
        and (not report_only or result.get("include_requirements"))
    ):
        lines.extend(_overall_component_requirement_lines(bridge, language))
    if not ordered:
        lines.append("- No scheme performance is available." if is_en else "- 当前没有可展示的方案性能。")
        return lines

    lines.extend(
        [
            "",
            (
                "| Scheme | Source candidate | State | Calculated thrust (N) | Thrust error | Actual compressor inlet flow (kg/s) | Flow error | SFC (kg/(h·N)) | Specific thrust (N·s/kg) | Turbine expansion ratio |"
                if is_en
                else "| 方案 | 原始候选 | 状态 | 设计点计算推力 (N) | 推力偏差 | 压气机进口实际流量 (kg/s) | 流量偏差 | SFC (kg/(h·N)) | 单位流量推力 (N·s/kg) | 涡轮膨胀比 |"
            ),
            "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for item in ordered[:20]:
        rank = item.get("rank")
        if rank is not None:
            label = (
                f"Scheme {int(rank)}" + (" (best)" if int(rank) == 1 else "")
                if is_en
                else f"方案{int(rank)}" + ("（综合最优）" if int(rank) == 1 else "")
            )
            if int(rank) == selected_index:
                label += " (current)" if is_en else "（当前）"
        else:
            label = "Invalid candidate" if is_en else "未形成有效方案"
        performance = item.get("performance")
        performance = performance if isinstance(performance, Mapping) else {}
        relative_error = item.get("thrust_error_relative")
        error_text = (
            f"{float(relative_error) * 100:.3f}%"
            if isinstance(relative_error, (int, float))
            and math.isfinite(float(relative_error))
            else "—"
        )
        flow_error = item.get("compressor_mass_flow_error_relative")
        flow_error_text = (
            f"{float(flow_error) * 100:.3f}%"
            if isinstance(flow_error, (int, float))
            and math.isfinite(float(flow_error))
            else "—"
        )
        status = ("Valid" if is_en else "有效") if rank is not None else ("Invalid" if is_en else "无效")
        lines.append(
            "| "
            + " | ".join(
                (
                    label,
                    str(item.get("candidate_id") or "—"),
                    status,
                    _display_number(performance.get("Actual_Thrust")),
                    error_text,
                    _display_number(
                        item.get("compressor_inlet_actual_mass_flow_kg_s")
                    ),
                    flow_error_text,
                    _display_number(performance.get("SFC")),
                    _display_number(performance.get("Thrust_Specific")),
                    _display_number(performance.get("ExpanRatio_Turb")),
                )
            )
            + " |"
        )
    if len(ordered) > 20:
        lines.append(
            f"\nThe remaining {len(ordered) - 20} candidates are retained in the workspace preview."
            if is_en
            else f"\n其余 {len(ordered) - 20} 个候选已保留在总体方案预览中。"
        )
    if result.get("explain_ranking"):
        lines.extend(["", *_overall_ranking_explanation_lines(ordered, language)])
    if result.get("include_parameters") or result.get("request_include_parameters"):
        lines.extend(["", *_overall_parameter_lines(ordered, language)])
    if result.get("run_id"):
        lines.append(
            f"\n- Referenced design run: `{result['run_id']}`"
            if is_en
            else f"\n- 关联设计运行编号：`{result['run_id']}`"
        )
    return lines


def _display_percent_fraction(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    percent = number * 100.0 if abs(number) <= 1.0 else number
    return f"{percent:.4f}%"


def _combustion_target_lines(target: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(target, Mapping):
        return []
    return [
        "设计目标：",
        f"- 燃烧效率：{_display_percent_fraction(target.get('efficiency_target'))}",
        f"- 总压损失：{_display_number(target.get('pressure_loss_target_pct'))}%",
        f"- 温升：{_display_number(target.get('temperature_rise_target_k'))} K",
        f"- 全环空气流量：{_display_number(target.get('air_mass_flow_kg_s'))} kg/s",
    ]


def _combustion_hole_rows_text(value: Any, label: str) -> str:
    if not isinstance(value, list) or not value:
        return f"{label}：—"
    rendered: list[str] = []
    for row_index, row in enumerate(value, start=1):
        if not isinstance(row, Mapping):
            continue
        center = row.get("reference_center_xyz_mm")
        center_text = (
            "(" + ", ".join(_display_number(item) for item in center) + ") mm"
            if isinstance(center, list) and len(center) == 3
            else "—"
        )
        rendered.append(
            f"第{row_index}排 Φ{_display_number(row.get('diameter_mm'))} mm × "
            f"{int(row.get('count') or 0)}，参考孔心 {center_text}"
        )
    return f"{label}：" + "；".join(rendered)


def _combustion_candidate_parameter_lines(candidate: Mapping[str, Any]) -> list[str]:
    scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
    params = candidate.get("design_params")
    if not isinstance(params, Mapping):
        return [f"方案{scheme}：没有可用的几何参数。"]
    return [
        f"方案{scheme}几何参数：",
        f"- {_combustion_hole_rows_text(params.get('main_hole_rows'), '主燃孔')}",
        f"- {_combustion_hole_rows_text(params.get('dilution_hole_rows'), '掺混孔')}",
        f"- 冷却孔直径：{_display_number(params.get('cooling_hole_diameter_mm'))} mm",
    ]


def _combustion_candidate_parameter_table(candidates: Any) -> list[str]:
    """Render saved combustor geometry parameters without LLM rewriting."""

    if not isinstance(candidates, list) or not candidates:
        return ["当前没有可用的燃烧室几何参数。"]
    lines = [
        "| 方案 | 几何方案 | 参数类别 | 排次 | 直径 (mm) | 数量 | 参考孔心 x, y, z (mm) |",
        "|---:|---|---|---:|---:|---:|---|",
    ]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
        geometry_id = str(candidate.get("geometry_id") or "—")
        params = candidate.get("design_params")
        if not isinstance(params, Mapping):
            lines.append(f"| {scheme} | {geometry_id} | 参数不可用 | — | — | — | — |")
            continue
        for field, label in (
            ("main_hole_rows", "主燃孔"),
            ("dilution_hole_rows", "掺混孔"),
        ):
            rows = params.get(field)
            if not isinstance(rows, list) or not rows:
                lines.append(f"| {scheme} | {geometry_id} | {label} | — | — | — | — |")
                continue
            for row_index, row in enumerate(rows, start=1):
                if not isinstance(row, Mapping):
                    continue
                center = row.get("reference_center_xyz_mm")
                center_text = (
                    ", ".join(_display_number(value) for value in center)
                    if isinstance(center, list) and len(center) == 3
                    else "—"
                )
                lines.append(
                    f"| {scheme} | {geometry_id} | {label} | {row_index} | "
                    f"{_display_number(row.get('diameter_mm'))} | "
                    f"{int(row.get('count') or 0)} | {center_text} |"
                )
        lines.append(
            f"| {scheme} | {geometry_id} | 冷却孔 | — | "
            f"{_display_number(params.get('cooling_hole_diameter_mm'))} | — | — |"
        )
    return lines


def _combustion_full_annulus_flows(
    performance: Mapping[str, Any],
) -> dict[str, float]:
    """Return display-only full-annulus flows without changing sector CFD metrics."""

    projected = performance.get("full_annulus_flow_rates_kg_s")
    if isinstance(projected, Mapping):
        result: dict[str, float] = {}
        for key in ("air_in", "fuel_in", "outlet"):
            try:
                result[key] = float(projected[key])
            except (KeyError, TypeError, ValueError):
                continue
        if result:
            return result
    raw_values = performance.get("raw_report_values")
    if not isinstance(raw_values, Mapping):
        return {}
    result = {}
    for key, raw_key in (
        ("air_in", "mass_flow_air_in_kg_s"),
        ("fuel_in", "mass_flow_fuel_in_kg_s"),
        ("outlet", "mass_flow_out_kg_s"),
    ):
        try:
            result[key] = abs(float(raw_values[raw_key])) * COMBUSTION_SECTOR_COUNT
        except (KeyError, TypeError, ValueError):
            continue
    return result


def _combustion_performance_lines(
    performance: Mapping[str, Any] | None, *, title: str
) -> list[str]:
    if not isinstance(performance, Mapping):
        return [f"{title}：尚未执行设计点 Fluent 仿真，当前没有实际求解性能。"]
    metrics = performance.get("metrics")
    values = metrics if isinstance(metrics, Mapping) else performance
    pressure_loss = values.get(
        "total_pressure_loss_pct", values.get("pressure_loss_pct")
    )
    temperature_rise = values.get("temperature_rise_k")
    efficiency = values.get(
        "combustion_efficiency_fraction",
        values.get("combustion_efficiency", values.get("combustion_efficiency_pct")),
    )
    lines = [
        f"{title}：",
        f"- 总压损失：{_display_number(pressure_loss)}%",
        f"- 温升：{_display_number(temperature_rise)} K",
        f"- 燃烧效率：{_display_percent_fraction(efficiency)}",
    ]
    flows = _combustion_full_annulus_flows(performance)
    if flows.get("air_in") is not None:
        lines.append(f"- 全环空气质量流量：{_display_number(flows['air_in'])} kg/s")
    if flows.get("fuel_in") is not None:
        lines.append(f"- 全环燃料质量流量：{_display_number(flows['fuel_in'])} kg/s")
    if flows.get("outlet") is not None:
        lines.append(f"- 全环出口质量流量：{_display_number(flows['outlet'])} kg/s")
    return lines


def _combustion_performance_table(
    candidates: Any,
    performance_by_scheme: Mapping[str, Any],
    selected_performance: Any,
    selected_scheme: int,
) -> list[str]:
    lines = [
        "| 方案 | CFD状态 | 全环空气流量 (kg/s) | 总压损失 (%) | 温升 (K) | 燃烧效率 |",
        "|---:|---|---:|---:|---:|---:|",
    ]
    for candidate in candidates if isinstance(candidates, list) else []:
        if not isinstance(candidate, Mapping):
            continue
        scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
        performance = performance_by_scheme.get(str(scheme))
        if not isinstance(performance, Mapping) and scheme == selected_scheme:
            performance = selected_performance
        if not isinstance(performance, Mapping):
            lines.append(f"| {scheme} | 尚未仿真 | — | — | — | — |")
            continue
        metrics = performance.get("metrics")
        values = metrics if isinstance(metrics, Mapping) else performance
        pressure_loss = values.get(
            "total_pressure_loss_pct", values.get("pressure_loss_pct")
        )
        efficiency = values.get(
            "combustion_efficiency_fraction",
            values.get("combustion_efficiency", values.get("combustion_efficiency_pct")),
        )
        full_annulus_air_flow = _combustion_full_annulus_flows(performance).get(
            "air_in"
        )
        lines.append(
            f"| {scheme} | 已有实际结果 | {_display_number(full_annulus_air_flow)} | "
            f"{_display_number(pressure_loss)} | "
            f"{_display_number(values.get('temperature_rise_k'))} | "
            f"{_display_percent_fraction(efficiency)} |"
        )
    return lines


def _combustion_summary_message(action: str, result: Mapping[str, Any]) -> str:
    if result.get("error"):
        return f"燃烧室任务失败：{result['error']}"
    selected = int(result.get("selected_scheme_index") or 1)
    if action == "design":
        candidates = result.get("candidates")
        candidates = candidates if isinstance(candidates, list) else []
        lines = [
            f"燃烧室目标驱动生成式设计完成，共生成 {len(candidates) or int(result.get('generated_count') or 1)} 个互不重复候选方案。",
            f"- 当前方案：方案{selected}",
        ]
        lines.extend(_combustion_target_lines(result.get("targets")))
        for candidate in candidates:
            if isinstance(candidate, Mapping):
                lines.extend(_combustion_candidate_parameter_lines(candidate))
        lines.append("- 以上是设计几何参数与设计目标；尚未启动 Fluent，不代表实际仿真性能。")
    elif action == "postprocess":
        label = str(result.get("requested_field_label") or "燃烧室流场图")
        lines = [
            f"已从当前会话已有的燃烧室 Fluent 后处理结果读取：{label}。",
            "- 本次只读取已发布的后处理图片，没有重新启动 Fluent。",
        ]
        if result.get("requested_field") == "outlet_surface_fields":
            lines.append(
                "- 出口静温位于出口表面四联图的“静温”子图；同图还包含表压、速度模和混合分数。"
            )
    elif action == "report":
        mode = str(result.get("mode") or "summary")
        table_requested = result.get("table_requested") is True
        include_performance = result.get("include_performance") is True
        candidates = result.get("reported_candidates")
        candidates = candidates if isinstance(candidates, list) else []
        count = int(result.get("candidate_count") or len(result.get("candidates") or []))
        if mode == "variables":
            lines = [
                "燃烧室固定 Fluent 工况当前支持查看以下结果：",
                "- 流场云图：纵向 mid 截面总温；出口表面的静温、表压、速度模和混合分数。",
                "- 性能数值：燃烧效率、总压损失、温升、全环空气/燃料/出口质量流量和质量不平衡率。",
                "- 边界统计：空气入口、燃料入口和出口的质量流量、总压、总温及表面统计值。",
                "- 求解诊断：本次续算区间的残差历史和收敛状态。",
                "其中云图属于 CFD 后处理结果；燃烧室几何预览只展示几何，不承载流场云图。",
                "当前固定后处理尚未导出的其他 Fluent 变量，不能仅通过对话直接生成。",
            ]
        elif mode == "count":
            lines = [f"当前会话保存了 {count} 个燃烧室方案，当前为方案{selected}；没有重新生成方案。"]
        elif mode == "select":
            lines = [f"已将燃烧室方案{selected}设为当前方案；没有重新生成方案。"]
        elif mode == "compare":
            labels = "、".join(
                str(int(item.get("scheme_index", item.get("rank")) or 0))
                for item in candidates
                if isinstance(item, Mapping)
            )
            compared_content = "已有设计结果" if include_performance else "已有几何参数"
            lines = [f"以下比较燃烧室方案{labels}的{compared_content}；没有重新生成方案。"]
        else:
            lines = [f"以下读取燃烧室已有方案结果；当前为方案{selected}，没有重新生成方案。"]
        if mode != "parameters":
            lines.extend(_combustion_target_lines(result.get("targets")))
        if mode in {"parameters", "compare", "select", "summary"}:
            if table_requested:
                lines.extend(["", *_combustion_candidate_parameter_table(candidates)])
            else:
                for candidate in candidates:
                    if isinstance(candidate, Mapping):
                        lines.extend(_combustion_candidate_parameter_lines(candidate))
        if mode in {"performance", "select", "summary"} or include_performance:
            performance_by_scheme = result.get("cfd_performance_by_scheme")
            performance_by_scheme = (
                performance_by_scheme
                if isinstance(performance_by_scheme, Mapping)
                else {}
            )
            if table_requested:
                lines.extend(
                    [
                        "",
                        *_combustion_performance_table(
                            candidates,
                            performance_by_scheme,
                            result.get("cfd_performance"),
                            selected,
                        ),
                    ]
                )
            else:
                for candidate in candidates:
                    if not isinstance(candidate, Mapping):
                        continue
                    scheme = int(candidate.get("scheme_index", candidate.get("rank")) or 1)
                    performance = performance_by_scheme.get(str(scheme))
                    if not isinstance(performance, Mapping) and scheme == selected:
                        performance = result.get("cfd_performance")
                    lines.extend(
                        _combustion_performance_lines(
                            performance if isinstance(performance, Mapping) else None,
                            title=f"方案{scheme}设计点实际性能",
                        )
                    )
            lines.append("- 设计目标与 Fluent 实际性能是两类数据，未仿真时不会用目标值冒充实际性能。")
    elif action == "visualize":
        schemes = result.get("visualized_scheme_indices")
        schemes = schemes if isinstance(schemes, list) else [selected]
        labels = "、".join(str(int(item)) for item in schemes)
        lines = [f"燃烧室方案{labels}的完整几何已加载到工作区，共 {len(schemes)} 个方案。"]
        if result.get("geometry_id"):
            lines.append(f"- 当前几何方案：`{result['geometry_id']}`")
        geometry = result.get("geometry_summary")
        if isinstance(geometry, Mapping):
            lines.extend(
                [
                    f"- 原始几何节点：{_display_number(geometry.get('node_count'))}",
                    f"- 原始三角面：{_display_number(geometry.get('triangle_count'))}",
                    f"- 交互预览三角面："
                    f"{_display_number(geometry.get('preview_triangle_count'))}",
                ]
            )
        failures = result.get("visualization_failures")
        if isinstance(failures, list) and failures:
            lines.append("- 未完成：" + "；".join(str(item) for item in failures))
    elif action == "simulate":
        schemes = result.get("simulated_scheme_indices")
        schemes = schemes if isinstance(schemes, list) else [selected]
        lines = [
            "燃烧室设计点 Fluent 仿真任务完成。",
            "- 工况策略：所有被指定方案均使用本次确认的固定设计点和求解配置。",
        ]
        solver = result.get("solver")
        if isinstance(solver, Mapping):
            lines.append(
                f"- 求解配置：{solver.get('name') or 'Fluent'} "
                f"{solver.get('version') or ''}，{_display_number(solver.get('cores'))} 核，"
                f"请求 {_display_number(result.get('iterations_requested'))} 轮。"
            )
        if result.get("convergence_status") is not None:
            lines.append(f"- 收敛状态：{result['convergence_status']}")
        if result.get("results_usable") is not None:
            lines.append(
                f"- 求解结果可用性：{'可用' if result.get('results_usable') else '不可用'}。"
            )
        performance_by_scheme = result.get("cfd_performance_by_scheme")
        performance_by_scheme = (
            performance_by_scheme
            if isinstance(performance_by_scheme, Mapping)
            else {}
        )
        for scheme in schemes:
            performance = performance_by_scheme.get(str(int(scheme)))
            if not isinstance(performance, Mapping) and int(scheme) == selected:
                performance = result.get("performance")
            lines.extend(
                _combustion_performance_lines(
                    performance if isinstance(performance, Mapping) else None,
                    title=f"方案{int(scheme)}设计点实际性能",
                )
            )
    else:
        return ""
    if result.get("run_id"):
        lines.append(f"- 关联运行编号：`{result['run_id']}`")
    return "\n".join(lines)


def _whole_engine_performance_lines(
    performances: Mapping[str, Any], language: str = "zh"
) -> list[str]:
    if language == "en":
        lines: list[str] = []
        overall = performances.get("overall")
        if isinstance(overall, Mapping):
            lines.extend(
                [
                    "\nOverall thermodynamic design-point performance:",
                    f"- Calculated thrust: {_display_number(overall.get('Actual_Thrust'))} N",
                    f"- SFC: {_display_number(overall.get('SFC'))} kg/(h·N)",
                    f"- Specific thrust: {_display_number(overall.get('Thrust_Specific'))} N·s/kg",
                ]
            )
        weak = performances.get("overall_weak_coupling")
        if isinstance(weak, Mapping) and weak:
            lines.extend(
                [
                    "\nWhole-engine weak-coupling performance at 100% speed:",
                    f"- Actual thrust: {_display_number(weak.get('Actual_Thrust'))} N",
                    f"- Turbine expansion ratio: {_display_number(weak.get('ExpanRatio_Turb'))}",
                    f"- SFC: {_display_number(weak.get('SFC'))} kg/(h·N)",
                    f"- Specific thrust: {_display_number(weak.get('Thrust_Specific'))} N·s/kg",
                ]
            )
        compressor = performances.get("compressor")
        if isinstance(compressor, Mapping):
            lines.extend(
                [
                    "\nFinal compressor CFD performance:",
                    f"- Mass flow: {_display_number(compressor.get('MassOut'))} kg/s",
                    f"- Total pressure ratio: {_display_number(compressor.get('PressRatio'))}",
                    f"- Isentropic efficiency: {_display_percent_fraction(compressor.get('IsEff2'))}",
                ]
            )
        turbine = performances.get("turbine")
        if isinstance(turbine, Mapping):
            mass_flow = turbine.get("massflow", turbine.get("mass_flow"))
            ratio = turbine.get("ExpRatio", turbine.get("expansion_ratio"))
            efficiency = turbine.get("isEff", turbine.get("efficiency"))
            lines.extend(
                [
                    "\nFinal turbine CFD performance:",
                    f"- Mass flow: {_display_number(mass_flow)} kg/s",
                    f"- Expansion ratio: {_display_number(ratio)}",
                    f"- Isentropic efficiency: {_display_percent_fraction(efficiency)}",
                ]
            )
        combustion = performances.get("combustion")
        if isinstance(combustion, Mapping):
            metrics = combustion.get("metrics")
            if isinstance(metrics, Mapping):
                efficiency = metrics.get("combustion_efficiency_pct")
                flows = _combustion_full_annulus_flows(combustion)
                lines.extend(
                    [
                        "\nFinal combustor Fluent performance:",
                        f"- Full-annulus air mass flow: {_display_number(flows.get('air_in'))} kg/s",
                        f"- Full-annulus fuel mass flow: {_display_number(flows.get('fuel_in'))} kg/s",
                        f"- Total-pressure loss: {_display_number(metrics.get('total_pressure_loss_pct'))}%",
                        f"- Temperature rise: {_display_number(metrics.get('temperature_rise_k'))} K",
                        "- Combustion efficiency: "
                        + (
                            f"{_display_number(efficiency)}%"
                            if efficiency is not None
                            else "not evaluated"
                        ),
                    ]
                )
        return lines
    lines: list[str] = []
    overall = performances.get("overall")
    if isinstance(overall, Mapping):
        lines.extend(
            [
                "\n总体实际性能：",
                f"- 实际推力：{_display_number(overall.get('Actual_Thrust'))} N",
                f"- SFC：{_display_number(overall.get('SFC'))}",
                "- 单位流量推力："
                f"{_display_number(overall.get('Thrust_Specific'))}",
            ]
        )
    weak = performances.get("overall_weak_coupling")
    if isinstance(weak, Mapping) and weak:
        lines.extend(
            [
                "\n100% 转速特性下的总体弱耦合性能：",
                f"- 实际推力：{_display_number(weak.get('Actual_Thrust'))} N",
                f"- 涡轮膨胀比：{_display_number(weak.get('ExpanRatio_Turb'))}",
                f"- SFC：{_display_number(weak.get('SFC'))} kg/(h·N)",
                f"- 单位流量推力：{_display_number(weak.get('Thrust_Specific'))} N·s/kg",
            ]
        )
    compressor = performances.get("compressor")
    if isinstance(compressor, Mapping):
        lines.extend(
            [
                "\n压气机最终 CFD 性能：",
                f"- 流量：{_display_number(compressor.get('MassOut'))} kg/s",
                f"- 总压比：{_display_number(compressor.get('PressRatio'))}",
                "- 等熵效率："
                f"{_display_percent_fraction(compressor.get('IsEff2'))}",
            ]
        )
    turbine = performances.get("turbine")
    if isinstance(turbine, Mapping):
        mass_flow = turbine.get("massflow", turbine.get("mass_flow"))
        ratio = turbine.get("ExpRatio", turbine.get("expansion_ratio"))
        efficiency = turbine.get("isEff", turbine.get("efficiency"))
        lines.extend(
            [
                "\n涡轮最终 CFD 性能：",
                f"- 流量：{_display_number(mass_flow)} kg/s",
                f"- 膨胀比：{_display_number(ratio)}",
                f"- 等熵效率：{_display_percent_fraction(efficiency)}",
            ]
        )
    combustion = performances.get("combustion")
    if isinstance(combustion, Mapping):
        metrics = combustion.get("metrics")
        if isinstance(metrics, Mapping):
            efficiency = metrics.get("combustion_efficiency_pct")
            flows = _combustion_full_annulus_flows(combustion)
            lines.extend(
                [
                    "\n燃烧室最终 Fluent 性能：",
                    f"- 全环空气质量流量：{_display_number(flows.get('air_in'))} kg/s",
                    f"- 全环燃料质量流量：{_display_number(flows.get('fuel_in'))} kg/s",
                    "- 总压损失："
                    f"{_display_number(metrics.get('total_pressure_loss_pct'))}%",
                    f"- 温升：{_display_number(metrics.get('temperature_rise_k'))} K",
                    "- 燃烧效率："
                    + (
                        f"{_display_number(efficiency)}%"
                        if efficiency is not None
                        else "未评估"
                    ),
                ]
            )
    return lines


def _integrated_target_comparison_lines(
    result: Mapping[str, Any],
    performances: Mapping[str, Any],
    language: str = "zh",
) -> list[str]:
    """Compare saved final results with the immutable original overall target."""

    target = result.get("target")
    pipeline = result.get("whole_engine_pipeline")
    if not isinstance(target, Mapping) and isinstance(pipeline, Mapping):
        target = pipeline.get("target")
    if not isinstance(target, Mapping):
        target = {}
    target = _recover_overall_target_from_candidates(result, target)

    policy = result.get("solver_policy")
    if not isinstance(policy, Mapping) and isinstance(pipeline, Mapping):
        policy = pipeline.get("solver_policy")
    policy = policy if isinstance(policy, Mapping) else {}
    conditional = policy.get("conditional_optimization")
    conditional = conditional if isinstance(conditional, Mapping) else {}
    try:
        tolerance = float(conditional.get("relative_error_tolerance") or 0.03)
    except (TypeError, ValueError):
        tolerance = 0.03
    if not math.isfinite(tolerance) or tolerance <= 0.0:
        tolerance = 0.03

    rows: list[tuple[str, float, float, str]] = []

    def append_row(label: str, target_value: Any, actual_value: Any, unit: str) -> None:
        try:
            expected = float(target_value)
            actual = float(actual_value)
        except (TypeError, ValueError):
            return
        if not math.isfinite(expected) or not math.isfinite(actual) or expected == 0.0:
            return
        rows.append((label, expected, actual, unit))

    overall = performances.get("overall")
    weak = performances.get("overall_weak_coupling")
    compressor = performances.get("compressor")
    thrust_target = target.get("target_thrust_n")
    if isinstance(overall, Mapping):
        append_row(
            "Overall thermodynamic thrust" if language == "en" else "总体热力设计点推力",
            thrust_target,
            overall.get("Actual_Thrust"),
            "N",
        )
    if isinstance(weak, Mapping):
        append_row(
            "Weak-coupling thrust" if language == "en" else "100%转速弱耦合推力",
            thrust_target,
            weak.get("Actual_Thrust"),
            "N",
        )
    if isinstance(compressor, Mapping):
        append_row(
            "Compressor CFD mass flow" if language == "en" else "压气机 CFD 流量",
            target.get("compressor_inlet_actual_mass_flow_kg_s"),
            compressor.get("MassOut"),
            "kg/s",
        )
    if not rows:
        return []

    if language == "en":
        lines = [
            "\nComparison with the original overall target:",
            "",
            "| Validation item | Target | Actual | Absolute error | Relative error | Within tolerance |",
            "|---|---:|---:|---:|---:|---|",
        ]
    else:
        lines = [
            "\n与本轮原始总体目标的误差：",
            "",
            "| 验证项 | 目标值 | 实际值 | 绝对误差 | 相对误差 | 是否满足误差要求 |",
            "|---|---:|---:|---:|---:|---|",
        ]
    evaluated: list[tuple[str, float, float]] = []
    for label, expected, actual, unit in rows:
        absolute_error = abs(actual - expected)
        relative_error = absolute_error / abs(expected)
        evaluated.append((label, relative_error, actual - expected))
        status = (
            f"Yes (≤ {tolerance * 100:g}%)"
            if language == "en" and relative_error <= tolerance
            else f"No (> {tolerance * 100:g}%)"
            if language == "en"
            else f"是（≤ {tolerance * 100:g}%）"
            if relative_error <= tolerance
            else f"否（> {tolerance * 100:g}%）"
        )
        lines.append(
            f"| {label} | {_display_number(expected)} {unit} | "
            f"{_display_number(actual)} {unit} | "
            f"{_display_number(absolute_error)} {unit} | "
            f"{relative_error * 100:.3f}% | {status} |"
        )

    largest_label, largest_error, signed_difference = max(
        evaluated, key=lambda item: item[1]
    )
    if language == "en":
        lines.extend(
            [
                "",
                (
                    f"- All {len(evaluated)} available validation items satisfy the "
                    f"{tolerance * 100:g}% criterion."
                    if all(item[1] <= tolerance for item in evaluated)
                    else "- At least one available validation item exceeds the "
                    f"{tolerance * 100:g}% criterion."
                ),
                f"- The largest available relative error is {largest_label} at "
                f"{largest_error * 100:.3f}%.",
            ]
        )
    else:
        direction = "偏高" if signed_difference > 0.0 else "偏低"
        lines.extend(
            [
                "",
                (
                    f"- 当前可比较的 {len(evaluated)} 项最终验证结果均满足 "
                    f"{tolerance * 100:g}% 误差要求。"
                    if all(item[1] <= tolerance for item in evaluated)
                    else f"- 当前至少一项最终验证结果超过 {tolerance * 100:g}% 误差要求。"
                ),
                f"- 当前最大相对误差来自“{largest_label}”："
                f"{largest_error * 100:.3f}%（实际值{direction}），后续改进应优先围绕该项进行匹配。",
            ]
        )
    return lines


def _existing_integrated_performance_lines(
    result: Mapping[str, Any], language: str = "zh"
) -> list[str]:
    performances = result.get("component_performance")
    if not isinstance(performances, Mapping):
        return [
            "No coupled whole-engine performance is available."
            if language == "en"
            else "当前没有可展示的整机实际性能。"
        ]
    lines = [
        (
            "Here is the final saved performance from the latest coupled whole-engine test; no rerun was performed."
            if language == "en"
            else "以下是本会话最近一次整机测试的最终实际性能；没有重新运行。"
        )
    ]
    lines.extend(
        _integrated_target_comparison_lines(
            result,
            performances,
            language=language,
        )
    )
    lines.extend(_whole_engine_performance_lines(performances, language=language))
    if result.get("run_id"):
        lines.append(
            f"\n- Whole-engine summary run: `{result['run_id']}`"
            if language == "en"
            else f"\n- 整机汇总运行编号：`{result['run_id']}`"
        )
    return lines


def _summary_message(
    component: str,
    action: str,
    result: Mapping[str, Any],
    *,
    _skip_turbine: bool = False,
    language: str = "zh",
) -> str:
    name = _DISPLAY_NAMES[component]
    if component == "compressor":
        compressor_summary = _compressor_summary_message(action, result)
        if compressor_summary is not None:
            return compressor_summary
    if component == "turbine" and not _skip_turbine:
        return _turbine_summary_message(action, result)
    if component == "combustion" and action in {
        "design",
        "report",
        "visualize",
        "simulate",
        "postprocess",
    }:
        return _combustion_summary_message(action, result)
    if component == "performance" and action == "visualize" and result.get("error"):
        readiness = result.get("geometry_readiness")
        if isinstance(readiness, Mapping):
            lines = [
                (
                    "Whole-engine geometry cannot be assembled yet. "
                    + str(readiness.get("message") or result["error"])
                    if language == "en"
                    else "整机几何暂不能装配。" + str(
                        readiness.get("message") or result["error"]
                    )
                )
            ]
            components = readiness.get("components")
            if isinstance(components, Mapping):
                labels = {
                    "compressor": "压气机",
                    "combustion": "燃烧室",
                    "turbine": "涡轮",
                }
                for component_id in ("compressor", "combustion", "turbine"):
                    status = components.get(component_id)
                    if not isinstance(status, Mapping):
                        continue
                    if status.get("ready"):
                        detail = "ready" if language == "en" else "已就绪"
                    else:
                        detail = str(status.get("reason") or "not ready")
                    label = component_id if language == "en" else labels[component_id]
                    lines.append(f"- {label}：{detail}")
            return "\n".join(lines)
    if component == "performance" and result.get("error"):
        return (
            f"Overall task failed: {result['error']}"
            if language == "en"
            else f"总体任务失败：{result['error']}"
        )
    if component == "performance" and action in {"design", "report"}:
        if result.get("integrated_report"):
            return "\n".join(
                _existing_integrated_performance_lines(result, language=language)
            )
        return "\n".join(
            _overall_candidate_summary_lines(result, language=language)
        )
    if component == "performance" and action == "status":
        if result.get("empty_workspace"):
            return (
                "There is no saved overall design or active overall task. No new run was started."
                if language == "en"
                else "当前没有已保存的总体设计，也没有运行中的总体任务；本次未启动新运行。"
            )
        run_id = result.get("referenced_run_id") or "—"
        if language == "en":
            return (
                "Latest overall state: the synchronous design task has finished; "
                f"{int(result.get('candidate_count') or 0)} candidates and "
                f"{int(result.get('valid_candidate_count') or 0)} valid schemes are saved.\n"
                f"- Current scheme: {int(result.get('selected_scheme_index') or 1)}\n"
                f"- Referenced design run: `{run_id}`\n"
                "- No recalculation was performed."
            )
        return (
            "最近总体状态：同步设计任务已经结束，"
            f"已保存 {int(result.get('candidate_count') or 0)} 个候选、"
            f"{int(result.get('valid_candidate_count') or 0)} 个有效方案。\n"
            f"- 当前方案：方案{int(result.get('selected_scheme_index') or 1)}\n"
            f"- 关联设计运行编号：`{run_id}`\n"
            "- 本次没有重新计算。"
        )
    if component == "performance" and action == "stop":
        return (
            "No active overall task is available to stop. Overall design requests are synchronous, and no new run was started."
            if language == "en"
            else "当前没有可停止的总体任务。总体设计请求为同步执行，本次没有启动任何新运行。"
        )
    if component == "performance" and action == "optimize":
        return (
            "No independent overall optimizer is configured, so no optimization or design run was started. The current overall workflow only generates candidates, calculates design points and ranks them."
            if language == "en"
            else "总体工作区当前未配置独立优化器，因此没有启动优化或设计运行。现有流程仅执行候选生成、设计点计算和综合排序。"
        )
    if component == "performance" and action == "simulate":
        return (
            "No standalone overall CFD solver is configured, so no solver was started. Use the explicit coupled whole-engine workflow when component simulations are required."
            if language == "en"
            else "总体工作区没有独立整机 CFD 求解器，因此没有启动求解。需要部件仿真时，请明确要求执行整机流程。"
        )
    if component == "performance" and action == "visualize":
        run_id = result.get("run_id") or result.get("referenced_run_id")
        lines = [
            (
                "The compressor, combustor and turbine geometry has been assembled into an interactive whole-engine scene in the workspace."
                if language == "en"
                else (
                    "压气机、燃烧室和涡轮几何已装配为整机三维场景并加载到工作区。"
                    "可切换部件显隐、聚焦部件并恢复整机视角；未虚构过渡机匣、轴、短舱或外涵道。"
                )
            )
        ]
        if run_id:
            lines.append(
                f"- Referenced run: `{run_id}`"
                if language == "en"
                else f"- 关联运行编号：`{run_id}`"
            )
        return "\n".join(lines)
    if action == "integrated":
        status_labels = {"success": "完成", "partial": "部分完成", "failed": "失败"}
        pipeline_status = str(result.get("pipeline_status") or "failed")
        execution_route = (
            "总体 → 压气机 → 燃烧室 → 涡轮 → 100%转速特性 → 弱耦合 → 整机装配 → 设计报告"
            if result.get("weak_coupling_executed")
            else "总体 → 压气机 → 燃烧室 → 涡轮 → 100%转速特性 → 整机装配 → 设计报告"
            if result.get("characteristic_executed")
            else "总体 → 压气机 → 燃烧室 → 涡轮 → 整机装配 → 设计报告"
        )
        lines = [
            f"整机流程{status_labels.get(pipeline_status, pipeline_status)}。",
            f"- 执行顺序：{execution_route}",
        ]
        component_statuses = result.get("component_statuses")
        if isinstance(component_statuses, Mapping):
            display_names = {
                "compressor": "压气机",
                "turbine": "涡轮",
                "combustion": "燃烧室",
            }
            for component_id in ("compressor", "turbine", "combustion"):
                status = str(component_statuses.get(component_id) or "failed")
                lines.append(
                    f"- {display_names[component_id]}："
                    f"{status_labels.get(status, status)}"
                )
        performances = result.get("component_performance")
        if isinstance(performances, Mapping):
            lines.extend(_whole_engine_performance_lines(performances))
        pipeline = result.get("whole_engine_pipeline")
        policy = pipeline.get("solver_policy") if isinstance(pipeline, Mapping) else {}
        policy = policy if isinstance(policy, Mapping) else {}
        compressor_policy = policy.get("compressor")
        compressor_policy = (
            compressor_policy if isinstance(compressor_policy, Mapping) else {}
        )
        cores = int(compressor_policy.get("cores") or 0)
        if cores:
            lines.append(
                f"- 求解配置：{cores} 核；"
                f"特性线{'已执行' if result.get('characteristic_executed') else '未执行'}，"
                f"弱耦合{'已执行' if result.get('weak_coupling_executed') else '未执行'}，"
                f"结构强度{'已执行' if policy.get('structural_enabled') else '未执行'}。"
            )
        report_path = result.get("design_report_path")
        if isinstance(report_path, str) and report_path:
            lines.append(f"- 完整 Markdown 设计报告：[打开/下载报告]({report_path})")
        if result.get("run_id"):
            lines.append(f"- 整机汇总运行编号：`{result['run_id']}`")
        if result.get("error"):
            lines.append(f"- 诊断：{result['error']}")
        return "\n".join(lines)
    if result.get("error"):
        return f"{name}任务失败：{result['error']}"
    labels = {
        "design": "目标驱动生成式设计完成",
        "evaluate": "性能评估完成",
        "optimize": "优化完成",
        "visualize": "完整几何已加载到工作区",
        "simulate": "设计点仿真任务完成",
        "characteristic": "特性线任务完成",
        "structural": "结构强度任务完成",
        "integrated": "整机流程完成",
        "stop": "停止请求已处理",
        "status": "状态查询完成",
    }
    lines = [f"{name}{labels.get(action, '任务完成')}。"]
    metrics = _result_performance(result)
    lines.extend(_metrics_lines(metrics or None))
    if result.get("geometry_id"):
        lines.append(f"- 几何方案：{result['geometry_id']}")
    if result.get("run_id"):
        lines.append(f"- 运行编号：`{result['run_id']}`")
    if result.get("results_usable") is False:
        lines.append("- 当前未形成可用求解结果，诊断信息已保留。")
    return "\n".join(lines)


def _chat_message(
    component: str,
    text: str = "",
    component_state: Mapping[str, Any] | None = None,
    language: str = "zh",
) -> str:
    if component == "performance":
        normalized = text.casefold()
        state = component_state or {}
        selected = int(state.get("selected_scheme_index") or 1)
        bridge = state.get("target_bridge")
        if isinstance(bridge, Mapping) and re.search(
            r"设计需求|设计目标|部件目标|进出口|入口条件|出口条件|"
            r"接口条件|边界条件|overall requirements?|component targets?|"
            r"inlet|outlet|interface|boundary conditions?",
            normalized,
        ):
            components = _requested_requirement_components(text)
            heading = (
                f"Scheme {selected} is reused below; no redesign or solver was started."
                if language == "en"
                else f"以下复用当前总体方案{selected}，未重新设计，也未启动求解器。"
            )
            return "\n".join(
                [heading]
                + _overall_component_requirement_lines(
                    bridge, language, components=components
                )
            )
        if re.search(r"sfc|耗油率|燃油消耗", normalized):
            return (
                "SFC is thrust-specific fuel consumption: fuel mass consumed per unit thrust and time. "
                "This workspace reports it in kg/(h·N); lower is better when the other constraints are comparable."
                if language == "en"
                else "SFC 是单位推力燃油消耗率，表示单位推力、单位时间所消耗的燃油质量。本总体工作区使用 kg/(h·N)；在其他约束相近时，数值越低越好。"
            )
        if re.search(r"目标推力.{0,12}实际推力|实际推力.{0,12}目标推力|target thrust.{0,20}actual", normalized):
            return (
                "Target thrust is the requested design condition. Calculated thrust is the value returned by the thermodynamic design-point solver for a generated scheme. Their relative difference is used in ranking."
                if language == "en"
                else "目标推力是用户给定的设计要求；设计点计算推力是生成方案经过总体热力求解后得到的结果。两者的相对偏差会参与方案综合排序。"
            )
        if re.search(r"压气机.{0,8}压比|compressor pressure ratio", normalized):
            return (
                "Compressor pressure ratio is the compressor outlet total pressure divided by its inlet total pressure. It is one of the 12 overall cycle design parameters and affects cycle efficiency, temperature level and turbine work matching."
                if language == "en"
                else "压气机总压比是压气机出口总压与入口总压之比，是总体循环的12项设计参数之一，会影响循环效率、温度水平以及与涡轮功的匹配。"
            )
        return (
            f"This is the overall-engine workspace. You can generate multiple schemes, select or compare a scheme, inspect its 12 design parameters and design-point performance, or load the interactive compressor-combustor-turbine geometry assembly. The current scheme is scheme {selected}."
            if language == "en"
            else f"当前是总体工作区。可以生成多个方案、选择或比较指定方案、查看12项设计参数和设计点计算性能，也可以加载压气机—燃烧室—涡轮交互式整机几何。当前为方案{selected}。"
        )
    if component == "turbine":
        return "当前是涡轮工作区。可以执行 66 维目标驱动设计、性能评估、完整两排几何、设计点 CFD 和转子结构强度分析。"
    state = component_state or {}
    count = len(state.get("candidates") or [])
    selected = int(state.get("selected_scheme_index") or 1)
    saved = (
        f"当前会话已有 {count} 个方案，当前为方案{selected}。"
        if count
        else "当前会话还没有生成燃烧室方案。"
    )
    return (
        "当前是燃烧室工作区。可以按燃烧效率、总压损失、温升和空气流量目标，"
        "一次生成1–10个候选方案，随后查询或比较参数、切换当前方案、批量展示完整几何；"
        "只有明确要求仿真时才会使用固定设计点执行 Fluent。" + saved
    )


def _project_performance_by_scheme(
    component: str,
    result: Mapping[str, Any],
    previous: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if component == "combustion" and isinstance(
        result.get("cfd_performance_by_scheme"), Mapping
    ):
        return deepcopy(dict(result["cfd_performance_by_scheme"]))
    if component == "combustion" and isinstance(result.get("candidates"), list):
        return {}
    if component in {"performance", "turbine"} and isinstance(
        result.get("candidates"), list
    ):
        projected: dict[str, Any] = {}
        for item in result["candidates"]:
            if not isinstance(item, Mapping) or item.get("rank") is None:
                continue
            performance = item.get("performance")
            if isinstance(performance, Mapping):
                projected[str(int(item["rank"]))] = dict(performance)
        if projected:
            return projected
    performance = result.get("performance")
    if isinstance(performance, Mapping):
        return {"1": dict(performance)}
    return deepcopy(dict(previous or {}))


def _propagate_overall_requirements(
    state: MultiAgentState,
    component_state: Mapping[str, Any],
) -> dict[str, Any]:
    workspaces = deepcopy(state.get("component_workspaces") or {})
    bridge = component_state.get("target_bridge")
    if not isinstance(bridge, Mapping) or not bridge:
        return workspaces
    interfaces = bridge.get("component_interfaces")
    interfaces = interfaces if isinstance(interfaces, Mapping) else {}
    simulation_requirements = _bridge_simulation_requirements(bridge)
    boundaries = simulation_requirements["boundaries"]
    controls = simulation_requirements["controls"]
    boundary_sources = simulation_requirements["sources"]
    source = {
        "overall_run_id": component_state.get("last_design_run_id")
        or component_state.get("overall_run_id")
        or component_state.get("last_run_id"),
        "overall_scheme_index": int(
            component_state.get("selected_scheme_index") or 1
        ),
        "bridge_version": bridge.get("bridge_version"),
    }
    for component in ("compressor", "turbine", "combustion"):
        target = bridge.get(component)
        if not isinstance(target, Mapping):
            continue
        workspace = deepcopy(workspaces.get(component) or {})
        child_state = deepcopy(workspace.get("component_state") or {})
        previous_target = child_state.get("target")
        child_state.update(
            {
                "target": deepcopy(dict(target)),
                "overall_design_requirements": deepcopy(dict(target)),
                "overall_interface_conditions": deepcopy(
                    dict(interfaces.get(component) or {})
                ),
                "overall_simulation_boundaries": deepcopy(
                    dict(boundaries.get(component) or {})
                ),
                "overall_simulation_controls": deepcopy(
                    dict(controls.get(component) or {})
                ),
                "overall_simulation_boundary_source": boundary_sources.get(
                    component
                ),
                "overall_requirement_source": deepcopy(source),
                "upstream_requirements_changed": bool(
                    child_state.get("upstream_requirements_changed")
                    or (
                        isinstance(previous_target, Mapping)
                        and dict(previous_target) != dict(target)
                    )
                    or (
                        workspace.get("design_params") is not None
                        and not isinstance(previous_target, Mapping)
                    )
                ),
            }
        )
        if component == "combustion" and isinstance(
            bridge.get("combustion_fixed_cfd"), Mapping
        ):
            child_state["overall_fixed_cfd"] = deepcopy(
                dict(bridge["combustion_fixed_cfd"])
            )
        workspace.update(
            {
                "component_state": child_state,
                "performance_targets": deepcopy(dict(target)),
            }
        )
        workspaces[component] = workspace
    return workspaces


def component_requirement_node(state: MultiAgentState) -> dict[str, Any]:
    """Answer an upstream overall-to-component contract query without rerunning tools."""

    component = str(state.get("component_id") or "compressor")
    component_state = deepcopy(state.get("component_state") or {})
    target = component_state.get("overall_design_requirements")
    target = target if isinstance(target, Mapping) else component_state.get("target")
    target = target if isinstance(target, Mapping) else {}
    boundary, controls, boundary_source = _component_state_simulation_requirements(
        component,
        component_state,
    )
    source = component_state.get("overall_requirement_source")
    source = source if isinstance(source, Mapping) else {}
    language = "en" if state.get("language") == "en" else "zh"
    display_name = {
        "compressor": ("压气机", "Compressor"),
        "turbine": ("涡轮", "Turbine"),
        "combustion": ("燃烧室", "Combustor"),
    }.get(component, (component, component))
    name = display_name[1] if language == "en" else display_name[0]
    target_definitions = {
        "compressor": (
            ("MassOut", "流量", "mass flow", "kg/s", False),
            ("PressRatio", "总压比", "total pressure ratio", "", False),
            ("IsEff2", "等熵效率", "isentropic efficiency", "", True),
        ),
        "turbine": (
            ("mass_flow_kg_s", "流量", "mass flow", "kg/s", False),
            ("expansion_ratio", "总压膨胀比", "expansion ratio", "", False),
            ("isentropic_efficiency", "等熵效率", "isentropic efficiency", "", True),
        ),
        "combustion": (
            ("efficiency_target", "燃烧效率", "combustion efficiency", "", True),
            ("pressure_loss_target_pct", "总压损失目标", "pressure-loss target", "%", False),
            ("temperature_rise_target_k", "温升目标", "temperature-rise target", "K", False),
            ("air_mass_flow_kg_s", "全环空气流量", "full-annulus air mass flow", "kg/s", False),
        ),
    }.get(component, ())
    lines = [
        (
            f"{name} requirements inherited from the current overall scheme (read-only; no redesign):"
            if language == "en"
            else f"{name}从当前总体方案继承的设计需求如下（只读查询，未重新设计）："
        )
    ]
    for key, zh_label, en_label, unit, percent in target_definitions:
        if target.get(key) is None:
            continue
        value = (
            _display_percent_fraction(target.get(key))
            if percent
            else f"{_display_number(target.get(key))} {unit}".strip()
        )
        lines.append(f"- {en_label if language == 'en' else zh_label}：{value}")
    lines.append(
        "\nSolver inputs required by this component:"
        if language == "en"
        else "\n该部件实际需要的仿真输入："
    )
    lines.extend(
        _simulation_requirement_lines(
            component,
            boundary,
            controls,
            boundary_source,
            language,
        )
    )
    scheme = source.get("overall_scheme_index")
    run_id = source.get("overall_run_id")
    if scheme is not None:
        lines.append(
            f"\n- Source overall scheme: {scheme}"
            if language == "en"
            else f"\n- 来源总体方案：方案{scheme}"
        )
    if run_id:
        lines.append(
            f"- Source overall run: `{run_id}`"
            if language == "en"
            else f"- 来源总体运行：`{run_id}`"
        )
    lines.append(
        "- These are planned solver inputs, not component CFD validation results; "
        "no solver was started."
        if language == "en"
        else "- 以上是计划采用的求解输入，不是部件 CFD 校核结果；本次查询未启动求解器。"
    )
    if not state.get("_suppress_component_plan"):
        _send_thinking(
            (
                f"Read the saved overall requirements for the {name}; no engineering program was started."
                if language == "en"
                else f"读取{name}已保存的总体派生需求；未启动工程程序。"
            ),
            "plan",
        )
    return {
        "current_agent": AgentNames.CHAT_EXPERT,
        "target_agent": AgentNames.CHAT_EXPERT,
        "intent": "chat",
        "component_state": component_state,
        "performance_targets": deepcopy(dict(target)),
        "design_params": state.get("design_params"),
        "active_design_ref": state.get("active_design_ref"),
        "selected_scheme_indices": deepcopy(
            state.get("selected_scheme_indices") or []
        ),
        "performance_by_scheme": deepcopy(state.get("performance_by_scheme") or {}),
        "task_queue": ["read_overall_requirements"],
        "current_task_index": 1,
        "last_task": "read_overall_requirements",
        "error_message": None,
        "final_result": "\n".join(lines),
        "next_action": "to_end",
    }


def _unified_chat_report_action(
    component: str,
    text: str,
    component_state: Mapping[str, Any],
) -> str:
    """Choose a safe structured reader inside the single chat task."""

    normalized = text.casefold()
    if component == "performance":
        action = _detect_overall_action(text, component_state)
        return action if action in {"report", "status"} else "chat"
    if component == "turbine":
        plan = _turbine_task_plan(text)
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
        plan = _combustion_task_plan(text, component_state)
        return "report" if "report" in plan else "chat"
    return "chat"


def _unified_chat_plan_message(
    component: str, language: str, planning_mode: str = "deep"
) -> str:
    scope = {
        "compressor": ("压气机", "compressor"),
        "performance": ("总体", "overall engine"),
        "turbine": ("涡轮", "turbine"),
        "combustion": ("燃烧室", "combustor"),
    }.get(component, ("当前会话", "current session"))
    if language == "en":
        mode_label = "Deep thinking" if planning_mode == "deep" else "Fast"
        return (
            "📋 **Task plan — Unified chat query**\n\n"
            f"1. **Identify the referenced data scope ({scope[1]})** → "
            "2. **Read saved session results and context** → "
            "3. **Answer or compare with explicit data provenance**\n\n"
            "> This chat task does not create an engineering run or start a solver.\n\n"
            f"> Planning mode: **{mode_label}**"
        )
    mode_label = "深度思考" if planning_mode == "deep" else "快速"
    return (
        "📋 **任务规划 — 统一聊天查询**\n\n"
        f"① **识别问题涉及的数据范围（{scope[0]}）** → "
        "② **读取当前会话已有结果与上下文** → "
        "③ **按数据来源回答、比较或解释**\n\n"
        "> 本聊天任务不创建工程运行，也不启动求解器。\n\n"
        f"> 规划模式：**{mode_label}**"
    )


def unified_chat_expert_node(state: MultiAgentState) -> dict[str, Any]:
    """Answer every non-engineering turn through one shared chat task."""

    component = str(state.get("component_id") or "compressor")
    language = "en" if state.get("language") == "en" else "zh"
    planning_mode = normalize_planning_mode(state.get("planning_mode"))
    _send_thinking(
        _unified_chat_plan_message(component, language, planning_mode), "plan"
    )
    routed_state = dict(state)
    routed_state["_suppress_component_plan"] = True
    routed_state["_organize_structured_answer"] = True

    if state.get("_component_requirement_query"):
        result = component_requirement_node(routed_state)
    elif component == "compressor":
        # Imported lazily to keep the component router independent of the
        # compressor chat implementation during module initialization.
        from .shared.chat import chat_expert_node

        result = dict(chat_expert_node(routed_state))
    else:
        component_state = state.get("component_state")
        component_state = (
            component_state if isinstance(component_state, Mapping) else {}
        )
        action = _unified_chat_report_action(component, str(state.get("user_input") or ""), component_state)
        if action == "chat":
            from .shared.chat import chat_expert_node

            result = dict(chat_expert_node(routed_state))
        else:
            routed_state["_forced_component_action"] = action
            result = component_expert_node(routed_state)
            structured = result.get("final_result")
            if isinstance(structured, str) and structured:
                from .shared.chat import organize_structured_chat_answer

                result["final_result"] = organize_structured_chat_answer(
                    str(state.get("user_input") or ""),
                    structured,
                    routed_state,
                )

    result["current_agent"] = AgentNames.CHAT_EXPERT
    result["intent"] = "chat"
    result["planning_mode"] = planning_mode
    result["task_queue"] = ["chat"]
    result["current_task_index"] = 1
    result["last_task"] = "chat"
    return result


def _component_collaboration_action(
    task_type: str,
    *,
    returning: bool,
    language: str,
) -> str:
    if language == "en":
        task_label = {
            "design": "design",
            "evaluate": "evaluation",
            "optimize": "optimization",
            "visualize": "visualization",
            "simulate": "physics validation",
            "chat": "chat",
        }.get(task_type, task_type)
        return (
            f"Returning {task_label} result"
            if returning
            else f"Dispatching {task_label} task"
        )
    labels = {
        "design": "设计",
        "evaluate": "评估",
        "optimize": "优化",
        "visualize": "可视化",
        "simulate": "仿真",
        "chat": "对话",
    }
    label = labels.get(task_type, task_type)
    return f"返回{label}结果" if returning else f"分派{label}任务"


def _component_task_result_phase(result: Mapping[str, Any]) -> str:
    status = _stage_status(result)
    return {"success": "completed", "partial": "partial"}.get(status, "failed")


def _component_workflow_completion_message(
    component: str,
    completed_actions: list[str],
    *,
    language: str,
    failed: bool,
) -> str:
    labels = [
        _component_action_label(component, action, language)
        for action in completed_actions
    ]
    route = " → ".join(labels)
    if language == "en":
        if failed:
            return (
                "⚠️ **The task sequence ended early**\n\n"
                f"Executed: {route}. The detailed result for each step is shown above."
            )
        return (
            "✅ **All tasks are complete**\n\n"
            f"Completed {len(labels)} tasks: {route}.\n\n"
            "The detailed result for each step is shown above."
        )
    if failed:
        return (
            "⚠️ **任务序列提前结束**\n\n"
            f"已执行：{route}。各步骤详细结果已在上方显示。"
        )
    return (
        "✅ **所有任务已完成**\n\n"
        f"已完成 {len(labels)} 个任务：{route}。\n\n"
        "各步骤详细结果已在上方显示。"
    )


def component_expert_node(state: MultiAgentState) -> dict[str, Any]:
    """Route one selected non-compressor workspace to its formal registered tools."""

    component = str(state.get("component_id") or "")
    if component not in _DISPLAY_NAMES:
        return {
            "current_agent": AgentNames.COORDINATOR,
            "intent": "unknown",
            "error_message": f"不支持的工作区部件：{component}",
            "final_result": f"不支持的工作区部件：{component}",
        }
    text = str(state.get("user_input") or "").strip()
    language = "en" if state.get("language") == "en" else "zh"
    explicit_planning_mode = state.get("planning_mode")
    planning_mode = normalize_planning_mode(state.get("planning_mode"))
    state["planning_mode"] = planning_mode
    full_access_mode = bool(state.get("full_access_mode", False))
    component_state = deepcopy(state.get("component_state") or {})
    target = _updated_target(component, text, component_state)
    # Use a recovered/updated target in this answer, not only after persistence.
    component_state["target"] = deepcopy(target)
    if component == "performance":
        last_target_field = _last_overall_target_field(text)
        if last_target_field is not None:
            component_state["last_target_field"] = last_target_field
    confirmation_granted = False
    pending_confirmation = (
        component_state.get("pending_simulation_confirmation")
        if component in {"turbine", "combustion"}
        else None
    )
    if isinstance(pending_confirmation, Mapping):
        pending_plan = list(pending_confirmation.get("task_plan") or ["simulate"])
        pending_target = dict(pending_confirmation.get("target") or target)
        pending_boundaries = dict(pending_confirmation.get("boundaries") or {})
        pending_controls = dict(pending_confirmation.get("controls") or {})
        pending_scheme_indices = list(
            pending_confirmation.get("scheme_indices") or []
        )
        boundary_updates = _turbine_boundary_updates(text) if component == "turbine" else {}
        if _is_affirmative_confirmation(text):
            target = pending_target
            task_plan = pending_plan
            component_state["confirmed_simulation_boundaries"] = pending_boundaries
            component_state["confirmed_simulation_controls"] = pending_controls
            if component == "combustion" and pending_scheme_indices:
                component_state["confirmed_simulation_scheme_indices"] = (
                    pending_scheme_indices
                )
            component_state.pop("pending_simulation_confirmation", None)
            confirmation_granted = True
        elif _is_negative_confirmation(text):
            component_state.pop("pending_simulation_confirmation", None)
            pending_task_ids, pending_subtypes, _ = _normalized_component_tasks(
                pending_plan
            )
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": pending_target},
                "task_queue": pending_task_ids,
                "task_subtypes": pending_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": False,
                "final_result": (
                    "已取消涡轮设计点仿真，没有启动NUMECA或CFX。"
                    if component == "turbine"
                    else "已取消燃烧室设计点仿真，没有启动 Fluent。"
                ),
                "next_action": "to_end",
            }
        else:
            if boundary_updates:
                pending_boundaries.update(boundary_updates)
                pending_confirmation = {
                    **dict(pending_confirmation),
                    "boundaries": pending_boundaries,
                }
                component_state["pending_simulation_confirmation"] = pending_confirmation
            question = (
                _turbine_boundary_confirmation_message(
                    pending_target,
                    pending_boundaries,
                    component_state,
                    pending_plan,
                    pending_controls,
                )
                if component == "turbine"
                else _combustion_boundary_confirmation_message(
                    pending_target, pending_boundaries, component_state
                )
            )
            pending_task_ids, pending_subtypes, _ = _normalized_component_tasks(
                pending_plan
            )
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": pending_target},
                "task_queue": pending_task_ids,
                "task_subtypes": pending_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": True,
                "user_question": question,
                "pending_agent": AgentNames.SIMULATION_EXPERT,
                "final_result": None,
                "next_action": "to_end",
            }
    else:
        forced_action = str(state.get("_forced_component_action") or "")
        if forced_action:
            task_plan = [forced_action]
        else:
            fast_plan = (
                _turbine_task_plan(text)
                if component == "turbine"
                else _combustion_task_plan(text, component_state)
                if component == "combustion"
                else [_detect_action(component, text, component_state)]
            )
            task_plan = (
                _deep_component_task_plan(
                    component,
                    text,
                    component_state,
                    fast_plan,
                )
                if explicit_planning_mode == "deep"
                and _component_plan_needs_deep_reasoning(text, fast_plan)
                and not (
                    component == "performance"
                    and fast_plan == ["integrated"]
                    and _is_explicit_whole_engine_workflow(text)
                )
                else fast_plan
            )
    action = task_plan[0] if task_plan else _detect_action(component, text, component_state)
    if action == "chat":
        return {
            "current_agent": AgentNames.CHAT_EXPERT,
            "target_agent": AgentNames.CHAT_EXPERT,
            "intent": "chat",
            "component_state": {**component_state, "target": target},
            "final_result": _chat_message(
                component,
                text,
                component_state,
                language,
            ),
            "next_action": "to_end",
        }
    if component == "performance" and action == "multi_component":
        stage_plan = _cross_component_stage_plan(text)
        stage_actions = [stage["action"] for stage in stage_plan]
        normalized_tasks, task_subtypes, _ = _normalized_component_tasks(stage_actions)
        state["component_id"] = component
        state["task_queue"] = normalized_tasks
        state["task_subtypes"] = task_subtypes
        state["current_task_index"] = 0
        state["current_agent"] = AgentNames.COORDINATOR
        state["target_agent"] = AgentNames.COORDINATOR
        if not state.get("_suppress_component_plan"):
            _announce_component_intent(component, [action], language)
            _emit_component_task_plan_normalized(state, component, normalized_tasks)
            _announce_component_plan(
                component,
                action,
                text,
                component_state,
                task_plan=[action],
                language=language,
                planning_mode=planning_mode,
            )
        workflow_result = _run_cross_component_workflow(
            state,
            component_state,
            request_text=text,
        )
        workflow = workflow_result.get("multi_component_workflow")
        workflow = workflow if isinstance(workflow, Mapping) else {}
        intermediate = workflow.get("intermediate_results")
        intermediate = deepcopy(intermediate) if isinstance(intermediate, list) else []
        completed = len(workflow.get("stages") or [])
        error = workflow_result.get("error")
        component_state.update(workflow_result)
        component_state["target"] = deepcopy(target)
        component_state["last_action"] = action
        component_state["multi_component_workflow"] = deepcopy(dict(workflow))
        final_message = str(
            workflow_result.get("summary")
            or (
                "跨部件动态任务已完成。"
                if language != "en"
                else "The cross-component workflow is complete."
            )
        )
        if intermediate:
            stage_summaries = [
                str(item.get("result") or "")
                for item in intermediate
                if isinstance(item, Mapping) and item.get("result")
            ]
            if stage_summaries:
                final_message = "\n\n".join([final_message, *stage_summaries])
        return {
            "planning_mode": planning_mode,
            "current_agent": AgentNames.COORDINATOR,
            "target_agent": AgentNames.COORDINATOR,
            "intent": "simulate",
            "component_state": component_state,
            "component_workspaces": deepcopy(state.get("component_workspaces") or {}),
            "performance_targets": target,
            "task_results": deepcopy(state.get("task_results") or {}),
            "task_queue": list(workflow.get("task_queue") or normalized_tasks),
            "task_subtypes": dict(workflow.get("task_subtypes") or task_subtypes),
            "current_task_index": completed,
            "last_task": action,
            "run_id": workflow_result.get("run_id"),
            "error_message": str(error) if error else None,
            "collaboration_log": deepcopy(state.get("collaboration_log") or []),
            "_component_intermediate_results": intermediate,
            "final_result": final_message,
            "next_action": "to_end",
        }
    execution_plan = task_plan or [action]
    normalized_tasks, task_subtypes, _ = _normalized_component_tasks(
        execution_plan
    )
    state["component_id"] = component
    state["task_queue"] = normalized_tasks
    state["task_subtypes"] = task_subtypes
    state["current_task_index"] = 0
    state["current_agent"] = AgentNames.COORDINATOR
    state["target_agent"] = AgentNames.COORDINATOR
    if not state.get("_suppress_component_plan"):
        _announce_component_intent(component, execution_plan, language)
        _emit_component_task_plan_normalized(state, component, normalized_tasks)
        _announce_component_plan(
            component,
            action,
            text,
            component_state,
            task_plan=execution_plan,
            language=language,
            planning_mode=planning_mode,
        )
    if component == "turbine" and "simulate" in execution_plan and not confirmation_granted:
        selected = _select_turbine_scheme(text, component_state)
        if isinstance(selected, Mapping) and selected.get("error"):
            message = str(selected["error"])
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "error_message": message,
                "final_result": message,
                "next_action": "to_end",
            }
        inherited_boundaries = component_state.get("overall_simulation_boundaries")
        if isinstance(inherited_boundaries, Mapping) and all(
            inherited_boundaries.get(key) is not None
            for key in _TURBINE_BOUNDARY_FIELDS
        ):
            boundaries = {
                key: float(inherited_boundaries[key])
                for key in _TURBINE_BOUNDARY_FIELDS
            }
        else:
            try:
                boundaries = dict(
                    invoke_component_operation(
                        "turbine", "read_design_boundary_conditions"
                    )
                )
            except Exception as exc:
                message = f"无法读取涡轮设计点边界条件，已阻止仿真启动：{exc}"
                return {
                    "current_agent": AgentNames.SIMULATION_EXPERT,
                    "target_agent": AgentNames.SIMULATION_EXPERT,
                    "intent": "simulate",
                    "component_state": {**component_state, "target": target},
                    "task_queue": normalized_tasks,
                    "task_subtypes": task_subtypes,
                    "current_task_index": 0,
                    "last_task": "simulate",
                    "error_message": message,
                    "final_result": message,
                    "next_action": "to_end",
                }
        pending = {
            "task_plan": execution_plan,
            "target": deepcopy(target),
            "boundaries": boundaries,
            "controls": {
                "cores": _requested_solver_cores(text, default=40),
                "maximum_iterations": _requested_solver_iterations(
                    text, default=30
                ),
            },
            "request_text": text,
        }
        if full_access_mode:
            component_state["confirmed_simulation_boundaries"] = deepcopy(boundaries)
            component_state["confirmed_simulation_controls"] = deepcopy(
                pending["controls"]
            )
            component_state.pop("pending_simulation_confirmation", None)
            confirmation_granted = True
        else:
            component_state["pending_simulation_confirmation"] = pending
            question = _turbine_boundary_confirmation_message(
                target,
                boundaries,
                component_state,
                execution_plan,
                pending["controls"],
            )
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": True,
                "user_question": question,
                "pending_agent": AgentNames.SIMULATION_EXPERT,
                "final_result": None,
                "next_action": "to_end",
            }
    if component == "combustion" and "simulate" in execution_plan and not confirmation_granted:
        requested, error = _combustion_requested_candidates(text, component_state)
        if error:
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "error_message": error,
                "final_result": error,
                "next_action": "to_end",
            }
        conditions = _combustion_simulation_conditions(component_state, text)
        pending = {
            "task_plan": execution_plan,
            "target": deepcopy(target),
            "boundaries": conditions,
            "controls": {
                "iterations": int(conditions["iterations"]),
                "cores": int(conditions["cores"]),
            },
            "scheme_indices": [
                int(candidate.get("scheme_index", candidate.get("rank")) or 1)
                for candidate in requested
            ],
            "request_text": text,
        }
        if full_access_mode:
            component_state["confirmed_simulation_boundaries"] = deepcopy(conditions)
            component_state["confirmed_simulation_controls"] = deepcopy(
                pending["controls"]
            )
            component_state["confirmed_simulation_scheme_indices"] = list(
                pending["scheme_indices"]
            )
            component_state.pop("pending_simulation_confirmation", None)
            confirmation_granted = True
        else:
            component_state["pending_simulation_confirmation"] = pending
            question = _combustion_boundary_confirmation_message(
                target, conditions, component_state
            )
            return {
                "current_agent": AgentNames.SIMULATION_EXPERT,
                "target_agent": AgentNames.SIMULATION_EXPERT,
                "intent": "simulate",
                "component_state": {**component_state, "target": target},
                "task_queue": normalized_tasks,
                "task_subtypes": task_subtypes,
                "current_task_index": 0,
                "last_task": "simulate",
                "waiting_for_user": True,
                "user_question": question,
                "pending_agent": AgentNames.SIMULATION_EXPERT,
                "final_result": None,
                "next_action": "to_end",
            }
    task_results = deepcopy(state.get("task_results") or {})
    summaries: list[str] = []
    intermediate_results: list[dict[str, Any]] = []
    result: dict[str, Any] = {}
    completed_actions: list[str] = []
    last_agent = AgentNames.COORDINATOR
    for step_index, planned_action in enumerate(execution_plan, start=1):
        task_id = normalized_tasks[step_index - 1]
        task_type, subtype = _component_task_contract(planned_action)
        expert_agent = _component_agent_for_action(planned_action)
        last_agent = expert_agent
        state["current_task_index"] = step_index - 1
        state["current_agent"] = AgentNames.COORDINATOR
        state["target_agent"] = expert_agent
        dispatch_action = _component_collaboration_action(
            task_type,
            returning=False,
            language=language,
        )
        expose_internal_dispatch = not state.get("_suppress_component_plan") and not (
            component == "performance" and planned_action == "integrated"
        )
        if expose_internal_dispatch:
            log_collaboration(
                state,
                AgentNames.COORDINATOR,
                expert_agent,
                dispatch_action,
                {
                    "component_id": component,
                    "component_action": planned_action,
                    "task_id": task_id,
                    "task_type": task_type,
                    "subtype": subtype,
                },
            )
        if language == "en":
            dispatch_message = (
                f"Dispatching task {step_index}/{len(execution_plan)} to the "
                f"{_component_agent_label(component, planned_action, language)}: "
                f"{_component_action_label(component, planned_action, language)}"
            )
        else:
            dispatch_message = (
                f"正在分派任务 {step_index}/{len(execution_plan)} 给"
                f"{_component_agent_label(component, planned_action, language)}："
                f"{_component_action_label(component, planned_action, language)}"
            )
        if expose_internal_dispatch:
            _send_thinking(dispatch_message, "dispatch")
        state["current_agent"] = expert_agent
        try:
            step_result = _tool_request(
                component,
                planned_action,
                text,
                target,
                component_state,
                state,
                language=language,
            )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            step_result = {"error": str(exc)}
        result = dict(step_result)
        if not result.get("error"):
            component_state.pop("error", None)
        if planned_action in {"design", "optimize"}:
            component_state.pop("geometry_provenance", None)
            component_state.pop("visualization_path", None)
            component_state.pop("visualization_json_path", None)
            component_state.pop("geometry_readiness", None)
            if component != "performance":
                component_state.pop("_visualization_all_schemes", None)
                component_state.pop("visualization_all_schemes", None)
        if component == "turbine" and component_state.get("selected_scheme_index"):
            result.setdefault(
                "selected_scheme_index", component_state["selected_scheme_index"]
            )
        if component == "performance" and planned_action == "integrated":
            state_result = _completed_integrated_result_projection(result)
            task_results[planned_action] = deepcopy(state_result)
            component_state.update(state_result)
        else:
            task_results[planned_action] = result
            component_state.update(result)
        component_state["target"] = target
        component_state["last_action"] = planned_action
        if planned_action in {"design", "optimize"}:
            component_state.pop("cfd_performance", None)
            component_state.pop("simulation_run_id", None)
            if component == "combustion":
                component_state.pop("cfd_performance_by_scheme", None)
        if planned_action in {"simulate", "characteristic"}:
            confirmed_boundaries = component_state.pop(
                "confirmed_simulation_boundaries", None
            )
            if isinstance(confirmed_boundaries, Mapping):
                component_state["last_simulation_boundaries"] = deepcopy(
                    dict(confirmed_boundaries)
                )
            confirmed_controls = component_state.pop(
                "confirmed_simulation_controls", None
            )
            if isinstance(confirmed_controls, Mapping):
                component_state["last_simulation_controls"] = deepcopy(
                    dict(confirmed_controls)
                )
        run_id = result.get("run_id")
        if run_id:
            component_state["last_run_id"] = run_id
            if planned_action == "design":
                component_state["last_design_run_id"] = run_id
            if planned_action in {"simulate", "characteristic"}:
                component_state["simulation_run_id"] = run_id
                performance = result.get("performance")
                if isinstance(performance, Mapping):
                    component_state["cfd_performance"] = deepcopy(dict(performance))
        if component == "turbine":
            if planned_action == "design":
                component_state.setdefault("selected_scheme_index", 1)
            if planned_action in {"design", "evaluate", "optimize"}:
                predicted = result.get("predicted_performance") or result.get("performance")
                if isinstance(predicted, Mapping):
                    component_state["predicted_performance"] = deepcopy(dict(predicted))
        elif component == "combustion":
            if planned_action == "design":
                component_state.setdefault("selected_scheme_index", 1)
            if planned_action == "simulate":
                by_scheme = result.get("cfd_performance_by_scheme")
                if isinstance(by_scheme, Mapping):
                    existing = component_state.get("cfd_performance_by_scheme")
                    merged_performance = (
                        deepcopy(dict(existing))
                        if isinstance(existing, Mapping)
                        else {}
                    )
                    merged_performance.update(deepcopy(dict(by_scheme)))
                    component_state["cfd_performance_by_scheme"] = merged_performance
        if not result.get("error") and (
            planned_action == "visualize"
            or (component == "combustion" and planned_action == "design")
        ):
            provenance = _component_geometry_provenance(
                component,
                component_state,
                result,
                action=planned_action,
            )
            if provenance is not None:
                component_state["geometry_provenance"] = provenance
        completed_actions.append(planned_action)
        step_summary = _summary_message(
            component,
            planned_action,
            result,
            language=language,
        )
        summaries.append(step_summary)
        phase = _component_task_result_phase(result)
        intermediate_results.append(
            {
                "task": task_type,
                "task_id": task_id,
                "task_type": task_type,
                "subtype": subtype,
                "component_id": component,
                "component_action": planned_action,
                "result": step_summary,
                "phase": phase,
            }
        )
        workspace_update = _component_stage_workspace_update(
            state,
            component,
            component_state,
        )
        if len(execution_plan) > 1:
            _send_task_result(
                task=task_type,
                result=step_summary,
                task_index=step_index,
                total_tasks=len(execution_plan),
                image_path=(
                    result.get("visualization_path")
                    or result.get("result_image_path")
                    or result.get("plot_path")
                ),
                json_path=result.get("visualization_json_path"),
                phase=phase,
                task_id=task_id,
                task_type=task_type,
                subtype=subtype,
                run_id=result.get("run_id"),
                component_id=component,
                workspace_update=workspace_update,
            )
        state["current_task_index"] = step_index
        return_action = _component_collaboration_action(
            task_type,
            returning=True,
            language=language,
        )
        if expose_internal_dispatch:
            log_collaboration(
                state,
                expert_agent,
                AgentNames.COORDINATOR,
                return_action,
                {
                    "component_id": component,
                    "component_action": planned_action,
                    "task_id": task_id,
                    "task_type": task_type,
                    "subtype": subtype,
                    "phase": phase,
                    "run_id": result.get("run_id"),
                },
            )
        if result.get("error"):
            break

    action = completed_actions[-1] if completed_actions else action
    merged = dict(component_state)
    if component == "performance" and action in {"design", "integrated"}:
        merged["latest_overall_result_type"] = action
    intent = {
        "design": "design",
        "evaluate": "evaluate",
        "optimize": "optimize",
        "visualize": "visualize",
        "report": "evaluate",
        "status": "status",
        "stop": "stop",
        "simulate": "simulate",
        "postprocess": "simulate",
        "integrated": "simulate",
    }.get(action, "simulate")
    error = str(result.get("error")) if result.get("error") else None
    selected_scheme_index = (
        int(merged.get("selected_scheme_index") or 1)
        if component == "performance" and merged.get("candidates")
        else None
    )
    active_design_ref = None
    if selected_scheme_index is not None:
        design_run_id = merged.get("last_design_run_id") or merged.get("run_id")
        if design_run_id:
            active_design_ref = {
                "component_id": "performance",
                "run_id": design_run_id,
                "scheme_index": selected_scheme_index,
            }
    component_workspaces = deepcopy(state.get("component_workspaces") or {})
    if component == "performance":
        component_workspaces = _propagate_overall_requirements(state, merged)
    elif component in {"compressor", "combustion", "turbine"} and any(
        item in {"design", "optimize", "visualize"} for item in completed_actions
    ):
        component_workspaces = _invalidate_saved_whole_engine_geometry(
            component_workspaces
        )
    if len(execution_plan) > 1:
        completion = _component_workflow_completion_message(
            component,
            completed_actions,
            language=language,
            failed=bool(error),
        )
        final_message = "\n\n".join([completion, *summaries])
    else:
        final_message = summaries[0] if summaries else ""
    returned_task_queue = normalized_tasks
    returned_task_subtypes = task_subtypes
    returned_task_index = len(completed_actions)
    returned_intermediate_results = (
        deepcopy(intermediate_results) if len(execution_plan) > 1 else []
    )
    if component == "performance" and action == "integrated":
        pipeline_state = result.get("whole_engine_pipeline")
        if isinstance(pipeline_state, Mapping):
            pipeline_tasks = pipeline_state.get("stage_task_ids")
            if isinstance(pipeline_tasks, Mapping):
                returned_task_queue = [
                    str(pipeline_tasks[stage])
                    for stage in pipeline_state.get("stage_order") or []
                    if stage in pipeline_tasks
                ]
            pipeline_subtypes = pipeline_state.get("task_subtypes")
            if isinstance(pipeline_subtypes, Mapping):
                returned_task_subtypes = dict(pipeline_subtypes)
            pipeline_intermediate = pipeline_state.get("intermediate_results")
            if isinstance(pipeline_intermediate, list):
                returned_intermediate_results = deepcopy(pipeline_intermediate)
            returned_task_index = len(returned_task_queue)
    return {
        "planning_mode": planning_mode,
        "current_agent": last_agent,
        "target_agent": last_agent,
        "intent": intent,
        "component_state": merged,
        "component_workspaces": component_workspaces,
        "performance_targets": target,
        "design_params": merged.get("design_params"),
        "active_design_ref": active_design_ref,
        "selected_scheme_indices": (
            [selected_scheme_index] if selected_scheme_index is not None else []
        ),
        "evaluation_results": merged.get("performance") or merged.get("summary"),
        "performance_by_scheme": _project_performance_by_scheme(
            component,
            merged,
            state.get("performance_by_scheme")
            if isinstance(state.get("performance_by_scheme"), Mapping)
            else None,
        ),
        "visualization_path": merged.get("visualization_path")
        or merged.get("result_image_path"),
        "visualization_json_path": merged.get("visualization_json_path"),
        "_visualization_all_schemes": deepcopy(
            merged.get("_visualization_all_schemes")
            or merged.get("visualization_all_schemes")
        ),
        "task_results": task_results,
        "task_queue": returned_task_queue,
        "task_subtypes": returned_task_subtypes,
        "current_task_index": returned_task_index,
        "last_task": action,
        "run_id": merged.get("last_run_id"),
        "error_message": error,
        "collaboration_log": deepcopy(state.get("collaboration_log") or []),
        "_component_intermediate_results": returned_intermediate_results,
        "final_result": final_message,
        "next_action": "to_end",
    }


__all__ = [
    "component_entry_node",
    "component_expert_node",
    "component_requirement_node",
    "is_unified_chat_query",
    "resolve_component_intent",
    "route_from_component_entry",
    "unified_chat_expert_node",
]
