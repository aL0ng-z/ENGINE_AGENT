"""Task parsing, LLM utilities, follow-up state, and conditional rewriting."""

from __future__ import annotations

from engine_agent.orchestration.planning.compressor_rules import (
    parse_fast_task_sequence,
    CHARACTERISTIC_PARAMETER_FIELDS,
    OPTIMIZATION_ALGORITHMS,
    _ALLOWED_TASK_TYPES,
    _CHARACTERISTIC_LINE_TOKENS,
    _CHARACTERISTIC_MAP_TOKENS,
    _CHARACTERISTIC_PARAM_ALIASES,
    _CHARACTERISTIC_PERCENT_CONTEXT_AFTER_RE,
    _CHARACTERISTIC_PERCENT_CONTEXT_BEFORE_RE,
    _CONDITION_METRICS,
    _CONDITION_OPERATOR_RE,
    _EXPLICIT_CONDITION_PATTERNS,
    _GENERIC_SIMULATION_PATTERN,
    _NON_SIMULATION_ACTION_PATTERNS,
    _NON_SPEED_PERCENT_CONTEXT_AFTER_RE,
    _NON_SPEED_PERCENT_CONTEXT_BEFORE_RE,
    _OPTIMIZATION_ALGORITHM_RE,
    _PERCENT_ATOM_PATTERN,
    _PERCENT_CLUSTER_RE,
    _PERCENT_RANGE_RE,
    _PERCENT_VALUE_RE,
    _SIMULATION_NEGATION_PATTERN,
    _SIMULATION_SUBTYPE_PATTERNS,
    _SPEED_PERCENT_CONTEXT_AFTER_RE,
    _SPEED_PERCENT_CONTEXT_BEFORE_RE,
    _TASK_INSTANCE_SUFFIX_RE,
    _bounded_text,
    _canonical_characteristic_updates,
    _characteristic_bool,
    _compare_condition_value,
    _condition_comparisons,
    _decimal_speed_fractions_from_text,
    _enforce_non_simulation_directives,
    _enforce_simulation_directives,
    _expand_percentage_range,
    _extract_explicit_legacy_condition,
    _finite_characteristic_number,
    _finite_float,
    _is_optimization_configuration_fragment,
    _legacy_value_for_instance,
    _normalize_task_subtype,
    _performance_evidence,
    _search_characteristic_number,
    _simulation_subtype_directives,
    _speed_fractions_from_text,
    _speed_percentage_spans,
    evaluate_task_condition,
    extract_json_from_text,
    normalize_characteristic_parameters,
    normalize_optimization_algorithms,
    normalize_speed_fractions,
    normalize_task_plan,
    parse_characteristic_parameters,
    parse_optimization_algorithms,
    task_base_type,
)

from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from engine_agent.orchestration.parsing.b2b import is_b2b_postprocess_request

from engine_agent.orchestration.adapters.langgraph.compressor.prompts import (
    get_lang_from_state,
    get_msg,
)

from engine_agent.orchestration.adapters.langgraph.shared import (
    callbacks,
    task_results as task_result_contract,
)
from engine_agent.orchestration.adapters.langgraph.shared.callbacks import _send_task_result
from engine_agent.agents.session import get_memory
from engine_agent.agents.session.workspace import project_component_workspace
from engine_agent.agents.session.context_builder import ContextPurpose
from engine_agent.agents.session.context_compression import (
    ContextCompressionError,
    run_contextual_llm_call,
)
from engine_agent.agents.session.context_projection import build_memory_context
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    BLADE_22D_PARAMETER_SPECS,
    CHARACTERISTIC_CONFIG_DEFAULTS,
    EdgeConditions,
    MultiAgentState,
    log_collaboration,
)
from engine_agent.tooling.adapters.agent_execution import current_execution_settings

import json
import math
import re
import time

# The agent-level metadata is rebuilt from the single packaged centrifugal
# contract.  This assignment deliberately makes the model-column order the
# only executable parameter definition used by parsing, sweeps and prompts.
BLADE_22D_PARAMS = {
    spec.name: {
        "name": spec.name,
        "unit": spec.unit,
        "range": (spec.minimum, spec.maximum),
        "default": spec.default,
        "aliases": [spec.name],
    }
    for spec in BLADE_22D_PARAMETER_SPECS
}
BLADE_22D_PARAMS_ORDER = list(BLADE_22D_PARAMS)


def parse_user_blade_params(user_input: str, llm: ChatOpenAI = None) -> Dict[str, float]:
    """
    从用户输入中解析22维叶片参数

    返回: Dict[param_name, value] - 用户提供的参数
    """
    extracted_params = {}

    # 使用LLM提取参数
    if llm:
        try:
            extraction_prompt = f"""你是叶片设计系统的参数识别助手。

用户说："{user_input}"

离心压气机设计有22个正式参数：{', '.join(BLADE_22D_PARAMS_ORDER)}

请识别用户明确提到的参数和数值，返回JSON格式：{{"参数名": 数值, ...}}

只提取用户明确说的，没提到的不要猜测。如果没有识别到参数，返回空JSON {{}}。"""

            response = track_llm_call(
                llm, [HumanMessage(content=extraction_prompt)], "utility", "parse_blade_params"
            )
            result = extract_json_from_text(response.content)
            if result:
                extracted_params = result
                print(f"[ParameterExtraction] LLM提取到 {len(extracted_params)} 个参数")
        except Exception as e:
            print(f"[ParameterExtraction] LLM提取失败: {e}")

    # Fallback：关键词匹配
    if not extracted_params:
        print(f"[ParameterExtraction] 尝试关键词匹配...")
        number_pattern = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
        # 支持“span=0.angle_in_metal=-43.2”等正式参数名与数值格式。
        for param_key, param_info in BLADE_22D_PARAMS.items():
            labels = [param_key, param_info["name"], *param_info.get("aliases", [])]
            for label in labels:
                pattern = rf"{re.escape(label)}\s*(?:为|是|=|:)\s*({number_pattern})"
                match = re.search(pattern, user_input, re.IGNORECASE)
                if match:
                    extracted_params[param_key] = float(match.group(1))
                    break

    return extracted_params


def validate_blade_params(params: Dict[str, float]) -> tuple[bool, list]:
    """
    验证22维参数是否在合理范围内

    返回: (is_valid, error_messages)
    """
    errors = []
    for param_key, value in params.items():
        if param_key not in BLADE_22D_PARAMS:
            errors.append(f"未知参数：{param_key}")
            continue

        param_info = BLADE_22D_PARAMS[param_key]
        min_val, max_val = param_info["range"]

        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            errors.append(f"{param_info['name']}（{param_key}）必须是数值")
            continue
        if not math.isfinite(numeric_value):
            errors.append(f"{param_info['name']}（{param_key}）不能是 NaN 或无穷值")
            continue
        if numeric_value < min_val or numeric_value > max_val:
            errors.append(
                f"{param_info['name']}（{param_key}）= {numeric_value} {param_info['unit']} "
                f"超出合理范围（{min_val}-{max_val}）"
            )

    return len(errors) == 0, errors


def format_missing_params_question(
    provided_params: Dict[str, float], task_type: str = "可视化"
) -> str:
    """
    格式化缺失参数的反问消息

    Args:
        provided_params: 用户已提供的参数
        task_type: 任务类型（"可视化" 或 "性能评估"）

    Returns:
        格式化的问题字符串
    """
    missing_params = [key for key in BLADE_22D_PARAMS_ORDER if key not in provided_params]

    question = f"❓ **{task_type}需要离心压气机正式22维参数。**\n\n"

    if provided_params:
        question += "✅ **已提供的参数：**\n"
        for key, value in provided_params.items():
            if key in BLADE_22D_PARAMS:
                param_info = BLADE_22D_PARAMS[key]
                question += f"  • {param_info['name']}（{key}）= {value} {param_info['unit']}\n"
        question += "\n"

    if missing_params:
        question += f"⚠️ **缺失的参数（共{len(missing_params)}个）：**\n"

        for span, label in (("span=0.", "Span 0"), ("span=1.", "Span 1")):
            span_missing = [key for key in missing_params if key.startswith(span)]
            if not span_missing:
                continue
            question += f"\n**{label}：**\n"
            for key in span_missing:
                param_info = BLADE_22D_PARAMS[key]
                question += (
                    f"  • {key} - 范围：{param_info['range']}，" f"单位：{param_info['unit']}\n"
                )

        question += "\n💡 **建议：**\n"
        question += "1. 如果您没有完整参数，可以先按性能目标生成离心压气机方案\n"
        question += "2. 部分参数请使用正式字段名，例如：span=0.angle_in_metal=-43.2\n"

    return question


def trigger_followup_question(
    state: "MultiAgentState",
    agent_name: str,
    question: str,
    log_action: str = "参数不完整，反问用户",
) -> "MultiAgentState":
    """
    统一的反问机制 - 当参数缺失或不合理时触发

    Args:
        state: 当前状态
        agent_name: 触发反问的智能体名称（使用 AgentNames 常量）
        question: 要问用户的问题
        log_action: 日志中记录的操作

    Returns:
        更新后的state，设置了反问相关字段

    使用示例:
        return trigger_followup_question(
            state=state,
            agent_name=AgentNames.DESIGN_EXPERT,
            question="请提供流量参数（5-30 kg/s）",
            log_action="缺少流量参数"
        )
    """
    # 设置统一的反问状态字段
    state["waiting_for_user"] = True
    state["user_question"] = question
    state["pending_agent"] = agent_name

    # 记录结构化交互（kind/agent/question/source_turn_id），旧字段保留为兼容投影。
    state["pending_interaction"] = {
        "kind": "expert_followup",
        "agent": agent_name,
        "question": question,
        "source_turn_id": state.get("turn_id"),
    }

    # 添加消息到对话历史
    state["messages"].append(AIMessage(content=question))

    # 设置路由到结束（等待用户输入）
    state["next_action"] = EdgeConditions.TO_END

    # 记录协作日志
    log_collaboration(state, agent_name, "user", log_action, question[:50] + "...")

    return state


