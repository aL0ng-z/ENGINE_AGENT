"""Compressor optimization expert."""

from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage

from .design_state import (
    read_design_params,
    select_performance_superlative,
    update_design_ref_version,
)
from .prompts import get_lang_from_state, get_msg
from ..shared import callbacks
from .planning import (
    BLADE_21D_PARAMS,
    _extract_version_info,
    _handle_next_task,
    clear_followup_state,
    create_llm,
    current_task_instance_id,
    extract_json_from_text,
    extract_task_specific_schemes,
    get_available_scheme_count,
    get_current_task_context,
    is_followup_response,
    normalize_optimization_algorithms,
    parse_optimization_algorithms,
    store_task_result,
    track_llm_call,
)
from ..session import get_memory
from ..state import AgentNames, EdgeConditions, MultiAgentState, log_collaboration
from ..tool_execution import invoke_component_operation, invoke_registered_tool

import math
import re


def _generate_optimization_result_notes(
    improvement: dict, primary_objective: str, lang: str
) -> str:
    """
    根据优化结果动态生成 i18n 友好的结果说明

    Args:
        improvement: 优化改进数据 {"flow": {"before": x, "after": y, "percent": z}, ...}
        primary_objective: 主要优化目标 ("flow", "efficiency", "pressure_ratio")
        lang: 语言代码 ("zh" 或 "en")

    Returns:
        结果说明字符串
    """
    metric_names = {
        "zh": {"flow": "流量", "efficiency": "效率", "pressure_ratio": "压比"},
        "en": {"flow": "Flow Rate", "efficiency": "Efficiency", "pressure_ratio": "Pressure Ratio"},
    }
    names = metric_names.get(lang, metric_names["zh"])

    message_parts = []
    primary_name = names.get(primary_objective, primary_objective)
    primary_imp = improvement.get(primary_objective, {})

    # 主要优化目标的变化
    if primary_imp:
        change = primary_imp.get("percent", 0)
        if lang == "en":
            if change > 0:
                message_parts.append(
                    f"Optimization complete, {primary_name} improved by {abs(change):.2f}%"
                )
            elif change < 0:
                message_parts.append(
                    f"Optimization complete, {primary_name} decreased by {abs(change):.2f}%"
                )
            else:
                message_parts.append(f"Optimization complete, {primary_name} unchanged")
        else:
            if change > 0:
                message_parts.append(f"优化完成，{primary_name}提升了{abs(change):.2f}%")
            elif change < 0:
                message_parts.append(f"优化完成，{primary_name}降低了{abs(change):.2f}%")
            else:
                message_parts.append(f"优化完成，{primary_name}保持不变")

    # 其他指标的变化
    other_changes = []
    for metric in ["flow", "efficiency", "pressure_ratio"]:
        if metric != primary_objective and metric in improvement:
            imp = improvement[metric]
            metric_name = names.get(metric, metric)
            change = imp.get("percent", 0)
            if abs(change) >= 0.1:  # 变化超过0.1%才显示
                if change > 0:
                    other_changes.append(f"{metric_name}+{change:.2f}%")
                else:
                    other_changes.append(f"{metric_name}{change:.2f}%")

    if other_changes:
        if lang == "en":
            message_parts.append(f"also {', '.join(other_changes)}")
        else:
            message_parts.append(f"同时{', '.join(other_changes)}")

    return (
        ", ".join(message_parts)
        if len(message_parts) > 1
        else (message_parts[0] if message_parts else "")
    )


def _optimization_result_rank(result: Dict[str, Any]) -> Tuple[int, float]:
    """Rank an already committed optimization output using stable service metrics."""

    objective = result.get("objective")
    if (
        isinstance(objective, (int, float))
        and not isinstance(objective, bool)
        and math.isfinite(float(objective))
    ):
        return (0, float(objective))
    reward = result.get("reward")
    if (
        isinstance(reward, (int, float))
        and not isinstance(reward, bool)
        and math.isfinite(float(reward))
    ):
        return (1, -float(reward))
    return (2, 0.0)


