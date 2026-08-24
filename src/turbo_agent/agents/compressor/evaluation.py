"""Compressor performance-evaluation expert."""

from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage

from .design_state import (
    persist_manual_design,
    read_design_params,
    record_evaluated_performance,
)
from .prompts import get_lang_from_state, get_msg
from .planning import (
    BLADE_21D_PARAMS,
    BLADE_21D_PARAMS_ORDER,
    _extract_version_info,
    _handle_next_task,
    clear_followup_state,
    create_llm,
    extract_task_specific_schemes,
    format_missing_params_question,
    get_available_scheme_count,
    get_current_task_context,
    is_followup_response,
    parse_user_blade_params,
    store_task_result,
    validate_blade_params,
)
from ..session import get_memory
from ..state import AgentNames, EdgeConditions, MultiAgentState, log_collaboration
from ..tool_execution import invoke_registered_tool

import math


def evaluation_expert_node(state: MultiAgentState) -> MultiAgentState:
    """
    评估专家Agent - 增强版

    新增能力：
    1. 自动使用已有设计结果
    2. 存储评估结果
    3. 支持多任务序列

    职责：
    1. 检查是否使用已有设计结果
    2. 从用户输入或state中提取21维参数
    3. 如果参数不全，详细列出缺失参数并反问
    4. 如果参数不合理，验证并反问
    5. 参数完整且合理，调用评估工具
    """

    print(f"\n{'=' * 60}")
    print(f"[EvaluationExpert] 开始评估性能...")
    print(f"{'=' * 60}")

    try:
        user_input = state.get("user_input", "")
        use_existing = state.get("use_existing_result")

        # ==================== 检查是否使用已有设计结果 ====================
        design_params = state.get("design_params")
        stored_design = state.get("task_results", {}).get("design")

        # 合并获取设计结果
        if not design_params and stored_design:
            design_params = stored_design
            state["design_params"] = stored_design
            print(f"[EvaluationExpert] 从task_results加载设计结果")

        # 如果明确要使用已有结果且有设计结果
        if use_existing is True and design_params and "第1个设计结果" in design_params:
            print(f"[EvaluationExpert] 使用已有设计结果进行评估")

            # ==================== 新增：识别用户选择的方案 ====================
            available_count = get_available_scheme_count(design_params)
            print(f"[EvaluationExpert] 可用方案数量: {available_count}")

            # ==================== 方案提取的输入源选择 ====================
            # 核心逻辑：如果我是 pending_agent，说明用户在回答我的问题，用 user_input
            is_answering = is_followup_response(state, AgentNames.EVALUATION_EXPERT)
            if is_answering:
                # 用户在回答方案询问，直接用当前输入
                scheme_extraction_input = user_input
                print(f"[EvaluationExpert] 【方案回答】使用用户输入: {user_input}")
            else:
                # 正常任务，使用任务上下文或原始输入
                # 使用智能函数获取当前任务的上下文（支持多个同类型任务）
                evaluate_context = get_current_task_context(state, "evaluate")
                if evaluate_context:
                    scheme_extraction_input = evaluate_context
                    print(
                        f"[EvaluationExpert] 【任务分离】使用评估专属子句: {evaluate_context[:60]}..."
                    )
                else:
                    original_input = state.get("original_user_input")
                    scheme_extraction_input = original_input if original_input else user_input
                    print(
                        f"[EvaluationExpert] 使用用户输入: {scheme_extraction_input[:50] if scheme_extraction_input else '(空)'}..."
                    )

            llm = create_llm()

            # 使用精确任务方案提取函数
            selected_schemes = extract_task_specific_schemes(
                user_input=scheme_extraction_input,
                task_type="evaluate",  # 指定当前任务类型
                available_count=available_count,
                llm=llm,
            )

            # 如果未指定，默认评估所有方案（当有多个时）或第一个（当只有一个时）
            if not selected_schemes:
                if available_count > 1:
                    # 检查是否已经在等待用户选择方案（用于显示不同提示）
                    if is_answering:
                        question = f"⚠️ 无法识别您指定的方案。\n\n"
                        question += f"**当前有 {available_count} 个设计方案**，请明确指定：\n"
                    else:
                        question = f"📋 **检测到 {available_count} 个设计方案**\n\n"
                        question += "请指定要评估的方案：\n"
                    question += "• 输入「评估第2个方案」或「第2个」评估特定方案\n"
                    question += "• 输入「评估方案1和3」或「前两个」评估多个方案\n"
                    question += "• 输入「评估所有方案」或「全部」评估全部\n"
                    question += "• 或直接回复「继续」评估第1个方案\n"

                    state["waiting_for_user"] = True
                    state["user_question"] = question
                    state["pending_agent"] = AgentNames.EVALUATION_EXPERT
                    state["messages"].append(AIMessage(content=question))
                    return state
                else:
                    selected_schemes = [1]

            print(f"[EvaluationExpert] 选中方案: {selected_schemes}")

            # ✅ 成功提取方案后，清除反问状态
            clear_followup_state(state)

            # ==================== 【新增】版本识别 ====================
            # 识别用户是否指定了特定版本
            version_info = _extract_version_info(scheme_extraction_input, llm, selected_schemes)
            print(f"[EvaluationExpert] 版本识别结果: {version_info}")

            # 获取 task_id 和 memory
            memory = get_memory()
            task_id = design_params.get("task_id") or memory.get_active_task_id()
            print(f"[EvaluationExpert] task_id: {task_id}")
            print(f"[EvaluationExpert] active_task_id: {memory.get_active_task_id()}")

            # 提取21维参数的键列表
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

            # ==================== 【修改】提取参数时考虑版本（支持多版本）====================
            params_list = []
            evaluated_scheme_indices = []
            scheme_version_labels = []  # 记录每个评估项的标签（如"方案1 v1" / "Scheme 1 v1"）
            lang = get_lang_from_state(state)

            for scheme_idx in selected_schemes:
                # 检查是否有指定版本（现在是列表格式）
                specified_versions = version_info.get(scheme_idx, [])
                current_mem_version = (
                    memory.get_current_scheme_version(task_id, scheme_idx) if task_id else 1
                )
                print(
                    f"[EvaluationExpert] 方案{scheme_idx}: 指定版本={specified_versions}, 当前版本=v{current_mem_version}"
                )

                if specified_versions and task_id:
                    # 用户明确指定了版本，遍历所有指定的版本
                    for ver in specified_versions:
                        try:
                            params_21d = read_design_params(
                                task_id,
                                scheme_idx,
                                ver,
                                legacy_reference=memory.get_scheme_csv_path(
                                    task_id, scheme_idx, ver
                                ),
                            )
                            params_list.append(params_21d)
                            evaluated_scheme_indices.append(scheme_idx)
                            # 使用 i18n 标签
                            scheme_version_labels.append(
                                get_msg("scheme_n_v", lang, n=scheme_idx, v=ver)
                            )
                            print(f"[EvaluationExpert] 方案{scheme_idx} v{ver}: 成功从CSV读取参数")
                        except (OSError, RuntimeError, TypeError, ValueError) as exc:
                            print(f"[EvaluationExpert] 方案{scheme_idx} v{ver}: CSV读取失败，跳过")
                            print(f"[EvaluationExpert] 设计引用被拒绝: {exc}")
                else:
                    # 未指定版本：有设计身份时始终通过组件读取当前不可变版本。
                    if task_id:
                        try:
                            params_21d = read_design_params(
                                task_id,
                                scheme_idx,
                                current_mem_version,
                                legacy_reference=memory.get_scheme_csv_path(
                                    task_id, scheme_idx, current_mem_version
                                ),
                            )
                            params_list.append(params_21d)
                            evaluated_scheme_indices.append(scheme_idx)
                            scheme_version_labels.append(
                                get_msg(
                                    "scheme_n_v",
                                    lang,
                                    n=scheme_idx,
                                    v=current_mem_version,
                                )
                            )
                            print(
                                f"[EvaluationExpert] 方案{scheme_idx}: 从 v{current_mem_version} 读取参数"
                            )
                        except (OSError, RuntimeError, TypeError, ValueError) as exc:
                            print(f"[EvaluationExpert] 方案{scheme_idx}: 设计引用被拒绝: {exc}")
                    else:
                        design = design_params.get(f"第{scheme_idx}个设计结果", {})
                        design_values = [design.get(key) for key in param_keys]
                        if not all(
                            isinstance(value, (int, float)) and math.isfinite(float(value))
                            for value in design_values
                        ):
                            print(f"[EvaluationExpert] 方案{scheme_idx}: 21维参数不完整，跳过")
                            continue
                        params_list.append(design_values)
                        evaluated_scheme_indices.append(scheme_idx)
                        # 使用 i18n 标签
                        scheme_version_labels.append(
                            get_msg("scheme_n_v", lang, n=scheme_idx, v=current_mem_version)
                        )
                        print(
                            f"[EvaluationExpert] 方案{scheme_idx}: 使用 design_params 中的最新参数 (v{current_mem_version})"
                        )

            if not params_list:
                state["error_message"] = "未找到有效的设计方案"
                state["final_result"] = "❌ 评估失败: 未找到有效的设计方案"
                state["messages"].append(AIMessage(content=state["final_result"]))
                state["next_action"] = EdgeConditions.TO_END
                return state

            # 调用评估工具
            print(f"[EvaluationExpert] 调用评估工具，评估 {len(params_list)} 个方案...")
            eval_result = invoke_registered_tool(
                "compressor",
                "blade_performance_evaluation_tool",
                {"design_params": params_list},
                state=state,
            )

            if "error" in eval_result:
                state["error_message"] = eval_result["error"]
                state["final_result"] = f"❌ 评估失败: {eval_result['error']}"
                state["messages"].append(AIMessage(content=state["final_result"]))
                state["next_action"] = EdgeConditions.TO_END
                return state

            # 保存结果
            state["evaluation_results"] = eval_result
            record_evaluated_performance(state, evaluated_scheme_indices, eval_result)
            store_task_result(state, "evaluate")

            # ==================== 记录到对话记忆 ====================
            memory = get_memory()
            evaluation_results_for_memory = {}
            for i, label in enumerate(scheme_version_labels):
                result_key = f"第{i + 1}个设计性能结果"
                result = eval_result.get(result_key, {})
                evaluation_results_for_memory[label] = {
                    "performance": {
                        "flow_rate": result.get("mass flow rate（预测流量[kg/s]）", 0),
                        "efficiency": result.get("isentropic efficiency（预测等熵效率[-]）", 0),
                        "pressure_ratio": result.get("total pressure ratio（预测总压比[-]）", 0),
                    }
                }
            memory.record_evaluation_task(
                scheme_indices=selected_schemes, evaluation_results=evaluation_results_for_memory,
                turn_id=state.get("turn_id"),
            )

            # ==================== 构建响应消息（使用版本标签，支持i18n） ====================
            eval_count = len(scheme_version_labels)
            lang = get_lang_from_state(state)  # 获取当前语言设置

            if eval_count == 1:
                # 单项评估：详细展示
                scheme_label = scheme_version_labels[0]
                response_msg = get_msg("eval_completed_label", lang, label=scheme_label) + "\n\n"
                first_result = eval_result.get("第1个设计性能结果", {})

                flow_rate = first_result.get("mass flow rate（预测流量[kg/s]）", "N/A")
                efficiency = first_result.get("isentropic efficiency（预测等熵效率[-]）", "N/A")
                pressure_ratio = first_result.get("total pressure ratio（预测总压比[-]）", "N/A")

                if isinstance(flow_rate, (int, float)):
                    flow_rate = f"{flow_rate:.3f}"
                if isinstance(efficiency, (int, float)):
                    efficiency = f"{efficiency:.3f}"
                if isinstance(pressure_ratio, (int, float)):
                    pressure_ratio = f"{pressure_ratio:.3f}"

                response_msg += get_msg("performance_metrics", lang) + "\n"
                response_msg += f"- {get_msg('flow_rate', lang)}：{flow_rate} kg/s\n"
                response_msg += f"- {get_msg('efficiency', lang)}：{efficiency}\n"
                response_msg += f"- {get_msg('pressure_ratio', lang)}：{pressure_ratio}"
            else:
                # 多项评估（多方案或多版本）：表格展示
                response_msg = get_msg("eval_completed_items", lang, count=eval_count) + "\n\n"

                # 构建Markdown表格（含版本信息）
                flow_label = get_msg("flow_rate", lang)
                eff_label = get_msg("efficiency", lang)
                pr_label = get_msg("pressure_ratio", lang)
                scheme_ver_label = get_msg("table_scheme_version", lang)
                response_msg += (
                    f"| {scheme_ver_label} | {flow_label} (kg/s) | {eff_label} | {pr_label} |\n"
                )
                response_msg += "|:---:|:---:|:---:|:---:|\n"

                for i, label in enumerate(scheme_version_labels):
                    result = eval_result.get(f"第{i + 1}个设计性能结果", {})

                    flow_rate = result.get("mass flow rate（预测流量[kg/s]）", "N/A")
                    efficiency = result.get("isentropic efficiency（预测等熵效率[-]）", "N/A")
                    pressure_ratio = result.get("total pressure ratio（预测总压比[-]）", "N/A")

                    if isinstance(flow_rate, (int, float)):
                        flow_rate = f"{flow_rate:.3f}"
                    if isinstance(efficiency, (int, float)):
                        efficiency = f"{efficiency:.3f}"
                    if isinstance(pressure_ratio, (int, float)):
                        pressure_ratio = f"{pressure_ratio:.3f}"

                    response_msg += f"| {label} | {flow_rate} | {efficiency} | {pressure_ratio} |\n"

                response_msg += (
                    "\n"
                    + get_msg("hint_continue_opt_viz", lang)
                    + " "
                    + get_msg("hint_version_specify", lang)
                )

            state["final_result"] = response_msg

            # 检查多任务序列（在添加消息之前检查，避免重复）
            if state.get("task_mode") == "sequential":
                return _handle_next_task(state, "evaluate", response_msg)

            # 非多任务序列，正常添加消息
            state["messages"].append(AIMessage(content=response_msg))
            state["next_action"] = EdgeConditions.TO_END
            return state

        # ==================== 原有逻辑：参数提取与累积 ====================
        # 初始化 partial_blade_params（如果不存在）
        if "partial_blade_params" not in state:
            state["partial_blade_params"] = {}

        # 尝试从用户输入中提取参数（无论是否有design_params）
        if user_input and state.get("intent_type") != "use_existing":
            print(f"[EvaluationExpert] 尝试从用户输入提取参数...")
            llm = create_llm()
            extracted_params = parse_user_blade_params(user_input, llm)

            if extracted_params:
                print(f"[EvaluationExpert] 本次提取到 {len(extracted_params)} 个参数")

                # 立即验证本次提取的参数
                is_valid, validation_errors = validate_blade_params(extracted_params)

                if not is_valid:
                    print(f"[EvaluationExpert] 检测到不合理参数，进行筛选")

                    valid_params = {}
                    invalid_info = []

                    for param_key, param_value in extracted_params.items():
                        if param_key in BLADE_21D_PARAMS:
                            param_info = BLADE_21D_PARAMS[param_key]
                            min_val, max_val = param_info["range"]

                            if min_val <= param_value <= max_val:
                                valid_params[param_key] = param_value
                            else:
                                invalid_info.append(
                                    f"{param_info['name']}（{param_key}）= {param_value} {param_info['unit']} "
                                    f"超出合理范围（{min_val}-{max_val}）"
                                )

                    if valid_params:
                        state["partial_blade_params"].update(valid_params)
                        print(f"[EvaluationExpert] 保留 {len(valid_params)} 个合理参数")

                    error_msg = "⚠️ **检测到参数不合理：**\n\n"
                    error_msg += "\n".join([f"  • {err}" for err in invalid_info])
                    error_msg += "\n\n请重新提供合理的参数值。"

                    if valid_params:
                        error_msg += f"\n\n✅ **本次已接受的合理参数：**\n"
                        for key in valid_params.keys():
                            param_info = BLADE_21D_PARAMS[key]
                            error_msg += f"  • {param_info['name']}（{key}）\n"

                    total_accumulated = len(state["partial_blade_params"])
                    error_msg += f"\n📊 **当前累积参数：{total_accumulated}/21**"

                    state["waiting_for_user"] = True
                    state["user_question"] = error_msg
                    state["pending_agent"] = AgentNames.EVALUATION_EXPERT
                    state["messages"].append(AIMessage(content=error_msg))

                    return state

                state["partial_blade_params"].update(extracted_params)
                print(
                    f"[EvaluationExpert] 当前累积参数数量: {len(state['partial_blade_params'])}/21"
                )
            else:
                print(f"[EvaluationExpert] 未能从输入中提取参数")

        partial_params = state["partial_blade_params"]
        print(f"[EvaluationExpert] 当前state中的累积参数: {len(partial_params)}/21")

        # 情况1：用户提供了部分参数，需要继续补充
        if partial_params and len(partial_params) < 21:
            print(f"[EvaluationExpert] 参数不完整（{len(partial_params)}/21），反问用户")

            question = format_missing_params_question(partial_params, "性能评估")

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.EVALUATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        # 情况2：参数完整，需要验证
        if partial_params and len(partial_params) == 21:
            print(f"[EvaluationExpert] 参数完整，验证合理性...")
            is_valid, errors = validate_blade_params(partial_params)

            if not is_valid:
                error_msg = "⚠️ **检测到参数不合理：**\n\n"
                error_msg += "\n".join([f"  • {err}" for err in errors])
                error_msg += "\n\n请重新提供合理的参数值。"

                state["waiting_for_user"] = True
                state["user_question"] = error_msg
                state["pending_agent"] = AgentNames.EVALUATION_EXPERT
                state["messages"].append(AIMessage(content=error_msg))

                print(f"[EvaluationExpert] 参数不合理，反问用户")
                return state

            print(f"[EvaluationExpert] 参数验证通过，准备评估...")
            design_params = persist_manual_design(state, partial_params)
            params_list = [[partial_params[key] for key in BLADE_21D_PARAMS_ORDER]]
            state["_selected_schemes"] = [1]

        # ==================== 新增情况：明确要求新任务但没有提供完整参数 ====================
        elif state.get("use_existing_result") == False:
            # 用户明确说"新的"任务，不应使用已有结果
            print(f"[EvaluationExpert] 用户要求新任务，不使用已有结果，需要询问参数")

            question = """📋 **您要进行一次新的性能评估**

请提供21维叶片设计参数进行评估。您可以：
1. 直接提供参数，例如：「叶根弦长0.17m，叶根进口角57度，叶根出口角-33度...」
2. 或者说「先设计一个叶片」，然后再评估

**需要的参数包括：**
- 叶根(7个): 进口角、出口角、弦长、最大厚度、最大厚度位置、SWA、BOWA
- 叶中(7个): 进口角、出口角、弦长、最大厚度、最大厚度位置、SWA、BOWA
- 叶顶(7个): 进口角、出口角、弦长、最大厚度、最大厚度位置、SWA、BOWA"""

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.EVALUATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        # 情况3：没有用户参数，但有design_params（且未明确拒绝使用已有结果）
        elif design_params and "第1个设计结果" in design_params:
            print(f"[EvaluationExpert] 使用设计专家提供的参数...")

            # ==================== 新增：识别用户选择的方案 ====================
            available_count = get_available_scheme_count(design_params)

            # 【关键改进】使用原始用户输入，精确提取与"评估"任务相关的方案
            original_input = state.get("original_user_input")
            input_for_extraction = original_input if original_input else user_input

            llm = create_llm()
            selected_schemes = extract_task_specific_schemes(
                user_input=input_for_extraction,
                task_type="evaluate",  # 指定当前任务类型
                available_count=available_count,
                llm=llm,
            )

            # 如果未指定且有多个方案，询问用户
            if not selected_schemes:
                if available_count > 1:
                    question = f"📋 **检测到 {available_count} 个设计方案**\n\n"
                    question += "请指定要评估的方案：\n"
                    question += "• 输入「评估第2个方案」评估特定方案\n"
                    question += "• 输入「评估方案1和3」评估多个方案\n"
                    question += "• 输入「评估所有方案」评估全部\n"
                    question += "• 或直接回复「继续」评估第1个方案\n"

                    state["waiting_for_user"] = True
                    state["user_question"] = question
                    state["pending_agent"] = AgentNames.EVALUATION_EXPERT
                    state["messages"].append(AIMessage(content=question))
                    return state
                else:
                    selected_schemes = [1]

            print(f"[EvaluationExpert] 选中方案: {selected_schemes}")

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

            # 提取选中方案的参数
            params_list = []
            task_id = design_params.get("task_id") or get_memory().get_active_task_id()
            memory = get_memory()
            for scheme_idx in selected_schemes:
                if task_id:
                    version = memory.get_current_scheme_version(task_id, scheme_idx)
                    try:
                        params_list.append(
                            read_design_params(
                                task_id,
                                scheme_idx,
                                version,
                                legacy_reference=memory.get_scheme_csv_path(
                                    task_id, scheme_idx, version
                                ),
                            )
                        )
                    except (OSError, RuntimeError, TypeError, ValueError) as exc:
                        print(f"[EvaluationExpert] 方案{scheme_idx}: 设计引用被拒绝: {exc}")
                else:
                    design = design_params.get(f"第{scheme_idx}个设计结果", {})
                    design_values = [design.get(key) for key in param_keys]
                    if all(
                        isinstance(value, (int, float)) and math.isfinite(float(value))
                        for value in design_values
                    ):
                        params_list.append(design_values)

            # 保存选中的方案索引供后续展示使用
            state["_selected_schemes"] = selected_schemes

        # 情况4：没有任何参数
        else:
            print(f"[EvaluationExpert] 缺少设计参数，询问用户")

            question = """❓ 性能评估需要21维设计参数。

您可以：
1. **先生成设计** - 说「我需要设计一个叶片」
2. **提供已有参数** - 直接提供21维设计参数，例如「叶根弦长为0.6m，叶根进口角为57度...」

推荐您先生成设计，然后再进行评估。"""

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.EVALUATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        print(f"[EvaluationExpert] 调用评估工具，评估 {len(params_list)} 个方案...")

        eval_result = invoke_registered_tool(
            "compressor",
            "blade_performance_evaluation_tool",
            {"design_params": params_list},
            state=state,
        )

        if "error" in eval_result:
            state["error_message"] = eval_result["error"]
            state["final_result"] = f"❌ 评估失败: {eval_result['error']}"
            state["messages"].append(AIMessage(content=state["final_result"]))
            state["next_action"] = EdgeConditions.TO_END
            return state

        print(f"[EvaluationExpert] 评估完成")

        # 保存结果
        state["evaluation_results"] = eval_result
        selected_schemes_for_memory = state.get("_selected_schemes", [1])
        record_evaluated_performance(state, selected_schemes_for_memory, eval_result)

        # ==================== 新增：存储任务结果 ====================
        store_task_result(state, "evaluate")

        # ==================== 记录到对话记忆 ====================
        memory = get_memory()
        evaluation_results_for_memory = {}
        for i, scheme_idx in enumerate(selected_schemes_for_memory):
            result_key = f"第{i + 1}个设计性能结果"
            result = eval_result.get(result_key, {})
            evaluation_results_for_memory[scheme_idx] = {
                "performance": {
                    "flow_rate": result.get("mass flow rate（预测流量[kg/s]）", 0),
                    "efficiency": result.get("isentropic efficiency（预测等熵效率[-]）", 0),
                    "pressure_ratio": result.get("total pressure ratio（预测总压比[-]）", 0),
                }
            }
        memory.record_evaluation_task(
            scheme_indices=selected_schemes_for_memory,
            evaluation_results=evaluation_results_for_memory,
            turn_id=state.get("turn_id"),
        )

        # ==================== 构建响应消息（支持多方案，支持i18n）====================
        selected_schemes = state.get("_selected_schemes", [1])  # 默认第1个方案
        lang = get_lang_from_state(state)  # 获取当前语言设置

        if len(selected_schemes) == 1:
            # 单方案评估：详细展示
            scheme_idx = selected_schemes[0]
            response_msg = get_msg("eval_completed_scheme", lang, scheme_idx=scheme_idx) + "\n\n"
            response_msg += get_msg("performance_metrics", lang) + "\n"

            first_result = eval_result.get("第1个设计性能结果", {})
            flow_rate = first_result.get("mass flow rate（预测流量[kg/s]）", "N/A")
            efficiency = first_result.get("isentropic efficiency（预测等熵效率[-]）", "N/A")
            pressure_ratio = first_result.get("total pressure ratio（预测总压比[-]）", "N/A")

            if isinstance(flow_rate, (int, float)):
                flow_rate = f"{flow_rate:.3f}"
            if isinstance(efficiency, (int, float)):
                efficiency = f"{efficiency:.3f}"
            if isinstance(pressure_ratio, (int, float)):
                pressure_ratio = f"{pressure_ratio:.3f}"

            response_msg += f"- {get_msg('flow_rate', lang)}：{flow_rate} kg/s\n"
            response_msg += f"- {get_msg('efficiency', lang)}：{efficiency}\n"
            response_msg += f"- {get_msg('pressure_ratio', lang)}：{pressure_ratio}"
        else:
            # 多方案评估：表格展示
            response_msg = (
                get_msg("eval_completed_multi", lang, count=len(selected_schemes)) + "\n\n"
            )

            # 构建Markdown表格
            scheme_label = get_msg("table_scheme", lang)
            flow_label = get_msg("flow_rate", lang)
            eff_label = get_msg("efficiency", lang)
            pr_label = get_msg("pressure_ratio", lang)
            response_msg += f"| {scheme_label} | {flow_label} (kg/s) | {eff_label} | {pr_label} |\n"
            response_msg += "|:---:|:---:|:---:|:---:|\n"

            for i, scheme_idx in enumerate(selected_schemes):
                result = eval_result.get(f"第{i + 1}个设计性能结果", {})

                flow_rate = result.get("mass flow rate（预测流量[kg/s]）", "N/A")
                efficiency = result.get("isentropic efficiency（预测等熵效率[-]）", "N/A")
                pressure_ratio = result.get("total pressure ratio（预测总压比[-]）", "N/A")

                if isinstance(flow_rate, (int, float)):
                    flow_rate = f"{flow_rate:.3f}"
                if isinstance(efficiency, (int, float)):
                    efficiency = f"{efficiency:.3f}"
                if isinstance(pressure_ratio, (int, float)):
                    pressure_ratio = f"{pressure_ratio:.3f}"

                scheme_n = get_msg("scheme_n", lang, n=scheme_idx)
                response_msg += f"| {scheme_n} | {flow_rate} | {efficiency} | {pressure_ratio} |\n"

            response_msg += "\n" + get_msg("hint_continue_opt_viz", lang)

        state["final_result"] = response_msg

        log_collaboration(
            state,
            from_agent=AgentNames.EVALUATION_EXPERT,
            to_agent="user",
            action="返回评估结果",
            details=f"评估了 {len(selected_schemes)} 个方案",
        )

        # ==================== 检查是否有后续任务（在添加消息之前检查，避免重复）====================
        if state.get("task_mode") == "sequential" and len(state.get("task_queue", [])) > 1:
            return _handle_next_task(state, "evaluate", response_msg)

        # 非多任务序列，正常添加消息
        state["messages"].append(AIMessage(content=response_msg))
        state["next_action"] = EdgeConditions.TO_END

    except Exception as e:
        import traceback

        traceback.print_exc()
        print(f"[EvaluationExpert] 错误: {str(e)}")
        state["error_message"] = f"评估专家执行失败: {str(e)}"
        state["final_result"] = f"❌ 评估失败: {str(e)}"
        state["messages"].append(AIMessage(content=state["final_result"]))
        state["next_action"] = EdgeConditions.TO_END

    return state


__all__ = [
    "evaluation_expert_node",
]
