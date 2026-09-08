"""Conversational expert and versioned parameter-modification helpers."""

from collections.abc import Mapping
import hashlib
import json

from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage

from engine_agent.orchestration.adapters.langgraph.compressor.prompts import (
    get_lang_from_state,
    get_llm_language_instruction,
    get_msg,
)
from engine_agent.orchestration.adapters.langgraph.compressor.design_state import (
    update_design_ref_version,
)

from engine_agent.orchestration.adapters.langgraph.shared import callbacks
from engine_agent.orchestration.adapters.langgraph.shared.callbacks import (
    _send_stream_end,
    _send_stream_start,
    _send_stream_token,
)
from engine_agent.orchestration.adapters.langgraph.compressor.planning import (
    BLADE_22D_PARAMS,
    BLADE_22D_PARAMS_ORDER,
    _handle_next_task,
    clear_followup_state,
    create_llm,
    extract_json_from_text,
    get_available_scheme_count,
    get_current_task_context,
    is_followup_response,
    normalize_characteristic_parameters,
    parse_characteristic_parameters,
    store_task_result,
    track_llm_call,
    track_llm_stream,
    trigger_followup_question,
)
from engine_agent.agents.session import get_memory
from engine_agent.agents.session.context_builder import ContextPurpose
from engine_agent.agents.session.context_compression import (
    ContextCompressionError,
    compress_after_context_length,
    compress_if_needed,
    default_context_compression_service,
)
from engine_agent.agents.session.context_projection import build_memory_context
from engine_agent.orchestration.parsing.pending import (
    format_pending_confirmation,
    infer_legacy_pending_actions,
    normalize_pending_action,
)
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    EdgeConditions,
    MultiAgentState,
    log_collaboration,
    validate_agent_params_22d as validate_params_22d,
)
from engine_agent.tooling.adapters.agent_execution import (
    current_tool_execution,
    invoke_component_operation,
)

import math
import re

_EXECUTION_CLAIM_PATTERN = re.compile(
    r"(?:"
    r"(?:我|我们|系统)?(?:已经|已|正在|现已|现在|立即)(?:为您|替您)?(?:开始)?"
    r"(?:启动|运行|执行|创建|提交|进行)"
    r"|(?:已经|已|正在|现已)(?:开始)?(?:CFD|结构|强度|仿真|模拟|优化|PSO|评估|设计|可视化|特性线|特性图)"
    r"|(?:CFD|结构|强度|仿真|模拟|优化|PSO|评估|设计|可视化|特性线|特性图|性能映射|求解器?)"
    r"(?:任务|仿真|分析)?"
    r"(?:已经|已|正在)(?:启动|运行|执行|创建|提交|开始)"
    r"|\b(?:i(?:'ve| have)?|we(?:'ve| have)?|the system has)\s+"
    r"(?:started|launched|submitted|created)\b"
    r"|\b(?:simulation|analysis|optimization|solver|job|run)\s+"
    r"(?:is|has)\s+(?:now\s+)?(?:running|started|launched|submitted)\b"
    r"|\b(?:starting|launching|submitting)\s+(?:the\s+)?"
    r"(?:simulation|analysis|optimization|solver|job|run)\b"
    r")",
    re.IGNORECASE,
)

_GENERIC_SIMULATION_CLAIM_PATTERN = re.compile(
    r"(?:仿真|模拟|求解器?|\bsimulation\b|\bsolver\b)",
    re.IGNORECASE,
)
_GENERIC_ENGINEERING_CLAIM_PATTERN = re.compile(
    r"(?:工程运行|工程任务|\bengineering\s+(?:run|job)\b)",
    re.IGNORECASE,
)
_GENERIC_SIMULATION_KIND = "__simulation__"
_GENERIC_ENGINEERING_KIND = "__engineering__"
_SIMULATION_RUN_KINDS = {"cfd", "structural", "characteristic"}


def _claimed_run_kinds(text: str) -> set[str] | None:
    if _EXECUTION_CLAIM_PATTERN.search(text) is None:
        return None
    lowered = text.lower()
    kinds: set[str] = set()
    if "cfd" in lowered or "流场" in text or "气动仿真" in text:
        kinds.add("cfd")
    if "结构" in text or "强度" in text or "structural" in lowered or "stress" in lowered:
        kinds.add("structural")
    if "pso" in lowered or "优化" in text or "optimiz" in lowered:
        kinds.add("optimization")
    if "评估" in text or "evaluate" in lowered or "evaluation" in lowered:
        kinds.add("evaluation")
    if "可视化" in text or "visualiz" in lowered:
        kinds.add("visualization")
    if "设计" in text or "design" in lowered:
        kinds.add("design")
    if (
        any(token in text for token in ("特性线", "特性图", "多转速", "性能映射", "工况映射"))
        or "characteristic" in lowered
        or "performance map" in lowered
    ):
        kinds.add("characteristic")
    if kinds:
        return kinds
    if _GENERIC_SIMULATION_CLAIM_PATTERN.search(text):
        return {_GENERIC_SIMULATION_KIND}
    if _GENERIC_ENGINEERING_CLAIM_PATTERN.search(text):
        return {_GENERIC_ENGINEERING_KIND}
    return None


def _normalise_run_kind(value: object) -> str:
    kind = str(value or "").strip().lower()
    for prefix in (
        "visualization",
        "optimization",
        "evaluation",
        "characteristic",
        "structural",
        "geomturbo",
        "cfd",
        "design",
    ):
        if kind.startswith(prefix):
            return "visualization" if prefix == "visualization" else prefix
    return kind