def derive_pending_interaction(state: "MultiAgentState") -> Optional[Dict[str, Any]]:
    """从旧字段推导结构化交互记录；新结构化交互直接保留。

    旧会话无须迁移：只有 ``pending_agent`` 时按其值构造 ``expert_followup``。
    ``use_existing_confirmation`` 由 coordinator 在消费确认菜单时显式写入。
    """

    interaction = state.get("pending_interaction")
    if isinstance(interaction, dict) and interaction.get("kind") in {
        "expert_followup",
        "use_existing_confirmation",
    }:
        return interaction
    pending = state.get("pending_agent")
    if not pending or not state.get("waiting_for_user"):
        return None
    return {
        "kind": "expert_followup",
        "agent": pending,
        "question": state.get("user_question"),
        "source_turn_id": state.get("turn_id"),
    }


def is_followup_response(state: "MultiAgentState", expected_agent: str = None) -> bool:
    """
    检测当前用户输入是否是对反问的回答

    优先检查结构化 ``pending_interaction``，兼容旧 ``pending_agent``。
    （web层在恢复执行前会清除 waiting_for_user，所以不能用它判断）

    Args:
        state: 当前状态
        expected_agent: 预期的等待智能体，如果提供则只有匹配时才返回True

    Returns:
        bool: 是否是反问的回答
    """
    interaction = derive_pending_interaction(state)
    if interaction is not None:
        agent = interaction.get("agent")
        if expected_agent is not None:
            return agent == expected_agent
        return True

    pending = state.get("pending_agent")
    if not pending:
        return False
    if expected_agent is not None:
        return pending == expected_agent
    return True


def clear_followup_state(state: "MultiAgentState") -> None:
    """
    清理反问状态标记

    应在专家节点成功处理用户回答后调用。同时清除结构化交互与旧字段，
    避免两套字段分叉。
    """
    # 清理基本状态
    state["pending_agent"] = None
    state["waiting_for_user"] = False
    state["user_question"] = None
    state["pending_interaction"] = None


def format_invalid_params_message(
    invalid_params: List[str],
    valid_params: Dict[str, Any] = None,
    param_name_mapping: Dict[str, str] = None,
) -> str:
    """
    格式化不合理参数的反问消息

    Args:
        invalid_params: 不合理参数的错误信息列表
        valid_params: 已接受的合理参数字典
        param_name_mapping: 参数键到中文名的映射

    Returns:
        格式化的反问消息
    """
    error_msg = "⚠️ **检测到参数不合理：**\n\n"
    error_msg += "\n".join([f"  • {err}" for err in invalid_params])
    error_msg += "\n\n请重新提供合理的参数值。"

    if valid_params and param_name_mapping:
        error_msg += f"\n\n✅ **已接受的参数：**\n"
        for key, value in valid_params.items():
            display_name = param_name_mapping.get(key, key)
            error_msg += f"  • {display_name}: {value}\n"

    return error_msg


def format_missing_required_params_message(
    missing_params: List[str],
    provided_params: Dict[str, Any] = None,
    param_name_mapping: Dict[str, str] = None,
    task_name: str = "任务",
) -> str:
    """
    格式化缺失必需参数的反问消息

    Args:
        missing_params: 缺失参数名列表
        provided_params: 已提供的参数字典
        param_name_mapping: 参数键到中文名的映射
        task_name: 任务名称（用于提示信息）

    Returns:
        格式化的反问消息
    """
    question = f"❓ **{task_name}需要以下参数：**\n\n"
    question += "⚠️ **缺失的参数：**\n"

    for param in missing_params:
        display_name = param_name_mapping.get(param, param) if param_name_mapping else param
        question += f"  • {display_name}\n"

    if provided_params and param_name_mapping:
        question += f"\n✅ **已提供的参数：**\n"
        for key, value in provided_params.items():
            display_name = param_name_mapping.get(key, key)
            question += f"  • {display_name}: {value}\n"

    question += "\n请补充缺失的参数。"

    return question


def create_llm(
    temperature: float = 0.5,
    *,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
    max_tokens: int | None = None,
) -> ChatOpenAI:
    """创建LLM实例（与单智能体一致）"""
    settings = current_execution_settings()
    api_key = settings.openai_api_key
    base_url = settings.openai_base_url
    model = settings.openai_model_name or "gpt-3.5-turbo"

    # 调试输出
    print(f"[LLM] 创建LLM实例...")
    print(f"[LLM] API Key: {'已设置' if api_key else '未设置'}")
    print(f"[LLM] Base URL: {base_url}")
    print(f"[LLM] Model: {model}")

    if not api_key:
        raise ValueError("API Key未设置！请先配置API设置")

    # 构建参数
    kwargs = {
        "model": model,
        "temperature": temperature,
        "timeout": max(
            1.0,
            float(
                timeout_seconds
                if timeout_seconds is not None
                else settings.environment_value("ENGINE_AGENT_LLM_TIMEOUT_SECONDS", "120") or "120"
            ),
        ),
        "max_retries": max(
            0,
            int(
                max_retries
                if max_retries is not None
                else settings.environment_value("ENGINE_AGENT_LLM_MAX_RETRIES", "2") or "2"
            ),
        ),
    }
    if max_tokens is not None:
        bounded_tokens = max(128, int(max_tokens))
        # DeepSeek's OpenAI-compatible endpoint consumes ``max_tokens``.  The
        # installed ChatOpenAI maps its public ``max_tokens`` argument to
        # ``max_completion_tokens``, which this endpoint may ignore.  Supplying
        # it through extra_body preserves the server's native field name.
        if base_url and "deepseek.com" in base_url.casefold():
            kwargs["extra_body"] = {"max_tokens": bounded_tokens}
        else:
            kwargs["max_tokens"] = bounded_tokens

    # 只在有配置时传入
    if api_key:
        kwargs["api_key"] = api_key
    if base_url:
        kwargs["base_url"] = base_url

    return ChatOpenAI(**kwargs)


def track_llm_call(llm, messages, caller: str = "unknown", task_label: str = ""):
    """
    封装 llm.invoke()，自动记录 token 消耗到 ConversationMemory

    Args:
        llm: ChatOpenAI 实例
        messages: 消息列表
        caller: 调用方（agent 名称）
        task_label: 子任务标签

    Returns:
        AIMessage（与 llm.invoke 返回完全一致）
    """
    response = llm.invoke(messages)
    try:
        # LangChain >= 0.2: usage_metadata
        usage = getattr(response, "usage_metadata", None)
        if usage:
            inp = usage.get("input_tokens", 0)
            out = usage.get("output_tokens", 0)
        else:
            # fallback: response_metadata.token_usage (OpenAI 兼容格式)
            meta = getattr(response, "response_metadata", {}) or {}
            tu = meta.get("token_usage", {})
            inp = tu.get("prompt_tokens", 0)
            out = tu.get("completion_tokens", 0)

        if inp or out:
            memory = get_memory()
            memory.record_token_usage(inp, out, caller=caller, task_label=task_label)
            print(f"[Token] {caller}/{task_label}: input={inp}, output={out}, total={inp + out}")
    except Exception as e:
        print(f"[Token] 记录失败: {e}")
    return response


def track_llm_stream(llm, messages, caller: str = "unknown", task_label: str = ""):
    """
    封装 llm.stream()，返回生成器 + 在结束后自动记录 token

    用法：
        for chunk in track_llm_stream(llm, messages, "chat_expert", "chat_response"):
            # 处理 chunk
    """
    total_input = 0
    total_output = 0
    for chunk in llm.stream(messages):
        # 某些模型在最后一个 chunk 中返回 usage
        usage = getattr(chunk, "usage_metadata", None)
        if usage:
            total_input = usage.get("input_tokens", 0)
            total_output = usage.get("output_tokens", 0)
        yield chunk

    # stream 结束后记录
    if total_input or total_output:
        try:
            memory = get_memory()
            memory.record_token_usage(
                total_input, total_output, caller=caller, task_label=task_label
            )
            print(
                f"[Token] {caller}/{task_label} (stream): input={total_input}, output={total_output}"
            )
        except Exception as e:
            print(f"[Token] 流式记录失败: {e}")


