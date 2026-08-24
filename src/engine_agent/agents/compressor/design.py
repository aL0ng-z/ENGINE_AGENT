"""Compressor design expert, including parameter-sweep execution."""

from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage

from .prompts import get_lang_from_state, get_msg
from ..shared.callbacks import _send_task_result, _send_thinking
from .planning import (
    BLADE_21D_PARAMS,
    BLADE_21D_PARAMS_ORDER,
    _handle_next_task,
    clear_followup_state,
    create_llm,
    extract_json_from_text,
    get_current_task_context,
    is_followup_response,
    store_task_result,
    track_llm_call,
    trigger_followup_question,
)
from ..session import get_memory
from ..state import AgentNames, EdgeConditions, MultiAgentState, log_collaboration
from ..tool_execution import (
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
    """基于已有方案构建符合模型 21 维固定顺序的扫描变体。"""
    short_to_long = {}
    for scheme_key in base_scheme:
        for short_key in BLADE_21D_PARAMS_ORDER:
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
                variant.get(short_to_long.get(key, key), BLADE_21D_PARAMS[key]["default"])
                for key in BLADE_21D_PARAMS_ORDER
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
    parameter_info = BLADE_21D_PARAMS[sweep_param_key]
    parameter_name = parameter_info["name"]
    unit = parameter_info["unit"]
    baseline_marker = " \u2b05 baseline" if lang == "en" else " \u2b05 \u57fa\u51c6"

    if lang == "en":
        response = f"📊 **Sensitivity Analysis: Effect of {parameter_name} ({sweep_param_key}) on Performance**\n\n"
        response += f"Baseline: Scheme 1 ({sweep_param_key} = {base_value}{unit})\n"
        response += f"Sweep range: {sweep_min} ~ {sweep_max}{unit}, {len(sweep_values)} points\n\n"
        response += f"| {parameter_name} | Flow Rate (kg/s) | Isentropic Eff. | Pressure Ratio |\n"
    else:
        response = (
            f"📊 **参数敏感性分析结果：{parameter_name}（{sweep_param_key}）对性能的影响**\n\n"
        )
        response += f"基准方案：方案1（{sweep_param_key} = {base_value}{unit}）\n"
        response += f"扫描范围：{sweep_min} ~ {sweep_max}{unit}，共 {len(sweep_values)} 个点\n\n"
        response += f"| {parameter_name} | 流量 (kg/s) | 等熵效率 | 压比 |\n"
    response += "|:---:|:---:|:---:|:---:|\n"

    for index, value in enumerate(sweep_values):
        prediction = eval_result.get(f"第{index + 1}个设计性能结果", {})
        flow = prediction.get("mass flow rate（预测流量[kg/s]）", None)
        efficiency = prediction.get("isentropic efficiency（预测等熵效率[-]）", None)
        pressure_ratio = prediction.get("total pressure ratio（预测总压比[-]）", None)
        if flow is not None:
            marker = baseline_marker if abs(value - base_value) < 1e-6 else ""
            response += (
                f"| {value}{unit}{marker} | {flow:.3f} | {efficiency:.4f} | "
                f"{pressure_ratio:.4f} |\n"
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
    parameter_info = BLADE_21D_PARAMS[sweep_param_key]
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
        {"design_params": variants},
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


def design_expert_node(state: MultiAgentState) -> MultiAgentState:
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
                best_match_len = 0  # 最长匹配优先，避免 "tip" 误匹配 "tip_Angle_in"
                for param_key, p_info in BLADE_21D_PARAMS.items():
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
                                for k, v in BLADE_21D_PARAMS.items()
                            ]
                        )
                        llm_match = create_llm(temperature=0.0)
                        match_prompt = f"""从以下21个叶片设计参数中，识别用户想要扫描/研究的参数。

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
                        if match_result and match_result.get("param_key") in BLADE_21D_PARAMS:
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
                    p_info = BLADE_21D_PARAMS[sweep_param_key]
                    param_name = p_info["name"]
                    p_min, p_max = p_info["range"]
                    # 从 base_scheme 提取基准值（key 可能是长格式 "tip_Chord（叶顶弦长[m]）"）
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
- Performance targets: flow_rate (mass flow in kg/s), efficiency (isentropic efficiency, 0-1), pressure_ratio (total pressure ratio)
- Sampling config: top_k (number of schemes/designs to return), batch_size (batch size), timesteps (diffusion steps)

IMPORTANT for top_k: If the user mentions a specific number of designs/schemes/方案 (e.g., "three schemes", "generate 5 designs", "生成3个方案"), extract that number as top_k.
Examples: "three design schemes" → top_k=3, "generate 5 designs" → top_k=5, "给我3个方案" → top_k=3

User input: "{input_for_extraction}"

Extract explicitly mentioned parameters. Convert efficiency percentages (e.g., 87%) to decimals (0.87).
Set unmentioned parameters to null.

Return JSON:
{{
    "flow_rate": number or null,
    "efficiency": number or null,
    "pressure_ratio": number or null,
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
                        "efficiency" in extracted
                        and extracted["efficiency"] is not None
                        and extracted["efficiency"] > 1
                    ):
                        original_value = extracted["efficiency"]
                        extracted["efficiency"] = extracted["efficiency"] / 100
                        print(
                            f"[DesignExpert] 效率值自动转换: {original_value} → {extracted['efficiency']}"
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
                        if param_key == "flow_rate":
                            if 12.5 <= param_value <= 16.5:
                                valid_params[param_key] = param_value
                            else:
                                invalid_params.append(
                                    f"流量 {param_value} kg/s 超出合理范围（12.5-16.5）"
                                )
                        elif param_key == "efficiency":
                            if 0.83 <= param_value <= 0.89:
                                valid_params[param_key] = param_value
                            else:
                                invalid_params.append(
                                    f"效率 {param_value} 超出合理范围（0.83-0.89）"
                                )
                        elif param_key == "pressure_ratio":
                            if 1.35 <= param_value <= 1.7:
                                valid_params[param_key] = param_value
                            else:
                                invalid_params.append(
                                    f"压比 {param_value} 超出合理范围（1.35-1.7）"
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
                                "flow_rate": "目标流量",
                                "efficiency": "目标效率",
                                "pressure_ratio": "目标压比",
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

            # 英文数词映射
            word_to_num = {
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
                    r"(?:生成|返回|输出|给我|设计)\s*(\d+)\s*(?:个|种)?\s*(?:方案|设计)", text_lower
                )
                if cn_match:
                    topk_val = int(cn_match.group(1))

            if en_match and topk_val is None:
                num_str = en_match.group(1)
                topk_val = word_to_num.get(num_str, None) or (
                    int(num_str) if num_str.isdigit() else None
                )

            if topk_val and 1 <= topk_val <= 20:
                state["performance_targets"]["top_k"] = topk_val
                print(f"[DesignExpert] 正则补充提取 top_k={topk_val}")

        # ==================== Fallback：正则提取性能目标参数 ====================
        # 当LLM不可用时，用正则从用户输入中提取流量、效率、压比
        if input_for_extraction and not state["performance_targets"]:
            print(f"[DesignExpert] LLM提取无结果，尝试正则Fallback...")
            fallback_extracted = {}
            text = input_for_extraction

            # 流量：匹配 "流量15.4" / "流量为15.4" / "flow_rate=15.4" 等
            flow_match = re.search(r"流量[为是:=\s]*([0-9]+\.?[0-9]*)", text)
            if not flow_match:
                flow_match = re.search(
                    r"flow[_\s]?rate[=:\s]*([0-9]+\.?[0-9]*)", text, re.IGNORECASE
                )
            if flow_match:
                fallback_extracted["flow_rate"] = float(flow_match.group(1))

            # 效率：匹配 "效率0.89" / "效率89%" / "efficiency=0.89" 等
            eff_match = re.search(r"效率[为是:=\s]*([0-9]+\.?[0-9]*)%?", text)
            if not eff_match:
                eff_match = re.search(r"efficiency[=:\s]*([0-9]+\.?[0-9]*)%?", text, re.IGNORECASE)
            if eff_match:
                eff_val = float(eff_match.group(1))
                if eff_val > 1:
                    eff_val = eff_val / 100  # 百分比转小数
                fallback_extracted["efficiency"] = eff_val

            # 压比：匹配 "压比1.5" / "压比为1.5" / "pressure_ratio=1.5" 等
            pr_match = re.search(r"压比[为是:=\s]*([0-9]+\.?[0-9]*)", text)
            if not pr_match:
                pr_match = re.search(
                    r"pressure[_\s]?ratio[=:\s]*([0-9]+\.?[0-9]*)", text, re.IGNORECASE
                )
            if pr_match:
                fallback_extracted["pressure_ratio"] = float(pr_match.group(1))

            # top_k：匹配 "生成3个方案" / "top_k=3" / "three schemes" 等
            topk_match = re.search(
                r"(?:生成|返回|输出)\s*([0-9]+)\s*(?:个|种)?\s*(?:方案|设计)", text
            )
            if not topk_match:
                topk_match = re.search(r"top[_\s]?k[=:\s]*([0-9]+)", text, re.IGNORECASE)
            if not topk_match:
                topk_match = re.search(
                    r"(\d+)\s+(?:design\s+)?(?:scheme|design|variant)s?", text, re.IGNORECASE
                )
            if topk_match:
                fallback_extracted["top_k"] = int(topk_match.group(1))

            if fallback_extracted:
                print(f"[DesignExpert] 正则Fallback提取到: {fallback_extracted}")
                # 验证范围并累积
                for param_key, param_value in fallback_extracted.items():
                    if param_key == "flow_rate" and 12.5 <= param_value <= 16.5:
                        state["performance_targets"][param_key] = param_value
                    elif param_key == "efficiency" and 0.83 <= param_value <= 0.89:
                        state["performance_targets"][param_key] = param_value
                    elif param_key == "pressure_ratio" and 1.35 <= param_value <= 1.7:
                        state["performance_targets"][param_key] = param_value
                    elif param_key == "top_k" and 1 <= param_value <= 20:
                        state["performance_targets"][param_key] = param_value
                print(f"[DesignExpert] Fallback后累积参数: {state['performance_targets']}")
            else:
                print(f"[DesignExpert] 正则Fallback也未提取到参数")

        # 从state中获取累积的参数
        targets = state["performance_targets"]
        print(f"[DesignExpert] 当前state中的累积参数: {targets}")

        # ==================== 自动继承：从已有结果/记忆中补全缺失的性能目标 ====================
        # 当用户进行参数敏感性分析、基于已有方案修改等场景时，
        # 性能目标不在当前输入中，需要从之前的设计结果中继承
        required_params = ["flow_rate", "efficiency", "pressure_ratio"]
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
                    # 评估结果中可能有 predicted_flow_rate, predicted_efficiency 等
                    eval_key_map = {
                        "flow_rate": ["predicted_flow_rate", "flow_rate", "avg_flow_rate"],
                        "efficiency": ["predicted_efficiency", "efficiency", "avg_efficiency"],
                        "pressure_ratio": [
                            "predicted_pressure_ratio",
                            "pressure_ratio",
                            "avg_pressure_ratio",
                        ],
                    }
                    inherited2 = {}
                    for p in missing_params:
                        for ek in eval_key_map.get(p, []):
                            val = eval_results.get(ek)
                            if val is not None:
                                targets[p] = float(val)
                                inherited2[p] = float(val)
                                break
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
                    "flow_rate": "Target flow rate (unit: kg/s, range: 12.5-16.5, recommended: 14.5)",
                    "efficiency": "Target efficiency (range: 0.83-0.89, recommended: 0.86)",
                    "pressure_ratio": "Target pressure ratio (range: 1.35-1.7, recommended: 1.52)",
                }
                question_parts = ["❓ Please provide the following missing design parameters:\n"]
            else:
                param_names = {
                    "flow_rate": "目标流量（单位：kg/s，范围：12.5-16.5，推荐14.5）",
                    "efficiency": "目标效率（范围：0.83-0.89，推荐0.86）",
                    "pressure_ratio": "目标压比（范围：1.35-1.7，推荐1.52）",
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
        if targets["flow_rate"] < 12.5 or targets["flow_rate"] > 16.5:
            validation_errors.append(
                f"Flow rate {targets['flow_rate']} kg/s out of range (12.5-16.5)"
                if lang == "en"
                else f"流量 {targets['flow_rate']} kg/s 超出合理范围（12.5-16.5）"
            )
        if targets["efficiency"] < 0.83 or targets["efficiency"] > 0.89:
            validation_errors.append(
                f"Efficiency {targets['efficiency']} out of range (0.83-0.89)"
                if lang == "en"
                else f"效率 {targets['efficiency']} 超出合理范围（0.83-0.89）"
            )
        if targets["pressure_ratio"] < 1.35 or targets["pressure_ratio"] > 1.7:
            validation_errors.append(
                f"Pressure ratio {targets['pressure_ratio']} out of range (1.35-1.7)"
                if lang == "en"
                else f"压比 {targets['pressure_ratio']} 超出合理范围（1.35-1.7）"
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
                "flow_rate": targets["flow_rate"],
                "efficiency": targets["efficiency"],
                "pressure_ratio": targets["pressure_ratio"],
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
        state["design_params"] = design_result
        state["active_design_ref"] = design_result.get("design_ref")
        state["selected_scheme_indices"] = [1]

        # 获取语言设置
        lang = get_lang_from_state(state)

        # ==================== 构建响应消息（支持i18n）====================
        response_msg = get_msg("design_completed", lang) + "\n\n"

        # 显示配置信息
        response_msg += get_msg("design_config", lang) + "\n"
        response_msg += f"  • {get_msg('target_flow_rate', lang)}: {targets['flow_rate']} kg/s\n"
        response_msg += f"  • {get_msg('target_efficiency', lang)}: {targets['efficiency']}\n"
        response_msg += (
            f"  • {get_msg('target_pressure_ratio', lang)}: {targets['pressure_ratio']}\n"
        )
        response_msg += f"  • {get_msg('num_schemes', lang)}: Top-{top_k}\n"
        response_msg += f"  • {get_msg('batch_size', lang)}: {batch_size}\n"
        response_msg += f"  • {get_msg('diffusion_steps', lang)}: {timesteps}\n\n"

        # 定义参数顺序和格式化（简化版，用于表格）- 支持 i18n
        param_names_zh = [
            "根β₁(前缘角)[°]",
            "根β₂(尾缘角)[°]",
            "根C(弦长)[m]",
            "根T(厚度)[%]",
            "根TP(厚度位置)",
            "根RS(掠)[m]",
            "根RB(弯)[m]",
            "中β₁(前缘角)[°]",
            "中β₂(尾缘角)[°]",
            "中C(弦长)[m]",
            "中T(厚度)[%]",
            "中TP(厚度位置)",
            "中RS(掠)[m]",
            "中RB(弯)[m]",
            "顶β₁(前缘角)[°]",
            "顶β₂(尾缘角)[°]",
            "顶C(弦长)[m]",
            "顶T(厚度)[%]",
            "顶TP(厚度位置)",
            "顶RS(掠)[m]",
            "顶RB(弯)[m]",
        ]
        param_names_en = [
            "Root β₁[°]",
            "Root β₂[°]",
            "Root C[m]",
            "Root T[%]",
            "Root TP",
            "Root RS[m]",
            "Root RB[m]",
            "Mid β₁[°]",
            "Mid β₂[°]",
            "Mid C[m]",
            "Mid T[%]",
            "Mid TP",
            "Mid RS[m]",
            "Mid RB[m]",
            "Tip β₁[°]",
            "Tip β₂[°]",
            "Tip C[m]",
            "Tip T[%]",
            "Tip TP",
            "Tip RS[m]",
            "Tip RB[m]",
        ]
        param_names = param_names_en if lang == "en" else param_names_zh

        param_full_keys = [
            "root_Angle_in（叶根进口金属角[°]）",
            "root_Angle_out（叶根出口金属角[°]）",
            "root_Chord（叶根弦长[m]）",
            "root_THmax_CH（叶根最大相对厚度[%]）",
            "root_THmaxP（叶根最大相对厚度位置[-]）",
            "root_SWA（叶根掠[m]）",
            "root_BOWA（叶根弯[m]）",
            "mid_Angle_in（叶中进口金属角[°]）",
            "mid_Angle_out（叶中出口金属角[°]）",
            "mid_Chord（叶中弦长[m]）",
            "mid_THmax_CH（叶中最大相对厚度[%]）",
            "mid_THmaxP（叶中最大相对厚度位置[-]）",
            "mid_SWA（叶中掠[m]）",
            "mid_BOWA（叶中弯[m]）",
            "tip_Angle_in（叶顶进口金属角[°]）",
            "tip_Angle_out（叶顶出口金属角[°]）",
            "tip_Chord（叶顶弦长[m]）",
            "tip_THmax_CH（叶顶最大相对厚度[%]）",
            "tip_THmaxP（叶顶最大相对厚度位置[-]）",
            "tip_SWA（叶顶掠[m]）",
            "tip_BOWA（叶顶弯[m]）",
        ]
        param_keys = list(zip(param_full_keys, param_names))

        # 如果只有1个方案，使用详细列表展示
        if top_k == 1:
            design = design_result.get("第1个设计结果", {})
            response_msg += get_msg("design_params_detail", lang) + "\n\n"

            # 叶根参数
            response_msg += get_msg("blade_root", lang) + "\n"
            for i in range(7):
                full_key, short_name = param_keys[i]
                value = design.get(full_key, "N/A")
                if isinstance(value, (int, float)):
                    value = f"{value:.3f}"
                response_msg += f"  • {short_name}: {value}\n"

            # 叶中参数
            response_msg += "\n" + get_msg("blade_mid", lang) + "\n"
            for i in range(7, 14):
                full_key, short_name = param_keys[i]
                value = design.get(full_key, "N/A")
                if isinstance(value, (int, float)):
                    value = f"{value:.3f}"
                response_msg += f"  • {short_name}: {value}\n"

            # 叶顶参数
            response_msg += "\n" + get_msg("blade_tip", lang) + "\n"
            for i in range(14, 21):
                full_key, short_name = param_keys[i]
                value = design.get(full_key, "N/A")
                if isinstance(value, (int, float)):
                    value = f"{value:.3f}"
                response_msg += f"  • {short_name}: {value}\n"
        else:
            # 多方案：使用表格展示
            response_msg += get_msg("design_comparison_table", lang, k=top_k) + "\n\n"

            # 构建Markdown表格
            # 表头
            param_label = get_msg("table_parameter", lang)
            header = f"| {param_label} |"
            separator = "|:---|"
            for k in range(1, top_k + 1):
                scheme_label = get_msg("scheme_n", lang, n=k)
                header += f" {scheme_label} |"
                separator += ":---:|"
            response_msg += header + "\n" + separator + "\n"

            # 表格内容 - 按参数分组
            root_label = "**Root**" if lang == "en" else "**叶根**"
            mid_label = "**Mid**" if lang == "en" else "**叶中**"
            tip_label = "**Tip**" if lang == "en" else "**叶顶**"
            groups = [
                (root_label, 0, 7),
                (mid_label, 7, 14),
                (tip_label, 14, 21),
            ]

            for group_name, start, end in groups:
                # 添加分组行
                response_msg += f"| {group_name} |" + " |" * top_k + "\n"

                for i in range(start, end):
                    full_key, short_name = param_keys[i]
                    row = f"| {short_name} |"
                    for k in range(1, top_k + 1):
                        design = design_result.get(f"第{k}个设计结果", {})
                        value = design.get(full_key, "N/A")
                        if isinstance(value, (int, float)):
                            value = f"{value:.3f}"
                        row += f" {value} |"
                    response_msg += row + "\n"

        response_msg += "\n" + get_msg("hint_params_ready", lang)

        state["final_result"] = response_msg

        # ==================== 存储任务结果 ====================
        store_task_result(state, "design")

        # ==================== 记录到对话记忆 ====================
        memory = get_memory()
        # 构建方案列表
        generated_schemes = []
        for k in range(1, top_k + 1):
            scheme = design_result.get(f"第{k}个设计结果", {})
            if scheme:
                generated_schemes.append(scheme)

        # 获取task_id和版本化CSV路径（新增）
        task_id = design_result.get("task_id")
        design_ref = design_result.get("design_ref")

        memory.record_design_task(
            performance_targets={
                "flow_rate": targets["flow_rate"],
                "efficiency": targets["efficiency"],
                "pressure_ratio": targets["pressure_ratio"],
            },
            generated_schemes=generated_schemes,
            top_k=top_k,
            batch_size=batch_size,
            timesteps=timesteps,
            csv_path=None,
            task_id=task_id,  # 传递task_id用于版本管理
            scheme_csv_paths=None,
            design_ref=design_ref,
            turn_id=state.get("turn_id"),
        )

        # 保存task_id到state（便于其他节点使用）
        if task_id:
            state["design_params"]["task_id"] = task_id

        log_collaboration(
            state,
            from_agent=AgentNames.DESIGN_EXPERT,
            to_agent="user",
            action="返回设计结果",
            details=f"生成 Top-{top_k} 设计方案（批量{batch_size}，步数{timesteps}）",
        )

        # ==================== 检查是否有后续任务（在添加消息之前检查，避免重复）====================
        if state.get("task_mode") == "sequential" and len(state.get("task_queue", [])) > 1:
            return _handle_next_task(state, "design", response_msg)

        # 非多任务序列，正常添加消息
        state["messages"].append(AIMessage(content=response_msg))
        state["next_action"] = EdgeConditions.TO_END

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