def _select_committed_optimization_result(
    committed_results: List[Dict[str, Any]],
    selected_algorithm: Any,
    *,
    mark_selected: bool = True,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Select the service winner, or the best output that actually committed."""

    requested = str(selected_algorithm or "").strip().lower()
    selected = next(
        (
            item
            for item in committed_results
            if str(item.get("algorithm", "")).strip().lower() == requested
        ),
        None,
    )
    used_fallback = selected is None and bool(committed_results)
    if selected is None and committed_results:
        selected = min(committed_results, key=_optimization_result_rank)
    if mark_selected:
        for item in committed_results:
            item["selected"] = item is selected
    return selected, used_fallback


def _merge_optimization_warnings(
    existing: Any,
    diagnostics: List[Dict[str, Any]],
) -> List[str]:
    """Merge service warnings with failures introduced while committing versions."""

    warnings = [str(item) for item in existing] if isinstance(existing, list) else []
    for diagnostic in diagnostics:
        if diagnostic.get("status") == "success":
            continue
        algorithm = str(diagnostic.get("algorithm", "unknown")).upper()
        detail = str(diagnostic.get("error") or "no feasible hard-constraint output")
        warning = f"{algorithm}: {detail}"
        already_reported = any(
            str(diagnostic.get("algorithm", "unknown")).lower() in item.lower() and detail in item
            for item in warnings
        )
        if not already_reported:
            warnings.append(warning)
    return warnings


def _select_global_optimization_context(
    contexts: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Select exactly one best local winner across all optimized schemes."""

    if not contexts:
        return None
    selected = min(
        contexts,
        key=lambda item: _optimization_result_rank(item["candidate"]),
    )
    for context in contexts:
        is_global = context is selected
        context["candidate"]["selected"] = is_global
        context["result"]["selected"] = is_global
    return selected


def _metric_value_from_text(text: str, aliases: str) -> float | None:
    match = re.search(
        rf"(?:{aliases})[^\d+-]{{0,20}}([+-]?\d+(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    value = float(match.group(1))
    return value if math.isfinite(value) else None


def normalize_optimization_semantics(
    config: Dict[str, Any],
    source_text: str,
    performance_targets: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Apply deterministic semantics for explicit efficiency optimization.

    A design efficiency baseline is not an optimization stopping threshold. The
    conventional phrase “在满足流量、压比设计目标的条件下优化效率” means
    maximizing efficiency under hard equality constraints for flow and pressure
    ratio, using their configured tolerances.
    """

    normalized = dict(config or {})
    text = source_text or ""
    lowered = text.lower()
    targets = performance_targets if isinstance(performance_targets, dict) else {}

    requested_algorithms = parse_optimization_algorithms(text)
    if requested_algorithms:
        normalized["algorithms"] = requested_algorithms
        normalized["algorithm"] = requested_algorithms[0]
    elif normalized.get("algorithms"):
        normalized["algorithms"] = normalize_optimization_algorithms(normalized["algorithms"])
        normalized["algorithm"] = normalized["algorithms"][0]
    elif normalized.get("algorithm"):
        normalized_algorithms = normalize_optimization_algorithms(
            str(normalized["algorithm"]),
            allow_all=True,
        )
        normalized["algorithms"] = normalized_algorithms
        if str(normalized["algorithm"]).lower() != "all":
            normalized["algorithm"] = normalized_algorithms[0]

    efficiency_optimization = bool(
        re.search(
            r"(?:优化|提高|提升|改善|最大化|maximi[sz]e|improve)[^，。,.]{0,16}(?:效率|efficiency)|"
            r"(?:效率|efficiency)[^，。,.]{0,16}(?:优化|提高|提升|改善|最大化|maximi[sz]e|improve)",
            lowered,
            re.IGNORECASE,
        )
    )
    explicit_efficiency_equal = bool(
        re.search(
            r"(?:效率|efficiency)\s*(?:保持|等于|达到|设为|目标为|equal(?:\s+to)?)\s*[:：]?\s*\d",
            lowered,
            re.IGNORECASE,
        )
    )
    constrained_phrase = any(
        token in lowered
        for token in ("条件下", "前提下", "subject to", "while meeting", "provided that")
    )
    mentions_flow = any(token in lowered for token in ("流量", "flow"))
    mentions_pressure_ratio = any(token in lowered for token in ("压比", "pressure ratio"))
    hard_efficiency_optimization = (
        efficiency_optimization and constrained_phrase and mentions_flow and mentions_pressure_ratio
    )

    if efficiency_optimization and not explicit_efficiency_equal:
        normalized["efficiency_target"] = "maximize"
        normalized.pop("efficiency_value", None)

    if hard_efficiency_optimization:
        flow_value = normalized.get("flow_value")
        if not isinstance(flow_value, (int, float)):
            flow_value = _metric_value_from_text(text, r"流量|flow(?:\s*rate)?")
        if not isinstance(flow_value, (int, float)):
            flow_value = targets.get("flow_rate")

        pressure_ratio_value = normalized.get("pressure_ratio_value")
        if not isinstance(pressure_ratio_value, (int, float)):
            pressure_ratio_value = _metric_value_from_text(text, r"压比|pressure\s*ratio")
        if not isinstance(pressure_ratio_value, (int, float)):
            pressure_ratio_value = targets.get("pressure_ratio")

        normalized["efficiency_target"] = "maximize"
        normalized.pop("efficiency_value", None)
        normalized["flow_target"] = "equal"
        normalized["pressure_ratio_target"] = "equal"
        normalized["constraint_mode"] = "hard"
        if isinstance(flow_value, (int, float)) and math.isfinite(float(flow_value)):
            normalized["flow_value"] = float(flow_value)
        if isinstance(pressure_ratio_value, (int, float)) and math.isfinite(
            float(pressure_ratio_value)
        ):
            normalized["pressure_ratio_value"] = float(pressure_ratio_value)

    return normalized


def optimization_expert_node(state: MultiAgentState) -> MultiAgentState:
    """
    优化专家Agent - 负责优化叶片设计

    职责：
    1. 从用户输入中提取优化参数（优化目标、目标值、迭代次数）
    2. 检查是否有可用的设计和评估结果
    3. 如果缺少必要数据，询问用户或引导用户先执行其他任务
    4. 设置优化目标和约束
    5. 执行LLM驱动的进化优化
    6. 返回优化后的设计方案和性能对比

    参数提取方式与 Design Expert 保持一致：
    - 在本节点内部使用 LLM 提取优化参数
    - 对参数进行验证
    - 参数不完整时反问用户
    """

    print(f"\n{'=' * 70}")
    print(f"[OptimizationExpert] 开始优化设计...")
    print(f"{'=' * 70}")

    try:
        user_input = state.get("user_input", "")
        use_existing = state.get("use_existing_result")
        intent_type = state.get("intent_type", "")

        # ==================== 【增强】获取优化任务专属的参数子句 ====================
        # 使用智能函数获取当前任务的上下文（支持多个同类型任务）
        optimize_context = get_current_task_context(state, "optimize")

        # 判断是否处于反问后的回答状态（使用统一的反问机制检测）
        is_followup_answer = is_followup_response(state, AgentNames.OPTIMIZATION_EXPERT)

        if is_followup_answer:
            # 反问后：使用当前用户输入（用户的回答）+ 已保存的有效参数
            input_for_extraction = user_input
            print(
                f"[OptimizationExpert] 【反问回答】使用当前用户输入: {user_input[:50] if user_input else '(空)'}..."
            )
        elif optimize_context:
            # 多任务模式：使用分离后的优化任务子句
            input_for_extraction = optimize_context
            print(f"[OptimizationExpert] 【任务分离】使用优化专属子句: {optimize_context[:60]}...")
        else:
            # 单任务模式：使用原始输入
            original_input = state.get("original_user_input")
            input_for_extraction = original_input if original_input else user_input
            print(
                f"[OptimizationExpert] 使用用户输入提取参数: {input_for_extraction[:50] if input_for_extraction else '(空)'}..."
            )

        # ==================== 1. 初始化优化配置（类似 Design Expert 的参数累积）====================
        if state.get("optimization_config") is None:
            state["optimization_config"] = {}

        # ==================== 2. 从用户输入中提取优化参数【核心修改：与 Design Expert 保持一致】====================
        if input_for_extraction:
            print(f"[OptimizationExpert] 尝试从用户输入提取优化参数...")
            llm = create_llm()

            extraction_prompt = f"""你是叶片优化系统的参数提取助手。

优化任务可配置以下参数：

**算法选择**：
- algorithm：优化算法（ga/de/pso/es/isres/llm/all），默认ga
  - ga：遗传算法，稳健通用【默认】
  - de：差分进化
  - pso：粒子群优化，收敛快
  - es：进化策略
  - isres：改进随机排序进化策略
  - llm：LLM驱动优化，智能探索
  - all：运行五种pymoo算法和LLM Opt对比

**优化目标**（每个指标可独立设置）：
- flow_target：流量目标类型（maximize/minimize/equal）
- flow_value：流量目标值（当target=equal时使用）
- efficiency_target：效率目标类型（maximize/minimize/equal）
- efficiency_value：效率目标值（当target=equal时使用，用小数如0.9）
- pressure_ratio_target：压比目标类型（maximize/minimize/equal）
- pressure_ratio_value：压比目标值（当target=equal时使用）

**其他参数**：
- max_generations：迭代次数（默认50）
- population_size：种群大小（默认10）
- constraint_mode：约束模式（soft/hard），默认soft
- tolerance：同时设置三个指标容差
- flow_tolerance/efficiency_tolerance/pressure_ratio_tolerance：分别设置相对容差，默认均为0.02（2%）
- penalty_weight：同时设置三个软约束权重
- flow_penalty_weight/efficiency_penalty_weight/pressure_ratio_penalty_weight：分别设置权重，默认均为0.01

用户说："{input_for_extraction}"

请识别用户提到的优化参数。常见表述：
- "用GA优化"/"遗传算法" → algorithm: "ga"
- "用DE优化"/"差分进化" → algorithm: "de"
- "用PSO优化"/"粒子群" → algorithm: "pso"
- "用ES优化"/"进化策略" → algorithm: "es"
- "用ISRES优化"/"改进随机排序" → algorithm: "isres"
- "用LLM优化"/"智能优化" → algorithm: "llm"
- "对比所有算法" → algorithm: "all"
- "使用硬约束" → constraint_mode: "hard"
- "容差设为0.01" → tolerance: 0.01
- "最大化效率" → efficiency_target: "maximize"
- "最小化流量" → flow_target: "minimize"
- "效率达到0.9" → efficiency_target: "equal", efficiency_value: 0.9
- "流量保持15" → flow_target: "equal", flow_value: 15
- "迭代30次" → max_generations: 30
- "种群大小20" → population_size: 20
- "在满足流量、压比设计目标的条件下优化效率" → efficiency_target: "maximize"，
  flow_target/pressure_ratio_target: "equal"，constraint_mode: "hard"；
  设计阶段的效率基准值不是 efficiency_value，也不是停止优化阈值
- "用PSO在流量15、压比1.5硬约束下优化效率" → algorithm: "pso"，
  flow_value: 15，pressure_ratio_value: 1.5，efficiency_target: "maximize"

没提到的设为null。如果只说"优化效率"而没指定类型，默认为maximize。

返回JSON：
{{
    "algorithm": "ga/de/pso/es/isres/llm/all"或null,
    "flow_target": "maximize/minimize/equal"或null,
    "flow_value": 数值或null,
    "efficiency_target": "maximize/minimize/equal"或null,
    "efficiency_value": 数值或null,
    "pressure_ratio_target": "maximize/minimize/equal"或null,
    "pressure_ratio_value": 数值或null,
    "max_generations": 整数或null,
    "population_size": 整数或null,
    "constraint_mode": "soft/hard"或null,
    "tolerance": 数值或null,
    "flow_tolerance": 数值或null,
    "efficiency_tolerance": 数值或null,
    "pressure_ratio_tolerance": 数值或null,
    "penalty_weight": 数值或null,
    "flow_penalty_weight": 数值或null,
    "efficiency_penalty_weight": 数值或null,
    "pressure_ratio_penalty_weight": 数值或null
}}"""

            try:
                response = track_llm_call(
                    llm,
                    [HumanMessage(content=extraction_prompt)],
                    "optimization_expert",
                    "param_extraction",
                )
                response_text = response.content.strip()
                print(f"[OptimizationExpert] LLM原始返回: {response_text[:200]}...")

                extracted = extract_json_from_text(response_text)

                if extracted:
                    # 后处理：效率值自动转换（如果>1，可能是百分比形式）
                    if (
                        extracted.get("efficiency_value") is not None
                        and extracted["efficiency_value"] > 1
                    ):
                        original_value = extracted["efficiency_value"]
                        extracted["efficiency_value"] = extracted["efficiency_value"] / 100
                        print(
                            f"[OptimizationExpert] 效率目标值自动转换: {original_value} → {extracted['efficiency_value']}"
                        )

                    print(f"[OptimizationExpert] 本次提取到参数: {extracted}")

                    # 验证参数合理性
                    valid_params = {}
                    invalid_params = []
                    valid_targets = ["maximize", "minimize", "equal"]

                    # 验证 algorithm（优化算法）
                    if extracted.get("algorithm"):
                        if extracted["algorithm"] in [
                            "ga",
                            "de",
                            "pso",
                            "es",
                            "isres",
                            "llm",
                            "all",
                        ]:
                            valid_params["algorithm"] = extracted["algorithm"]
                            print(f"[OptimizationExpert] 识别到优化算法: {extracted['algorithm']}")
                        else:
                            invalid_params.append(
                                f"优化算法 '{extracted['algorithm']}' 无效，只能是 ga/de/pso/es/isres/llm/all"
                            )

                    # 验证 flow 目标
                    if extracted.get("flow_target"):
                        if extracted["flow_target"] in valid_targets:
                            valid_params["flow_target"] = extracted["flow_target"]
                        else:
                            invalid_params.append(f"流量目标类型 '{extracted['flow_target']}' 无效")

                    if extracted.get("flow_value") is not None:
                        fv = extracted["flow_value"]
                        if 12.5 <= fv <= 16.5:
                            valid_params["flow_value"] = fv
                            if "flow_target" not in valid_params:
                                valid_params["flow_target"] = "equal"
                        else:
                            invalid_params.append(f"流量目标值 {fv} 超出合理范围（12.5-16.5 kg/s）")

                    # 验证 efficiency 目标
                    if extracted.get("efficiency_target"):
                        if extracted["efficiency_target"] in valid_targets:
                            valid_params["efficiency_target"] = extracted["efficiency_target"]
                        else:
                            invalid_params.append(
                                f"效率目标类型 '{extracted['efficiency_target']}' 无效"
                            )

                    if extracted.get("efficiency_value") is not None:
                        ev = extracted["efficiency_value"]
                        if 0.83 <= ev <= 0.89:
                            valid_params["efficiency_value"] = ev
                            if "efficiency_target" not in valid_params:
                                valid_params["efficiency_target"] = "equal"
                        else:
                            invalid_params.append(f"效率目标值 {ev} 超出合理范围（0.83-0.89）")

                    # 验证 pressure_ratio 目标
                    if extracted.get("pressure_ratio_target"):
                        if extracted["pressure_ratio_target"] in valid_targets:
                            valid_params["pressure_ratio_target"] = extracted[
                                "pressure_ratio_target"
                            ]
                        else:
                            invalid_params.append(
                                f"压比目标类型 '{extracted['pressure_ratio_target']}' 无效"
                            )

                    if extracted.get("pressure_ratio_value") is not None:
                        pv = extracted["pressure_ratio_value"]
                        if 1.35 <= pv <= 1.7:
                            valid_params["pressure_ratio_value"] = pv
                            if "pressure_ratio_target" not in valid_params:
                                valid_params["pressure_ratio_target"] = "equal"
                        else:
                            invalid_params.append(f"压比目标值 {pv} 超出合理范围（1.35-1.7）")

                    # 验证 max_generations
                    if extracted.get("max_generations") is not None:
                        mg = extracted["max_generations"]
                        if isinstance(mg, (int, float)) and 1 <= mg <= 200:
                            valid_params["max_generations"] = int(mg)
                        else:
                            invalid_params.append(f"迭代次数 {mg} 超出合理范围（1-200）")

                    # 验证 population_size
                    if extracted.get("population_size") is not None:
                        ps = extracted["population_size"]
                        if isinstance(ps, (int, float)) and 5 <= ps <= 100:
                            valid_params["population_size"] = int(ps)
                        else:
                            invalid_params.append(f"种群大小 {ps} 超出合理范围（5-100）")

                    if extracted.get("constraint_mode") is not None:
                        mode = str(extracted["constraint_mode"]).lower()
                        if mode in {"soft", "hard"}:
                            valid_params["constraint_mode"] = mode
                        else:
                            invalid_params.append("约束模式只能是 soft 或 hard")

                    tolerance_keys = (
                        "flow_tolerance",
                        "efficiency_tolerance",
                        "pressure_ratio_tolerance",
                    )
                    generic_tolerance = extracted.get("tolerance")
                    if generic_tolerance is not None:
                        if (
                            isinstance(generic_tolerance, (int, float))
                            and math.isfinite(generic_tolerance)
                            and generic_tolerance > 0
                        ):
                            for key in tolerance_keys:
                                valid_params[key] = float(generic_tolerance)
                        else:
                            invalid_params.append("容差必须是大于0的有限数")
                    for key in tolerance_keys:
                        value = extracted.get(key)
                        if value is None:
                            continue
                        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
                            valid_params[key] = float(value)
                        else:
                            invalid_params.append(f"{key} 必须是大于0的有限数")

                    penalty_keys = (
                        "flow_penalty_weight",
                        "efficiency_penalty_weight",
                        "pressure_ratio_penalty_weight",
                    )
                    generic_penalty = extracted.get("penalty_weight")
                    if generic_penalty is not None:
                        if (
                            isinstance(generic_penalty, (int, float))
                            and math.isfinite(generic_penalty)
                            and generic_penalty >= 0
                        ):
                            for key in penalty_keys:
                                valid_params[key] = float(generic_penalty)
                        else:
                            invalid_params.append("软约束权重必须是非负有限数")
                    for key in penalty_keys:
                        value = extracted.get(key)
                        if value is None:
                            continue
                        if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
                            valid_params[key] = float(value)
                        else:
                            invalid_params.append(f"{key} 必须是非负有限数")

                    # 如果有不合理的参数，立即反问
                    if invalid_params:
                        print(f"[OptimizationExpert] 检测到不合理参数，立即反问")

                        # 先累积合理的参数（如果有）
                        if valid_params:
                            state["optimization_config"].update(valid_params)
                            print(f"[OptimizationExpert] 保留合理参数: {valid_params}")

                        # 构建反问消息
                        error_msg = "⚠️ **检测到优化参数不合理：**\n\n"
                        error_msg += "\n".join([f"  • {err}" for err in invalid_params])
                        error_msg += "\n\n请重新提供合理的参数值。"

                        # 显示已接受的合理参数
                        if valid_params:
                            error_msg += f"\n\n✅ **已接受的参数：**\n"
                            param_names = {
                                "algorithm": "优化算法",
                                "flow_target": "流量目标类型",
                                "flow_value": "流量目标值",
                                "efficiency_target": "效率目标类型",
                                "efficiency_value": "效率目标值",
                                "pressure_ratio_target": "压比目标类型",
                                "pressure_ratio_value": "压比目标值",
                                "max_generations": "迭代次数",
                                "population_size": "种群大小",
                                "constraint_mode": "约束模式",
                                "flow_tolerance": "流量容差",
                                "efficiency_tolerance": "效率容差",
                                "pressure_ratio_tolerance": "压比容差",
                                "flow_penalty_weight": "流量惩罚权重",
                                "efficiency_penalty_weight": "效率惩罚权重",
                                "pressure_ratio_penalty_weight": "压比惩罚权重",
                            }
                            algorithm_display = {
                                "ga": "遗传算法(GA)",
                                "de": "差分进化(DE)",
                                "pso": "粒子群(PSO)",
                                "es": "进化策略(ES)",
                                "isres": "改进随机排序(ISRES)",
                                "llm": "LLM驱动",
                                "all": "全部对比",
                            }
                            target_display = {
                                "maximize": "最大化",
                                "minimize": "最小化",
                                "equal": "等于",
                            }
                            for key, value in valid_params.items():
                                if key == "algorithm":
                                    display_value = algorithm_display.get(value, value)
                                elif key.endswith("_target"):
                                    display_value = target_display.get(value, value)
                                else:
                                    display_value = value
                                error_msg += f"  • {param_names.get(key, key)}: {display_value}\n"

                        state["waiting_for_user"] = True
                        state["user_question"] = error_msg
                        state["pending_agent"] = AgentNames.OPTIMIZATION_EXPERT
                        state["messages"].append(AIMessage(content=error_msg))

                        return state

                    # 所有参数都合理，累积参数
                    state["optimization_config"].update(valid_params)
                    print(f"[OptimizationExpert] 累积后参数: {state['optimization_config']}")
                else:
                    print(f"[OptimizationExpert] 未能从输入中提取参数")
            except Exception as e:
                print(f"[OptimizationExpert] 参数提取失败: {e}")

        # LLM 只负责抽取；关键目标语义由确定性规则收口，避免把设计效率
        # 基准误当成停止优化阈值。
        semantic_parts = []
        for value in (
            state.get("original_user_input"),
            optimize_context,
            input_for_extraction,
        ):
            if isinstance(value, str) and value.strip() and value not in semantic_parts:
                semantic_parts.append(value)
        task_parameters = (state.get("task_parameters") or {}).get(
            current_task_instance_id(state, "optimize"),
            {},
        )
        task_algorithms: List[str] = []
        if isinstance(task_parameters, dict) and task_parameters.get("algorithms"):
            task_algorithms = normalize_optimization_algorithms(task_parameters["algorithms"])
        state["optimization_config"] = normalize_optimization_semantics(
            state["optimization_config"],
            "\n".join(semantic_parts),
            state.get("performance_targets", {}),
        )
        if task_algorithms:
            # The planner has already isolated algorithms for this task instance.
            # Reapply them after broad objective parsing so algorithms mentioned by
            # sibling optimize tasks cannot leak into the current execution.
            state["optimization_config"]["algorithms"] = task_algorithms
            state["optimization_config"]["algorithm"] = task_algorithms[0]

        # 从state中获取累积的优化配置
        opt_config = state["optimization_config"]
        print(f"[OptimizationExpert] 当前state中的累积参数: {opt_config}")

        # ==================== 3. 获取设计参数 ====================
        design_params = state.get("design_params")
        stored_design = state.get("task_results", {}).get("design")

        # 只有明确是"新任务"且不使用已有结果时，才清空历史数据
        # continue/use_existing 等意图应该使用历史数据
        if intent_type == "new" and use_existing is False:
            design_params = None
            print(f"[OptimizationExpert] 新任务，不使用历史数据")
        elif not design_params and stored_design:
            design_params = stored_design
            state["design_params"] = stored_design
            print(f"[OptimizationExpert] 从task_results加载设计结果")

        # 检查是否有设计结果
        if not design_params or "第1个设计结果" not in design_params:
            print(f"[OptimizationExpert] 缺少设计结果，询问用户")

            question = """❓ **优化需要已有的叶片设计方案。**

您可以：
1. 先执行叶片设计，例如：「设计一个流量15、效率0.85、压比1.5的叶片」
2. 或者提供完整的21维设计参数

优化将在获得设计方案后自动进行。"""

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.OPTIMIZATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        # ==================== 新增：识别用户选择要优化的方案（支持多方案）====================
        available_count = get_available_scheme_count(design_params)
        print(f"[OptimizationExpert] 可用方案数量: {available_count}")

        # ==================== 方案提取的输入源选择 ====================
        # 核心逻辑：如果我是 pending_agent，说明用户在回答我的问题，用 user_input
        is_answering = is_followup_response(state, AgentNames.OPTIMIZATION_EXPERT)
        if is_answering:
            scheme_extraction_input = user_input
            print(f"[OptimizationExpert] 【方案回答】使用用户输入: {user_input}")
        else:
            scheme_extraction_input = input_for_extraction

        llm = create_llm()
        superlative_scheme = select_performance_superlative(
            scheme_extraction_input,
            design_params,
            state.get("performance_by_scheme"),
        )
        if superlative_scheme is not None:
            selected_schemes = [superlative_scheme]
        else:
            selected_schemes = extract_task_specific_schemes(
                user_input=scheme_extraction_input,
                task_type="optimize",  # 指定当前任务类型
                available_count=available_count,
                llm=llm,
            )
        if not selected_schemes:
            selected_schemes = list(state.get("selected_scheme_indices") or [])
            if selected_schemes:
                print("[OptimizationExpert] 承接最近活动方案: " f"{selected_schemes}")

        # 如果有多个方案但用户未指定，询问
        if not selected_schemes:
            if available_count > 1:
                # 检查是否已经在等待用户选择方案（用于显示不同提示）
                if is_answering:
                    question = f"⚠️ 无法识别您指定的方案。\n\n"
                    question += f"**当前有 {available_count} 个设计方案**，请明确指定：\n"
                else:
                    question = f"📋 **检测到 {available_count} 个设计方案**\n\n"
                    question += "请指定要优化的方案：\n"
                question += "• 输入「优化第2个方案」或「第2个」优化单个方案\n"
                question += "• 输入「优化方案1和3」或「前两个」优化多个方案\n"
                question += "• 输入「优化所有方案」或「全部」优化全部\n"
                question += "• 或直接回复「继续」优化第1个方案\n"

                state["waiting_for_user"] = True
                state["user_question"] = question
                state["pending_agent"] = AgentNames.OPTIMIZATION_EXPERT
                state["messages"].append(AIMessage(content=question))
                return state
            else:
                selected_schemes = [1]

        print(f"[OptimizationExpert] 选中优化方案: {selected_schemes}")
        state["_optimization_schemes"] = selected_schemes  # 保存选中的方案编号列表

        # ✅ 成功提取方案后，清除反问状态
        clear_followup_state(state)

        # ==================== 【新增】版本识别 ====================
        version_info = _extract_version_info(scheme_extraction_input, llm, selected_schemes)
        print(f"[OptimizationExpert] 版本识别结果: {version_info}")

        # 获取 task_id 和 memory
        memory = get_memory()
        active_ref = state.get("active_design_ref") or {}
        task_id = (
            design_params.get("task_id")
            or active_ref.get("design_task_id")
            or memory.get_active_task_id()
        )

        param_keys = [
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

        # ==================== 【修改】验证方案并支持版本化参数读取 ====================
        valid_schemes = []
        scheme_version_map = {}  # 记录每个方案使用的版本
        scheme_params_override = {}  # 如果指定了历史版本，存储从CSV读取的参数

        for scheme_idx in selected_schemes:
            # 检查是否有指定版本（现在是列表格式）
            specified_versions = version_info.get(scheme_idx, [])
            # 优化任务通常只对一个版本进行，取第一个指定的版本
            specified_version = (
                specified_versions[0]
                if isinstance(specified_versions, list) and specified_versions
                else None
            )

            selected_version = specified_version or (
                memory.get_current_scheme_version(task_id, scheme_idx) if task_id else 1
            )
            if task_id:
                try:
                    params_21d = read_design_params(
                        task_id,
                        scheme_idx,
                        selected_version,
                        legacy_reference=memory.get_scheme_csv_path(
                            task_id, scheme_idx, selected_version
                        ),
                    )
                    valid_schemes.append(scheme_idx)
                    scheme_version_map[scheme_idx] = selected_version
                    # 将21维参数转换为字典格式
                    scheme_params_override[scheme_idx] = dict(zip(param_keys, params_21d))
                    print(
                        f"[OptimizationExpert] 方案{scheme_idx}: 使用版本 v{selected_version} 的参数"
                    )
                    continue
                except (OSError, RuntimeError, TypeError, ValueError) as exc:
                    print(
                        f"[OptimizationExpert] 方案{scheme_idx}: 版本 v{selected_version} 参数读取失败: {exc}"
                    )
                    continue

            # 无设计身份的兼容状态只能使用内存参数，不执行文件操作。
            scheme_design = design_params.get(f"第{scheme_idx}个设计结果", {})
            if scheme_design:
                valid_schemes.append(scheme_idx)
                current_version = (
                    memory.get_current_scheme_version(task_id, scheme_idx) if task_id else 1
                )
                scheme_version_map[scheme_idx] = current_version
            else:
                print(f"[OptimizationExpert] 警告：未找到方案{scheme_idx}的设计数据，跳过")

        if not valid_schemes:
            state["error_message"] = "未找到任何有效的设计方案"
            state["final_result"] = "❌ 优化失败: 未找到任何有效的设计方案"
            state["messages"].append(AIMessage(content=state["final_result"]))
            state["next_action"] = EdgeConditions.TO_END
            return state

        # 获取任务结果回调（用于推送每个方案的优化结果）
        # 回调由本模块拥有；避免 nodes -> workflow 的反向依赖。
        task_result_callback = callbacks.get_task_result_callback()

        # ==================== 4. 构建优化配置（使用本节点提取的参数）====================
        # 智能默认值：如果用户显式指定了某个指标为 maximize/minimize，
        # 其他未提及的指标默认为 "equal"（保持），避免错误地把效率也最大化。
        # 只有当用户完全没指定任何优化目标时，才默认最大化效率。
        _has_explicit_target = any(
            opt_config.get(k) in ["maximize", "minimize"]
            for k in ["flow_target", "efficiency_target", "pressure_ratio_target"]
        )
        _default_eff = "equal" if _has_explicit_target else "maximize"

        flow_target = opt_config.get("flow_target", "equal")
        flow_value = opt_config.get("flow_value")  # None 表示使用初始值
        efficiency_target = opt_config.get("efficiency_target", _default_eff)
        efficiency_value = opt_config.get("efficiency_value")
        pressure_ratio_target = opt_config.get("pressure_ratio_target", "equal")
        pressure_ratio_value = opt_config.get("pressure_ratio_value")

        print(
            f"[OptimizationExpert] 优化目标: flow={flow_target}, efficiency={efficiency_target}, pr={pressure_ratio_target} (显式指定={_has_explicit_target})"
        )

        max_generations = opt_config.get("max_generations") or 50  # 默认50次
        population_size = opt_config.get("population_size") or 10  # 默认10
        algorithm = str(opt_config.get("algorithm", "ga")).lower()
        algorithms = normalize_optimization_algorithms(
            opt_config.get("algorithms") or algorithm,
            allow_all=not bool(opt_config.get("algorithms")),
        )
        if not algorithms:
            algorithms = ["ga"]
        # 保留标量字段作为兼容投影；执行合同以 algorithms 为准。
        algorithm = (
            algorithm if algorithm == "all" and not opt_config.get("algorithms") else algorithms[0]
        )
        constraint_mode = opt_config.get("constraint_mode", "soft")
        flow_tolerance = float(opt_config.get("flow_tolerance", 0.02))
        efficiency_tolerance = float(opt_config.get("efficiency_tolerance", 0.02))
        pressure_ratio_tolerance = float(opt_config.get("pressure_ratio_tolerance", 0.02))
        flow_penalty_weight = float(opt_config.get("flow_penalty_weight", 0.01))
        efficiency_penalty_weight = float(opt_config.get("efficiency_penalty_weight", 0.01))
        pressure_ratio_penalty_weight = float(opt_config.get("pressure_ratio_penalty_weight", 0.01))

        # 确定主目标（用于显示）
        primary_objective = "efficiency"  # 默认
        for metric, target in [
            ("efficiency", efficiency_target),
            ("flow", flow_target),
            ("pressure_ratio", pressure_ratio_target),
        ]:
            if target in ["maximize", "minimize"]:
                primary_objective = metric
                break

        # 指标名称映射 - 支持 i18n
        lang = get_lang_from_state(state)
        from .prompts import get_objective_name

        objective_name = get_objective_name(primary_objective, lang)

        # 算法名称映射
        algorithm_names = {
            "ga": "遗传算法(GA)",
            "de": "差分进化(DE)",
            "pso": "粒子群(PSO)",
            "es": "进化策略(ES)",
            "isres": "改进随机排序(ISRES)",
            "llm": "LLM驱动",
            "all": "全部对比",
        }
        algorithm_display = " + ".join(algorithm_names.get(item, item) for item in algorithms)

        # 目标类型显示
        target_display = {"maximize": "最大化", "minimize": "最小化", "equal": "保持"}

        print(f"[OptimizationExpert] 优化配置:")
        print(
            f"   流量: {target_display.get(flow_target, flow_target)}"
            + (f" → {flow_value}" if flow_value else "")
        )
        print(
            f"   效率: {target_display.get(efficiency_target, efficiency_target)}"
            + (f" → {efficiency_value}" if efficiency_value else "")
        )
        print(
            f"   压比: {target_display.get(pressure_ratio_target, pressure_ratio_target)}"
            + (f" → {pressure_ratio_value}" if pressure_ratio_value else "")
        )
        print(f"[OptimizationExpert] 优化算法: {algorithm_display}")
        print(f"[OptimizationExpert] 迭代次数: {max_generations}, 种群大小: {population_size}")
        print(
            f"[OptimizationExpert] 约束模式: {constraint_mode}, "
            f"容差(flow/eff/pr)={flow_tolerance}/{efficiency_tolerance}/{pressure_ratio_tolerance}"
        )
        print(f"[OptimizationExpert] 待优化方案数: {len(valid_schemes)}")

        # ==================== 5. 多方案优化循环 ====================
        all_optimization_results = []
        all_response_msgs = []
        global_selection_contexts: list[dict[str, Any]] = []

        for scheme_idx_in_loop, scheme_idx in enumerate(valid_schemes):
            print(f"\n{'=' * 70}")
            print(
                f"[OptimizationExpert] 开始优化方案 {scheme_idx} ({scheme_idx_in_loop + 1}/{len(valid_schemes)})"
            )
            print(f"{'=' * 70}")

            # ✅ 发送进度重置信号（每个方案优化前重置进度条）
            if task_result_callback:
                try:
                    task_result_callback(
                        {
                            "stage": "optimization_reset",
                            "progress": 0,
                            "message": (
                                f"开始优化方案 {scheme_idx} "
                                f"({scheme_idx_in_loop + 1}/{len(valid_schemes)})"
                            ),
                            "scheme_index": scheme_idx,
                            "current_scheme": scheme_idx_in_loop + 1,
                            "total_schemes": len(valid_schemes),
                        }
                    )
                except Exception as exc:
                    print(f"[优化进度回调错误] {exc}")

            # 获取当前方案的设计参数（优先使用版本化参数）
            if scheme_idx in scheme_params_override:
                # 使用从版本化CSV读取的参数
                scheme_design = scheme_params_override[scheme_idx]
                version_str = f" v{scheme_version_map.get(scheme_idx, 1)}"
                print(f"[OptimizationExpert] 使用版本化参数: 方案{scheme_idx}{version_str}")
                # 从版本化参数中提取21维设计参数
                design_21d = [scheme_design.get(key) for key in param_keys]
            else:
                # 使用 design_params 中的最新参数
                scheme_design = design_params.get(f"第{scheme_idx}个设计结果", {})
                design_21d = [scheme_design.get(key) for key in param_keys]

            if any(
                not isinstance(value, (int, float)) or not math.isfinite(float(value))
                for value in design_21d
            ):
                all_optimization_results.append(
                    {
                        "scheme_idx": scheme_idx,
                        "success": False,
                        "error": "方案缺少完整、有限的21维参数",
                    }
                )
                continue

            # 评估当前方案的初始性能
            print(f"[OptimizationExpert] 评估方案{scheme_idx}的初始性能...")
            eval_result = invoke_registered_tool(
                "compressor",
                "blade_performance_evaluation_tool",
                {"design_params": [design_21d]},
                state=state,
            )

            if "error" in eval_result:
                print(f"[OptimizationExpert] 方案{scheme_idx}评估失败: {eval_result['error']}")
                all_optimization_results.append(
                    {"scheme_idx": scheme_idx, "success": False, "error": eval_result["error"]}
                )
                continue

            first_eval = eval_result.get("第1个设计性能结果", {})
            initial_performance = {
                "flow": first_eval.get("mass flow rate（预测流量[kg/s]）", 15.0),
                "efficiency": first_eval.get("isentropic efficiency（预测等熵效率[-]）", 0.85),
                "pressure_ratio": first_eval.get("total pressure ratio（预测总压比[-]）", 1.5),
            }

            print(
                f"[OptimizationExpert] 方案{scheme_idx}初始性能: 流量={initial_performance['flow']:.3f}, 效率={initial_performance['efficiency']:.4f}, 压比={initial_performance['pressure_ratio']:.3f}"
            )

            # 构建新格式优化配置
            # 对于 "equal" 目标但未指定值的情况，使用初始性能值
            optimization_config = {
                "flow_target": flow_target,
                "flow_value": (
                    flow_value
                    if flow_value is not None
                    else (initial_performance["flow"] if flow_target == "equal" else None)
                ),
                "efficiency_target": efficiency_target,
                "efficiency_value": (
                    efficiency_value
                    if efficiency_value is not None
                    else (
                        initial_performance["efficiency"] if efficiency_target == "equal" else None
                    )
                ),
                "pressure_ratio_target": pressure_ratio_target,
                "pressure_ratio_value": (
                    pressure_ratio_value
                    if pressure_ratio_value is not None
                    else (
                        initial_performance["pressure_ratio"]
                        if pressure_ratio_target == "equal"
                        else None
                    )
                ),
                "constraint_mode": constraint_mode,
                "flow_tolerance": flow_tolerance,
                "efficiency_tolerance": efficiency_tolerance,
                "pressure_ratio_tolerance": pressure_ratio_tolerance,
                "flow_penalty_weight": flow_penalty_weight,
                "efficiency_penalty_weight": efficiency_penalty_weight,
                "pressure_ratio_penalty_weight": pressure_ratio_penalty_weight,
            }

            # 生成任务ID（用于文件命名，使用可读时间戳格式）
            from datetime import datetime

            task_id_for_file = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_scheme{scheme_idx}"

            # 执行优化
            print(f"[OptimizationExpert] 开始方案{scheme_idx}的{algorithm_display}优化...")

            opt_result = invoke_registered_tool(
                "compressor",
                "blade_optimization_tool",
                {
                    "initial_design": design_21d,
                    "initial_performance": initial_performance,
                    "optimization_config": optimization_config,
                    "max_generations": max_generations,
                    "population_size": population_size,
                    "algorithm": algorithm,
                    "algorithms": algorithms,
                    "task_id": task_id_for_file,
                },
                state=state,
            )

            requested_results = opt_result.get("algorithm_results")
            if not isinstance(requested_results, list) or not requested_results:
                # Scalar compatibility for older tool implementations.
                legacy_status = (
                    "success"
                    if opt_result.get("success", False)
                    and (constraint_mode != "hard" or opt_result.get("feasible", False))
                    else "infeasible" if opt_result.get("success", False) else "error"
                )
                requested_results = [
                    {
                        **dict(opt_result),
                        "algorithm": opt_result.get("algorithm_used", algorithm),
                        "status": legacy_status,
                    }
                ]

            selected_algorithm = opt_result.get("selected_algorithm") or opt_result.get(
                "algorithm_used",
                opt_result.get("algorithm"),
            )
            source_version = scheme_version_map.get(scheme_idx, 1)
            committed_results: list[dict[str, Any]] = []
            enriched_results: list[dict[str, Any]] = []
            next_version = (
                memory.get_current_scheme_version(task_id, scheme_idx) + 1 if task_id else None
            )

            for result_position, algorithm_result in enumerate(requested_results):
                diagnostic = dict(algorithm_result)
                current_algorithm = str(diagnostic.get("algorithm", "unknown")).lower()
                adoptable = diagnostic.get("status") == "success" and (
                    constraint_mode != "hard" or diagnostic.get("feasible", False)
                )
                optimized_design_for_save = diagnostic.get("optimized_design", [])
                if not adoptable:
                    enriched_results.append(diagnostic)
                    continue
                if not task_id or len(optimized_design_for_save) != 21 or next_version is None:
                    diagnostic.update(
                        status="error",
                        success=False,
                        error="优化结果缺少 task_id 或完整21维参数，未更新方案版本",
                    )
                    enriched_results.append(diagnostic)
                    continue

                version_file_written = False
                try:
                    invoke_component_operation(
                        "compressor",
                        "write_versioned_scheme_csv",
                        task_id,
                        scheme_idx,
                        next_version,
                        optimized_design_for_save,
                    )
                    version_file_written = True
                    reference_for_algorithm = invoke_component_operation(
                        "compressor",
                        "describe_design_version",
                        task_id,
                        scheme_idx,
                        next_version,
                    )
                    improvement_for_version = diagnostic.get("improvement", {})
                    primary_imp = improvement_for_version.get(primary_objective, {})
                    modification_desc = (
                        f"{current_algorithm.upper()}优化{primary_objective}: "
                        f"{primary_imp.get('before', 0):.4f}→"
                        f"{primary_imp.get('after', 0):.4f}; 输入版本v{source_version}"
                    )
                    record_args = (
                        task_id,
                        scheme_idx,
                        next_version,
                        reference_for_algorithm["artifact_id"],
                        modification_desc,
                    )
                    record_kwargs = {
                        "params": dict(zip(param_keys, optimized_design_for_save)),
                        "algorithm": current_algorithm,
                        "source_version": source_version,
                        "selected": False,
                        "feasible": diagnostic.get("feasible"),
                        "constraint_violation": diagnostic.get("constraint_violation"),
                    }
                    try:
                        recorded_version = memory.record_scheme_version(
                            *record_args,
                            **record_kwargs,
                        )
                    except Exception as first_record_error:
                        try:
                            recorded_version = memory.record_scheme_version(
                                *record_args,
                                **record_kwargs,
                            )
                        except Exception as retry_error:
                            retry_error.add_note(
                                "首次版本登记失败后幂等重试仍失败: "
                                f"{type(first_record_error).__name__}: {first_record_error}"
                            )
                            raise
                    if recorded_version != next_version:
                        raise RuntimeError(
                            f"版本登记不一致：文件v{next_version}，记忆v{recorded_version}"
                        )
                except Exception as version_error:
                    diagnostic.update(
                        status="error",
                        success=False,
                        error=f"优化完成但版本保存失败，状态未更新: {version_error}",
                    )
                    enriched_results.append(diagnostic)
                    if version_file_written:
                        # The immutable version slot now exists on disk. Stop this
                        # scheme instead of reusing it for another candidate.
                        for pending_result in requested_results[result_position + 1 :]:
                            pending_diagnostic = dict(pending_result)
                            if pending_diagnostic.get("status") == "success":
                                pending_diagnostic.update(
                                    status="error",
                                    success=False,
                                    error=(
                                        "前一算法的不可变版本已写入但登记失败，"
                                        "为避免版本冲突未提交该结果"
                                    ),
                                )
                            enriched_results.append(pending_diagnostic)
                        break
                    continue

                diagnostic.update(
                    {
                        "success": True,
                        "version": next_version,
                        "scheme_idx": scheme_idx,
                        "source_version": source_version,
                        "selected": False,
                        "artifact_id": reference_for_algorithm["artifact_id"],
                        "design_ref": {
                            "design_task_id": task_id,
                            "schemes": [reference_for_algorithm],
                        },
                    }
                )
                committed_results.append(diagnostic)
                enriched_results.append(diagnostic)

                # A version-complete event is emitted only after both the file
                # and memory record have been committed.
                if task_result_callback:
                    try:
                        task_result_callback(
                            {
                                "stage": "optimization_scheme_complete",
                                "task": "optimize",
                                "task_id": task_id,
                                "scheme_index": scheme_idx,
                                "version": next_version,
                                "source_version": source_version,
                                "algorithm": current_algorithm,
                                "selected": False,
                                "plot_path": opt_result.get("plot_path"),
                                "history_path": opt_result.get("history_path"),
                            }
                        )
                    except Exception as callback_error:
                        print(f"[OptimizationExpert] 版本完成事件推送失败: {callback_error}")
                next_version += 1

            selected_committed, used_committed_fallback = _select_committed_optimization_result(
                committed_results,
                selected_algorithm,
                mark_selected=False,
            )
            if selected_committed is not None:
                selected_algorithm = selected_committed.get("algorithm")
                if used_committed_fallback:
                    selected_committed["selection_fallback"] = True

            if selected_committed is None:
                failure = {
                    **dict(opt_result),
                    "scheme_idx": scheme_idx,
                    "success": False,
                    "algorithm_results": enriched_results,
                    "error": opt_result.get("error", "没有可提交的优化结果"),
                }
                all_optimization_results.append(failure)
                lang = get_lang_from_state(state)
                all_response_msgs.append(
                    (
                        f"⚠️ Scheme {scheme_idx}: no adoptable optimization result; "
                        "the source version was retained."
                        if lang == "en"
                        else f"⚠️ 方案{scheme_idx}：没有可采用的优化结果，原版本保持不变。"
                    )
                )
                continue

            warnings = _merge_optimization_warnings(
                opt_result.get("warnings"),
                enriched_results,
            )
            result_status = str(opt_result.get("status", "success")).strip().lower()
            if any(item.get("status") != "success" for item in enriched_results):
                result_status = "partial"

            new_version = int(selected_committed["version"])
            reference = selected_committed["design_ref"]["schemes"][0]

            opt_result = {
                **dict(opt_result),
                **selected_committed,
                "success": True,
                "status": result_status,
                "scheme_idx": scheme_idx,
                "version": new_version,
                "source_version": source_version,
                "artifact_id": reference["artifact_id"],
                "algorithm_results": enriched_results,
                "selected_algorithm": selected_committed.get("algorithm"),
                "algorithm_used": selected_committed.get("algorithm"),
                "selected_output": selected_committed,
                "warnings": warnings,
                "design_ref": {
                    "design_task_id": task_id,
                    "schemes": [reference],
                },
            }
            all_optimization_results.append(opt_result)

            # ==================== 构建单个方案的结果消息（支持 i18n）====================
            lang = get_lang_from_state(state)
            improvement = opt_result.get("improvement", {})
            opt_perf = opt_result.get("optimized_performance", {})
            optimized_design = opt_result.get("optimized_design", [])

            scheme_msg = (
                get_msg(
                    "opt_completed_scheme",
                    lang,
                    scheme_idx=scheme_idx,
                    current=scheme_idx_in_loop + 1,
                    total=len(valid_schemes),
                )
                + "\n\n"
            )
            scheme_msg += (
                get_msg(
                    "opt_progress",
                    lang,
                    n=opt_result.get("total_generations", 0),
                    max=max_generations,
                )
                + "\n\n"
            )

            # 显示使用的算法
            algorithm_used = opt_result.get("algorithm_used", algorithm)
            algorithm_names_i18n = {
                "ga": {"zh": "遗传算法(GA)", "en": "Genetic Algorithm (GA)"},
                "de": {"zh": "差分进化(DE)", "en": "Differential Evolution (DE)"},
                "pso": {"zh": "粒子群(PSO)", "en": "Particle Swarm (PSO)"},
                "es": {"zh": "进化策略(ES)", "en": "Evolution Strategy (ES)"},
                "isres": {
                    "zh": "改进随机排序(ISRES)",
                    "en": "Improved Stochastic Ranking ES (ISRES)",
                },
                "llm": {"zh": "LLM驱动", "en": "LLM-Driven"},
                "all": {"zh": "全部对比", "en": "All Algorithms"},
            }
            algo_display = algorithm_names_i18n.get(algorithm_used.lower(), {}).get(
                lang, algorithm_used
            )
            scheme_msg += get_msg("opt_algorithm", lang, algorithm=algo_display) + "\n\n"
            warnings = opt_result.get("warnings", [])
            if opt_result.get("status") == "partial" and isinstance(warnings, list):
                warning_label = "Warnings" if lang == "en" else "警告"
                scheme_msg += f"**⚠️ {warning_label}：**\n"
                scheme_msg += "\n".join(f"- {warning}" for warning in warnings)
                scheme_msg += "\n\n"

            # 生成优化目标描述（基于新格式配置）
            target_desc_parts = []
            target_display_i18n = {
                "maximize": {"zh": "最大化", "en": "Maximize"},
                "minimize": {"zh": "最小化", "en": "Minimize"},
                "equal": {"zh": "保持", "en": "Maintain"},
            }
            metric_names_i18n = {
                "flow": {"zh": "流量", "en": "Flow"},
                "efficiency": {"zh": "效率", "en": "Efficiency"},
                "pressure_ratio": {"zh": "压比", "en": "Pressure Ratio"},
            }

            for metric, target, value in [
                ("flow", flow_target, flow_value),
                ("efficiency", efficiency_target, efficiency_value),
                ("pressure_ratio", pressure_ratio_target, pressure_ratio_value),
            ]:
                metric_name = metric_names_i18n[metric].get(lang, metric)
                target_name = target_display_i18n.get(target, {}).get(lang, target)
                if target in ["maximize", "minimize"]:
                    target_desc_parts.append(f"{target_name}{metric_name}")
                elif target == "equal" and value is not None:
                    target_desc_parts.append(f"{metric_name}≈{value:.3f}")

            if target_desc_parts:
                target_desc = ", ".join(target_desc_parts)
                opt_target_label = "**🎯 优化目标**:" if lang == "zh" else "**🎯 Target**:"
                scheme_msg += f"{opt_target_label} {target_desc}\n\n"

            scheme_msg += get_msg("opt_comparison", lang) + "\n"
            # 表格标题
            metric_label = get_msg("table_metric", lang)
            before_label = get_msg("table_before", lang)
            after_label = get_msg("table_after", lang)
            change_label = get_msg("table_change", lang)
            scheme_msg += f"| {metric_label} | {before_label} | {after_label} | {change_label} |\n"
            scheme_msg += "| --- | --- | --- | --- |\n"

            # 指标名称映射
            metric_names_zh = {"flow": "流量", "efficiency": "效率", "pressure_ratio": "压比"}
            metric_names_en = {
                "flow": "Flow Rate",
                "efficiency": "Efficiency",
                "pressure_ratio": "Pressure Ratio",
            }
            metric_names = metric_names_en if lang == "en" else metric_names_zh

            for metric in ["flow", "efficiency", "pressure_ratio"]:
                if metric in improvement:
                    imp = improvement[metric]
                    metric_name = metric_names.get(metric, metric)
                    scheme_msg += f"| {metric_name} | {imp['before']:.4f} | {imp['after']:.4f} | {imp['percent']:+.2f}% |\n"

            if optimized_design and len(optimized_design) == 21:
                scheme_msg += "\n" + get_msg("opt_new_params", lang) + "\n"
                scheme_msg += f"`{[round(v, 4) for v in optimized_design]}`\n"

            # 动态生成结果说明（支持 i18n）- 不使用工具返回的中文消息
            result_notes = _generate_optimization_result_notes(improvement, primary_objective, lang)
            scheme_msg += "\n" + get_msg("opt_result_notes", lang, message=result_notes)

            # 如果使用 "all" 算法，显示所有算法的对比结果
            all_algo_results = opt_result.get("all_results")
            if all_algo_results and len(all_algo_results) > 1:
                scheme_msg += "\n\n" + get_msg("opt_algorithm_comparison", lang) + "\n"

                # 构建算法对比表格
                if lang == "en":
                    scheme_msg += "| Algorithm | Reward | Flow | Efficiency | Pressure Ratio |\n"
                else:
                    scheme_msg += "| 算法 | 奖励值 | 流量 | 效率 | 压比 |\n"
                scheme_msg += "| --- | --- | --- | --- | --- |\n"

                # 硬约束按可行性/违反量优先；软约束按奖励值排序。
                if constraint_mode == "hard":
                    sorted_results = sorted(
                        all_algo_results,
                        key=lambda item: (
                            0 if item.get("feasible", False) else 1,
                            float(item.get("constraint_violation", 0.0)),
                            -float(item.get("reward", 0.0)),
                        ),
                    )
                else:
                    sorted_results = sorted(
                        all_algo_results, key=lambda item: item.get("reward", 0), reverse=True
                    )
                for algo_result in sorted_results:
                    algo_name = algo_result.get("algorithm", "unknown").upper()
                    reward = algo_result.get("reward", 0)
                    perf = algo_result.get("optimized_performance", {})
                    flow = perf.get("flow", 0)
                    efficiency = perf.get("efficiency", 0)
                    pr = perf.get("pressure_ratio", 0)

                    # 标记最佳算法
                    if algo_result == sorted_results[0]:
                        algo_name = f"**{algo_name}** 🏆"

                    scheme_msg += f"| {algo_name} | {reward:.2f} | {flow:.3f} | {efficiency:.4f} | {pr:.3f} |\n"

                # 显示最佳算法
                best_algo = sorted_results[0]
                best_algo_name = algorithm_names_i18n.get(
                    best_algo.get("algorithm", "").lower(), {}
                ).get(lang, best_algo.get("algorithm", ""))
                scheme_msg += "\n" + get_msg(
                    "opt_best_algorithm",
                    lang,
                    algorithm=best_algo_name,
                    reward=best_algo.get("reward", 0),
                )

            # 显示优化曲线图和历史数据文件路径（始终显示）
            plot_path = opt_result.get("plot_path")
            history_path = opt_result.get("history_path")
            if plot_path or history_path:
                scheme_msg += "\n\n" + get_msg("opt_output_files", lang) + "\n"
                if plot_path:
                    scheme_msg += get_msg("opt_plot_path", lang, path=plot_path) + "\n"
                if history_path:
                    scheme_msg += get_msg("opt_history_path", lang, path=history_path)

            all_response_msgs.append(scheme_msg)
            global_selection_contexts.append(
                {
                    "candidate": selected_committed,
                    "result": opt_result,
                    "message": scheme_msg,
                }
            )

            print(f"[OptimizationExpert] ✅ 方案{scheme_idx}优化完成")

        # ==================== 6. 汇总所有结果 ====================
        globally_selected_result: Optional[Dict[str, Any]] = None
        global_context = _select_global_optimization_context(global_selection_contexts)
        if global_context is not None:
            global_candidate = global_context["candidate"]
            globally_selected_result = global_context["result"]

            global_scheme_idx = int(global_candidate["scheme_idx"])
            global_version = int(global_candidate["version"])
            set_selected_version = getattr(memory, "set_selected_scheme_version", None)
            if callable(set_selected_version):
                set_selected_version(task_id, global_scheme_idx, global_version)
            update_design_ref_version(
                state,
                task_id,
                global_scheme_idx,
                global_version,
            )
            selected_optimization_output = {
                "scheme_index": global_scheme_idx,
                "version": global_version,
                "algorithm": global_candidate.get("algorithm"),
                "artifact_id": global_candidate.get("artifact_id"),
            }
            state["selected_optimization_output"] = selected_optimization_output
            if hasattr(memory, "set_selected_optimization_output"):
                memory.set_selected_optimization_output(selected_optimization_output)
            else:
                memory.current_state["selected_optimization_output"] = dict(
                    selected_optimization_output
                )

            if task_result_callback:
                try:
                    plot_path = globally_selected_result.get("plot_path")
                    history_path = globally_selected_result.get("history_path")
                    safe_plot_path = (
                        plot_path
                        if isinstance(plot_path, str) and plot_path.startswith("/api/artifacts/")
                        else None
                    )
                    safe_history_path = (
                        history_path
                        if isinstance(history_path, str)
                        and history_path.startswith("/api/artifacts/")
                        else None
                    )
                    task_result_callback(
                        {
                            "stage": "optimization_batch_selected",
                            "task": "optimize",
                            "result": global_context["message"],
                            "task_id": task_id,
                            "scheme_index": global_scheme_idx,
                            "version": global_version,
                            "algorithm": global_candidate.get("algorithm"),
                            "selected": True,
                            "current_scheme": len(valid_schemes),
                            "total_schemes": len(valid_schemes),
                            "progress": 100,
                            "plot_path": safe_plot_path,
                            "history_path": safe_history_path,
                        }
                    )
                    print(
                        "[OptimizationExpert] ✅ 已推送跨方案综合最优结果到前端 "
                        f"(task={task_id}, scheme={global_scheme_idx}, v{global_version})"
                    )
                except Exception as e:
                    print(f"[OptimizationExpert] 推送综合最优结果失败: {e}")
                    import traceback

                    traceback.print_exc()

        success_count = sum(1 for r in all_optimization_results if r.get("success", False))
        failed_results = [r for r in all_optimization_results if not r.get("success", False)]
        task_phase = (
            "partial"
            if success_count > 0
            and (
                bool(failed_results)
                or any(
                    str(result.get("status", "")).strip().lower() == "partial"
                    for result in all_optimization_results
                    if result.get("success", False)
                )
            )
            else "completed"
        )
        if success_count == 0:
            failure_text = "; ".join(
                f"方案{r.get('scheme_idx', '?')}: {r.get('error', '未知错误')}"
                for r in failed_results
            )
            state["error_message"] = f"全部优化任务失败。{failure_text}"

        # 保存跨方案综合最优结果到 state。
        if all_optimization_results:
            if globally_selected_result:
                state["optimization_result"] = globally_selected_result
                store_task_result(state, "optimize")

                # ==================== 记录到对话记忆 ====================
                memory = get_memory()
                for opt_result in all_optimization_results:
                    if opt_result.get("success", False):
                        memory.record_optimization_task(
                            scheme_index=opt_result.get("scheme_idx", 1),
                            optimization_config={
                                "primary_objective": primary_objective,
                                "flow_target": flow_target,
                                "flow_value": flow_value,
                                "efficiency_target": efficiency_target,
                                "efficiency_value": efficiency_value,
                                "pressure_ratio_target": pressure_ratio_target,
                                "pressure_ratio_value": pressure_ratio_value,
                                "algorithm": algorithm,
                                "algorithms": algorithms,
                                "iterations": max_generations,
                                "population_size": population_size,
                                "constraint_mode": constraint_mode,
                                "flow_tolerance": flow_tolerance,
                                "efficiency_tolerance": efficiency_tolerance,
                                "pressure_ratio_tolerance": pressure_ratio_tolerance,
                            },
                            optimization_result=opt_result,
                            turn_id=state.get("turn_id"),
                        )

                # 【关键逻辑】优化后的结果直接更新到 design_params 中对应的方案位置
                # 每个方案位置只保留一个最新结果（优化后的覆盖优化前的）
                for opt_result in all_optimization_results:
                    if opt_result.get("success", False):
                        scheme_idx = opt_result.get("scheme_idx", 1)
                        optimized_design = opt_result.get("optimized_design", [])
                        if optimized_design and len(optimized_design) == 21:
                            # 构建优化后的方案数据
                            optimized_design_dict = {
                                key: val for key, val in zip(param_keys, optimized_design)
                            }

                            # 直接更新 design_params 中对应方案的位置
                            if state.get("design_params"):
                                key_name = f"第{scheme_idx}个设计结果"
                                # 保留原有的其他方案，只更新被优化的方案
                                state["design_params"][key_name] = optimized_design_dict
                                # 添加元数据标记这是优化后的结果
                                state["design_params"][f"_方案{scheme_idx}_meta"] = {
                                    "source": "optimization",
                                    "original_performance": opt_result.get(
                                        "initial_performance", {}
                                    ),
                                    "optimized_performance": opt_result.get(
                                        "optimized_performance", {}
                                    ),
                                    "optimization_config": {
                                        "objective": primary_objective,
                                        "flow_target": flow_target,
                                        "efficiency_target": efficiency_target,
                                        "pressure_ratio_target": pressure_ratio_target,
                                        "algorithm": algorithm,
                                        "algorithms": algorithms,
                                        "iterations": max_generations,
                                        "population_size": population_size,
                                        "constraint_mode": constraint_mode,
                                        "flow_tolerance": flow_tolerance,
                                        "efficiency_tolerance": efficiency_tolerance,
                                        "pressure_ratio_tolerance": pressure_ratio_tolerance,
                                    },
                                }
                                print(
                                    f"[OptimizationExpert] ✅ 已更新 design_params 中的方案{scheme_idx}"
                                )

                                # CSV 与版本记录已在成功结果入队前完成；此处只更新内存 state。

                # 更新 task_results
                if "task_results" not in state or state["task_results"] is None:
                    state["task_results"] = {}
                state["task_results"][
                    current_task_instance_id(state, "optimize")
                ] = all_optimization_results

        # Diagnostics must survive even when no algorithm produced an adoptable
        # version, so dependent tasks can make a deterministic stop decision.
        state.setdefault("task_results", {})[
            current_task_instance_id(state, "optimize")
        ] = all_optimization_results

        # 构建最终响应消息
        lang = get_lang_from_state(state)

        # 完整结果已通过 SSE (optimization_scheme_complete) 实时推送到前端，
        # HTTP 响应只需返回简短完成提示，避免前端重复显示同一内容。
        if task_result_callback and all_response_msgs:
            # SSE 已推送详细结果，HTTP 只返回简短提示
            if success_count == len(valid_schemes):
                response_msg = (
                    get_msg(
                        "opt_completed_scheme",
                        lang,
                        scheme_idx=valid_schemes[0],
                        current=1,
                        total=1,
                    ).split("\n")[0]
                    if len(valid_schemes) == 1
                    else get_msg("opt_completed_batch", lang)
                    + " "
                    + get_msg("opt_summary", lang, n=len(valid_schemes), m=success_count)
                )
            else:
                response_msg = get_msg("opt_summary", lang, n=len(valid_schemes), m=success_count)
                if failed_results:
                    response_msg += "\n" + "\n".join(
                        f"- {'Scheme' if lang == 'en' else '方案'} {r.get('scheme_idx', '?')}: {r.get('error', 'Unknown error')}"
                        for r in failed_results
                    )
        else:
            # 没有 SSE 回调（极少数情况），使用完整消息
            if len(valid_schemes) == 1:
                opt_failed_msg = (
                    get_msg("opt_failed", lang, error="") if lang == "en" else "❌ 优化失败"
                )
                response_msg = all_response_msgs[0] if all_response_msgs else opt_failed_msg
            else:
                response_msg = get_msg("opt_completed_batch", lang) + "\n\n"
                response_msg += (
                    get_msg("opt_summary", lang, n=len(valid_schemes), m=success_count) + "\n\n"
                )
                response_msg += "---\n\n"
                response_msg += "\n\n---\n\n".join(all_response_msgs)

        state["final_result"] = response_msg

        # 日志记录
        log_collaboration(
            state,
            from_agent=AgentNames.OPTIMIZATION_EXPERT,
            to_agent="user",
            action=get_msg("log_return_opt", lang),
            details=(
                f"optimized {success_count}/{len(valid_schemes)} schemes"
                if lang == "en"
                else f"优化了 {success_count}/{len(valid_schemes)} 个方案"
            ),
        )

        # ==================== 7. 检查是否有后续任务 ====================
        if state.get("task_mode") == "sequential" and len(state.get("task_queue", [])) > 1:
            if success_count == 0:
                state["messages"].append(AIMessage(content=response_msg))
                state["next_action"] = EdgeConditions.TO_END
                return state
            # 后续任务携带的展示制品必须与跨方案综合最优结果一致。
            selected_plot_path = (
                globally_selected_result.get("plot_path")
                if isinstance(globally_selected_result, dict)
                else None
            )
            last_plot_path = (
                selected_plot_path
                if isinstance(selected_plot_path, str)
                and selected_plot_path.startswith("/api/artifacts/")
                else None
            )
            return _handle_next_task(
                state,
                "optimize",
                response_msg,
                image_path=last_plot_path,
                phase=task_phase,
            )

        # 非多任务序列，正常添加消息
        state["messages"].append(AIMessage(content=response_msg))
        state["next_action"] = EdgeConditions.TO_END

    except Exception as e:
        import traceback

        traceback.print_exc()
        print(f"[OptimizationExpert] 错误: {str(e)}")
        state["error_message"] = f"优化专家执行失败: {str(e)}"
        state["final_result"] = f"❌ 优化失败: {str(e)}"
        state["messages"].append(AIMessage(content=state["final_result"]))
        state["next_action"] = EdgeConditions.TO_END

    return state


__all__ = [
    "_generate_optimization_result_notes",
    "normalize_optimization_semantics",
    "optimization_expert_node",
]