def extract_selected_schemes(
    user_input: str, available_count: int, llm: ChatOpenAI = None
) -> List[int]:
    """
    从用户输入中提取要操作的方案编号（简单版本，不区分任务类型）

    Args:
        user_input: 用户输入文本
        available_count: 可用的方案总数
        llm: LLM实例（可选，用于复杂情况的识别）

    Returns:
        方案编号列表（1-indexed），如 [1, 3] 表示第1个和第3个方案
        如果返回空列表，表示操作所有方案或默认第一个

    示例：
        "评估第2个方案" -> [2]
        "评估方案1和3" -> [1, 3]
        "对第一个和第三个方案进行评估" -> [1, 3]
        "评估所有方案" -> [] (返回空列表表示所有)
        "评估" -> [] (未指定，由调用者决定默认行为)
    """

    selected = []

    # 1. 首先尝试正则匹配常见模式
    # 匹配 "第X个" 模式
    pattern1 = r"第\s*([一二三四五六七八九十\d]+)\s*个"
    matches1 = re.findall(pattern1, user_input)

    # 匹配 "方案X" 模式
    pattern2 = r"方案\s*([一二三四五六七八九十\d]+)"
    matches2 = re.findall(pattern2, user_input)

    # 匹配 "设计X" 模式
    pattern3 = r"设计\s*([一二三四五六七八九十\d]+)"
    matches3 = re.findall(pattern3, user_input)

    # 中文数字映射
    cn_num_map = {
        "一": 1,
        "二": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
        "十": 10,
        "第一": 1,
        "第二": 2,
        "第三": 3,
        "第四": 4,
        "第五": 5,
    }

    def parse_num(s: str) -> int:
        """解析数字字符串（支持中文和阿拉伯数字）"""
        s = s.strip()
        if s.isdigit():
            return int(s)
        elif s in cn_num_map:
            return cn_num_map[s]
        else:
            # 尝试解析复杂中文数字如"十一"
            if s.startswith("十"):
                if len(s) == 1:
                    return 10
                rest = s[1:]
                if rest in cn_num_map:
                    return 10 + cn_num_map[rest]
            return 0

    # 合并所有匹配结果
    all_matches = matches1 + matches2 + matches3
    for m in all_matches:
        num = parse_num(m)
        if 1 <= num <= available_count and num not in selected:
            selected.append(num)

    # 2. 检查是否要求"所有"或"全部"
    if re.search(r"(所有|全部|每个|各个)", user_input):
        return list(range(1, available_count + 1))

    # 3. 如果正则未匹配到且有LLM，尝试用LLM识别
    if not selected and llm and available_count > 1:
        try:
            extraction_prompt = f"""从用户输入识别方案编号。共有{available_count}个方案。

用户说："{user_input}"

返回JSON：{{"scheme_indices": [方案号列表], "select_all": true/false}}

没指定方案返回空列表，说"所有/全部"则select_all为true。"""

            response = track_llm_call(
                llm, [HumanMessage(content=extraction_prompt)], "utility", "extract_schemes"
            )
            result = extract_json_from_text(response.content)

            if result:
                if result.get("select_all"):
                    return list(range(1, available_count + 1))
                indices = result.get("scheme_indices", [])
                # 验证并过滤有效的编号
                selected = [i for i in indices if isinstance(i, int) and 1 <= i <= available_count]
        except Exception as e:
            print(f"[SchemeExtraction] LLM提取失败: {e}")

    # 4. 排序并返回
    selected.sort()
    return selected


def extract_task_specific_schemes(
    user_input: str, task_type: str, available_count: int, llm: ChatOpenAI
) -> List[int]:
    """
    【核心函数】从用户输入中精确提取与特定任务相关的方案编号

    这个函数是多任务序列精确识别的关键！
    它使用LLM分析复杂用户输入，区分不同任务各自对应哪些方案。

    Args:
        user_input: 完整的用户输入文本
        task_type: 当前任务类型（"evaluate", "optimize", "visualize"）
        available_count: 可用的方案总数
        llm: LLM实例

    Returns:
        方案编号列表（1-indexed），仅包含与指定任务相关的方案
        如果返回空列表，表示用户未为该任务指定方案

    示例：
        输入: "对第三个方案进行评估，然后对第一个和第五个方案进行优化"
        - task_type="evaluate" -> [3]
        - task_type="optimize" -> [1, 5]

        输入: "评估方案2，然后可视化方案1和3，最后优化所有方案"
        - task_type="evaluate" -> [2]
        - task_type="visualize" -> [1, 3]
        - task_type="optimize" -> [1, 2, 3, ...] (所有方案)
    """

    # 任务类型对应的中文关键词
    task_keywords = {
        "evaluate": ["评估", "评价", "测试", "性能分析", "分析性能", "测评"],
        "optimize": ["优化", "改进", "提升", "最大化", "最小化", "迭代"],
        "visualize": ["可视化", "展示", "显示", "查看", "画图", "绘制", "看看"],
    }

    task_name_cn = {
        "evaluate": "性能评估",
        "optimize": "优化",
        "visualize": "可视化",
    }

    keywords = task_keywords.get(task_type, [])
    task_cn = task_name_cn.get(task_type, task_type)

    print(f"[TaskSpecificExtraction] 正在提取'{task_cn}'任务相关的方案...")

    try:
        extraction_prompt = f"""你是叶片设计系统的方案选择助手。

当前任务：{task_cn}
可用方案：共 {available_count} 个（方案1 到 方案{available_count}）

用户说："{user_input}"

请理解用户想对哪些方案进行{task_cn}。用户可能用各种方式表达：
- 直接编号："方案1"、"第2个"
- 相对位置："前两个"、"最后一个"
- 全选："所有"、"全部"
- 简短确认："好的"、"继续" 通常表示接受默认（方案1）

返回JSON：
{{
    "scheme_indices": [方案编号列表],
    "select_all": true/false,
    "analysis": "你的理解"
}}"""

        response = track_llm_call(
            llm, [HumanMessage(content=extraction_prompt)], "utility", "extract_task_schemes"
        )
        result = extract_json_from_text(response.content)

        if result:
            analysis = result.get("analysis", "")
            confidence = result.get("confidence", "unknown")
            print(f"[TaskSpecificExtraction] LLM分析: {analysis} (置信度: {confidence})")

            if result.get("select_all"):
                print(
                    f"[TaskSpecificExtraction] '{task_cn}'任务: 选择所有方案 (1-{available_count})"
                )
                return list(range(1, available_count + 1))

            indices = result.get("scheme_indices", [])
            # 验证并过滤有效的编号
            valid_indices = [i for i in indices if isinstance(i, int) and 1 <= i <= available_count]
            valid_indices.sort()

            print(f"[TaskSpecificExtraction] '{task_cn}'任务: 方案 {valid_indices}")
            return valid_indices

    except Exception as e:
        print(f"[TaskSpecificExtraction] LLM提取失败: {e}")

    # 失败时回退到简单提取
    print(f"[TaskSpecificExtraction] 回退到简单模式...")
    return extract_selected_schemes(user_input, available_count, llm)


def _extract_version_info(
    user_input: str, llm: ChatOpenAI, selected_schemes: List[int]
) -> Dict[int, int]:
    """
    【版本识别】从用户输入中提取方案的版本信息

    支持的表达方式：
    - "评估方案1的v2版本"
    - "评估方案1 v2"
    - "评估第一个方案的第二版"
    - "评估方案1的历史版本2"
    - "评估方案1的上一个版本"（需要配合 memory 解析）

    Args:
        user_input: 用户输入文本
        llm: LLM实例
        selected_schemes: 已选中的方案列表

    Returns:
        Dict[方案索引, 版本号]，未指定版本的方案不在字典中
    """
    if not user_input or not selected_schemes:
        return {}

    # 快速检查：是否包含版本相关关键词（扩展关键词列表）
    version_keywords = [
        "v1",
        "v2",
        "v3",
        "v4",
        "v5",
        "v6",
        "v7",
        "v8",
        "v9",
        "v10",
        "版本",
        "version",
        "历史",
        "上一个",
        "之前的",
        "初始",
        "原始",
        "最初",
        "第一个版本",
        "第二个版本",
        "第三个版本",
        "原版",
        "修改前",
        "修改后",
    ]
    has_version_hint = any(kw in user_input.lower() for kw in version_keywords)

    if not has_version_hint:
        return {}

    print(f"[VersionExtraction] 检测到版本关键词，开始提取...")

    extraction_prompt = f"""你是版本识别助手。请从用户输入中识别用户指定的方案版本信息。

# 用户输入
"{user_input}"

# 当前相关方案
{selected_schemes}

# 版本表达方式
- "v1"、"版本1"、"初始版本"、"原版"、"修改前" = 版本1
- "v2"、"版本2"、"第二版"、"修改后" = 版本2
- "v3"、"版本3"、"第三版" = 版本3
- 依此类推...

# 重要：多版本识别
用户可能同时指定同一方案的多个版本，例如：
- "方案1 v1和方案1 v2" → 方案1需要处理v1和v2两个版本
- "方案1的初始版本和修改后版本" → 方案1需要处理v1和v2两个版本

# 返回格式（JSON）
请返回一个对象，键是方案号（字符串），值是**版本号列表**：
- 如果只有一个版本：{{"1": [2]}}
- 如果有多个版本：{{"1": [1, 2]}}
- 如果未指定版本：{{}}

请只返回JSON，不要其他内容。"""

    try:
        response = track_llm_call(
            llm, [HumanMessage(content=extraction_prompt)], "utility", "extract_version_info"
        )
        content = response.content.strip()

        # 提取JSON
        import json

        if "```" in content:
            json_match = re.search(r"```(?:json)?\s*(.*?)\s*```", content, re.DOTALL)
            if json_match:
                content = json_match.group(1)

        result = json.loads(content)
        print(f"[VersionExtraction] LLM返回: {result}")

        # 转换键为整数，处理版本列表
        version_map = {}
        for scheme_str, versions in result.items():
            try:
                scheme_idx = int(scheme_str)
                if scheme_idx not in selected_schemes:
                    continue

                # 处理版本：可能是单个数字或列表
                if isinstance(versions, list):
                    # 多版本情况：返回第一个版本（后续需要专门处理多版本评估）
                    valid_versions = [
                        int(v) for v in versions if isinstance(v, (int, float)) and v >= 1
                    ]
                    if valid_versions:
                        # 存储所有版本供后续使用
                        version_map[scheme_idx] = valid_versions
                elif isinstance(versions, (int, float)):
                    version_num = int(versions)
                    if version_num >= 1:
                        version_map[scheme_idx] = [version_num]
            except (ValueError, TypeError) as e:
                print(f"[VersionExtraction] 解析方案{scheme_str}版本失败: {e}")
                continue

        print(f"[VersionExtraction] 解析后版本映射: {version_map}")
        return version_map

    except Exception as e:
        print(f"[VersionExtraction] 版本提取失败: {e}")
        return {}


