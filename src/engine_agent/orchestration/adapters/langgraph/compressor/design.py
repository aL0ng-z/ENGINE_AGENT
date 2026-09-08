"""Compressor design expert, including parameter-sweep execution."""

from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage

from engine_agent.orchestration.adapters.langgraph.compressor.prompts import (
    get_lang_from_state,
    get_msg,
)
from engine_agent.orchestration.adapters.langgraph.compressor.design_state import (
    invalidate_whole_engine_geometry,
)
from engine_agent.orchestration.adapters.langgraph.shared.callbacks import (
    _send_task_result,
    _send_thinking,
)
from engine_agent.orchestration.adapters.langgraph.compressor.planning import (
    BLADE_22D_PARAMS,
    BLADE_22D_PARAMS_ORDER,
    _compressor_workspace_update,
    _handle_next_task,
    clear_followup_state,
    create_llm,
    extract_json_from_text,
    get_current_task_context,
    is_followup_response,
    store_task_result,
    task_base_type,
    track_llm_call,
    trigger_followup_question,
)
from engine_agent.agents.session import get_memory
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    EdgeConditions,
    MultiAgentState,
    log_collaboration,
)
from engine_agent.tooling.adapters.agent_execution import (
    current_execution_settings,
    current_tool_execution,
    invoke_registered_tool,
)
from engine_agent.platform.design_identity import design_task_id_for_execution

import re

_SWEEP_CONFIRM_KEYWORDS = [
    "确认",
    "默认",
    "好的",
    "ok",
    "确定",
    "可以",
    "行",
    "confirm",
    "yes",
    "sure",
    "go ahead",
    "proceed",
]