def _current_turn_runs(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    execution = current_tool_execution()
    if execution is None:
        return []
    run_manager = execution.context.metadata.get("run_manager")
    repository = getattr(run_manager, "repository", None)
    list_runs = getattr(repository, "list_runs", None)
    session_id = state.get("session_id")
    if not callable(list_runs) or not isinstance(session_id, str):
        return []
    try:
        records = list_runs(session_id=session_id)
    except Exception as exc:
        print(f"[ChatExpert] 查询本轮工程运行失败: {type(exc).__name__}")
        return []
    turn_id = state.get("turn_id")
    return [
        record
        for record in records
        if isinstance(record, Mapping) and record.get("turn_id") == turn_id
    ]


def _task_run_kinds(task_type: object, subtype: object = None) -> set[str]:
    task = str(task_type or "").split("_", 1)[0].lower()
    resolved_subtype = str(subtype or "").lower()
    if task == "simulate":
        if resolved_subtype in {"cfd", "structural", "characteristic"}:
            return {resolved_subtype}
        return {"cfd", "structural", "characteristic"}
    return {
        "design": {"design"},
        "evaluate": {"evaluation"},
        "visualize": {"visualization"},
        "optimize": {"optimization"},
    }.get(task, set())


def _dispatch_run_kinds(state: Mapping[str, Any]) -> set[str]:
    dispatches = state.get("_task_dispatches") or state.get("task_dispatches") or []
    if not isinstance(dispatches, list):
        return set()
    kinds: set[str] = set()
    for dispatch in dispatches:
        if not isinstance(dispatch, Mapping):
            continue
        task_type = dispatch.get("task_type") or dispatch.get("task_id")
        kinds.update(_task_run_kinds(task_type, dispatch.get("subtype")))
    return kinds


def _latest_assistant_text(memory: Any) -> str:
    try:
        history = memory.snapshot().get("conversation_history", ())
    except Exception:
        return ""
    for item in reversed(history):
        if isinstance(item, Mapping) and item.get("role") == "assistant":
            content = item.get("content")
            return content if isinstance(content, str) else ""
    return ""


def _execution_evidence_matches(required: set[str], available: set[str]) -> bool:
    if not required:
        return False
    if required == {_GENERIC_SIMULATION_KIND}:
        return bool(_SIMULATION_RUN_KINDS.intersection(available))
    if required == {_GENERIC_ENGINEERING_KIND}:
        return bool(available)
    return required.issubset(available)


def _guard_execution_claim(
    response: str,
    state: MultiAgentState,
    memory: Any,
    *,
    run_records: list[Mapping[str, Any]] | None = None,
) -> str:
    """Prevent a streamed answer from claiming engineering work without evidence."""

    claimed_kinds = _claimed_run_kinds(response)
    if claimed_kinds is None:
        return response

    records = _current_turn_runs(state) if run_records is None else run_records
    run_kinds = {
        _normalise_run_kind(record.get("kind"))
        for record in records
        if isinstance(record, Mapping) and record.get("kind")
    }
    if _execution_evidence_matches(claimed_kinds, run_kinds):
        return response

    dispatch_kinds = _dispatch_run_kinds(state)
    dispatched = _execution_evidence_matches(claimed_kinds, dispatch_kinds)
    digest = hashlib.sha256(response.encode("utf-8", errors="replace")).hexdigest()[:16]
    print(
        "[EngineAgentEvent] "
        + json.dumps(
            {
                "event": "execution_claim_without_run",
                "level": "warning" if dispatched else "error",
                "turn_id": state.get("turn_id"),
                "claimed_kinds": sorted(claimed_kinds),
                "dispatch_count": len(state.get("_task_dispatches") or []),
                "run_count": len(records),
                "response_length": len(response),
                "response_sha256": digest,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    if dispatched:
        return (
            "任务已完成分派，但本轮尚未创建对应的工程 run，因此不能宣称求解已启动。"
            "我会在创建 run 后再报告真实运行状态。"
        )

    if state.get("_unified_chat_query"):
        state["pending_action"] = None
        state["waiting_for_user"] = False
        state["pending_agent"] = None
        state["user_question"] = None
        return (
            "本轮是只读查询，没有分派工程任务，也没有启动设计、几何可视化或仿真。"
            "如需执行，请明确说明部件、操作和方案数量。"
        )

    action = normalize_pending_action(state.get("pending_action"))
    inference: Mapping[str, Any] | None = None
    if action is None:
        inference = infer_legacy_pending_actions(
            _latest_assistant_text(memory),
            source_turn_id=state.get("turn_id"),
            require_confirmation=True,
        )
        if inference.get("status") == "unique":
            action = inference["actions"][0]
    if action is None:
        inference = infer_legacy_pending_actions(
            f"{state.get('user_input', '')}\n{response}",
            source_turn_id=state.get("turn_id"),
            require_confirmation=False,
        )
        if inference.get("status") == "unique":
            action = inference["actions"][0]

    if action is not None:
        state["pending_action"] = action
        state["waiting_for_user"] = True
        state["pending_agent"] = AgentNames.COORDINATOR
        question = format_pending_confirmation(
            action,
            language="en" if state.get("language") == "en" else "zh",
        )
        state["user_question"] = question
        return question
    if inference is not None and inference.get("status") == "ambiguous":
        state["waiting_for_user"] = True
        state["pending_agent"] = AgentNames.COORDINATOR
        question = (
            "检测到多个可能执行项，但本轮没有任何任务分派或工程 run。"
            "请明确要执行哪一项（例如 CFD 仿真或结构强度校核）。"
        )
        state["user_question"] = question
        return question
    return "本轮尚未调度任务或创建工程 run，未实际启动执行。请明确指定要执行的任务。"


def _analyze_user_intent_with_llm(state: MultiAgentState, user_input: str, memory) -> dict:
    """
    使用LLM分析用户意图（增强版）

    支持识别以下类型的意图：
    1. 叶片几何参数修改（22维参数）
    2. 仿真配置参数修改（CFD/结构强度/特性计算）
    3. 性能目标修改
    4. 后续任务规划（如"修改后重新仿真"）

    Args:
        state: 当前状态
        user_input: 用户输入
        memory: 对话记忆实例

    Returns:
        {
            "intent_type": "blade_param_modify" | "simulation_config_modify" |
                          "performance_target_modify" | "query" | "chat" | None,
            "modify_details": {...},
            "follow_up_tasks": ["task1", "task2", ...],  # 后续任务
            "reason": "判断理由"
        }
    """
    design_params = state.get("design_params", {})
    available_count = get_available_scheme_count(design_params) if design_params else 0

    # 获取仿真配置信息
    sim_config = memory.get_simulation_config() if hasattr(memory, "get_simulation_config") else {}
    active_task_id = memory.get_active_task_id() if hasattr(memory, "get_active_task_id") else None

    llm = create_llm(temperature=0.1)

    analysis_prompt = f"""你是一个离心压气机设计系统的智能助手。系统当前有 {available_count} 个设计方案，每个方案包含22个正式参数。

用户说："{user_input}"

请仔细理解用户的**真实意图**。关键是区分用户是在"询问/请求建议"还是"下达修改指令"。

# 意图类型

1. **请求分析或建议** (analysis_request)
   用户希望你分析数据并给出建议，而不是执行具体操作。

   典型表达：
   - "你觉得应该修改什么参数"
   - "哪些参数对效率影响最大"
   - "怎样才能提升性能"
   - "给我一些优化建议"

   特点：用户在**提问**，期望你的分析和建议，没有给出具体的新数值。

2. **修改叶片参数** (blade_param_modify)
   用户明确指示修改参数，并给出了**具体的新数值**。

   典型表达：
   - "把方案1的 span=0.angle_in_metal 改成 -43.2"
   - "将方案1的 span=1.thickness.max_thickness 设为 0.62"

   特点：必须同时有**参数名**和**具体新数值**，这是执行指令而非询问。

3. **修改仿真配置** (simulation_config_modify)
   修改CFD、结构强度或特性计算的参数，并给出具体值。

4. **查询当前状态** (query)
   询问当前参数值、系统状态或历史记录。
   如："方案1的 span=0.angle_in_metal 是多少"

5. **普通对话** (chat)
   闲聊、讨论结果、解释概念等。

# 判断要点

- 如果用户用疑问句式（"什么"、"哪些"、"怎么"、"你觉得"）询问建议 → analysis_request
- 如果用户用祈使句式并给出具体数值（"改成X"、"设为Y"）→ 对应的modify类型
- 没有具体数值的"修改"相关表达，通常是在询问建议，不是执行指令
- **转速、密度、杨氏模量、泊松比**属于结构强度仿真参数 → simulation_config_modify + config_type="structural"
- **出口压力**属于CFD仿真参数 → simulation_config_modify + config_type="cfd"
- **特性线/特性图语境中的转速比例、设计转速、初始背压、背压步长/边界、迭代次数、二分精度和绘图开关**属于特性配置 → simulation_config_modify + config_type="characteristic"
- “将特性图转速设置为70%、80%、90%、100%”应返回 characteristic，speed_fractions=[0.7,0.8,0.9,1.0]，mode="map"

# 返回格式（JSON）

根据不同的意图类型，modify_details 的格式不同：

{{
    "intent_type": "意图类型",
    "modify_details": {{
        // === 当 intent_type = "blade_param_modify" 时 ===
        "per_scheme_modifications": [
            {{"scheme_index": 方案号, "modifications": [{{"param_name": "参数名", "new_value": 数值}}]}}
        ],

        // === 当 intent_type = "simulation_config_modify" 时 ===
        "config_type": "structural、cfd 或 characteristic",
        "param_updates": {{
            "转速": 10000  // 或 "出口压力": 101325，键名要用中文或英文原名
        }},

        // === 当 intent_type = "performance_target_modify" 时 ===
        "target_updates": {{
            "流量": 15.0,
            "效率": 0.86,
            "压比": 1.70
        }}
    }},
    "analysis_context": {{
        // 仅当 intent_type 是 analysis_request 时填写
        "topic": "用户关心的主题",
        "target_schemes": [相关方案号],
        "focus": "用户关注的重点（如效率、强度等）"
    }},
    "follow_up_tasks": [],
    "reason": "你的判断理由"
}}"""

    try:
        response = track_llm_call(
            llm, [HumanMessage(content=analysis_prompt)], "chat_expert", "user_intent_analysis"
        )
        result = extract_json_from_text(response.content)

        if result:
            print(f"[ChatExpert] LLM意图分析结果: intent_type={result.get('intent_type')}")
            return result
        else:
            print(f"[ChatExpert] LLM意图分析未返回有效JSON")
            return {"intent_type": "chat", "reason": "无法解析LLM响应"}

    except Exception as e:
        print(f"[ChatExpert] 意图分析失败: {e}")
        return {"intent_type": "chat", "reason": str(e)}


def _check_and_handle_param_modification(state: MultiAgentState, user_input: str, memory) -> tuple:
    """
    检测用户输入是否是参数修改请求，如果是则执行修改（增强版）

    支持：
    1. 叶片几何参数修改
    2. 仿真配置参数修改
    3. 识别后续任务需求

    Args:
        state: 当前状态
        user_input: 用户输入
        memory: 对话记忆实例

    Returns:
        (is_modify_task: bool, result: dict)
    """
    # 检测关键词（快速预筛选）
    modify_keywords = [
        "调整",
        "修改",
        "改成",
        "改为",
        "设为",
        "设置为",
        "变成",
        "变为",
        "换成",
        "更改",
        "把.*改",
        "将.*调",
        "设置",
        "配置",
    ]

    # 检查是否包含修改关键词
    has_modify_intent = any(kw in user_input or re.search(kw, user_input) for kw in modify_keywords)

    if not has_modify_intent:
        return False, {}

    lowered = user_input.lower()
    if any(
        token in lowered
        for token in (
            "特性线",
            "特性图",
            "多转速",
            "性能映射",
            "characteristic",
            "performance map",
        )
    ):
        try:
            characteristic_updates = parse_characteristic_parameters(user_input)
        except ValueError as exc:
            return True, {"success": False, "message": f"特性配置无效：{exc}"}
        if characteristic_updates:
            return _execute_simulation_config_modification(
                state,
                "characteristic",
                characteristic_updates,
                memory,
            )

    print(f"[ChatExpert] 检测到可能的参数修改意图，使用LLM进一步分析...")

    # 使用增强的LLM意图分析
    intent_result = _analyze_user_intent_with_llm(state, user_input, memory)
    intent_type = intent_result.get("intent_type")

    # ==================== 处理分析/建议请求 ====================
    if intent_type == "analysis_request":
        # 用户在询问建议，不是执行修改
        # 返回 False 让普通对话流程处理，但传递分析上下文
        print(f"[ChatExpert] 识别为分析/建议请求，交由对话流程处理")
        analysis_context = intent_result.get("analysis_context", {})
        return False, {"is_analysis_request": True, "context": analysis_context}

    # ==================== 处理叶片参数修改 ====================
    if intent_type == "blade_param_modify":
        # 叶片几何参数修改
        design_params = state.get("design_params", {})
        if not design_params or not design_params.get("designs"):
            return False, {"success": False, "message": "当前没有可修改的设计方案"}

        available_count = get_available_scheme_count(design_params)
        modify_details = intent_result.get("modify_details", {})
        follow_up_tasks = intent_result.get("follow_up_tasks", [])

        # 支持新格式：per_scheme_modifications（每个方案独立的修改）
        per_scheme_mods = modify_details.get("per_scheme_modifications", [])

        # ==================== 后验检查：是否有实际的修改内容 ====================
        has_actual_modifications = False
        if per_scheme_mods:
            for mod in per_scheme_mods:
                modifications = mod.get("modifications", [])
                # 检查是否有带具体数值的修改
                if modifications and any(m.get("new_value") is not None for m in modifications):
                    has_actual_modifications = True
                    break

        if not has_actual_modifications:
            # LLM返回了blade_param_modify但没有具体参数值
            # 这可能是误判，实际上用户是在询问建议
            print(f"[ChatExpert] blade_param_modify 没有具体参数值，回退为普通对话")
            return False, {"is_analysis_request": True, "context": {"topic": "参数修改建议"}}

        if per_scheme_mods:
            # 新格式：每个方案有独立的修改列表
            print(f"[ChatExpert] 使用新格式解析，共 {len(per_scheme_mods)} 个方案修改")
            return _execute_per_scheme_modifications(
                state, per_scheme_mods, memory, available_count, follow_up_tasks
            )
        else:
            # 兼容旧格式：所有方案共用同一组修改
            scheme_indices = modify_details.get("scheme_indices", [])
            param_modifications = modify_details.get("param_modifications", [])

            if not scheme_indices or not param_modifications:
                # 没有具体修改内容，转为普通对话
                print(f"[ChatExpert] 旧格式无具体修改内容，回退为普通对话")
                return False, {"is_analysis_request": True, "context": {"topic": "参数修改建议"}}

            return _execute_param_modification_versioned(
                state, scheme_indices, param_modifications, memory, available_count, follow_up_tasks
            )

    # ==================== 处理仿真配置修改 ====================
    elif intent_type == "simulation_config_modify":
        # 仿真配置参数修改
        modify_details = intent_result.get("modify_details", {})
        config_type = modify_details.get("config_type", "cfd")
        param_updates = modify_details.get("param_updates", {})

        if param_updates:
            return _execute_simulation_config_modification(
                state, config_type, param_updates, memory
            )
        else:
            # 没有具体参数，转为普通对话
            return False, {"is_analysis_request": True, "context": {"topic": "仿真配置建议"}}

    # ==================== 处理性能目标修改 ====================
    elif intent_type == "performance_target_modify":
        # 性能目标修改 - 这可能需要重新设计，所以返回提示
        return True, {
            "success": True,
            "message": "如果您想修改性能目标，建议启动新的设计任务。您可以告诉我新的目标值，我会为您生成新的设计方案。",
            "needs_new_design": True,
        }

    # 其他情况（query/chat）不是修改任务。该返回必须位于上方分支之外，
    # 否则 query/chat 会隐式返回 None，调用方解包时抛出 TypeError。
    return False, {}


def _execute_simulation_config_modification(
    state: MultiAgentState, config_type: str, param_updates: dict, memory
) -> tuple:
    """
    执行仿真配置参数修改

    Args:
        state: 当前状态
        config_type: "cfd"、"structural" 或 "characteristic"
        param_updates: 参数更新字典
        memory: 对话记忆实例

    Returns:
        (True, result_dict)
    """
    print(f"[ChatExpert] 执行仿真配置修改: {config_type}, {param_updates}")

    config_type = {
        "特性": "characteristic",
        "特性线": "characteristic",
        "特性图": "characteristic",
        "characteristic_line": "characteristic",
        "structure": "structural",
    }.get(str(config_type).strip().lower(), str(config_type).strip().lower())

    allowed_by_type = {
        "cfd": {"outlet_pressure", "partitions", "max_iterations"},
        "structural": {"rotation_speed", "density", "youngs_modulus", "poisson_ratio"},
        "characteristic": {
            "mode",
            "speed_fractions",
            "design_speed_rpm",
            "initial_back_pressure",
            "pressure_step",
            "min_choke_pressure",
            "max_stall_pressure",
            "max_iterations",
            "binary_search_tolerance",
            "generate_plots",
        },
    }
    value_ranges = {
        "outlet_pressure": (0.0, 1.0e7),
        "partitions": (1, 256),
        "max_iterations": (1, 1_000_000),
        "rotation_speed": (0.0, 2.0e5),
        "density": (1.0, 3.0e4),
        "youngs_modulus": (1.0e6, 1.0e13),
        "poisson_ratio": (-0.999, 0.499),
    }
    if config_type not in allowed_by_type:
        return True, {"success": False, "message": f"不支持的仿真配置类型: {config_type}"}

    # 参数名称映射
    param_name_mapping = {
        # CFD参数
        "出口压力": "outlet_pressure",
        "outlet_pressure": "outlet_pressure",
        "并行核数": "partitions",
        "核数": "partitions",
        "partitions": "partitions",
        "仿真轮数": "max_iterations",
        "求解轮数": "max_iterations",
        "迭代轮数": "max_iterations",
        "迭代次数": "max_iterations",
        # 结构强度参数
        "转速": "rotation_speed",
        "rotation_speed": "rotation_speed",
        "密度": "density",
        "材料密度": "density",
        "杨氏模量": "youngs_modulus",
        "youngs_modulus": "youngs_modulus",
        "泊松比": "poisson_ratio",
        "poisson_ratio": "poisson_ratio",
        # 特性线/特性图参数
        "模式": "mode",
        "计算模式": "mode",
        "mode": "mode",
        "转速比例": "speed_fractions",
        "转速百分比": "speed_fractions",
        "转速集合": "speed_fractions",
        "speed_fractions": "speed_fractions",
        "设计转速": "design_speed_rpm",
        "design_speed_rpm": "design_speed_rpm",
        "design_angular_velocity": "design_speed_rpm",
        "初始背压": "initial_back_pressure",
        "起始背压": "initial_back_pressure",
        "initial_back_pressure": "initial_back_pressure",
        "initial_pressure": "initial_back_pressure",
        "背压步长": "pressure_step",
        "压力步长": "pressure_step",
        "pressure_step": "pressure_step",
        "堵塞压力下界": "min_choke_pressure",
        "背压下界": "min_choke_pressure",
        "min_choke_pressure": "min_choke_pressure",
        "失速压力上界": "max_stall_pressure",
        "背压上界": "max_stall_pressure",
        "max_stall_pressure": "max_stall_pressure",
        "最大迭代次数": "max_iterations",
        "max_iterations": "max_iterations",
        "二分精度": "binary_search_tolerance",
        "二分容差": "binary_search_tolerance",
        "binary_search_tolerance": "binary_search_tolerance",
        "生成图": "generate_plots",
        "绘图": "generate_plots",
        "generate_plots": "generate_plots",
    }

    # 转换参数名
    mapped_updates = {}
    for name, value in param_updates.items():
        normalized_name = param_name_mapping.get(name, name)
        if normalized_name not in allowed_by_type[config_type]:
            return True, {
                "success": False,
                "message": f"{config_type} 不支持参数: {name}",
            }
        mapped_updates[normalized_name] = value

    if config_type == "characteristic":
        try:
            current_config = (
                memory.get_simulation_config("characteristic")
                if hasattr(memory, "get_simulation_config")
                else {}
            )
            validated_config = normalize_characteristic_parameters(
                mapped_updates,
                base=current_config,
            )
            normalized_updates = {key: validated_config[key] for key in mapped_updates}
        except ValueError as exc:
            return True, {
                "success": False,
                "message": f"特性配置无效：{exc}",
            }
    else:
        normalized_updates = {}
        for name, value in mapped_updates.items():
            try:
                normalized_value = float(value)
            except (TypeError, ValueError):
                return True, {"success": False, "message": f"参数 {name} 必须是数值"}
            lower, upper = value_ranges[name]
            if not math.isfinite(normalized_value) or not lower <= normalized_value <= upper:
                return True, {
                    "success": False,
                    "message": f"参数 {name} 必须位于 [{lower:g}, {upper:g}] 范围内",
                }
            normalized_updates[name] = (
                int(normalized_value)
                if name in {"partitions", "max_iterations"}
                else normalized_value
            )

    # 更新记忆中的配置
    if hasattr(memory, "update_simulation_config"):
        result = memory.update_simulation_config(config_type, normalized_updates)
    else:
        result = {"success": False, "updated_params": []}

    # 构建响应消息
    config_name = {
        "cfd": "CFD仿真",
        "structural": "结构强度分析",
        "characteristic": "特性计算",
    }[config_type]

    if result.get("updated_params"):
        message = f"✅ **{config_name}配置已更新！**\n\n"
        for update in result["updated_params"]:
            message += f"- {update['param']}: `{update['old']}` → `{update['new']}`\n"
        message += f"\n💡 新配置将在下次{config_name}时生效。"
    else:
        message = f"❌ 未能更新{config_name}配置。请检查参数名称是否正确。"

    return True, {"success": result.get("success", False), "message": message}


def _execute_per_scheme_modifications(
    state: MultiAgentState,
    per_scheme_mods: list,
    memory,
    available_count: int,
    follow_up_tasks: list = None,
) -> tuple:
    """
    执行每个方案独立的参数修改

    Args:
        state: 当前状态
        per_scheme_mods: 每个方案的修改列表，格式如下：
            [
                {"scheme_index": 1, "modifications": [{"param_name": "xxx", "new_value": 123}]},
                {"scheme_index": 2, "modifications": [{"param_name": "yyy", "new_value": 456}]}
            ]
        memory: 对话记忆实例
        available_count: 可用方案数量
        follow_up_tasks: 后续任务列表

    Returns:
        (True, result_dict)
    """
    all_results = []

    for scheme_mod in per_scheme_mods:
        scheme_index = scheme_mod.get("scheme_index")
        modifications = scheme_mod.get("modifications", [])

        if not scheme_index or not modifications:
            continue

        if scheme_index < 1 or scheme_index > available_count:
            all_results.append(
                {
                    "scheme_index": scheme_index,
                    "success": False,
                    "message": f"方案{scheme_index}不存在",
                }
            )
            continue

        # 对单个方案执行修改
        success, result = _execute_param_modification_versioned(
            state,
            [scheme_index],
            modifications,
            memory,
            available_count,
            follow_up_tasks=None,  # 后续任务在最后统一处理
        )

        all_results.append(
            {
                "scheme_index": scheme_index,
                "success": result.get("success", False),
                "message": result.get("message", ""),
                "changes": result.get("changes", []),
            }
        )

    # 构建汇总消息
    success_count = sum(1 for r in all_results if r.get("success"))
    total_count = len(all_results)

    # 支持 i18n
    lang = get_lang_from_state(state)
    if success_count == total_count:
        title = (
            "✅ **Parameter Modification Complete!**\n"
            if lang == "en"
            else "✅ **参数修改完成！**\n"
        )
        message_parts = [title]
        for r in all_results:
            changes_str = ", ".join(r.get("changes", []))
            scheme_label = (
                f"Scheme {r['scheme_index']}" if lang == "en" else f"方案{r['scheme_index']}"
            )
            updated = "updated" if lang == "en" else "已更新"
            message_parts.append(f"- {scheme_label}: {changes_str or updated}")
        message = "\n".join(message_parts)
    else:
        result_label = "Parameter Modification Result" if lang == "en" else "参数修改结果"
        success_label = "succeeded" if lang == "en" else "成功"
        message_parts = [
            f"{'⚠️' if success_count > 0 else '❌'} **{result_label}** ({success_count}/{total_count} {success_label})\n"
        ]
        for r in all_results:
            scheme_label = (
                f"Scheme {r['scheme_index']}" if lang == "en" else f"方案{r['scheme_index']}"
            )
            if r.get("success"):
                message_parts.append(f"- {scheme_label}: ✅ {', '.join(r.get('changes', []))}")
            else:
                failed = "failed" if lang == "en" else "失败"
                message_parts.append(f"- {scheme_label}: ❌ {r.get('message', failed)}")
        message = "\n".join(message_parts)

    # 处理后续任务
    if follow_up_tasks and success_count > 0:
        followup_label = "Follow-up tasks detected:" if lang == "en" else "检测到后续任务需求："
        message += f"\n\n📋 {followup_label} {', '.join(follow_up_tasks)}"
        # 设置后续任务队列
        state["pending_follow_up_tasks"] = follow_up_tasks
        state["modified_schemes"] = [r["scheme_index"] for r in all_results if r.get("success")]

    return True, {"success": success_count > 0, "message": message}


def _execute_param_modification_versioned(
    state: MultiAgentState,
    scheme_indices: list,
    param_modifications: list,
    memory,
    available_count: int,
    follow_up_tasks: list = None,
) -> tuple:
    """Modify native centrifugal parameters and create immutable design versions."""

    lang = get_lang_from_state(state)
    design_params = state.get("design_params") or {}
    designs = design_params.get("designs")
    if not isinstance(designs, list):
        return True, {
            "success": False,
            "message": "旧轴流设计记录不受支持，请重新生成离心压气机方案。",
            "modifications": [],
        }

    def canonical_name(raw_name: Any) -> str | None:
        requested = str(raw_name or "").strip()
        if not requested:
            return None
        folded = requested.casefold().replace(" ", "")
        for name, metadata in BLADE_22D_PARAMS.items():
            candidates = (name, *(metadata.get("aliases") or ()))
            if any(
                str(candidate).casefold().replace(" ", "") == folded for candidate in candidates
            ):
                return name
        return None

    task_id = (
        memory.get_active_task_id() if hasattr(memory, "get_active_task_id") else None
    ) or design_params.get("task_id")
    all_modifications: list[dict[str, Any]] = []
    version_updates: list[dict[str, Any]] = []
    errors: list[str] = []

    for scheme_idx in scheme_indices:
        if not isinstance(scheme_idx, int) or not 1 <= scheme_idx <= min(
            available_count, len(designs)
        ):
            errors.append(f"方案{scheme_idx}不存在（当前共有{len(designs)}个方案）")
            continue
        entry = designs[scheme_idx - 1]
        if not isinstance(entry, dict):
            errors.append(f"方案{scheme_idx}数据无效")
            continue

        by_name = entry.get("params_by_name")
        if isinstance(by_name, Mapping):
            candidate = dict(by_name)
        else:
            raw_values = entry.get("params_22d")
            if not isinstance(raw_values, (list, tuple)) or len(raw_values) != 22:
                errors.append(f"方案{scheme_idx}缺少 params_22d")
                continue
            candidate = dict(zip(BLADE_22D_PARAMS_ORDER, raw_values, strict=True))

        try:
            validate_params_22d(candidate)
        except (TypeError, ValueError) as exc:
            errors.append(f"方案{scheme_idx}的22维参数无效: {exc}")
            continue

        scheme_changes: list[dict[str, Any]] = []
        for modification in param_modifications:
            name = canonical_name(modification.get("param_name"))
            if name is None:
                errors.append(
                    f"方案{scheme_idx}中未找到离心参数" f"'{modification.get('param_name', '')}'"
                )
                continue
            raw_value = modification.get("new_value")
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                errors.append(f"参数{name}的新值必须是数值")
                continue
            minimum, maximum = BLADE_22D_PARAMS[name]["range"]
            if not math.isfinite(value) or not minimum <= value <= maximum:
                errors.append(f"参数{name}={value!r}超出范围[{minimum:g}, {maximum:g}]")
                continue
            previous = float(candidate[name])
            candidate[name] = value
            scheme_changes.append(
                {
                    "param": name,
                    "full_key": name,
                    "old_value": previous,
                    "new_value": value,
                }
            )

        if not scheme_changes:
            continue
        try:
            values = validate_params_22d(candidate)
            if not task_id:
                raise RuntimeError("缺少设计任务ID，无法创建新版本")
            current_version = (
                int(memory.get_current_scheme_version(task_id, scheme_idx))
                if hasattr(memory, "get_current_scheme_version")
                else 1
            )
            new_version = current_version + 1
            invoke_component_operation(
                "compressor",
                "write_versioned_scheme_csv",
                task_id,
                scheme_idx,
                new_version,
                values,
            )
            reference = invoke_component_operation(
                "compressor",
                "describe_design_version",
                task_id,
                scheme_idx,
                new_version,
            )
            if hasattr(memory, "record_scheme_version"):
                recorded_version = memory.record_scheme_version(
                    task_id,
                    scheme_idx,
                    new_version,
                    reference["artifact_id"],
                    "; ".join(
                        f"{item['param']}: " f"{item['old_value']:.8g}->{item['new_value']:.8g}"
                        for item in scheme_changes
                    ),
                    source="user_modification",
                    params=candidate,
                )
                if int(recorded_version) != new_version:
                    raise RuntimeError(
                        f"版本登记不一致：期望v{new_version}，实际v{recorded_version}"
                    )

            entry["params_22d"] = values
            entry["params_by_name"] = dict(candidate)
            entry.pop("predicted_performance", None)
            entry.pop("feasible", None)
            entry["needs_evaluation"] = True
            update_design_ref_version(state, task_id, scheme_idx, new_version)
            state.setdefault("performance_by_scheme", {}).pop(str(scheme_idx), None)
            state["performance_by_scheme"].pop(scheme_idx, None)

            all_modifications.append({"scheme_idx": scheme_idx, "modifications": scheme_changes})
            version_updates.append(
                {
                    "scheme_idx": scheme_idx,
                    "old_version": current_version,
                    "new_version": new_version,
                    "artifact_id": reference["artifact_id"],
                }
            )
            callback = callbacks.get_task_result_callback()
            if callback:
                callback(
                    {
                        "stage": "optimization_scheme_complete",
                        "task": "modification",
                        "result": get_msg("scheme_param_modified", lang, idx=scheme_idx),
                        "task_id": task_id,
                        "scheme_index": scheme_idx,
                        "version": new_version,
                    }
                )
        except Exception as exc:
            errors.append(f"方案{scheme_idx}版本保存失败，修改未应用: {exc}")

    state["design_params"] = design_params
    memory_schemes = memory.current_state.get("design_schemes", [])
    for modification in all_modifications:
        index = modification["scheme_idx"] - 1
        if 0 <= index < len(memory_schemes):
            memory_schemes[index] = dict(designs[index]["params_by_name"])

    changes = [
        f"{item['param']}: {item['old_value']:.8g}->{item['new_value']:.8g}"
        for group in all_modifications
        for item in group["modifications"]
    ]
    if all_modifications:
        title = (
            "✅ **Centrifugal parameter modification complete**"
            if lang == "en"
            else "✅ **离心压气机参数修改完成**"
        )
        lines = [title, ""]
        for group in all_modifications:
            update = next(
                item for item in version_updates if item["scheme_idx"] == group["scheme_idx"]
            )
            lines.append(
                f"- 方案{group['scheme_idx']}: "
                f"v{update['old_version']} -> v{update['new_version']}"
            )
            lines.extend(
                f"  - {item['param']}: " f"{item['old_value']:.8g} -> {item['new_value']:.8g}"
                for item in group["modifications"]
            )
        if errors:
            lines.extend(("", "未应用的修改：", *(f"- {error}" for error in errors)))
        if follow_up_tasks:
            state["pending_follow_up_tasks"] = list(follow_up_tasks)
            state["modified_schemes"] = [item["scheme_idx"] for item in all_modifications]
        return True, {
            "success": True,
            "message": "\n".join(lines),
            "modifications": all_modifications,
            "version_updates": version_updates,
            "follow_up_tasks": follow_up_tasks or [],
            "changes": changes,
        }

    message = "❌ 离心压气机参数修改失败"
    if errors:
        message += "\n\n" + "\n".join(f"- {error}" for error in errors)
    return True, {"success": False, "message": message, "modifications": [], "changes": []}


def _extract_22d_params_from_scheme(scheme: dict) -> list:
    """Extract and validate the canonical centrifugal 22D vector."""

    if not isinstance(scheme, Mapping):
        return []
    if isinstance(scheme.get("params_22d"), (list, tuple)):
        source: Any = scheme["params_22d"]
    elif isinstance(scheme.get("params_by_name"), Mapping):
        source = scheme["params_by_name"]
    else:
        source = scheme
    try:
        return validate_params_22d(source)
    except (TypeError, ValueError):
        return []


def _stream_contextual_chat_response(
    llm: Any,
    memory: Any,
    state: Mapping[str, Any],
    context_text: str,
    build_prompt: Any,
) -> str:
    """Stream Chat once, with one safe pre-chunk context-length retry."""

    service = default_context_compression_service()
    compressed_context, outcome = compress_if_needed(
        memory,
        state,
        ContextPurpose.CHAT,
        lambda text: [HumanMessage(content=build_prompt(text))],
        service=service,
        model=llm,
    )
    print(
        "[ChatExpert] 上下文压缩: "
        f"triggered={outcome.triggered}, "
        f"tokens_before={outcome.tokens_before}, "
        f"tokens_after={outcome.tokens_after}, "
        f"summarized_messages={outcome.summarized_message_count}"
    )

    response = ""
    retried = False
    while True:
        yielded_chunk = False
        prompt = build_prompt(compressed_context)
        try:
            for chunk in track_llm_stream(
                llm,
                [HumanMessage(content=prompt)],
                "chat_expert",
                "chat_response",
            ):
                yielded_chunk = True
                if chunk.content:
                    response += chunk.content
            return response
        except Exception as exc:
            if retried:
                raise ContextCompressionError(
                    f"上下文压缩后重试仍失败: {type(exc).__name__}"
                ) from exc
            if yielded_chunk:
                # Retrying after any yielded chunk could duplicate user-visible text.
                raise ContextCompressionError(
                    f"流式输出开始后模型调用失败: {type(exc).__name__}"
                ) from exc
            if not service.is_context_length_error(exc):
                raise
            compressed_context = compress_after_context_length(
                memory,
                state,
                ContextPurpose.CHAT,
                service=service,
                model=llm,
            )
            retried = True


def _saved_compressor_scheme_report(text: str, state: Mapping[str, Any]) -> str | None:
    """Render an exact read-only table for saved compressor-scheme questions."""

    normalized = str(text or "").casefold()
    if not re.search(
        r"哪个设计|哪(?:个|一).*方案|最接近|已有方案|当前设计|"
        r"方案\s*\d+.{0,10}(?:参数|性能)|"
        r"(?:它|这个方案|该方案|当前方案).{0,8}(?:参数|性能)|"
        r"设计参数|22\s*维参数|预测性能|比较.*(?:参数|性能)|"
        r"对比.*(?:参数|性能)|(?:参数|性能).*(?:比较|对比)|"
        r"哪个更好|哪个好|孰优|区别|差异|表格",
        normalized,
    ):
        return None
    if re.search(
        r"重新(?:设计|生成|评估|预测)|生成(?:新)?方案|创建(?:新)?方案|"
        r"帮我(?:设计|生成|评估|预测)|执行(?:评估|预测)|"
        r"优化|可视化|仿真|求解|cfd|numeca|cfx",
        normalized,
    ) and not re.search(
        r"(?:不要|无需|不需要|不再|别)\s*(?:重新)?\s*"
        r"(?:设计|生成|评估|预测|优化|可视化|仿真|求解)",
        normalized,
    ):
        return None

    design_params = state.get("design_params")
    if not isinstance(design_params, Mapping):
        return None
    designs = design_params.get("designs")
    if not isinstance(designs, list) or not designs:
        return None
    targets = state.get("performance_targets")
    if not isinstance(targets, Mapping) or not targets:
        targets = design_params.get("target_performance")
    targets = targets if isinstance(targets, Mapping) else {}
    saved_performance = state.get("performance_by_scheme")
    saved_performance = saved_performance if isinstance(saved_performance, Mapping) else {}

    rows: list[dict[str, Any]] = []
    metric_names = ("MassOut", "PressRatio", "IsEff2")
    for ordinal, design in enumerate(designs, start=1):
        if not isinstance(design, Mapping):
            continue
        scheme = int(design.get("rank") or ordinal)
        performance = saved_performance.get(str(scheme)) or saved_performance.get(scheme)
        if not isinstance(performance, Mapping):
            performance = design.get("predicted_performance")
        performance = performance if isinstance(performance, Mapping) else {}
        errors: dict[str, float | None] = {}
        finite_errors: list[float] = []
        for metric in metric_names:
            try:
                actual = float(performance[metric])
                target = float(targets[metric])
                error = abs(actual - target) / abs(target) if target != 0.0 else abs(actual)
                if not math.isfinite(error):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                errors[metric] = None
            else:
                errors[metric] = error
                finite_errors.append(error)
        rows.append(
            {
                "scheme": scheme,
                "performance": performance,
                "errors": errors,
                "score": sum(finite_errors) if len(finite_errors) == 3 else math.inf,
                "params": design.get("params_by_name"),
                "raw_params": design.get("params_22d"),
            }
        )
    if not rows:
        return None
    requested_schemes: list[int] = []
    for match in re.finditer(r"方案\s*(\d+)", normalized):
        scheme = int(match.group(1))
        if scheme not in requested_schemes:
            requested_schemes.append(scheme)
    available_schemes = {int(row["scheme"]) for row in rows}
    unavailable_schemes = [
        scheme for scheme in requested_schemes if scheme not in available_schemes
    ]
    if unavailable_schemes:
        missing = "、".join(str(item) for item in unavailable_schemes)
        available = "、".join(str(item) for item in sorted(available_schemes))
        return (
            f"当前压气机工作区不存在方案{missing}；已保存的方案为：{available}。"
            "本次只查询已有会话数据，没有重新设计、评估或启动仿真。"
        )
    closest = min(rows, key=lambda item: (float(item["score"]), int(item["scheme"])))

    def _number(value: Any) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return "—"
        return f"{number:.6g}" if math.isfinite(number) else "—"

    def _percent(value: Any) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return "—"
        return f"{number * 100:.4f}%" if math.isfinite(number) else "—"

    lines = [
        "以下直接读取当前已保存的压气机方案，没有重新设计或重新运行性能评估。",
        "",
        "| 方案 | 流量 MassOut (kg/s) | 流量误差 | 总压比 PressRatio | 压比误差 | 等熵效率 IsEff2 | 效率误差 | 三指标相对误差和 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in sorted(rows, key=lambda item: int(item["scheme"])):
        performance = row["performance"]
        errors = row["errors"]
        label = f"方案{row['scheme']}"
        if row is closest and math.isfinite(float(row["score"])):
            label += "（最接近目标）"
        lines.append(
            f"| {label} | {_number(performance.get('MassOut'))} | "
            f"{_percent(errors.get('MassOut'))} | "
            f"{_number(performance.get('PressRatio'))} | "
            f"{_percent(errors.get('PressRatio'))} | "
            f"{_percent(performance.get('IsEff2'))} | "
            f"{_percent(errors.get('IsEff2'))} | "
            f"{_percent(row['score'])} |"
        )
    if math.isfinite(float(closest["score"])):
        lines.extend(
            [
                "",
                f"按三个指标绝对相对误差等权求和，**方案{closest['scheme']}最接近当前设计目标**；"
                "该判据只用于回答本次‘最接近’查询。",
            ]
        )

    requested_rows = [row for row in rows if int(row["scheme"]) in requested_schemes]
    show_all_parameters = bool(
        re.search(r"全部|所有|每个|各个|分别|方案\s*\d.*方案\s*\d|all|each", normalized)
    )
    parameter_rows = (
        requested_rows if requested_rows else rows if show_all_parameters else [closest]
    )
    include_parameters = bool(re.search(r"参数|22\s*维|parameters?", normalized))
    for row in parameter_rows if include_parameters else []:
        params = row.get("params")
        if not isinstance(params, Mapping):
            raw = row.get("raw_params")
            if isinstance(raw, list) and len(raw) == len(BLADE_22D_PARAMS_ORDER):
                params = dict(zip(BLADE_22D_PARAMS_ORDER, raw, strict=True))
        if not isinstance(params, Mapping):
            continue
        lines.extend(
            [
                "",
                f"方案{row['scheme']}的 22 维设计参数：",
                "",
                "| 参数 | 叶根 span=0 | 叶顶 span=1 |",
                "|---|---:|---:|",
            ]
        )
        for root_name, tip_name in zip(
            BLADE_22D_PARAMS_ORDER[:11],
            BLADE_22D_PARAMS_ORDER[11:],
            strict=True,
        ):
            parameter = root_name.removeprefix("span=0.")
            lines.append(
                f"| `{parameter}` | {_number(params.get(root_name))} | "
                f"{_number(params.get(tip_name))} |"
            )
    lines.append("\n以上性能均为 ViT 代理模型预测值，尚不是 CFD 实际求解性能。")
    return "\n".join(lines)


def organize_structured_chat_answer(
    question: str,
    structured_answer: str,
    state: Mapping[str, Any],
) -> str:
    """Append a DeepSeek interpretation without letting it rewrite fact tables."""

    if not state.get("_organize_structured_answer") or not re.search(
        r"为什么|解释|分析|建议|哪个好|哪个更好|最接近|比较|对比|差异|"
        r"why|explain|analy[sz]e|recommend|better|closest|compare|difference",
        question,
        re.IGNORECASE,
    ):
        return structured_answer
    prompt = f"""你是 EngineAgent 的统一聊天智能体。程序已经生成了下面的权威事实区。

用户问题：{question}

权威事实区：
{structured_answer[:12000]}

请只补充一个简短的“分析与结论”，要求：
1. 不重写、不复制表格，不修改任何数值、单位、方案编号或数据来源；
2. 仅依据事实区解释排序、差异或结论，不能补造未出现的数据；
3. 最多4个要点；如果事实不足，明确说明不足；
4. 不得声称已启动任何设计、优化或仿真任务；
5. 不使用 LaTeX 命令，公式一律写成普通文本。"""
    try:
        llm = create_llm(temperature=0.1)
        response = track_llm_call(
            llm,
            [HumanMessage(content=prompt)],
            caller="unified_chat",
            task_label="structured_interpretation",
        )
        content = getattr(response, "content", "")
        if isinstance(content, list):
            content = "".join(
                str(item.get("text", "")) if isinstance(item, Mapping) else str(item)
                for item in content
            )
        interpretation = str(content or "").strip()
        if not interpretation:
            return structured_answer
        interpretation = _guard_execution_claim(interpretation, state, get_memory())
        return structured_answer + "\n\n### DeepSeek 分析与结论\n\n" + interpretation
    except Exception as exc:
        print(f"[UnifiedChat] DeepSeek结构化结果解读失败，保留权威事实区：{type(exc).__name__}")
        return structured_answer


def _chat_expert_node_body(state: MultiAgentState) -> MultiAgentState:
    """
    闲聊专家Agent（增强版）- 具备上下文感知能力的智能对话助手

    核心能力：
    1. 完整了解会话上下文（对话历史、任务结果、性能目标等）
    2. 根据上下文智能回答用户问题
    3. 能够分析任务结果、对比数据、提供专业建议
    4. 支持流式输出，体验更自然
    5. 【新增】支持修改已有方案的参数
    """

    print(f"\n{'=' * 60}")
    print(f"[ChatExpert] 开始处理（上下文感知模式）...")
    print(f"{'=' * 60}")

    user_input = state.get("user_input", "")

    # ==================== 1. 获取对话记忆并生成上下文 ====================
    memory = get_memory()

    # 生成上下文摘要
    context_result = build_memory_context(memory, state, ContextPurpose.CHAT)
    context_summary = context_result.text
    print(f"[ContextBuilder] chat: {dict(context_result.log_metadata)}")

    print(f"[ChatExpert] 上下文摘要长度: {len(context_summary)} 字符")
    print(f"[ChatExpert] 任务执行记录数: {len(memory.task_executions)}")

    saved_scheme_response = _saved_compressor_scheme_report(user_input, state)

    # ==================== 1.5 【新增】检测是否是"修改参数"任务 ====================
    # 在多任务模式下，优先使用 task_context（更精确），否则用 user_input
    chat_context = get_current_task_context(state, "chat")
    input_for_modify_check = chat_context if chat_context else user_input

    # ==================== 1.5a 材料预设快捷映射 ====================
    # 当用户说"钛合金"/"镍基合金"等材料名时，自动展开为具体参数并执行修改
    MATERIAL_PRESETS = {
        "钛合金": {"density": 4430, "youngs_modulus": 1.14e11, "poisson_ratio": 0.34},
        "titanium": {"density": 4430, "youngs_modulus": 1.14e11, "poisson_ratio": 0.34},
        "ti-6al-4v": {"density": 4430, "youngs_modulus": 1.14e11, "poisson_ratio": 0.34},
        "镍基合金": {"density": 8220, "youngs_modulus": 2.06e11, "poisson_ratio": 0.30},
        "inconel": {"density": 8220, "youngs_modulus": 2.06e11, "poisson_ratio": 0.30},
        "铝合金": {"density": 2700, "youngs_modulus": 7.1e10, "poisson_ratio": 0.33},
        "aluminum": {"density": 2700, "youngs_modulus": 7.1e10, "poisson_ratio": 0.33},
        "钢": {"density": 7850, "youngs_modulus": 2.1e11, "poisson_ratio": 0.30},
        "steel": {"density": 7850, "youngs_modulus": 2.1e11, "poisson_ratio": 0.30},
    }

    material_matched = None
    text_lower = input_for_modify_check.lower()
    for mat_name, mat_props in MATERIAL_PRESETS.items():
        if mat_name in text_lower:
            material_matched = (mat_name, mat_props)
            break

    # 材料变更关键词（用于检测用户是否在说材料相关的话题）
    material_change_kws = [
        "材料",
        "material",
        "更换",
        "换成",
        "改为",
        "替换",
        "合金",
        "alloy",
        "碳纤维",
        "carbon fiber",
        "陶瓷",
        "ceramic",
        "复合材料",
        "composite",
    ]
    is_material_topic = any(kw in text_lower for kw in material_change_kws)
    explicit_change_kws = [
        "请改",
        "修改",
        "更换",
        "换成",
        "改为",
        "替换",
        "设置",
        "设为",
        "采用",
        "please change",
        "change to",
        "replace",
        "set to",
        "switch to",
        "use ",
    ]
    question_kws = [
        "什么",
        "多少",
        "为何",
        "为什么",
        "如何",
        "怎么",
        "是否",
        "吗",
        "影响",
        "区别",
        "what",
        "why",
        "how",
        "whether",
        "difference",
        "?",
        "？",
    ]
    has_explicit_change_intent = any(kw in text_lower for kw in explicit_change_kws) and not any(
        kw in text_lower for kw in question_kws
    )
    # 仅提到材料名称/转速的知识问句不得产生配置写操作。
    if not has_explicit_change_intent:
        material_matched = None
        is_material_topic = False
    is_modify_task = False
    modify_result = None

    pending_material = state.get("_pending_material_config")
    if is_followup_response(state, AgentNames.CHAT_EXPERT) and isinstance(pending_material, dict):
        answer = user_input.strip().lower()
        affirmative = {"确认", "确定", "是", "可以", "同意", "yes", "y", "ok", "1"}
        negative = {"取消", "否", "不", "不同意", "no", "n", "cancel", "2"}
        state.pop("_pending_material_config", None)
        clear_followup_state(state)
        if answer in affirmative:
            modify_exec = _execute_simulation_config_modification(
                state,
                "structural",
                dict(pending_material.get("params", {})),
                memory,
            )
            is_modify_task, modify_result = modify_exec
            if modify_result and modify_result.get("success"):
                material_name = pending_material.get("material_name", "材料")
                modify_result["message"] += f"\n\n✅ 已确认并应用 {material_name} 的材料参数。"
        elif answer in negative:
            response = "已取消材料参数修改，现有结构强度配置保持不变。"
            memory.add_assistant_message(response, turn_id=state.get("turn_id"))
            state["final_result"] = response
            state["messages"].append(AIMessage(content=response))
            state["next_action"] = EdgeConditions.TO_END
            return state
        # 其他回答按普通参数修改文本继续解析，允许用户提供具体数值。

    if not is_modify_task and material_matched:
        mat_name, mat_props = material_matched
        print(f"[ChatExpert] 检测到材料预设: {mat_name} → {mat_props}")

        # 同时检查输入中是否还包含转速修改（如 "18000rpm"）
        speed_match = re.search(r"(\d+)\s*(?:rpm|RPM|转)", input_for_modify_check)
        if speed_match:
            speed_val = float(speed_match.group(1))
            mat_props["rotation_speed"] = speed_val
            print(f"[ChatExpert] 同时检测到转速修改: {speed_val} rpm")

        modify_exec = _execute_simulation_config_modification(
            state, "structural", mat_props, memory
        )
        is_modify_task = modify_exec[0]
        modify_result = modify_exec[1]
        if modify_result and modify_result.get("success"):
            lang = get_lang_from_state(state)
            if lang == "en":
                modify_result["message"] += f"\n\n📋 **Material Preset: {mat_name}**\n"
                modify_result["message"] += f"- Density: {mat_props['density']} kg/m³\n"
                modify_result[
                    "message"
                ] += f"- Young's Modulus: {mat_props['youngs_modulus']:.2e} Pa\n"
                modify_result["message"] += f"- Poisson's Ratio: {mat_props['poisson_ratio']}\n"
                if "rotation_speed" in mat_props:
                    modify_result[
                        "message"
                    ] += f"- Rotation Speed: {mat_props['rotation_speed']:.0f} rpm\n"
            else:
                modify_result["message"] += f"\n\n📋 **材料预设：{mat_name}**\n"
                modify_result["message"] += f"- 密度：{mat_props['density']} kg/m³\n"
                modify_result["message"] += f"- 杨氏模量：{mat_props['youngs_modulus']:.2e} Pa\n"
                modify_result["message"] += f"- 泊松比：{mat_props['poisson_ratio']}\n"
                if "rotation_speed" in mat_props:
                    modify_result["message"] += f"- 转速：{mat_props['rotation_speed']:.0f} rpm\n"

    elif is_material_topic and not material_matched:
        # 用户提到了材料但不在预设列表中 → 尝试用 LLM 提取具体参数
        print(f"[ChatExpert] 检测到未知材料名称，尝试LLM提取...")
        try:
            llm = create_llm(temperature=0.1)
            mat_extract_prompt = f"""用户说："{input_for_modify_check}"

用户想更换结构强度分析的材料。请提取材料的三个力学属性参数。
如果用户只说了材料名称（如"碳纤维复合材料"），请使用该材料的典型工程值。
如果无法确定具体材料，返回 null。

返回JSON：
{{
    "material_name": "材料名称",
    "density": 密度(kg/m³)或null,
    "youngs_modulus": 杨氏模量(Pa)或null,
    "poisson_ratio": 泊松比或null,
    "confidence": "high/medium/low"
}}"""
            mat_response = track_llm_call(
                llm,
                [HumanMessage(content=mat_extract_prompt)],
                "chat_expert",
                "material_extraction",
            )
            mat_extracted = extract_json_from_text(mat_response.content)

            if (
                mat_extracted
                and mat_extracted.get("density")
                and mat_extracted.get("youngs_modulus")
            ):
                llm_mat_props = {}
                for k in ["density", "youngs_modulus", "poisson_ratio"]:
                    if mat_extracted.get(k) is not None:
                        llm_mat_props[k] = float(mat_extracted[k])

                mat_name_llm = mat_extracted.get("material_name", "未知材料")
                confidence = mat_extracted.get("confidence", "medium")
                print(
                    f"[ChatExpert] LLM提取材料参数: {mat_name_llm} ({confidence}) → {llm_mat_props}"
                )

                # LLM 推断值无论置信度如何都必须经用户确认后才能写入配置。
                question = f"🔍 **材料参数确认**\n\n"
                question += f"检测到您想使用 **{mat_name_llm}**，以下是推荐的参数值：\n\n"
                for k, v in llm_mat_props.items():
                    label = {
                        "density": "密度 (kg/m³)",
                        "youngs_modulus": "杨氏模量 (Pa)",
                        "poisson_ratio": "泊松比",
                    }.get(k, k)
                    question += f"- {label}：{v:.4g}\n"
                question += f"\n请确认这些参数是否正确，或提供您的具体数值。"

                state["_pending_material_config"] = {
                    "material_name": mat_name_llm,
                    "params": llm_mat_props,
                }
                return trigger_followup_question(
                    state, AgentNames.CHAT_EXPERT, question, "材料参数确认"
                )
            else:
                print(f"[ChatExpert] LLM未能提取有效材料参数，回退到普通对话")
        except Exception as e:
            print(f"[ChatExpert] 材料参数LLM提取失败: {e}")

    # 单独检测转速修改（无材料变更时）
    if not is_modify_task and not material_matched and has_explicit_change_intent:
        characteristic_context = any(
            token in input_for_modify_check.lower()
            for token in (
                "特性线",
                "特性图",
                "多转速",
                "性能映射",
                "characteristic",
                "performance map",
            )
        )
        if characteristic_context:
            try:
                characteristic_updates = parse_characteristic_parameters(input_for_modify_check)
                modify_exec = _execute_simulation_config_modification(
                    state,
                    "characteristic",
                    characteristic_updates,
                    memory,
                )
            except ValueError as exc:
                modify_exec = (
                    True,
                    {"success": False, "message": f"特性配置无效：{exc}"},
                )
            is_modify_task, modify_result = modify_exec
        else:
            speed_only_match = re.search(
                r"(?:转速|speed|rotating|rpm)[^\d]*(\d+)\s*(?:rpm|RPM|转)?",
                input_for_modify_check,
                re.IGNORECASE,
            )
            if not speed_only_match:
                speed_only_match = re.search(
                    r"(\d{4,})\s*(?:rpm|RPM)",
                    input_for_modify_check,
                )
            if speed_only_match:
                speed_val = float(speed_only_match.group(1))
                print(f"[ChatExpert] 检测到单独转速修改: {speed_val} rpm")
                modify_exec = _execute_simulation_config_modification(
                    state, "structural", {"rotation_speed": speed_val}, memory
                )
                is_modify_task = modify_exec[0]
                modify_result = modify_exec[1]

    if not is_modify_task and not material_matched:
        is_modify_task, modify_result = _check_and_handle_param_modification(
            state, input_for_modify_check, memory
        )

    if is_modify_task:
        # 如果是参数修改任务，直接返回修改结果
        print(f"[ChatExpert] 检测到参数修改任务，已处理")

        response = modify_result["message"]

        # 记录助手回复到记忆
        memory.add_assistant_message(response, turn_id=state.get("turn_id"))

        # 更新状态
        state["final_result"] = response
        state["messages"].append(AIMessage(content=response))

        lang = get_lang_from_state(state)
        action_text = "Executing parameter modification" if lang == "en" else "执行参数修改"
        result_text = "Modification result" if lang == "en" else "修改结果"
        log_collaboration(
            state,
            from_agent=AgentNames.CHAT_EXPERT,
            to_agent="user",
            action=action_text,
            details=f"{result_text}: {modify_result.get('success', False)}",
        )

        # 检查是否有后续任务（在多任务序列中）
        if state.get("task_mode") == "sequential" and len(state.get("task_queue", [])) > 1:
            return _handle_next_task(state, "chat", response)

        state["next_action"] = EdgeConditions.TO_END
        return state

    # ==================== 1.6 【新增】检查是否是分析/建议请求 ====================
    is_analysis_request = (
        modify_result.get("is_analysis_request", False) if modify_result else False
    )
    analysis_context = modify_result.get("context", {}) if modify_result else {}

    # ==================== 2. 构建增强的系统提示（支持i18n）====================
    lang = get_lang_from_state(state)  # 获取当前语言设置
    language_instruction = get_llm_language_instruction(lang)  # 获取语言指令

    if lang == "en":
        system_prompt = f"""# EngineAgent Unified Chat Assistant

{language_instruction}

## System Capabilities
This is one shared conversation for the overall engine, centrifugal compressor,
turbine and combustor workspaces. Engineering execution remains delegated to
the corresponding domain workflows.

## Your Role
You are the core dialogue assistant of this intelligent design system. With full session context memory, you can:
1. **Understand User Intent**: Accurately understand user questions about task results, professional knowledge, or casual chat
2. **Analyze Task Results**: Analyze design parameters, evaluation results, optimization data from context
3. **Compare & Suggest**: Compare design goals with actual results, identify gaps, provide improvement suggestions
4. **Professional Answers**: Answer questions about the whole engine and every component
5. **Friendly Communication**: Communicate in a friendly, professional manner

## Response Principles
1. **Utilize Context**: If the question relates to previous tasks (e.g., "how is my scheme's IsEff2"), directly reference specific data
2. **Data-Driven**: Reference specific values and percentages when analyzing
3. **Professional but Clear**: Use technical terms while ensuring understanding
4. **Proactive Suggestions**: Actively suggest improvements when issues are found
5. **Clear Format**: Use Markdown format with clear paragraphs and highlights"""
    else:
        system_prompt = f"""# EngineAgent 航空发动机统一聊天智能体

{language_instruction}

## 系统能力
这是总体、离心压气机、涡轮和燃烧室共用的一段连续对话。你负责统一查询、
比较和解释会话中的已有结果；真正的设计、优化、几何与仿真执行仍由对应工程工作流完成。

## 你的角色
你是这个智能设计系统的核心对话助手。你拥有完整的会话上下文记忆，能够：
1. **理解用户意图**：准确理解用户的问题，无论是关于任务结果、专业知识还是闲聊
2. **分析任务结果**：根据上下文中的设计参数、评估结果、优化数据等，进行专业分析
3. **对比与建议**：对比设计目标与实际结果，识别差距，提供改进建议
4. **专业解答**：回答总体及各部件相关的专业问题
5. **友好交流**：以亲切、专业的方式与用户交流

## 回答原则
1. **充分利用上下文**：如果用户问的问题与之前的任务相关（如"我的方案效率怎么样"），直接引用具体数据
2. **数据驱动**：在分析和建议时，引用具体的数值和百分比
3. **专业但易懂**：使用专业术语，但确保用户能理解
4. **主动建议**：如果发现问题或改进空间，主动提出建议
5. **格式清晰**：使用 Markdown 格式，段落分明，重点突出

## 示例场景

### 用户问"方案1和我的目标差多少"
→ 查找上下文中的性能目标和评估结果，计算偏差，给出具体数据

### 用户问"这次优化效果怎么样"
→ 查找上下文中的优化结果，分析改进幅度，评价优化效果

### 用户问"你觉得这个设计怎么样"
→ 综合设计参数和评估结果，给出专业评价和改进建议

### 用户问专业知识问题
→ 结合上下文（如当前正在设计的叶片）给出相关的专业解答

### 用户闲聊
→ 友好回应，适当关联到航空发动机总体与部件设计领域"""

    # ==================== 3. 构建完整的 Prompt ====================
    # 如果是分析/建议请求，添加特定的分析指导
    analysis_guidance = ""
    if is_analysis_request:
        topic = analysis_context.get("topic", "优化建议")
        target_schemes = analysis_context.get("target_schemes", [])
        focus = analysis_context.get("focus", "")

        analysis_guidance = f"""
## ⚠️ 重要：用户正在请求分析和建议

用户不是在要求你执行修改操作，而是希望你：
1. **分析当前数据**：查看上下文中的设计参数和评估结果
2. **识别改进空间**：找出性能瓶颈或可优化的参数
3. **给出专业建议**：基于气动力学原理，提出具体的改进方向

关注主题：{topic}
{"目标方案：" + str(target_schemes) if target_schemes else ""}
{"重点关注：" + focus if focus else ""}

请基于历史数据和专业知识，给出有针对性的分析和建议。
"""

    # ==================== 结果区分指导 ====================
    result_distinction_guide = """
## ⚠️ 重要：性能数据来源区分
系统中存在两种不同精度的性能数据，回答时必须严格区分：

1. **性能评估结果（ML预测值）**：基于机器学习代理模型的快速预测，精度约85%，标记为"性能评估结果"
   - 用于快速筛选方案，不能作为最终性能指标
   - 上下文中标注为"基于ML模型的快速预测"

2. **CFD/结构仿真结果（真实求解值）**：基于NUMECA/CFX求解器实际计算的真实性能数据，精度>95%
   - 这是经过物理求解的真实结果，优先级远高于ML预测
   - 上下文中标注为"基于实际求解器计算的真实性能数据"
   - 包含 cfd_performance::{task_id}::scheme{X}_v{Y} 格式的详细数据

**关键规则**：
- 用户问"仿真结果"时，必须引用CFD/结构仿真的真实数据，绝不能用ML预测值替代
- 如果两种数据都存在，应明确对比说明预测值与真实值的差异
- 如果仅有ML预测值而无仿真数据，必须明确告知用户"目前仅有ML预测评估结果，尚未进行CFD仿真验证"
"""

    # 根据语言生成回答要求
    if lang == "en":
        answer_requirements = """**Response Requirements**:
1. If the question relates to previous task results, reference specific data
2. If comparison is needed, provide specific values and percentages
3. If there are improvement suggestions, make them specific and actionable
4. Use clear Markdown format
5. Maintain a professional but friendly tone
6. CRITICAL: Distinguish between ML-predicted evaluation results and actual CFD simulation results
7. CRITICAL: Never say an engineering task has started, is running, or was submitted unless this turn actually dispatched it and created a matching run; otherwise ask for confirmation
8. Do not use LaTeX commands; write formulas as plain text

Please answer the user's question directly:"""
        current_question_label = "## Current User Question"
    else:
        answer_requirements = """**回答要求**：
1. 如果问题涉及之前的任务结果，必须引用具体数据
2. 如果需要对比，给出具体的数值和百分比
3. 如果有改进建议，要具体可行
4. 使用清晰的 Markdown 格式
5. 语气专业但友好
6. 关键：严格区分ML预测评估结果和CFD仿真真实结果，不可混淆
7. 关键：除非本轮已真实分派任务并创建匹配的工程 run，否则不得声称任务已启动、正在运行或已提交；应改为请求用户确认
8. 不使用 LaTeX 命令，公式统一写成普通文本，避免网页安全清洗导致显示缺失

请直接回答用户的问题："""
        current_question_label = "## 用户当前问题"

    full_prompt = f"""{system_prompt}

---

{context_summary}

---
{result_distinction_guide}
{analysis_guidance}
{current_question_label}
{user_input}

---

{answer_requirements}"""

    # ==================== 4. 调用 LLM 生成回答（流式输出）====================
    if saved_scheme_response is not None:
        _send_stream_start()
        response = organize_structured_chat_answer(user_input, saved_scheme_response, state)
    else:
        try:
            # 组装完整 prompt；若本地估算超窗，先压缩较早对话再重建投影。
            def _build_chat_prompt(context_text: str) -> str:
                return f"""{system_prompt}

---

{context_text}

---
{result_distinction_guide}
{analysis_guidance}
{current_question_label}
{user_input}

---

{answer_requirements}"""

            llm = create_llm(temperature=0.5)  # 中等温度，平衡准确性和创造性

            print(f"[ChatExpert] 开始流式生成上下文感知回答...")
            _send_stream_start()
            response = _stream_contextual_chat_response(
                llm,
                memory,
                state,
                context_summary,
                _build_chat_prompt,
            )

        except Exception as e:
            print(f"[ChatExpert] LLM调用失败: {e}")
            import traceback

            traceback.print_exc()

            # 降级回复
            response = f"""抱歉，组织本次答复时遇到了问题，本轮没有启动工程程序。

您的问题是："{user_input}"

我是航空发动机多部件智能设计助手，可以读取和解释当前会话中的总体、压气机、燃烧室与涡轮设计、仿真及后处理结果，也可以继续执行相应工程任务。

请重试刚才的问题；如果需要读取指定结果，也可以补充部件、方案编号和结果类型。"""

    response = _guard_execution_claim(response, state, memory)
    if response:
        _send_stream_token(response)
    _send_stream_end()
    print(f"[ChatExpert] 流式生成完成，共 {len(response)} 字符")

    # ==================== 5. 记录助手回复到记忆 ====================
    memory.add_assistant_message(response, turn_id=state.get("turn_id"))

    # ==================== 6. 更新状态并返回 ====================
    state["final_result"] = None if state.get("waiting_for_user") else response
    state["messages"].append(AIMessage(content=response))

    log_collaboration(
        state,
        from_agent=AgentNames.CHAT_EXPERT,
        to_agent="user",
        action="返回上下文感知回答",
        details=f"上下文任务数: {len(memory.task_executions)}",
    )

    if state.get("waiting_for_user"):
        return state

    # 保存结果到 task_results
    if "task_results" not in state:
        state["task_results"] = {}
    state["task_results"]["chat"] = {"response": response}

    # 存储结果并处理多任务序列
    store_task_result(state, "chat")

    # 检查是否在多任务序列中
    task_mode = state.get("task_mode", "single")

    if task_mode == "sequential":
        # 使用 _handle_next_task 统一处理多任务逻辑（和其他专家一致）
        # already_streamed=True: 内容已通过 LLM 流式输出推送到前端，避免 _send_task_result 重复发送
        return _handle_next_task(state, "chat", response, already_streamed=True)
    else:
        # 单任务模式，直接结束
        state["next_action"] = EdgeConditions.TO_END
        return state


__all__ = [
    "_analyze_user_intent_with_llm",
    "_check_and_handle_param_modification",
    "_execute_simulation_config_modification",
    "_execute_per_scheme_modifications",
    "_execute_param_modification_versioned",
    "_extract_22d_params_from_scheme",
    "chat_expert_node",
    "organize_structured_chat_answer",
]


def chat_expert_node(state: MultiAgentState) -> MultiAgentState:
    if state.get("component_id", "compressor") != "compressor":
        return _chat_expert_node_body(state)
    from engine_agent.orchestration.adapters.langgraph.compressor.execution import (
        execute_expert_stage,
    )

    return execute_expert_stage(state, _chat_expert_node_body, "chat")