def get_available_scheme_count(design_params: Dict) -> int:
    """
    获取可用的设计方案数量

    Args:
        design_params: 设计结果字典

    Returns:
        可用方案数量
    """
    if not design_params:
        return 0

    native_designs = design_params.get("designs")
    return len(native_designs) if isinstance(native_designs, list) else 0


def normalize_task_state(state: MultiAgentState) -> MultiAgentState:
    """In-place normalization for legacy checkpoints before task dispatch."""

    normalized = normalize_task_plan(
        {
            "task_queue": state.get("task_queue", []),
            "task_contexts": state.get("task_contexts", {}),
            "task_subtypes": state.get("task_subtypes", {}),
            "task_conditions": state.get("task_conditions", {}),
            "task_parameters": state.get("task_parameters", {}),
        },
        state.get("original_user_input") or state.get("user_input", ""),
    )
    normalized = _enforce_simulation_directives(
        normalized,
        state.get("original_user_input") or state.get("user_input", ""),
    )
    state["task_queue"] = normalized["tasks"]
    state["task_contexts"] = normalized["task_contexts"]
    state["task_subtypes"] = normalized["task_subtypes"]
    state["task_conditions"] = normalized["task_conditions"]
    state["task_parameters"] = normalized["task_parameters"]
    state["has_conditional_logic"] = normalized["has_conditional_logic"]
    state["task_mode"] = normalized["mode"]
    return state


def current_task_instance_id(state: Dict[str, Any], expected_type: str = "") -> str:
    """Resolve the current stable instance id, with a base-type fallback."""

    expected_base = task_base_type(expected_type)
    task_queue = state.get("task_queue", [])
    current_index = int(state.get("current_task_index", 0) or 0)
    if isinstance(task_queue, list) and 0 <= current_index < len(task_queue):
        task_id = str(task_queue[current_index])
        if not expected_base or task_base_type(task_id) == expected_base:
            return task_id
    return expected_base


def task_display_name(state: Dict[str, Any], task_id: str, lang: str | None = None) -> str:
    """Return a subtype-aware localized task label for announcements and summaries."""

    language = lang or get_lang_from_state(state)
    task_type = task_base_type(task_id)
    subtype = (state.get("task_subtypes", {}) or {}).get(task_id, "")
    if task_type == "simulate":
        subtype_keys = {
            "cfd": "task_name_simulate_cfd",
            "structural": "task_name_simulate_structural",
            "characteristic": "task_name_simulate_characteristic",
            "postprocess": "task_name_simulate_postprocess",
        }
        return get_msg(subtype_keys.get(subtype, "task_name_simulate"), language)
    task_keys = {
        "design": "task_name_design",
        "evaluate": "task_name_evaluate",
        "visualize": "task_name_visualize",
        "optimize": "task_name_optimize",
        "chat": "task_name_chat",
    }
    return get_msg(task_keys.get(task_type, "task_name_chat"), language)


def get_current_task_context(state: Dict, task_type: str) -> str:
    """
    【核心函数】获取当前任务的专属上下文

    解决问题：当任务队列中有多个相同类型的任务时（如两个 optimize），
    LLM 返回的 task_contexts 可能使用 optimize_2、optimize_3 等键名来区分。
    本函数根据当前任务索引，智能地获取正确的任务上下文。
    """
    task_contexts = state.get("task_contexts", {})
    task_queue = state.get("task_queue", [])
    current_index = state.get("current_task_index", 0)

    if not task_contexts:
        return ""

    # 获取当前任务（可能带有后缀如 design_1）
    current_task = task_queue[current_index] if current_index < len(task_queue) else ""

    # 标准化：提取基础任务类型
    base_task_type = task_base_type(task_type)

    # 统计当前任务类型在队列中是第几个同类型任务
    same_type_count = 0
    for i, task in enumerate(task_queue):
        # 标准化队列中的任务类型进行比较
        base_task = task_base_type(task)
        if base_task == base_task_type:
            if i == current_index:
                break
            same_type_count += 1

    # 尝试多种可能的键名
    possible_keys = [
        current_task,  # 首先尝试完整的当前任务名（如 design_1）
        base_task_type if same_type_count == 0 else f"{base_task_type}_{same_type_count + 1}",
        base_task_type,  # 回退到基础键
    ]

    for key in possible_keys:
        if key in task_contexts:
            return task_contexts[key]

    return ""