def _parse_small_scheme_count(value: str) -> int | None:
    token = str(value or "").strip().lower()
    if token.isdigit():
        return int(token)
    english = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
    }
    if token in english:
        return english[token]
    chinese_digits = {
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
    if token in chinese_digits:
        return chinese_digits[token]
    if token == "十":
        return 10
    if token.startswith("十") and token[1:] in chinese_digits:
        return 10 + chinese_digits[token[1:]]
    if token.endswith("十") and token[:-1] in chinese_digits:
        return chinese_digits[token[:-1]] * 10
    return None


def _parse_sweep_configuration(
    text: str, parameter_min: float, parameter_max: float, confirmation_uses_default: bool = False
) -> Tuple[float, float, int, bool]:
    """解析扫描范围和采样数量，并返回用户是否显式提供了扫描设置。"""
    text_lower = (text or "").lower()
    number_match = re.search(r"(\d+)\s*(?:个|种|组|步|点|steps?|variants?|points?)", text_lower)
    step_match = re.search(r"(?:步长|step\s*(?:size)?)[为是:=\s]*([0-9.]+)", text_lower)
    range_match = re.search(r"(?:从|from)\s*([0-9.]+)\s*(?:到|to)\s*([0-9.]+)", text_lower)
    has_explicit_settings = bool(number_match or step_match or range_match)

    sweep_min, sweep_max = parameter_min, parameter_max
    num_points = 5

    # 反问恢复分支原有语义：只要回答中含确认词，就完整采用默认配置。
    if confirmation_uses_default and any(
        keyword in text_lower for keyword in _SWEEP_CONFIRM_KEYWORDS
    ):
        return sweep_min, sweep_max, num_points, has_explicit_settings

    if range_match:
        sweep_min = max(float(range_match.group(1)), parameter_min)
        sweep_max = min(float(range_match.group(2)), parameter_max)
    if number_match:
        num_points = max(3, min(int(number_match.group(1)), 20))
    if step_match:
        step = float(step_match.group(1))
        if step > 0:
            num_points = max(3, int((sweep_max - sweep_min) / step) + 1)

    return sweep_min, sweep_max, num_points, has_explicit_settings


def _generate_sweep_values(
    sweep_min: float, sweep_max: float, num_points: int, base_value: float
) -> List[float]:
    """均匀生成扫描值，并用基准值替换距离最近的采样点。"""
    import numpy as np

    sweep_values = np.linspace(sweep_min, sweep_max, num_points).tolist()
    closest_idx = min(
        range(len(sweep_values)), key=lambda index: abs(sweep_values[index] - base_value)
    )
    sweep_values[closest_idx] = base_value
    return sorted(set(round(value, 4) for value in sweep_values))


def _build_sweep_variants(
    base_scheme: Dict[str, Any], sweep_param_key: str, sweep_values: List[float]
) -> List[List[float]]:
    """基于已有方案构建符合模型 22 维固定顺序的扫描变体。"""
    short_to_long = {}
    for scheme_key in base_scheme:
        for short_key in BLADE_22D_PARAMS_ORDER:
            if (
                scheme_key == short_key
                or scheme_key.startswith(short_key + "（")
                or scheme_key.startswith(short_key + "(")
            ):
                short_to_long[short_key] = scheme_key
                break

    variants = []
    for value in sweep_values:
        variant = dict(base_scheme)
        long_key = short_to_long.get(sweep_param_key, sweep_param_key)
        variant[long_key] = value
        variants.append(
            [
                variant.get(short_to_long.get(key, key), BLADE_22D_PARAMS[key]["default"])
                for key in BLADE_22D_PARAMS_ORDER
            ]
        )
    return variants


def _format_sweep_response(
    lang: str,
    sweep_param_key: str,
    base_value: float,
    sweep_min: float,
    sweep_max: float,
    sweep_values: List[float],
    eval_result: Dict[str, Any],
) -> str:
    """按既有中英文文案生成参数扫描结果表格。"""
    parameter_info = BLADE_22D_PARAMS[sweep_param_key]
    parameter_name = parameter_info["name"]
    unit = parameter_info["unit"]
    baseline_marker = " \u2b05 baseline" if lang == "en" else " \u2b05 \u57fa\u51c6"

    if lang == "en":
        response = f"📊 **Sensitivity Analysis: Effect of {parameter_name} ({sweep_param_key}) on Performance**\n\n"
        response += f"Baseline: Scheme 1 ({sweep_param_key} = {base_value}{unit})\n"
        response += f"Sweep range: {sweep_min} ~ {sweep_max}{unit}, {len(sweep_values)} points\n\n"
        response += (
            f"| {parameter_name} | Mass Flow (kg/s) | Total Pressure Ratio | "
            "Isentropic Efficiency |\n"
        )
    else:
        response = (
            f"📊 **参数敏感性分析结果：{parameter_name}（{sweep_param_key}）对性能的影响**\n\n"
        )
        response += f"基准方案：方案1（{sweep_param_key} = {base_value}{unit}）\n"
        response += f"扫描范围：{sweep_min} ~ {sweep_max}{unit}，共 {len(sweep_values)} 个点\n\n"
        response += f"| {parameter_name} | 流量 (kg/s) | 总压比 | 等熵效率 |\n"
    response += "|:---:|:---:|:---:|:---:|\n"

    predictions = list(eval_result.get("predictions") or [])
    for index, value in enumerate(sweep_values):
        prediction = predictions[index].get("performance", {}) if index < len(predictions) else {}
        flow = prediction.get("MassOut")
        IsEff2 = prediction.get("IsEff2")
        PressRatio = prediction.get("PressRatio")
        if flow is not None and IsEff2 is not None and PressRatio is not None:
            marker = baseline_marker if abs(value - base_value) < 1e-6 else ""
            response += (
                f"| {value}{unit}{marker} | {flow:.3f} | {PressRatio:.4f} | " f"{IsEff2:.4f} |\n"
            )

    if lang == "en":
        response += (
            f"\n> 💡 Evaluated {len(sweep_values)} variants, observing {parameter_name} "
            f"impact from {sweep_min} to {sweep_max}."
        )
    else:
        response += (
            f"\n> 💡 共评估了 {len(sweep_values)} 个变体，观察 {parameter_name} "
            f"从 {sweep_min} 到 {sweep_max} 的性能变化趋势。"
        )
    return response


def _format_response_number(value: Any) -> str:
    """Render one generated-design value without exposing Python float noise."""
    try:
        return f"{float(value):.8g}"
    except (TypeError, ValueError):
        return "N/A"


def _design_parameter_mapping(design: Dict[str, Any]) -> Dict[str, Any]:
    """Return the canonical 22D parameter mapping carried by one design."""
    params_by_name = design.get("params_by_name")
    if isinstance(params_by_name, dict) and params_by_name:
        return params_by_name
    params_22d = design.get("params_22d")
    if isinstance(params_22d, (list, tuple)) and len(params_22d) == len(BLADE_22D_PARAMS_ORDER):
        return dict(zip(BLADE_22D_PARAMS_ORDER, params_22d, strict=True))
    return {}


def _format_generated_design_response(
    designs: List[Dict[str, Any]], targets: Dict[str, Any], lang: str
) -> str:
    """Present generated geometry variables first and predictions as supporting data."""
    is_english = lang == "en"
    response_lines = [
        "✅ Centrifugal compressor design completed" if is_english else "✅ 离心压气机设计完成",
        "",
        (
            f"Targets: mass flow={targets['MassOut']} kg/s, "
            f"total pressure ratio={targets['PressRatio']}, "
            f"isentropic efficiency={targets['IsEff2']}"
            if is_english
            else f"目标：流量={targets['MassOut']} kg/s，总压比={targets['PressRatio']}，"
            f"等熵效率={targets['IsEff2']}"
        ),
        "",
        (
            "Design parameters (22D, canonical model-input order):"
            if is_english
            else "设计参数（22维，按模型输入顺序）："
        ),
    ]

    # Keep wide multi-scheme replies readable by placing at most four schemes
    # in one parameter table. Every generated scheme is still included.
    for start in range(0, len(designs), 4):
        group = designs[start : start + 4]
        if start:
            response_lines.append("")
        labels = [
            (
                f"Scheme {design.get('rank', start + index + 1)}"
                if is_english
                else f"方案 {design.get('rank', start + index + 1)}"
            )
            for index, design in enumerate(group)
        ]
        parameter_header = "Parameter" if is_english else "参数"
        response_lines.append(f"| {parameter_header} | " + " | ".join(labels) + " |")
        response_lines.append("|:---|" + "---:|" * len(group))
        mappings = [_design_parameter_mapping(design) for design in group]
        for parameter_name in BLADE_22D_PARAMS_ORDER:
            values = [_format_response_number(mapping.get(parameter_name)) for mapping in mappings]
            response_lines.append(f"| `{parameter_name}` | " + " | ".join(values) + " |")

    response_lines.extend(
        [
            "",
            (
                "Predicted performance (surrogate-model estimate, not CFD results):"
                if is_english
                else "预测性能（代理模型预测，并非 CFD 实际结果）："
            ),
            (
                "| Scheme | Mass Flow (kg/s) | Total Pressure Ratio | " "Isentropic Efficiency |"
                if is_english
                else "| 方案 | 流量 (kg/s) | 总压比 | 等熵效率 |"
            ),
            "|---:|---:|---:|---:|",
        ]
    )
    for index, design in enumerate(designs):
        performance = design.get("predicted_performance") or {}
        response_lines.append(
            f"| {design.get('rank', index + 1)} | "
            f"{_format_response_number(performance.get('MassOut'))} | "
            f"{_format_response_number(performance.get('PressRatio'))} | "
            f"{_format_response_number(performance.get('IsEff2'))} |"
        )
    return "\n".join(response_lines)


def _finish_sweep_tasks(state: MultiAgentState, skip_contiguous_only: bool) -> None:
    """保持直接请求与反问恢复分支既有的后续任务跳过语义。"""
    task_queue = state.get("task_queue", [])
    current_idx = state.get("current_task_index", 0)
    skip_tasks = {"evaluate", "visualize", "simulate"}

    if skip_contiguous_only:
        new_idx = current_idx
        for index in range(current_idx + 1, len(task_queue)):
            if task_queue[index] not in skip_tasks:
                break
            new_idx = index + 1
            print(f"[DesignExpert] 参数扫描模式：跳过后续 {task_queue[index]} 任务")
        if new_idx > current_idx:
            state["current_task_index"] = new_idx
    else:
        for index in range(current_idx + 1, len(task_queue)):
            if task_queue[index] in skip_tasks:
                state["current_task_index"] = index + 1
                print(f"[DesignExpert] 参数扫描模式：跳过后续 {task_queue[index]} 任务")

    if state.get("task_mode") == "sequential" and state.get("current_task_index", 0) < len(
        task_queue
    ):
        state["next_action"] = "to_coordinator"
    else:
        state["next_action"] = EdgeConditions.TO_END


def _execute_parameter_sweep(
    state: MultiAgentState,
    base_scheme: Dict[str, Any],
    sweep_param_key: str,
    base_value: float,
    sweep_min: float,
    sweep_max: float,
    num_points: int,
    *,
    resumed_from_followup: bool,
    send_result_callback: bool,
    log_completion: bool,
    skip_contiguous_only: bool,
    log_evaluation_failure: bool,
) -> bool:
    """生成、评估并收尾一次参数扫描；成功时返回 ``True``。"""
    parameter_info = BLADE_22D_PARAMS[sweep_param_key]
    parameter_name = parameter_info["name"]
    sweep_values = _generate_sweep_values(sweep_min, sweep_max, num_points, base_value)

    if resumed_from_followup:
        print(f"[DesignExpert] 用户确认扫描: {parameter_name}, 值={sweep_values}")
    else:
        print(f"[DesignExpert] 扫描值: {sweep_values}")

    variants = _build_sweep_variants(base_scheme, sweep_param_key, sweep_values)
    lang = get_lang_from_state(state)
    log_collaboration(
        state,
        AgentNames.DESIGN_EXPERT,
        AgentNames.EVALUATION_EXPERT,
        (
            f"Parameter sweep: evaluating {len(variants)} variants"
            if lang == "en"
            else f"参数扫描：评估 {len(variants)} 个变体"
        ),
        {"param": sweep_param_key, "num_variants": len(variants)},
    )
    _send_thinking(
        (
            f"🔬 Evaluating {len(variants)} {parameter_name} variants..."
            if lang == "en"
            else f"🔬 正在评估 {len(variants)} 个 {parameter_name} 变体方案..."
        ),
        "info",
    )
    eval_result = invoke_registered_tool(
        "compressor",
        "blade_performance_evaluation_tool",
        {"params_22d": variants},
        state=state,
    )
    if not eval_result or "error" in eval_result:
        if log_evaluation_failure:
            print(f"[DesignExpert] 参数扫描评估失败: {eval_result}")
        return False

    response = _format_sweep_response(
        get_lang_from_state(state),
        sweep_param_key,
        base_value,
        sweep_min,
        sweep_max,
        sweep_values,
        eval_result,
    )
    state["design_params"] = {
        "sweep_param": sweep_param_key,
        "sweep_values": sweep_values,
        "variants_count": len(variants),
        "eval_result": eval_result,
    }
    store_task_result(state, "design")
    state["evaluation_results"] = eval_result
    store_task_result(state, "evaluate")
    state["messages"].append(AIMessage(content=response))
    state["final_result"] = response

    if send_result_callback:
        _send_task_result(
            task="design",
            result=response,
            task_index=state.get("current_task_index", 0) + 1,
            total_tasks=len(state.get("task_queue", [])),
            component_id="compressor",
            workspace_update=_compressor_workspace_update(state),
        )

    _finish_sweep_tasks(state, skip_contiguous_only)
    if log_completion:
        log_collaboration(
            state,
            AgentNames.DESIGN_EXPERT,
            AgentNames.COORDINATOR,
            f"参数扫描完成: {parameter_name}, {len(variants)} 个变体",
        )
    return True


def _design_expert_node_body(state: MultiAgentState) -> MultiAgentState:
    """
    设计专家Agent - 带详细反问机制（与评估和可视化专家一致）

    职责：
    1. 从用户输入或state中提取性能目标参数（流量、效率、压比）
    2. 如果参数不全，列出缺失参数并反问
    3. 如果参数不合理，验证并反问
    4. 参数完整且合理，调用设计工具
    """

    print(f"\n{'=' * 60}")
    print(f"[DesignExpert] 开始生成设计...")
    print(f"{'=' * 60}")

    try:
        user_input = state.get("user_input", "")

        # ==================== 【统一】检测反问回答状态 ====================
        is_followup_answer = is_followup_response(state, AgentNames.DESIGN_EXPERT)

        # ==================== 获取设计任务专属的参数子句 ====================
        # 使用智能函数获取当前任务的上下文（支持多个同类型任务）
        design_context = get_current_task_context(state, "design")

        if is_followup_answer:
            # 反问后：使用当前用户输入（用户的回答）
            input_for_extraction = user_input
            print(
                f"[DesignExpert] 【反问回答】使用当前用户输入: {user_input[:50] if user_input else '(空)'}..."
            )
        elif design_context:
            # 多任务模式：使用分离后的设计任务子句
            task_queue = list(state.get("task_queue") or [])
            original_input = str(state.get("original_user_input") or "").strip()
            if (
                len(task_queue) == 1
                and task_base_type(str(task_queue[0])) == "design"
                and original_input
            ):
                input_for_extraction = original_input
                print(f"[DesignExpert] 【单任务】使用完整原始输入: {original_input[:60]}...")
            else:
                input_for_extraction = design_context
                print(f"[DesignExpert] 【任务分离】使用设计专属子句: {design_context[:60]}...")
        else:
            # 单任务模式：使用用户输入
            input_for_extraction = user_input
            print(f"[DesignExpert] 使用用户输入: {user_input[:50] if user_input else '(空)'}...")

        # ==================== 参数扫描模式检测 ====================
        # 当用户请求"研究某个参数对性能的影响"时，走参数扫描路径（不需要性能目标）
        sweep_indicators = [
            "影响",
            "敏感性",
            "参数扫描",
            "parameter sweep",
            "研究",
            "分析",
            "不同的",
            "变化",
            "变体",
            "扫描",
            "趋势",
            "impact",
            "influence",
            "effect",
            "sensitivity",
            "investigate",
            "sweep",
            "vary",
            "variation",
            "parametric",
            "study",
        ]
        is_sweep = any(kw in (input_for_extraction or "").lower() for kw in sweep_indicators)

        if is_sweep and not is_followup_answer:
            print(f"[DesignExpert] 检测到参数扫描请求，进入扫描模式...")
            memory = get_memory()
            base_scheme = memory.get_scheme_params(1)

            if base_scheme:
                # ==================== 识别要扫描的参数（三级匹配策略）====================
                sweep_param_key = None
                text_lower = (input_for_extraction or "").lower()

                # 第1级：别名模糊匹配（覆盖中英文自然语言表达）
                best_match_key = None
                best_match_len = 0  # 最长匹配优先，避免字段子串误匹配。
                for param_key, p_info in BLADE_22D_PARAMS.items():
                    # 检查中文名（去括号后也检查）
                    cn_name = p_info["name"]
                    cn_name_short = re.sub(r"\(.*?\)", "", cn_name)  # 去括号
                    if cn_name in (input_for_extraction or "") or cn_name_short in (
                        input_for_extraction or ""
                    ):
                        if len(cn_name) > best_match_len:
                            best_match_key = param_key
                            best_match_len = len(cn_name)
                        continue
                    # 检查 param_key（下划线替换为空格后匹配）
                    key_spaced = param_key.lower().replace("_", " ")
                    if key_spaced in text_lower:
                        if len(key_spaced) > best_match_len:
                            best_match_key = param_key
                            best_match_len = len(key_spaced)
                        continue
                    # 检查英文别名
                    for alias in p_info.get("aliases", []):
                        if alias.lower() in text_lower:
                            if len(alias) > best_match_len:
                                best_match_key = param_key
                                best_match_len = len(alias)
                            break
                sweep_param_key = best_match_key

                # 第2级：LLM智能识别（当别名匹配失败时）
                if not sweep_param_key:
                    print(f"[DesignExpert] 别名匹配未命中，使用LLM智能识别参数...")
                    try:
                        param_list_str = "\n".join(
                            [
                                f"  - {k}: {v['name']} (aliases: {', '.join(v.get('aliases', [])[:3])})"
                                for k, v in BLADE_22D_PARAMS.items()
                            ]
                        )
                        llm_match = create_llm(temperature=0.0)
                        match_prompt = f"""从以下22个离心压气机设计参数中，识别用户想要扫描/研究的参数。

用户输入: "{input_for_extraction}"

可选参数:
{param_list_str}

只返回JSON: {{"param_key": "参数key", "reason": "匹配理由"}}
如果无法识别，返回: {{"param_key": null, "reason": "原因"}}"""
                        match_response = track_llm_call(
                            llm_match,
                            [HumanMessage(content=match_prompt)],
                            "design_expert",
                            "param_match",
                        )
                        match_result = extract_json_from_text(match_response.content)
                        if match_result and match_result.get("param_key") in BLADE_22D_PARAMS:
                            sweep_param_key = match_result["param_key"]
                            print(
                                f"[DesignExpert] LLM识别参数: {sweep_param_key} (理由: {match_result.get('reason', '')})"
                            )
                        else:
                            print(f"[DesignExpert] LLM也未能识别参数: {match_result}")
                    except Exception as e:
                        print(f"[DesignExpert] LLM参数识别失败: {e}")

                if sweep_param_key:
                    print(f"[DesignExpert] 最终匹配参数: {sweep_param_key}")

                if sweep_param_key:
                    p_info = BLADE_22D_PARAMS[sweep_param_key]
                    param_name = p_info["name"]
                    p_min, p_max = p_info["range"]
                    # 从正式 params_by_name 字段提取基准值。
                    base_value = None
                    for sk, sv in base_scheme.items():
                        if (
                            sk == sweep_param_key
                            or sk.startswith(sweep_param_key + "（")
                            or sk.startswith(sweep_param_key + "(")
                        ):
                            base_value = sv
                            break
                    if base_value is None:
                        base_value = p_info["default"]
                        print(
                            f"[DesignExpert] 警告: 未在方案中找到 {sweep_param_key}，使用默认值 {base_value}"
                        )

                    print(
                        f"[DesignExpert] 参数扫描: {param_name}（{sweep_param_key}），基准值={base_value}，范围=[{p_min}, {p_max}]"
                    )

                    # ==================== 反问用户确认扫描配置 ====================
                    # 检查用户输入中是否已经指定了步长/数量
                    sweep_min, sweep_max, num_points, has_explicit_settings = (
                        _parse_sweep_configuration(text_lower, p_min, p_max)
                    )

                    # 如果用户未指定任何扫描参数，先反问确认
                    if not has_explicit_settings:
                        lang = get_lang_from_state(state)
                        if lang == "en":
                            question = f"🔍 **Parameter Sensitivity Configuration**\n\n"
                            question += f"Target: **{param_name}** ({sweep_param_key})\n"
                            question += (
                                f"Baseline: **{base_value}{p_info['unit']}** (from Scheme 1)\n"
                            )
                            question += f"Valid range: **{p_min} ~ {p_max}{p_info['unit']}**\n\n"
                            question += f"Please confirm sweep settings (choose one):\n"
                            question += f"- Number of points, e.g. **5 points** (uniform sampling in {p_min}~{p_max})\n"
                            question += f"- Step size, e.g. **step 5** (increment from {p_min} to {p_max})\n"
                            question += f"- Custom range, e.g. **from {int(p_min)} to {int(p_max)}, 5 points**\n"
                            question += (
                                f"- Reply **confirm** to use default (5 evenly spaced points)"
                            )
                        else:
                            question = f"🔍 **参数敏感性分析配置**\n\n"
                            question += f"目标参数：**{param_name}**（{sweep_param_key}）\n"
                            question += f"基准值：**{base_value}{p_info['unit']}**（来自方案1）\n"
                            question += f"有效范围：**{p_min} ~ {p_max}{p_info['unit']}**\n\n"
                            question += f"请确认扫描设置（任选一种方式回复）：\n"
                            question += (
                                f"• 回复数量，如 「**5个点**」（将在 {p_min}~{p_max} 间均匀取值）\n"
                            )
                            question += (
                                f"• 回复步长，如 「**步长5**」（从 {p_min} 按步长递增到 {p_max}）\n"
                            )
                            question += (
                                f"• 回复范围，如 「**从{int(p_min)}到{int(p_max)}，5个点**」\n"
                            )
                            question += f"• 直接回复 「**确认**」使用默认设置（5个均匀分布点）"

                        # 保存扫描上下文到 state，供回答后恢复
                        state["_sweep_context"] = {
                            "param_key": sweep_param_key,
                            "base_value": base_value,
                            "p_min": p_min,
                            "p_max": p_max,
                        }
                        return trigger_followup_question(
                            state, AgentNames.DESIGN_EXPERT, question, "参数扫描配置确认"
                        )

                    if _execute_parameter_sweep(
                        state,
                        base_scheme,
                        sweep_param_key,
                        base_value,
                        sweep_min,
                        sweep_max,
                        num_points,
                        resumed_from_followup=False,
                        send_result_callback=True,
                        log_completion=True,
                        skip_contiguous_only=True,
                        log_evaluation_failure=True,
                    ):
                        return state
                else:
                    print(f"[DesignExpert] 未能识别扫描参数，fallthrough 到正常设计流程")
            else:
                print(
                    f"[DesignExpert] 没有已有设计方案，无法执行参数扫描，fallthrough 到正常设计流程"
                )

        # ==================== 参数扫描反问回答处理 ====================
        # 当用户回答了扫描配置反问时，恢复扫描流程
        if is_followup_answer and state.get("_sweep_context"):
            ctx = state["_sweep_context"]
            sweep_param_key = ctx["param_key"]
            base_value = ctx["base_value"]
            p_min_ctx, p_max_ctx = ctx["p_min"], ctx["p_max"]

            # 解析用户回答
            answer = user_input.lower()
            sweep_min, sweep_max, num_points, _ = _parse_sweep_configuration(
                answer, p_min_ctx, p_max_ctx, confirmation_uses_default=True
            )

            clear_followup_state(state)
            state["_sweep_context"] = None

            memory = get_memory()
            base_scheme = memory.get_scheme_params(1)
            if not base_scheme:
                state["final_result"] = "❌ 无法获取基准方案参数，请先执行一次设计任务。"
                state["messages"].append(AIMessage(content=state["final_result"]))
                state["next_action"] = EdgeConditions.TO_END
                return state

            if _execute_parameter_sweep(
                state,
                base_scheme,
                sweep_param_key,
                base_value,
                sweep_min,
                sweep_max,
                num_points,
                resumed_from_followup=True,
                send_result_callback=False,
                log_completion=False,
                skip_contiguous_only=False,
                log_evaluation_failure=False,
            ):
                return state

        # ==================== 参数提取与累积 ====================
        # 初始化 performance_targets（如果不存在）
        if state.get("performance_targets") is None:
            state["performance_targets"] = {}

        # 从用户输入中提取性能目标参数
        if input_for_extraction:
            print(f"[DesignExpert] 尝试从用户输入提取参数...")
            llm = create_llm()

            # 使用LLM提取参数（包括性能目标和配置参数）
            extraction_prompt = f"""You are a parameter extraction assistant for a blade design system.

The design task uses a diffusion model to generate blade designs with the following parameters:
- Performance targets: MassOut (mass flow in kg/s), IsEff2 (isentropic IsEff2, 0-1), PressRatio (total pressure ratio)
- Sampling config: top_k (number of schemes/designs to return), batch_size (batch size), timesteps (diffusion steps)

IMPORTANT for top_k: If the user mentions a specific number of designs/schemes/方案 (e.g., "three schemes", "generate 5 designs", "生成3个方案"), extract that number as top_k.
Examples: "three design schemes" → top_k=3, "generate 5 designs" → top_k=5, "给我3个方案" → top_k=3

User input: "{input_for_extraction}"

Extract explicitly mentioned parameters. Convert IsEff2 percentages (e.g., 87%) to decimals (0.87).
Set unmentioned parameters to null.

Return JSON:
{{
    "MassOut": number or null,
    "IsEff2": number or null,
    "PressRatio": number or null,
    "top_k": integer or null,
    "batch_size": integer or null,
    "timesteps": integer or null
}}"""

            try:
                response = track_llm_call(
                    llm,
                    [HumanMessage(content=extraction_prompt)],
                    "design_expert",
                    "param_extraction",
                )
                response_text = response.content.strip()
                print(f"[DesignExpert] LLM原始返回: {response_text[:200]}...")

                extracted = extract_json_from_text(response_text)

                if extracted:
                    # ✅ 后处理：效率值自动转换（如果>1，可能是百分比形式）
                    if (
                        "IsEff2" in extracted
                        and extracted["IsEff2"] is not None
                        and extracted["IsEff2"] > 1
                    ):
                        original_value = extracted["IsEff2"]
                        extracted["IsEff2"] = extracted["IsEff2"] / 100
                        print(
                            f"[DesignExpert] 效率值自动转换: {original_value} → {extracted['IsEff2']}"
                        )

                    print(f"[DesignExpert] 本次提取到参数: {extracted}")

                    # ✅ 立即验证本次提取的参数
                    valid_params = {}
                    invalid_params = []

                    for param_key, param_value in extracted.items():
                        # 跳过 None 值
                        if param_value is None:
                            continue

                        # 验证每个参数的范围
                        if param_key == "MassOut":
                            if 0.7501 <= param_value <= 0.8857:
                                valid_params[param_key] = param_value
                            else:
                                invalid_params.append(
                                    f"流量 {param_value} kg/s 超出合理范围（0.7501-0.8857）"
                                )
                        elif param_key == "IsEff2":
                            if 0.7334 <= param_value <= 0.7698:
                                valid_params[param_key] = param_value
                            else:
                                invalid_params.append(
                                    f"等熵效率 {param_value} 超出合理范围（0.7334-0.7698）"
                                )
                        elif param_key == "PressRatio":
                            if 4.6437 <= param_value <= 4.6875:
                                valid_params[param_key] = param_value
                            else:
                                invalid_params.append(
                                    f"总压比 {param_value} 超出合理范围（4.6437-4.6875）"
                                )
                        # ✅ 新增：验证配置参数
                        elif param_key == "top_k":
                            if isinstance(param_value, (int, float)) and 1 <= param_value <= 20:
                                valid_params[param_key] = int(param_value)
                            else:
                                invalid_params.append(
                                    f"返回方案数 {param_value} 超出合理范围（1-20）"
                                )
                        elif param_key == "batch_size":
                            if isinstance(param_value, (int, float)) and 10 <= param_value <= 500:
                                valid_params[param_key] = int(param_value)
                            else:
                                invalid_params.append(
                                    f"批量大小 {param_value} 超出合理范围（10-500）"
                                )
                        elif param_key == "timesteps":
                            if isinstance(param_value, (int, float)) and 10 <= param_value <= 500:
                                valid_params[param_key] = int(param_value)
                            else:
                                invalid_params.append(
                                    f"扩散步数 {param_value} 超出合理范围（10-500）"
                                )

                    # 如果有不合理的参数，立即反问
                    if invalid_params:
                        print(f"[DesignExpert] 检测到不合理参数，立即反问")

                        # 先累积合理的参数（如果有）
                        if valid_params:
                            state["performance_targets"].update(valid_params)
                            print(f"[DesignExpert] 保留合理参数: {valid_params}")

                        # 构建反问消息
                        error_msg = "⚠️ **检测到参数不合理：**\n\n"
                        error_msg += "\n".join([f"  • {err}" for err in invalid_params])
                        error_msg += "\n\n请重新提供合理的参数值。"

                        # 显示已接受的合理参数
                        if valid_params:
                            error_msg += f"\n\n✅ **已接受的参数：**\n"
                            param_names = {
                                "MassOut": "目标流量",
                                "PressRatio": "目标总压比",
                                "IsEff2": "目标等熵效率",
                                "top_k": "返回方案数",
                                "batch_size": "批量大小",
                                "timesteps": "扩散步数",
                            }
                            for key, value in valid_params.items():
                                error_msg += f"  • {param_names.get(key, key)}: {value}\n"

                        state["waiting_for_user"] = True
                        state["user_question"] = error_msg
                        state["pending_agent"] = AgentNames.DESIGN_EXPERT
                        state["messages"].append(AIMessage(content=error_msg))

                        return state

                    # 所有参数都合理，累积参数
                    state["performance_targets"].update(valid_params)
                    print(f"[DesignExpert] 累积后参数: {state['performance_targets']}")
                else:
                    print(f"[DesignExpert] 未能从输入中提取参数")
            except Exception as e:
                print(f"[DesignExpert] 参数提取失败: {e}")

        # ==================== 补充提取：top_k（方案数量）====================
        # 无论 LLM 是否提取到 top_k，都用正则兜底检查方案数量
        # 因为 LLM 经常忽略 "three schemes" / "3个方案" 的 top_k 含义
        if input_for_extraction and "top_k" not in state.get("performance_targets", {}):
            text_lower = input_for_extraction.lower()
            topk_val = None

            # 英文模式: "three design schemes", "generate 5 designs", "5 schemes"
            # 允许中间有最多5个修饰词: "three distinct preliminary design schemes"
            en_match = re.search(
                r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
                r"(?:\w+\s+){0,5}"  # 允许中间最多5个修饰词
                r"(?:scheme|design|variant|option|方案)s?\b",
                text_lower,
            )

            # 中文模式: "生成3个方案" / "返回5个设计"
            if not en_match:
                cn_match = re.search(
                    r"(?:需要|生成|返回|输出|给我|设计)?\s*"
                    r"(\d+|[一二两三四五六七八九十]+)\s*(?:个|种)?\s*(?:方案|设计)",
                    text_lower,
                )
                if cn_match:
                    topk_val = _parse_small_scheme_count(cn_match.group(1))

            if en_match and topk_val is None:
                topk_val = _parse_small_scheme_count(en_match.group(1))

            if topk_val and 1 <= topk_val <= 20:
                state["performance_targets"]["top_k"] = topk_val
                print(f"[DesignExpert] 正则补充提取 top_k={topk_val}")

        # ==================== Fallback：正则提取性能目标参数 ====================
        # 当LLM不可用时，用正则从用户输入中提取流量、效率、压比
        if input_for_extraction and any(
            key not in state["performance_targets"] or state["performance_targets"].get(key) is None
            for key in ("MassOut", "IsEff2", "PressRatio")
        ):
            print(f"[DesignExpert] LLM提取无结果，尝试正则Fallback...")
            fallback_extracted = {}
            text = input_for_extraction

            # 流量：匹配“流量0.83”/“MassOut=0.83”等。
            flow_match = re.search(r"流量[为是:=\s]*([0-9]+\.?[0-9]*)", text)
            if not flow_match:
                flow_match = re.search(
                    r"flow[_\s]?rate[=:\s]*([0-9]+\.?[0-9]*)", text, re.IGNORECASE
                )
            if flow_match:
                fallback_extracted["MassOut"] = float(flow_match.group(1))

            # 效率：匹配 "效率0.7698" / "效率89%" / "IsEff2=0.7698" 等
            eff_match = re.search(r"效率[为是:=\s]*([0-9]+\.?[0-9]*)%?", text)
            if not eff_match:
                eff_match = re.search(r"IsEff2[=:\s]*([0-9]+\.?[0-9]*)%?", text, re.IGNORECASE)
            if eff_match:
                eff_val = float(eff_match.group(1))
                if eff_val > 1:
                    eff_val = eff_val / 100  # 百分比转小数
                fallback_extracted["IsEff2"] = eff_val

            # 压比：匹配“压比4.67”/“PressRatio=4.67”等。
            pr_match = re.search(r"压比[为是:=\s]*([0-9]+\.?[0-9]*)", text)
            if not pr_match:
                pr_match = re.search(
                    r"pressure[_\s]?ratio[=:\s]*([0-9]+\.?[0-9]*)", text, re.IGNORECASE
                )
            if pr_match:
                fallback_extracted["PressRatio"] = float(pr_match.group(1))

            # top_k：匹配 "生成3个方案" / "top_k=3" / "three schemes" 等
            topk_match = re.search(
                r"(?:需要|生成|返回|输出|给我|设计)?\s*"
                r"([0-9]+|[一二两三四五六七八九十]+)\s*(?:个|种)?\s*(?:方案|设计)",
                text,
            )
            if not topk_match:
                topk_match = re.search(r"top[_\s]?k[=:\s]*([0-9]+)", text, re.IGNORECASE)
            if not topk_match:
                topk_match = re.search(
                    r"(\d+)\s+(?:design\s+)?(?:scheme|design|variant)s?", text, re.IGNORECASE
                )
            if topk_match:
                parsed_top_k = _parse_small_scheme_count(topk_match.group(1))
                if parsed_top_k is not None:
                    fallback_extracted["top_k"] = parsed_top_k

            if fallback_extracted:
                print(f"[DesignExpert] 正则Fallback提取到: {fallback_extracted}")
                # 验证范围并累积
                for param_key, param_value in fallback_extracted.items():
                    if param_key == "MassOut" and 0.7501 <= param_value <= 0.8857:
                        state["performance_targets"].setdefault(param_key, param_value)
                    elif param_key == "IsEff2" and 0.7334 <= param_value <= 0.7698:
                        state["performance_targets"].setdefault(param_key, param_value)
                    elif param_key == "PressRatio" and 4.6437 <= param_value <= 4.6875:
                        state["performance_targets"].setdefault(param_key, param_value)
                    elif param_key == "top_k" and 1 <= param_value <= 20:
                        state["performance_targets"].setdefault(param_key, param_value)
                print(f"[DesignExpert] Fallback后累积参数: {state['performance_targets']}")
            else:
                print(f"[DesignExpert] 正则Fallback也未提取到参数")

        # 从state中获取累积的参数
        targets = state["performance_targets"]
        print(f"[DesignExpert] 当前state中的累积参数: {targets}")

        # ==================== 自动继承：从已有结果/记忆中补全缺失的性能目标 ====================
        # 当用户进行参数敏感性分析、基于已有方案修改等场景时，
        # 性能目标不在当前输入中，需要从之前的设计结果中继承
        required_params = ["MassOut", "IsEff2", "PressRatio"]
        missing_params = [p for p in required_params if p not in targets or targets[p] is None]

        if missing_params:
            # 尝试从 memory 中继承性能目标
            memory = get_memory()
            prev_targets = memory.current_state.get("performance_targets")
            if prev_targets and isinstance(prev_targets, dict):
                inherited = {}
                for p in missing_params:
                    if p in prev_targets and prev_targets[p] is not None:
                        targets[p] = prev_targets[p]
                        inherited[p] = prev_targets[p]
                if inherited:
                    print(f"[DesignExpert] 从记忆中继承性能目标: {inherited}")
                    state["performance_targets"] = targets

            # 再次检查：尝试从 evaluation_results 中提取实际性能值作为目标
            missing_params = [p for p in required_params if p not in targets or targets[p] is None]
            if missing_params:
                eval_results = state.get("evaluation_results") or state.get("task_results", {}).get(
                    "evaluate"
                )
                if eval_results and isinstance(eval_results, dict):
                    predictions = list(eval_results.get("predictions") or [])
                    first_prediction = predictions[0] if predictions else {}
                    eval_performance = (
                        first_prediction.get("performance")
                        if isinstance(first_prediction, dict)
                        else {}
                    )
                    inherited2 = {}
                    for p in missing_params:
                        val = (
                            eval_performance.get(p) if isinstance(eval_performance, dict) else None
                        )
                        if val is not None:
                            targets[p] = float(val)
                            inherited2[p] = float(val)
                    if inherited2:
                        print(f"[DesignExpert] 从评估结果中继承性能目标: {inherited2}")
                        state["performance_targets"] = targets

            # 最终检查
            missing_params = [p for p in required_params if p not in targets or targets[p] is None]

        # 情况1：参数不全 → 反问用户
        if missing_params:
            print(f"[DesignExpert] 参数不完整，缺失: {missing_params}")

            # 构建友好的问题（支持中英文）
            lang = get_lang_from_state(state)
            if lang == "en":
                param_names = {
                    "MassOut": "Target MassOut (kg/s, range: 0.7501-0.8857, original design: 0.879786372184753)",
                    "IsEff2": "Target IsEff2 (range: 0.7334-0.7698, original design: 0.754687190055847)",
                    "PressRatio": "Target PressRatio (range: 4.6437-4.6875, original design: 4.68271732330322)",
                }
                question_parts = ["❓ Please provide the following missing design parameters:\n"]
            else:
                param_names = {
                    "MassOut": "目标 MassOut（kg/s，范围：0.7501-0.8857，原始设计0.879786372184753）",
                    "IsEff2": "目标 IsEff2（范围：0.7334-0.7698，原始设计0.754687190055847）",
                    "PressRatio": "目标 PressRatio（范围：4.6437-4.6875，原始设计4.68271732330322）",
                }
                question_parts = ["❓ 请提供以下缺失的设计参数：\n"]
            for param in missing_params:
                question_parts.append(f"• {param_names[param]}")

            # 如果已有部分参数，显示出来
            if targets:
                question_parts.append(
                    f"\n✅ **{'Parameters provided' if lang == 'en' else '已提供的参数'}:**"
                )
                for key, value in targets.items():
                    question_parts.append(f"• {param_names.get(key, key)}: {value}")

            question = "\n".join(question_parts)

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.DESIGN_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        # 情况2：参数完整，需要验证
        print(f"[DesignExpert] 参数完整，验证合理性...")

        # 验证参数范围
        lang = get_lang_from_state(state)
        validation_errors = []
        if targets["MassOut"] < 0.7501 or targets["MassOut"] > 0.8857:
            validation_errors.append(
                f"Flow rate {targets['MassOut']} kg/s out of range (0.7501-0.8857)"
                if lang == "en"
                else f"流量 {targets['MassOut']} kg/s 超出合理范围（0.7501-0.8857）"
            )
        if targets["IsEff2"] < 0.7334 or targets["IsEff2"] > 0.7698:
            validation_errors.append(
                f"IsEff2 {targets['IsEff2']} out of range (0.7334-0.7698)"
                if lang == "en"
                else f"等熵效率 {targets['IsEff2']} 超出合理范围（0.7334-0.7698）"
            )
        if targets["PressRatio"] < 4.6437 or targets["PressRatio"] > 4.6875:
            validation_errors.append(
                f"Pressure ratio {targets['PressRatio']} out of range (4.6437-4.6875)"
                if lang == "en"
                else f"总压比 {targets['PressRatio']} 超出合理范围（4.6437-4.6875）"
            )

        if validation_errors:
            # 参数不合理 → 反问用户
            if lang == "en":
                error_msg = "⚠️ **Parameter validation issues detected:**\n\n"
                error_msg += "\n".join([f"  • {err}" for err in validation_errors])
                error_msg += "\n\nPlease provide valid parameter values."
            else:
                error_msg = "⚠️ **检测到参数不合理：**\n\n"
                error_msg += "\n".join([f"  • {err}" for err in validation_errors])
                error_msg += "\n\n请重新提供合理的参数值。"

            state["waiting_for_user"] = True
            state["user_question"] = error_msg
            state["pending_agent"] = AgentNames.DESIGN_EXPERT
            state["messages"].append(AIMessage(content=error_msg))

            print(f"[DesignExpert] 参数不合理，反问用户")
            return state

        # 情况3：参数完整且合理 → 调用设计工具
        print(f"[DesignExpert] 参数验证通过，开始设计...")
        print(f"[DesignExpert] 性能目标: {targets}")

        # ==================== 获取配置参数（使用环境缺省值或用户指定值）====================
        settings = current_execution_settings()
        top_k = targets.get("top_k", settings.design_top_k)
        batch_size = targets.get("batch_size", settings.design_batch_size)
        timesteps = targets.get("timesteps", settings.design_timesteps)

        # 确保 batch_size >= top_k
        if batch_size < top_k:
            batch_size = top_k
            print(f"[DesignExpert] 自动调整 batch_size 为 {batch_size}（需 >= top_k）")

        print(
            f"[DesignExpert] 配置参数: top_k={top_k}, batch_size={batch_size}, timesteps={timesteps}"
        )

        # 调用设计工具
        active_execution = current_tool_execution()
        execution_id = (
            active_execution.context.execution_id
            if active_execution is not None
            else state.get("execution_id", "")
        )
        design_task_id = design_task_id_for_execution(
            execution_id,
            int(state.get("current_task_index", 0)) + 1,
        )
        design_result = invoke_registered_tool(
            "compressor",
            "blade_design_tool",
            {
                "MassOut": targets["MassOut"],
                "IsEff2": targets["IsEff2"],
                "PressRatio": targets["PressRatio"],
                "top_k": top_k,
                "batch_size": batch_size,
                "timesteps": timesteps,
                "design_task_id": design_task_id,
            },
            state=state,
        )

        if "error" in design_result:
            state["error_message"] = design_result["error"]
            state["final_result"] = f"❌ 设计失败: {design_result['error']}"
            state["messages"].append(AIMessage(content=state["final_result"]))
            state["next_action"] = EdgeConditions.TO_END
            return state

        print(f"[DesignExpert] 设计生成成功")

        # 保存结果
        invalidate_whole_engine_geometry(state)
        state["design_params"] = design_result
        state["active_design_ref"] = design_result.get("design_ref")
        state["selected_scheme_indices"] = [1]

        # 获取语言设置
        lang = get_lang_from_state(state)

        # 离心设计工具返回统一的 designs/params_22d/native-performance 合同。
        designs = list(design_result.get("designs") or [])
        response_msg = _format_generated_design_response(designs, targets, lang)
        state["final_result"] = response_msg
        store_task_result(state, "design")
        memory = get_memory()
        memory.record_design_task(
            performance_targets={
                "IsEff2": targets["IsEff2"],
                "MassOut": targets["MassOut"],
                "PressRatio": targets["PressRatio"],
            },
            generated_schemes=[dict(item.get("params_by_name") or {}) for item in designs],
            top_k=top_k,
            batch_size=batch_size,
            timesteps=timesteps,
            csv_path=design_result.get("csv_path"),
            task_id=design_result.get("task_id"),
            scheme_csv_paths=design_result.get("scheme_csv_paths"),
            design_ref=design_result.get("design_ref"),
            turn_id=state.get("turn_id"),
        )
        state["design_tasks"] = deepcopy(memory.current_state.get("design_tasks", {}))
        state["scheme_versions"] = deepcopy(memory.current_state.get("scheme_versions", {}))
        if state.get("task_mode") == "sequential" and len(state.get("task_queue", [])) > 1:
            return _handle_next_task(state, "design", response_msg)
        state["messages"].append(AIMessage(content=response_msg))
        state["next_action"] = EdgeConditions.TO_END
        return state

    except Exception as e:
        import traceback

        traceback.print_exc()
        print(f"[DesignExpert] 错误: {str(e)}")
        state["error_message"] = f"设计专家执行失败: {str(e)}"
        state["final_result"] = f"❌ 设计失败: {str(e)}"
        state["messages"].append(AIMessage(content=state["final_result"]))
        state["next_action"] = EdgeConditions.TO_END

    return state


__all__ = [
    "_parse_sweep_configuration",
    "_generate_sweep_values",
    "_build_sweep_variants",
    "_format_sweep_response",
    "_finish_sweep_tasks",
    "_execute_parameter_sweep",
    "design_expert_node",
]


def design_expert_node(state: MultiAgentState) -> MultiAgentState:
    from .execution import execute_expert_stage

    return execute_expert_stage(state, _design_expert_node_body, "design")
