"""Compressor performance-evaluation expert."""

from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage

from engine_agent.orchestration.adapters.langgraph.compressor.design_state import (
    persist_manual_design,
    read_design_params,
    record_evaluated_performance,
)
from engine_agent.orchestration.adapters.langgraph.compressor.prompts import (
    get_lang_from_state,
    get_msg,
)
from engine_agent.orchestration.adapters.langgraph.compressor.planning import (
    BLADE_22D_PARAMS,
    BLADE_22D_PARAMS_ORDER,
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
from engine_agent.agents.session import get_memory
from engine_agent.orchestration.adapters.langgraph.state import (
    AgentNames,
    EdgeConditions,
    MultiAgentState,
    log_collaboration,
)
from engine_agent.tooling.adapters.agent_execution import invoke_registered_tool

import math


def _complete_native_evaluation(
    state: MultiAgentState,
    eval_result: Dict[str, Any],
    scheme_indices: List[int],
    labels: List[str] | None = None,
) -> MultiAgentState:
    """Persist and present the native centrifugal evaluation payload."""

    predictions = list(eval_result.get("predictions") or [])
    if len(predictions) != len(scheme_indices):
        raise ValueError(
            f"evaluation returned {len(predictions)} predictions for {len(scheme_indices)} schemes"
        )
    state["evaluation_results"] = eval_result
    record_evaluated_performance(state, scheme_indices, eval_result)
    store_task_result(state, "evaluate")
    memory_payload = {
        int(scheme_index): {"performance": dict(prediction.get("performance") or {})}
        for scheme_index, prediction in zip(scheme_indices, predictions, strict=True)
    }
    get_memory().record_evaluation_task(
        scheme_indices=scheme_indices,
        evaluation_results=memory_payload,
        turn_id=state.get("turn_id"),
    )
    display_labels = labels or [f"方案{index}" for index in scheme_indices]
    lang = get_lang_from_state(state)
    lines = [
        (
            "✅ Centrifugal compressor performance evaluation completed"
            if lang == "en"
            else "✅ 离心压气机性能评估完成"
        ),
        "",
        (
            "| Scheme | Mass Flow (kg/s) | Total Pressure Ratio | Isentropic Efficiency |"
            if lang == "en"
            else "| 方案 | 流量 (kg/s) | 总压比 | 等熵效率 |"
        ),
        "|:---:|---:|---:|---:|",
    ]
    for label, prediction in zip(display_labels, predictions, strict=True):
        performance = prediction.get("performance") or {}
        lines.append(
            f"| {label} | {performance.get('MassOut', 'N/A')} | "
            f"{performance.get('PressRatio', 'N/A')} | "
            f"{performance.get('IsEff2', 'N/A')} |"
        )
    response = "\n".join(lines)
    state["final_result"] = response
    if state.get("task_mode") == "sequential":
        return _handle_next_task(state, "evaluate", response)
    state["messages"].append(AIMessage(content=response))
    state["next_action"] = EdgeConditions.TO_END
    return state


def _evaluation_expert_node_body(state: MultiAgentState) -> MultiAgentState:
    """
    评估专家Agent - 增强版

    新增能力：
    1. 自动使用已有设计结果
    2. 存储评估结果
    3. 支持多任务序列

    职责：
    1. 检查是否使用已有设计结果
    2. 从用户输入或state中提取22维参数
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

        native_designs = (
            list(design_params.get("designs") or []) if isinstance(design_params, dict) else []
        )
        if native_designs and use_existing is not False:
            selected = state.get("selected_scheme_indices") or [
                int(item.get("rank", index)) for index, item in enumerate(native_designs, start=1)
            ]
            params_list = [
                native_designs[index - 1]["params_22d"]
                for index in selected
                if 1 <= index <= len(native_designs)
            ]
            if not params_list:
                raise ValueError("没有可评估的离心压气机方案")
            eval_result = invoke_registered_tool(
                "compressor",
                "blade_performance_evaluation_tool",
                {"params_22d": params_list},
                state=state,
            )
            if "error" in eval_result:
                raise RuntimeError(eval_result["error"])
            return _complete_native_evaluation(state, eval_result, selected)

        if use_existing is True and design_params:
            message = "旧轴流设计记录不受支持，请重新生成离心压气机方案。"
            state["error_message"] = message
            state["final_result"] = f"❌ {message}"
            state["messages"].append(AIMessage(content=state["final_result"]))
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
                        if param_key in BLADE_22D_PARAMS:
                            param_info = BLADE_22D_PARAMS[param_key]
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
                            param_info = BLADE_22D_PARAMS[key]
                            error_msg += f"  • {param_info['name']}（{key}）\n"

                    total_accumulated = len(state["partial_blade_params"])
                    error_msg += f"\n📊 **当前累积参数：{total_accumulated}/22**"

                    state["waiting_for_user"] = True
                    state["user_question"] = error_msg
                    state["pending_agent"] = AgentNames.EVALUATION_EXPERT
                    state["messages"].append(AIMessage(content=error_msg))

                    return state

                state["partial_blade_params"].update(extracted_params)
                print(
                    f"[EvaluationExpert] 当前累积参数数量: {len(state['partial_blade_params'])}/22"
                )
            else:
                print(f"[EvaluationExpert] 未能从输入中提取参数")

        partial_params = state["partial_blade_params"]
        print(f"[EvaluationExpert] 当前state中的累积参数: {len(partial_params)}/22")

        # 情况1：用户提供了部分参数，需要继续补充
        if partial_params and len(partial_params) < 22:
            print(f"[EvaluationExpert] 参数不完整（{len(partial_params)}/22），反问用户")

            question = format_missing_params_question(partial_params, "性能评估")

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.EVALUATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        # 情况2：参数完整，需要验证
        if partial_params and len(partial_params) == 22:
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
            params_list = [[partial_params[key] for key in BLADE_22D_PARAMS_ORDER]]
            state["_selected_schemes"] = [1]

        # ==================== 新增情况：明确要求新任务但没有提供完整参数 ====================
        elif state.get("use_existing_result") == False:
            # 用户明确说"新的"任务，不应使用已有结果
            print(f"[EvaluationExpert] 用户要求新任务，不使用已有结果，需要询问参数")

            question = """📋 **您要进行一次新的性能评估**

请提供正式22维离心压气机参数进行评估。您可以：
1. 逐项提供正式字段，例如：「span=0.angle_in_metal=-43.2」
2. 或者说「先设计一个叶片」，然后再评估

**参数分组：** Span 0（11个）与 Span 1（11个），字段顺序以22维契约为准。"""

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.EVALUATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        elif design_params:
            message = "旧轴流设计记录不受支持，请重新生成离心压气机方案。"
            state["error_message"] = message
            state["final_result"] = f"❌ {message}"
            state["messages"].append(AIMessage(content=state["final_result"]))
            state["next_action"] = EdgeConditions.TO_END
            return state

        # 情况4：没有任何参数
        else:
            print(f"[EvaluationExpert] 缺少设计参数，询问用户")

            question = """❓ 性能评估需要22维设计参数。

您可以：
1. **先生成设计** - 说「我需要设计一个叶片」
2. **提供已有参数** - 使用正式字段名直接提供完整22维参数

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
            {"params_22d": params_list},
            state=state,
        )

        if "error" in eval_result:
            state["error_message"] = eval_result["error"]
            state["final_result"] = f"❌ 评估失败: {eval_result['error']}"
            state["messages"].append(AIMessage(content=state["final_result"]))
            state["next_action"] = EdgeConditions.TO_END
            return state

        return _complete_native_evaluation(
            state,
            eval_result,
            list(state.get("_selected_schemes", [1])),
        )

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


def evaluation_expert_node(state: MultiAgentState) -> MultiAgentState:
    from .execution import execute_expert_stage

    return execute_expert_stage(state, _evaluation_expert_node_body, "evaluate")