def parse_task_sequence(
    user_input: str, llm: ChatOpenAI, state: MultiAgentState = None
) -> Dict[str, Any]:
    """
    智能任务规划器（增强版）- 具备上下文感知和 CoT 思考能力

    核心改进：
    1. 注入会话上下文，支持基于历史结果的智能决策
    2. 使用 System + User 分离的 Prompt 结构
    3. 加入 CoT 思考链，深度理解用户意图
    4. 识别条件逻辑（"若...则..."）和任务依赖
    5. 为后续任务预留动态改写空间

    返回：
    {
        "mode": "single" | "sequential",
        "tasks": ["design", "evaluate", ...],
        "task_contexts": {...},
        "task_subtypes": {...},
        "task_conditions": {...},
        "task_parameters": {...},
        "has_dependencies": true/false,
        "has_conditional_logic": true/false,
        "thinking": "规划思考过程"
    }
    """

    normalized_input = str(user_input or "").casefold()
    if is_b2b_postprocess_request(normalized_input):
        return normalize_task_plan(
            {
                "task_instances": [
                    {
                        "type": "simulate",
                        "subtype": "postprocess",
                        "context": user_input,
                        "condition": None,
                    }
                ],
                "thinking": "读取当前方案已有CFD结果并生成指定叶高二维云图，不重新求解",
            },
            user_input,
        )
    has_saved_design = bool(
        isinstance(state, dict)
        and (
            state.get("design_params")
            or state.get("task_results", {}).get("design")
            or state.get("performance_by_scheme")
            or state.get("evaluation_results")
        )
    )
    saved_result_query = bool(
        re.search(
            r"哪个设计|哪(?:个|一).*方案|最接近|已有|当前|刚才|上次|"
            r"方案\s*\d+.{0,10}(?:参数|性能)|"
            r"(?:它|这个方案|该方案|当前方案).{0,8}(?:参数|性能)|"
            r"(?:列出|显示|给出).*(?:设计参数|22\s*维参数|预测性能)|"
            r"(?:设计参数|22\s*维参数|预测性能).*(?:列出|显示|给出|表格)|"
            r"比较.*(?:参数|性能)|对比.*(?:参数|性能)|"
            r"(?:参数|性能).*(?:比较|对比)|哪个更好|哪个好|孰优|区别|差异",
            normalized_input,
        )
    )
    starts_new_engineering_task = bool(
        re.search(
            r"重新(?:设计|生成|评估|预测)|生成(?:新)?方案|创建(?:新)?方案|"
            r"帮我(?:设计|生成|评估|预测)|执行(?:评估|预测)|"
            r"优化|可视化|仿真|求解|cfd|numeca|cfx",
            normalized_input,
        )
    )
    if re.search(
        r"(?:不要|无需|不需要|不再|别|禁止)\s*(?:重新)?\s*"
        r"(?:设计|生成|评估|预测|优化|可视化|仿真|求解|启动)",
        normalized_input,
    ):
        starts_new_engineering_task = False
    if has_saved_design and saved_result_query and not starts_new_engineering_task:
        return normalize_task_plan(
            {
                "tasks": ["chat"],
                "task_contexts": {"chat": user_input},
                "thinking": "读取并比较已有压气机方案，不重新设计或评估",
            },
            user_input,
        )

    # ==================== 1. 获取上下文（与 Chat 智能体相同方式）====================
    # Planner/Chat/Rewrite 共享统一窗口：ContextBuilder 生成无裁剪投影，
    # 完整 LLM 请求组装后由 ContextCompressionService 在超窗时压缩并重建。
    context_summary = ""
    eval_analysis = ""

    if state:
        memory = get_memory()
        # 使用与 Chat 智能体相同的上下文生成方法
        context_result = build_memory_context(memory, state, ContextPurpose.PLANNER)
        context_summary = context_result.text
        print(f"[ContextBuilder] planner: {dict(context_result.log_metadata)}")

        # ==================== 2. 构建评估结果分析（用于智能决策）====================
        eval_results = state.get("evaluation_results", {})
        if eval_results:
            performances = []
            for idx, result in enumerate(eval_results.get("predictions") or [], start=1):
                performance = result.get("performance") if isinstance(result, dict) else None
                if isinstance(performance, dict):
                    performances.append(
                        {
                            "index": idx,
                            "MassOut": performance.get("MassOut", 0),
                            "IsEff2": performance.get("IsEff2", 0),
                            "PressRatio": performance.get("PressRatio", 0),
                        }
                    )

            if performances:
                sorted_by_flow = sorted(performances, key=lambda x: x["MassOut"], reverse=True)
                sorted_by_eff = sorted(performances, key=lambda x: x["IsEff2"], reverse=True)
                sorted_by_pr = sorted(performances, key=lambda x: x["PressRatio"], reverse=True)

                eval_analysis = f"""
## 评估结果分析（用于智能决策）
- 流量最大: 方案{sorted_by_flow[0]['index']} ({sorted_by_flow[0]['MassOut']:.3f} kg/s)
- 流量最小: 方案{sorted_by_flow[-1]['index']} ({sorted_by_flow[-1]['MassOut']:.3f} kg/s)
- 效率最高: 方案{sorted_by_eff[0]['index']} ({sorted_by_eff[0]['IsEff2']:.4f})
- 效率最低: 方案{sorted_by_eff[-1]['index']} ({sorted_by_eff[-1]['IsEff2']:.4f})
- 压比最高: 方案{sorted_by_pr[0]['index']} ({sorted_by_pr[0]['PressRatio']:.3f})
"""
                # 检查目标达成情况
                targets = state.get("performance_targets", {})
                if targets:
                    below_target = []
                    above_target = []
                    for p in performances:
                        reasons = []
                        if targets.get("MassOut") and p["MassOut"] < targets["MassOut"]:
                            reasons.append("流量")
                        if targets.get("IsEff2") and p["IsEff2"] < targets["IsEff2"]:
                            reasons.append("效率")
                        if targets.get("PressRatio") and p["PressRatio"] < targets["PressRatio"]:
                            reasons.append("压比")
                        if reasons:
                            below_target.append(f"方案{p['index']}({','.join(reasons)}不足)")
                        else:
                            above_target.append(f"方案{p['index']}")

                    if below_target:
                        eval_analysis += f"- 未达目标: {', '.join(below_target)}\n"
                    if above_target:
                        eval_analysis += f"- 已达目标: {', '.join(above_target)}\n"

    # ==================== 3. 构建 System Prompt（角色 + 上下文）====================
    system_prompt = f"""你是叶片设计系统的【智能任务规划器】。你具备深度理解能力，能够分析复杂的用户需求。

## 你的核心能力
1. 深入理解用户的复杂、连贯需求
2. 识别任务之间的依赖关系
3. 识别条件逻辑（"若...则..."、"如果...就..."）
4. 根据上下文智能解析模糊引用（"最大的"、"那个"、"上述"）
5. 为后续任务预留动态改写空间

## 可用专家
| 专家 | 任务类型 | 关键词 | 说明 |
|------|----------|--------|------|
| 设计专家 | design | 设计、生成、创建 | 生成新叶片方案 |
| 评估专家 | evaluate | 评估、性能、测试 | 评估性能指标 |
| 优化专家 | optimize | 优化、改进、提升 | 迭代优化设计 |
| 可视化专家 | visualize | 可视化、画、3D图 | 叶片几何可视化 |
| 仿真专家 | simulate | CFD、结构强度、特性线、叶高云图 | CFD流场、结构强度、characteristic 或已有结果后处理 |
| 闲聊专家 | chat | 讨论、修改参数、问答 | 对话和参数修改 |

**注意**："仿真可视化"、"仿真分析"默认指CFD流场分析；"结构强度/应力分析"指结构分析；"特性线/特性图/多转速/性能映射"必须使用 characteristic subtype；"指定叶高/span 的云图、等值线或二维流场提取"必须使用 postprocess subtype，并且只读取已有 .res。

## 当前会话上下文
{{__CONTEXT_BLOCK__}}

## 重要规划原则

1. **任务实例和条件（关键）**：
   - 每一个动作必须输出为独立 task_instances 元素，按用户要求的顺序排列，禁止按 type 去重。
   - CFD 与结构强度是两个独立 simulate 实例，subtype 分别为 cfd、structural，禁止合并；相邻、无条件且方案集合一致时按方案流水执行。存在既定性能目标时，某方案只有在 CFD 性能校核通过后才自动启动同方案结构校核；流量/压比采用相对容差，效率采用目标下限。CFD 求解收敛独立判定，仅在收敛门控启用且未通过时阻止后续流程。未达标时必须等待用户选择继续强度校核或继续优化。两个实例身份始终保持独立。
   - characteristic 中，“特性线”使用 parameters.mode="line"，未给转速时 parameters.speed_fractions=[1.0]；“特性图/多转速/性能映射”使用 mode="map"，只记录用户明确给出的转速。整图未给转速时不得自行补默认集合。
   - condition 只保存明确的“若/如果/仅当/if/unless”等执行条件；无条件任务必须为 null。
   - “目标效率0.85”“满足流量和压比目标后优化效率”中的“目标/满足”本身不是跳过优化的条件。
   - 条件任务不能省略；后续由 verify_and_rewrite_tasks 根据该实例自己的 condition 决定。

2. **模糊引用解析**：
   - 如果上下文有评估结果，"流量最大的" → 改写为 "方案X（流量最大）"
   - 如果没有评估结果，保持原描述，标记需要后续改写

3. **任务改写原则**：
   - 能确定具体方案的：直接改写（如 "方案3"）
   - 不能确定的：保留原描述 + 标记依赖

4. **区分多方案 vs 多任务**：
   - "对方案1和3评估" → 一个 evaluate 任务
   - "先评估，再可视化" → 两个任务
   - "执行CFD和结构强度校核" → 两个 simulate 任务实例，不得合并

5. **任务类型区分**：
   - "可视化叶片几何" → visualize
   - "结构强度分析/可视化" → simulate（不是visualize！）
   - "CFD仿真/流场可视化" → simulate（不是visualize！）
   - "特性线/特性图/多转速/性能映射" → simulate + subtype=characteristic
   - "把参数改成XX" → chat

6. **⚠️ 参数敏感性分析（关键规则）**：
   当用户说"研究XX参数对性能的影响"、"investigate the impact of XX on performance"、"参数扫描"、"sensitivity analysis"时：
   - 这是**参数敏感性分析**任务，必须路由到 **design** 专家（不是chat！）
   - 设计专家内置参数扫描模式：会自动基于已有方案生成多个变体，逐一评估性能
   - 正确规划：tasks=["design"]（单任务即可，设计专家会内联完成评估）
   - 错误规划：tasks=["chat", "evaluate"] ← 这样只会聊天+评估现有方案，不会做参数扫描
   - task_context示例："研究 span=0.angle_in_metal 对性能的影响，基于现有方案进行参数扫描"
   - 注意：不需要加 evaluate 和 visualize，设计专家的参数扫描模式会自动内联评估并输出结果表格

7. **⚠️ 分析已有数据（关键规则）**：
   当用户基于已有的仿真结果/评估结果进行分析时（如"分析偏差"、"对比目标"、"总结性能"、"compare CFD results"），这是**数据分析任务**：
   - 路由到 **chat** 专家（不是evaluate！）
   - chat专家能访问对话记忆中存储的所有历史数据（CFD性能指标、代理模型预测、设计目标等），直接做对比分析
   - evaluate专家只会重新运行ViT代理模型预测，**不会使用已有的CFD物理验证结果**
   - 错误规划：tasks=["evaluate"] ← 会重新跑ViT模型，忽略已有CFD结果
   - 正确规划：tasks=["chat"] ← 使用记忆中的实际CFD数据做偏差分析

8. **⚠️ 修改仿真参数后再仿真（关键规则）**：
   当用户说"换材料/change material then simulate"、"改转速再仿真"、"用钛合金重新校核"等同时包含**参数修改 + 仿真执行**时：
   - 必须规划为 **sequential** 两步：tasks=["chat", "simulate"]
   - 第一步 chat：修改仿真配置参数（材料属性、转速等）—— chat专家内置材料预设和配置修改功能
   - 第二步 simulate：使用更新后的参数执行仿真
   - 错误规划：tasks=["simulate"] ← 仿真专家不会修改材料参数，会用旧材料直接跑
   - simulate专家只负责执行仿真流程（几何→求解→后处理），不负责修改配置参数"""

    # ==================== 4. 构建 User Prompt ====================
    user_prompt = f"""请分析以下用户输入，进行任务规划。

## 用户输入
"{user_input}"

## 输出要求

请先进行思考分析，然后输出 JSON 格式的规划结果：

```json
{{
    "thinking": "你的思考过程（分析用户意图、识别依赖、条件判断）",
    "task_instances": [
        {{
            "type": "design/evaluate/visualize/optimize/simulate/chat",
            "subtype": "仅 simulate 使用 cfd/structural/characteristic/postprocess，其他为 null",
            "context": "具体、明确、后续专家可直接执行的描述",
            "condition": "仅明确条件任务填写条件，否则为 null",
            "parameters": "optimize 时填写 algorithms 数组；characteristic 时填写本轮明确给出的 canonical 参数对象，其他为 null"
        }}
    ]
}}
```

**关键**：
- 每个 context 要足够具体。如果涉及"最大"、"最好"等引用，根据上下文改写为具体方案号。
- 同一 type 可以出现多次，必须保留全部实例及原顺序。
- optimize parameters 只允许 algorithms，按用户顺序保存 ga/de/pso/es/isres/llm，禁止在数组中使用 all。
- characteristic parameters 只允许 mode、speed_fractions、design_speed_rpm、initial_back_pressure、pressure_step、min_choke_pressure、max_stall_pressure、max_iterations、binary_search_tolerance、generate_plots。
- “70%～100% 特性图”的 speed_fractions 写为 [0.7, 0.8, 0.9, 1.0]；“整个特性图”未给转速时必须省略 speed_fractions。
- 如果用户说"如果不达标就优化"，必须保留 optimize 实例，并将明确条件单独写入 condition。
- 无条件的显式优化即使描述里出现“目标、达到、满足”，condition 也必须为 null。

**条件任务示例**：
用户说: "Design a compressor with IsEff2 0.89, evaluate it, optimize if not meeting targets"
正确输出:
```json
{{
    "thinking": "用户需要设计→评估→条件优化的闭环流程",
    "task_instances": [
        {{"type": "design", "subtype": null, "context": "设计压气机叶片，目标效率0.89", "condition": null}},
        {{"type": "evaluate", "subtype": null, "context": "评估设计性能", "condition": null}},
        {{"type": "optimize", "subtype": null, "context": "优化未达标的设计", "condition": "若评估效率低于0.89"}}
    ]
}}
```

**重复仿真实例示例**：
```json
{{
    "thinking": "CFD与结构强度必须独立执行",
    "task_instances": [
        {{"type": "simulate", "subtype": "cfd", "context": "对优化后的方案3执行CFD仿真", "condition": null}},
        {{"type": "simulate", "subtype": "structural", "context": "对优化后的方案3执行结构强度校核", "condition": null}}
    ]
}}
```
"""

    # ==================== 4.5 根据语言设置追加语言指令 ====================
    lang = get_lang_from_state(state) if state else "zh"
    if lang == "en":
        user_prompt += "\n\n**IMPORTANT: Write 'thinking', every 'context', and every non-null 'condition' in English.**"

    # ==================== 5. 调用 LLM ====================
    llm_result = None
    if llm is not None:
        try:

            def _build_planning_messages(context_text: str):
                context_block = (
                    f"{context_text}\n{eval_analysis}" if context_text else f"{eval_analysis}"
                )
                if not context_block.strip():
                    context_block = "（暂无历史上下文）"
                return [
                    SystemMessage(
                        content=system_prompt.replace("__CONTEXT_BLOCK__", context_block)
                    ),
                    HumanMessage(content=user_prompt),
                ]

            # Planner 与 Chat/Rewrite 共用统一窗口：完整历史进入投影，仅超窗时压缩。
            if state:
                response, _compression_outcome = run_contextual_llm_call(
                    llm,
                    get_memory(),
                    state,
                    ContextPurpose.PLANNER,
                    build_messages=_build_planning_messages,
                    invoke=lambda messages: track_llm_call(
                        llm, messages, "coordinator", "task_planning"
                    ),
                )
            else:
                response = track_llm_call(
                    llm,
                    _build_planning_messages(""),
                    "coordinator",
                    "task_planning",
                )
            result = extract_json_from_text(response.content)

            thinking = result.get("thinking", "无") if result else "解析失败"
            print(f"[TaskPlanner] 思考: {thinking[:150]}...")

            if result and ("task_instances" in result or "tasks" in result):
                preview = result.get("task_instances", result.get("tasks"))
                print(f"[TaskPlanner] 规划结果: {preview}")
                llm_result = result
        except Exception as e:
            print(f"[TaskPlanner] LLM解析失败: {e}")

    # ==================== 6. 处理 LLM 结果 ====================
    if llm_result:
        normalized = normalize_task_plan(llm_result, user_input)
        normalized = _enforce_simulation_directives(normalized, user_input)
        normalized = _enforce_non_simulation_directives(normalized, user_input)
        final_tasks = normalized["tasks"]
        task_contexts = normalized["task_contexts"]

        if not final_tasks:
            print("[TaskPlanner] LLM 返回的任务列表无有效白名单任务，进入关键词回退")
            llm_result = None

        if final_tasks:
            print(f"[TaskPlanner] 任务描述改写结果:")
            for task, ctx in task_contexts.items():
                ctx_preview = ctx[:60] + "..." if len(ctx) > 60 else ctx
                print(f"    {task}: {ctx_preview}")
            return normalized

    # ==================== Fallback：关键词匹配（仅当LLM失败时）====================
    print(
        "[TaskPlanner] 使用快速关键词规划..."
        if llm is None
        else "[TaskPlanner] LLM解析失败，使用关键词匹配..."
    )

    # 定义 user_lower 用于关键词匹配
    return parse_fast_task_sequence(user_input)


def analyze_intent_type(state: MultiAgentState, user_input: str, llm: ChatOpenAI) -> Dict[str, Any]:
    """
    意图类型分析器：判断用户是新任务、继续任务还是使用已有结果

    返回：
    {
        "intent_type": "new" | "continue" | "use_existing" | "sequence",
        "use_existing_result": true/false/null,
        "reason": "判断理由"
    }
    """
    if is_b2b_postprocess_request(user_input):
        return {
            "intent_type": "use_existing",
            "use_existing_result": True,
            "reason": "叶高二维云图读取已有CFD结果，不创建新的求解任务",
        }

    # 获取上下文信息
    last_task = state.get("last_task")
    has_design = (
        state.get("design_params") is not None
        or state.get("task_results", {}).get("design") is not None
    )
    has_eval = (
        state.get("evaluation_results") is not None
        or state.get("task_results", {}).get("evaluate") is not None
    )
    pending_agent = state.get("pending_agent")

    # 计算距离上次任务的时间（如果有）
    last_time = state.get("last_task_time")
    time_since_last = None
    if last_time:
        try:
            if isinstance(last_time, (int, float)):
                time_since_last = time.time() - last_time
            elif isinstance(last_time, str):
                # 从 JSON 恢复的 ISO 格式时间戳
                from datetime import datetime

                dt = datetime.fromisoformat(last_time)
                time_since_last = time.time() - dt.timestamp()
        except (ValueError, TypeError, OSError):
            time_since_last = None

    analyze_prompt = f"""你是叶片设计系统的意图分析助手。

当前状态：
- 上次任务：{last_task or "无"}
- 已有设计：{has_design}，已有评估：{has_eval}
- 系统等待补充：{pending_agent or "否"}

用户说："{user_input}"

请判断用户意图：
- **new**：开始全新任务（明确说"新的"、"重新"，或首次提问）
- **continue**：回应系统询问，补充参数（如简短数值回答）
- **use_existing**：对已有结果继续操作（如"评估一下"、"优化它"）
- **sequence**：多任务序列（"先设计，再评估"）

理解隐含意图：用户刚设计完说"评估一下"，显然是想评估刚才的结果。

返回JSON：
{{
    "intent_type": "new/continue/use_existing/sequence",
    "use_existing_result": true/false/null,
    "reason": "简短理由"
}}"""

    try:
        if llm is None:
            raise LookupError("deterministic intent analysis requested")
        response = track_llm_call(
            llm, [HumanMessage(content=analyze_prompt)], "coordinator", "intent_analysis"
        )
        result = extract_json_from_text(response.content)

        if result and "intent_type" in result:
            print(
                f"[IntentAnalyzer] 意图类型: {result.get('intent_type')}, 原因: {result.get('reason', '')}"
            )
            return result
    except Exception as e:
        if llm is not None:
            print(f"[IntentAnalyzer] LLM分析失败: {e}")

    # Fallback：基于规则判断
    user_lower = user_input.lower()

    # 检查是否是多任务序列
    if any(kw in user_lower for kw in ["然后", "接着", "再", "之后"]):
        return {
            "intent_type": "sequence",
            "use_existing_result": None,
            "reason": "检测到顺序关键词",
        }

    # 检查是否明确新任务
    if any(kw in user_lower for kw in ["新的", "重新", "另一个", "换个"]):
        return {"intent_type": "new", "use_existing_result": False, "reason": "检测到新任务关键词"}

    # 检查是否使用已有结果
    if any(kw in user_lower for kw in ["刚才", "那个", "这个设计", "它", "直接"]):
        return {
            "intent_type": "use_existing",
            "use_existing_result": True,
            "reason": "检测到引用关键词",
        }

    # 如果有pending_agent，可能是继续补充参数
    if pending_agent:
        # 检查是否主要是数字
        has_numbers = bool(re.search(r"\d+\.?\d*", user_input))
        if has_numbers:
            return {
                "intent_type": "continue",
                "use_existing_result": None,
                "reason": "正在补充参数",
            }

    # 如果刚完成设计且用户提到评估/可视化
    if has_design and last_task == "design":
        if any(kw in user_lower for kw in ["评估", "性能", "画", "图", "可视化"]):
            return {
                "intent_type": "use_existing",
                "use_existing_result": None,
                "reason": "可能想用已有设计",
            }

    # 如果有设计结果且用户提到优化（类似评估/可视化的处理）
    if has_design and any(kw in user_lower for kw in ["优化", "改进", "提升", "提高", "改善"]):
        return {
            "intent_type": "use_existing",
            "use_existing_result": None,
            "reason": "可能想用已有设计进行优化",
        }

    return {"intent_type": "new", "use_existing_result": False, "reason": "默认为新任务"}


def extract_22d_from_design_result(design_result: Dict) -> Dict[str, float]:
    """
    从设计结果中提取22维参数

    Args:
        design_result: 设计工具返回的结果

    Returns:
        22维参数字典
    """
    if not design_result:
        return {}

    designs = design_result.get("designs")
    if not isinstance(designs, list) or not designs:
        return {}
    first_design = designs[0]
    if not isinstance(first_design, dict):
        return {}
    params = first_design.get("params_by_name")
    if not isinstance(params, dict):
        return {}
    return {name: float(params[name]) for name in BLADE_22D_PARAMS_ORDER if name in params}


def store_task_result(state: MultiAgentState, task: str) -> None:
    """
    存储任务结果到state

    Args:
        state: 当前状态
        task: 任务类型 (design/evaluate/visualize/optimize)
    """
    if "task_results" not in state or state["task_results"] is None:
        state["task_results"] = {}

    task_id = current_task_instance_id(state, task)
    if task == "design" and state.get("design_params"):
        state["task_results"][task_id] = state["design_params"]
    elif task == "evaluate" and state.get("evaluation_results"):
        state["task_results"][task_id] = state["evaluation_results"]
    elif task == "visualize" and state.get("visualization_path"):
        state["task_results"][task_id] = state["visualization_path"]
    elif task == "optimize" and state.get("optimization_result"):
        state["task_results"][task_id] = state["optimization_result"]
    elif task == "simulate" and state.get("final_result"):
        state["task_results"][task_id] = state["final_result"]
    elif task == "characteristic" and state.get("final_result"):
        state["task_results"][task_id] = state["final_result"]

    state["last_task"] = task
    state["last_task_time"] = time.time()

    print(f"[ResultStore] 存储 {task_id} 结果, last_task={task}")


def _compressor_workspace_update(state: MultiAgentState) -> dict[str, Any]:
    """Synchronize the active legacy compressor graph with the shared Web workspace."""

    snapshot = project_component_workspace(state)
    workspaces = deepcopy(state.get("component_workspaces") or {})
    workspaces["compressor"] = deepcopy(snapshot)
    state["component_workspaces"] = workspaces
    design_params = state.get("design_params")
    return {
        "component_id": "compressor",
        "component_state": snapshot,
        "design_params": (deepcopy(design_params) if isinstance(design_params, dict) else None),
    }


def _handle_next_task(
    state: MultiAgentState,
    current_task: str,
    response_msg: str,
    image_path: str = None,
    json_path: str = None,
    already_streamed: bool = False,
    phase: str = "completed",
) -> MultiAgentState:
    """
    处理多任务序列中的下一个任务

    Args:
        state: 当前状态
        current_task: 刚完成的任务类型
        response_msg: 当前任务的响应消息
        image_path: 当前任务产生的图片路径（可选）
        json_path: 当前任务产生的3D数据路径（可选）
        already_streamed: 结果是否已通过LLM流式输出推送到前端（避免重复发送）
        phase: 当前任务的标准阶段状态

    Returns:
        更新后的状态
    """
    task_queue = state.get("task_queue", [])
    current_index = state.get("current_task_index", 0)
    total_tasks = len(task_queue)

    # ==================== 安全校验：防止索引越界 ====================
    if total_tasks == 0 or current_index >= total_tasks:
        print(
            f"[_handle_next_task] 警告：task_queue为空或索引越界 (index={current_index}, total={total_tasks})，直接结束"
        )
        state["next_action"] = EdgeConditions.TO_END
        state["final_result"] = response_msg
        return state

    current_task_id = current_task_instance_id(state, current_task)
    current_task_type = task_base_type(current_task_id)
    current_subtype = (state.get("task_subtypes", {}) or {}).get(current_task_id)

    # ==================== 新增：累积中间结果 ====================
    # 将当前任务的结果累积到 accumulated_results 中
    if "accumulated_results" not in state or state.get("accumulated_results") is None:
        state["accumulated_results"] = []

    # 添加当前任务的结果
    task_result_item = {
        "task": current_task_type,
        "task_id": current_task_id,
        "subtype": current_subtype,
        "task_name": task_display_name(state, current_task_id),
        "result": response_msg,
        "phase": phase,
    }
    if image_path:
        task_result_item["image_path"] = image_path
    if json_path:
        task_result_item["json_path"] = json_path
    state["accumulated_results"].append(task_result_item)

    # ==================== 将子任务结果写入 Memory（跨会话持久化）====================
    try:
        from engine_agent.agents.session import get_memory

        memory = get_memory()
        if response_msg and len(response_msg.strip()) > 0:
            memory.add_assistant_message(response_msg, turn_id=state.get("turn_id"))
    except Exception:
        pass

    # ==================== 发送当前任务结果到前端（跳过已流式输出的）====================
    if not already_streamed:
        _send_task_result(
            task=current_task_type,
            result=response_msg,
            task_index=current_index + 1,
            total_tasks=total_tasks,
            image_path=image_path,
            json_path=json_path,
            task_id=current_task_id,
            task_type=current_task_type,
            subtype=current_subtype,
            phase=phase,
            component_id="compressor",
            workspace_update=_compressor_workspace_update(state),
        )
    else:
        print(f"[_handle_next_task] 跳过 _send_task_result（已通过LLM流式输出）")

    if current_index + 1 < len(task_queue):
        # 还有后续任务
        state["current_task_index"] = current_index + 1
        next_task = task_queue[current_index + 1]
        lang = get_lang_from_state(state)

        if phase == "completed":
            transition_msg = (
                "\n\n"
                + get_msg(
                    "task_n_of_total_complete",
                    lang,
                    current=current_index + 1,
                    total=len(task_queue),
                    next_task=task_display_name(state, next_task, lang),
                )
                + "\n"
            )
        else:
            phase_labels = {
                "partial": ("Ended early; results are usable", "提前结束，结果可用"),
                "waiting": ("Waiting for user choice", "等待用户选择"),
                "skipped": ("Skipped", "已跳过"),
                "cancelled": ("Cancelled", "已取消"),
                "failed": ("Failed", "失败"),
                "started": ("Started", "已启动"),
            }
            phase_label = phase_labels.get(phase, phase_labels["failed"])[0 if lang == "en" else 1]
            transition_msg = (
                f"\n\n任务 {current_index + 1}/{len(task_queue)}：{phase_label}\n"
                if lang != "en"
                else (f"\n\nTask {current_index + 1}/{len(task_queue)}: " f"{phase_label}\n")
            )
        transition_msg += "─" * 50

        state["use_existing_result"] = True  # 后续任务默认使用已有结果
        state["partial_blade_params"] = {}  # 清除累积参数
        state["next_action"] = "to_coordinator"  # 返回协调者进行下一任务调度

        log_collaboration(
            state,
            state.get("current_agent", "unknown"),
            AgentNames.COORDINATOR,
            (
                get_msg("log_task_complete_next", lang, task=current_task_id)
                if phase == "completed"
                else f"{current_task_id} phase={phase}"
            ),
            {
                "task_id": current_task_id,
                "task_type": current_task_type,
                "subtype": current_subtype,
                "next_task": next_task,
            },
        )

        # 只保留过渡提示，不重复结果内容（结果已通过 SSE _send_task_result 实时推送）
        state["final_result"] = transition_msg.strip()

        return state
    else:
        # 所有任务完成 - 由于SSE已经实时发送了每个任务的结果，这里只发送简单的完成提示
        accumulated = state.get("accumulated_results", [])
        lang = get_lang_from_state(state)

        print(f"[_handle_next_task] 所有任务完成，汇总 {len(accumulated)} 个结果")

        completed_names = []
        invalid_simulation_names = []
        for item in accumulated:
            item_task_id = item.get("task_id", item.get("task", "chat"))
            item_name = item.get("task_name") or task_display_name(state, item_task_id, lang)
            if task_base_type(
                item_task_id
            ) == "simulate" and not task_result_contract.simulation_result_is_complete(
                state, item_task_id
            ):
                invalid_simulation_names.append(item_name)
            else:
                completed_names.append(item_name)

        if invalid_simulation_names:
            if lang == "zh":
                summary = "⚠️ **任务序列已结束，但部分仿真未通过完成校验**"
                if completed_names:
                    summary += f"\n\n✅ **通过完成校验（{len(completed_names)}）**: " + " → ".join(
                        completed_names
                    )
                summary += "\n\n⚠️ **未通过完成校验**: " + "、".join(invalid_simulation_names)
            else:
                summary = (
                    "⚠️ **Task sequence ended, but some simulations failed "
                    "completion validation**"
                )
                if completed_names:
                    summary += (
                        f"\n\n✅ **Passed completion validation ({len(completed_names)})**: "
                        + " → ".join(completed_names)
                    )
                summary += "\n\n⚠️ **Failed completion validation**: " + ", ".join(
                    invalid_simulation_names
                )
            summary += "\n\n" + get_msg("tasks_detail_shown_above", lang)
            state["final_result"] = summary
            state["messages"].append(AIMessage(content=summary))
        elif len(accumulated) > 1:
            summary = get_msg("multi_task_all_complete", lang) + "\n\n"
            summary += (
                get_msg(
                    "tasks_completed",
                    lang,
                    tasks=" → ".join(completed_names),
                    n=len(completed_names),
                )
                + "\n\n"
            )
            summary += get_msg("tasks_detail_shown_above", lang)
            state["final_result"] = summary
            state["messages"].append(AIMessage(content=summary))
            print(f"[_handle_next_task] 多任务完成提示已生成")
        else:
            # 只有一个任务，直接显示
            state["final_result"] = response_msg

        state["next_action"] = EdgeConditions.TO_END
        return state


def _emit_task_decision(
    state: MultiAgentState,
    task_id: str,
    decision: str,
    reason: str,
    evidence: List[Dict[str, Any]] | None = None,
) -> None:
    safe_reason = _bounded_text(reason, 240)
    record = {
        "task_id": task_id,
        "task_type": task_base_type(task_id),
        "subtype": (state.get("task_subtypes", {}) or {}).get(task_id),
        "decision": decision,
        "reason": safe_reason,
        "evidence_count": len(evidence or []),
        "turn_id": state.get("turn_id"),
    }
    task_result_callback = callbacks.get_task_result_callback()
    if task_result_callback:
        try:
            task_result_callback(
                {
                    "stage": "task_decision",
                    "task": record["task_type"],
                    **record,
                    "evidence": evidence or [],
                }
            )
        except Exception as exc:
            print(f"[TaskVerifier] task_decision 推送失败: {type(exc).__name__}")
    print(
        "[EngineAgentEvent] "
        + json.dumps(
            {"event": "task_decision", **record},
            ensure_ascii=False,
            sort_keys=True,
        )
    )


def _rewrite_task_reference(
    state: MultiAgentState,
    completed_task: str,
    task_id: str,
    original_context: str,
) -> None:
    """Rewrite references without granting the LLM authority to skip a task."""

    try:
        memory = get_memory()
        context_result = build_memory_context(memory, state, ContextPurpose.REWRITE)
        prompt = f"""你是任务引用改写助手。你只能把模糊引用改写成具体方案号，
无权决定是否执行或跳过任务。

当前会话上下文：
{{__CONTEXT_BLOCK__}}

刚完成的任务：{completed_task}
待改写任务：{original_context}

返回JSON：
{{
  "rewritten_context": "具体且可执行的任务描述",
  "target_schemes": [方案号]
}}"""

        def _build_rewrite_messages(context_text: str):
            return [HumanMessage(content=prompt.replace("__CONTEXT_BLOCK__", context_text))]

        # Rewrite 与 Planner/Chat 共用统一窗口，仅在超窗时压缩。
        rewrite_llm = create_llm(temperature=0.1)
        response, _compression_outcome = run_contextual_llm_call(
            rewrite_llm,
            memory,
            state,
            ContextPurpose.REWRITE,
            build_messages=_build_rewrite_messages,
            invoke=lambda messages: track_llm_call(
                rewrite_llm,
                messages,
                "coordinator",
                "task_reference_rewrite",
            ),
        )
        result = extract_json_from_text(response.content)
        rewritten = _bounded_text(result.get("rewritten_context")) if result else ""
        if not rewritten:
            return
        task_contexts = state.get("task_contexts", {}) or {}
        task_contexts[task_id] = rewritten
        state["task_contexts"] = task_contexts
        task_result_callback = callbacks.get_task_result_callback()
        if task_result_callback:
            task_result_callback(
                {
                    "stage": "task_rewritten",
                    "task": task_base_type(task_id),
                    "task_id": task_id,
                    "original": original_context[:100],
                    "rewritten": rewritten[:100],
                }
            )
    except Exception as exc:
        print(f"[TaskVerifier] 引用改写失败: {exc}，保持原任务描述")


def _mark_condition_unknown(
    state: MultiAgentState, task_id: str, condition: str, reason: str
) -> MultiAgentState:
    lang = get_lang_from_state(state)
    task_type = task_base_type(task_id)
    if lang == "en":
        question = (
            f"I cannot verify the condition for {task_display_name(state, task_id, lang)} "
            f"from numeric evidence: {condition}. Please provide the missing result or "
            "confirm whether to execute it."
        )
    else:
        question = (
            f"目前缺少数值证据，无法判断“{condition}”是否成立。\n\n"
            f"请补充相关结果，或明确确认是否执行{task_display_name(state, task_id, lang)}。"
        )
    pending = {
        "task_id": task_id,
        "task_type": task_type,
        "subtype": (state.get("task_subtypes", {}) or {}).get(task_id),
        "condition": condition,
        "reason": reason,
        "decision": "unknown",
    }
    task_queue = state.get("task_queue", []) or []
    current_index = int(state.get("current_task_index", 0) or 0)
    remaining_queue = list(task_queue[current_index:])
    remaining_ids = set(remaining_queue)
    remaining_contexts = {
        key: value
        for key, value in (state.get("task_contexts", {}) or {}).items()
        if key in remaining_ids
    }
    remaining_subtypes = {
        key: value
        for key, value in (state.get("task_subtypes", {}) or {}).items()
        if key in remaining_ids
    }
    # Explicit confirmation is an override for this unknown condition.  The
    # resumed plan therefore omits only the current condition and keeps later
    # instance conditions intact.
    remaining_conditions = {
        key: value
        for key, value in (state.get("task_conditions", {}) or {}).items()
        if key in remaining_ids and key != task_id
    }
    state["pending_action"] = {
        "kind": "execute_task_plan",
        "task_queue": remaining_queue,
        "task_contexts": remaining_contexts,
        "task_subtypes": remaining_subtypes,
        "task_conditions": remaining_conditions,
        "selected_scheme_indices": list(state.get("selected_scheme_indices", []) or []),
        "source_turn_id": state.get("turn_id"),
        "condition_override_task_id": task_id,
        "original_condition": condition,
    }
    agent_by_task = {
        "design": AgentNames.DESIGN_EXPERT,
        "evaluate": AgentNames.EVALUATION_EXPERT,
        "visualize": AgentNames.VISUALIZATION_EXPERT,
        "optimize": AgentNames.OPTIMIZATION_EXPERT,
        "simulate": AgentNames.SIMULATION_EXPERT,
        "chat": AgentNames.CHAT_EXPERT,
    }
    state["waiting_for_user"] = True
    state["user_question"] = question
    state["final_result"] = question
    state["pending_agent"] = agent_by_task.get(task_type)
    state["pending_condition"] = pending
    state["pending_task_decision"] = pending
    messages = state.setdefault("messages", [])
    if not messages or getattr(messages[-1], "content", None) != question:
        messages.append(AIMessage(content=question))
    return state


def verify_and_rewrite_tasks(state: MultiAgentState, completed_task: str) -> MultiAgentState:
    """Rewrite references and decide only the current task instance's condition."""

    normalize_task_state(state)
    task_queue = state.get("task_queue", [])
    current_index = int(state.get("current_task_index", 0) or 0)
    if current_index >= len(task_queue):
        return state

    task_id = task_queue[current_index]
    task_type = task_base_type(task_id)
    task_contexts = state.get("task_contexts", {}) or {}
    original_context = task_contexts.get(task_id, "")
    ambiguous_patterns = (
        "最大",
        "最小",
        "最高",
        "最低",
        "最好",
        "最差",
        "那个",
        "这个",
        "上述",
        "刚才的",
        "该方案",
        "highest",
        "lowest",
        "best",
        "worst",
    )
    if any(pattern in original_context.lower() for pattern in ambiguous_patterns):
        _rewrite_task_reference(state, completed_task, task_id, original_context)

    condition = _bounded_text((state.get("task_conditions", {}) or {}).get(task_id))
    if not condition:
        reason = "当前任务实例没有显式条件，必须执行"
        print(f"[TaskVerifier] {task_id}: unconditional_execute")
        _emit_task_decision(state, task_id, "unconditional_execute", reason)
        return state

    result = evaluate_task_condition(condition, state)
    decision = result["decision"]
    reason = result["reason"]
    evidence = result.get("evidence", [])
    _emit_task_decision(state, task_id, f"condition_{decision}", reason, evidence)

    if decision == "execute":
        print(f"[TaskVerifier] {task_id}: condition_execute")
        return state
    if decision == "skip":
        print(f"[TaskVerifier] {task_id}: condition_skip - {reason}")
        state["current_task_index"] = current_index + 1
        return verify_and_rewrite_tasks(state, completed_task)

    print(f"[TaskVerifier] {task_id}: condition_unknown - {reason}")
    return _mark_condition_unknown(state, task_id, condition, reason)


__all__ = [
    "parse_user_blade_params",
    "validate_blade_params",
    "format_missing_params_question",
    "trigger_followup_question",
    "is_followup_response",
    "clear_followup_state",
    "derive_pending_interaction",
    "format_invalid_params_message",
    "format_missing_required_params_message",
    "create_llm",
    "track_llm_call",
    "track_llm_stream",
    "extract_json_from_text",
    "extract_selected_schemes",
    "extract_task_specific_schemes",
    "_extract_version_info",
    "get_available_scheme_count",
    "OPTIMIZATION_ALGORITHMS",
    "normalize_optimization_algorithms",
    "parse_optimization_algorithms",
    "CHARACTERISTIC_PARAMETER_FIELDS",
    "normalize_speed_fractions",
    "normalize_characteristic_parameters",
    "parse_characteristic_parameters",
    "task_base_type",
    "current_task_instance_id",
    "normalize_task_plan",
    "normalize_task_state",
    "task_display_name",
    "get_current_task_context",
    "parse_task_sequence",
    "analyze_intent_type",
    "extract_22d_from_design_result",
    "store_task_result",
    "_handle_next_task",
    "evaluate_task_condition",
    "verify_and_rewrite_tasks",
]
