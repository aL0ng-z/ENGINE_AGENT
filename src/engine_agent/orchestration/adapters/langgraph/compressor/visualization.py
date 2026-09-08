"""Compressor geometry-visualization expert."""

from typing import Any, Dict, List, Optional, Tuple
import uuid

from langchain_core.messages import AIMessage

from engine_agent.orchestration.adapters.langgraph.compressor.design_state import (
    persist_manual_design,
    select_performance_superlative,
    update_active_design_selection,
)
from engine_agent.orchestration.adapters.langgraph.compressor.prompts import (
    get_lang_from_state,
    get_msg,
)
from engine_agent.orchestration.adapters.langgraph.shared import callbacks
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
from engine_agent.tooling.adapters.agent_execution import (
    invoke_component_operation,
    invoke_registered_tool,
)


def _report_visualization_progress(
    stage: str,
    progress: float,
    message: str = "",
    **kwargs: Any,
) -> None:
    """Forward the existing visualization payload through the request callback."""

    callback = callbacks.get_task_result_callback()
    if callback:
        try:
            data = {
                "stage": stage,
                "progress": progress,
                "message": message,
                "component_id": "compressor",
                "event_id": f"viz_event_{uuid.uuid4().hex}",
            }
            data.update(kwargs)
            callback(data)
        except Exception as exc:
            print(f"[可视化进度回调错误] {exc}")


def _geometry_gallery_entries(
    scheme_index: int,
    visualization: Dict[str, Any],
    generation_id: str,
) -> List[Dict[str, Any]]:
    """Return ordered 2D-then-3D gallery entries for one scheme."""

    raw_views = visualization.get("views")
    if isinstance(raw_views, list) and raw_views:
        entries: List[Dict[str, Any]] = []
        for view in raw_views:
            if not isinstance(view, dict) or not view.get("image_path"):
                continue
            entries.append(
                {
                    "scheme": int(scheme_index),
                    "type": "visualization",
                    "view": view.get("view", ""),
                    "label": view.get("label") or f"方案{scheme_index}",
                    "image_path": view.get("image_path", ""),
                    "json_path": view.get("json_path", ""),
                    "generation_id": generation_id,
                }
            )
        if entries:
            return entries
    return [
        {
            "scheme": int(scheme_index),
            "type": "visualization",
            "label": f"方案{scheme_index}",
            "image_path": visualization.get("image_path", ""),
            "json_path": visualization.get("json_path", ""),
            "generation_id": generation_id,
        }
    ]


def _record_whole_engine_geometry_provenance(
    state: Dict[str, Any],
    *,
    task_id: str,
    scheme_index: int,
    design_version: int,
) -> None:
    component_state = state.get("component_state")
    source = (
        component_state.get("overall_requirement_source")
        if isinstance(component_state, dict)
        else None
    )
    if not isinstance(source, dict):
        state.pop("geometry_provenance", None)
        return
    state["geometry_provenance"] = {
        "component_id": "compressor",
        "overall_run_id": source.get("overall_run_id"),
        "overall_scheme_index": int(source.get("overall_scheme_index") or 1),
        "design_task_id": task_id,
        "design_version": int(design_version),
        "component_scheme_index": int(scheme_index),
        "geometry_run_id": None,
        "visualization_path": state.get("visualization_path"),
        "visualization_json_path": state.get("visualization_json_path"),
    }


def _visualization_expert_node_body(state: MultiAgentState) -> MultiAgentState:
    """
    可视化专家Agent - 增强版（支持多方案可视化）

    功能：
    1. 支持从设计结果CSV可视化指定方案
    2. 支持用户手动输入22维参数的可视化
    3. 支持多方案选择（类似评估和优化专家）
    4. 通过几何生成模块生成真实DAT文件
    5. 使用Plot_blade进行高级3D可视化

    工作流程：
    1. 检查是否有设计结果（CSV）
    2. 如果有多个方案，识别用户要可视化哪些方案
    3. 调用几何生成模块生成DAT文件
    4. 调用可视化模块生成3D图片
    """

    print(f"\n{'=' * 60}")
    print(f"[VisualizationExpert] 开始生成可视化...")
    print(f"{'=' * 60}")

    try:
        visualization_generation_id = f"viz_generation_{uuid.uuid4().hex}"
        user_input = state.get("user_input", "")
        use_existing = state.get("use_existing_result")

        # ==================== 检查是否使用已有设计结果 ====================
        design_params = state.get("design_params")
        stored_design = state.get("task_results", {}).get("design")

        # 合并获取设计结果
        if not design_params and stored_design:
            design_params = stored_design
            state["design_params"] = stored_design
            print(f"[VisualizationExpert] 从task_results加载设计结果")

        # ==================== 情况1：使用已有设计结果（支持多方案选择） ====================
        if use_existing is not False and design_params and design_params.get("designs"):
            print(f"[VisualizationExpert] 使用已有设计结果进行可视化")

            # 获取可用方案数量
            available_count = get_available_scheme_count(design_params)
            print(f"[VisualizationExpert] 可用方案数量: {available_count}")

            # ==================== 获取版本化信息 ====================
            memory = get_memory()
            active_ref = state.get("active_design_ref") or {}
            task_id = (
                design_params.get("task_id")
                or active_ref.get("design_task_id")
                or memory.get_active_task_id()
            )

            # ==================== 方案提取的输入源选择 ====================
            # 核心逻辑：如果我是 pending_agent，说明用户在回答我的问题，用 user_input
            is_answering = is_followup_response(state, AgentNames.VISUALIZATION_EXPERT)
            if is_answering:
                scheme_extraction_input = user_input
                print(f"[VisualizationExpert] 【方案回答】使用用户输入: {user_input}")
            else:
                # 正常任务，使用任务上下文或原始输入
                # 使用智能函数获取当前任务的上下文（支持多个同类型任务）
                visualize_context = get_current_task_context(state, "visualize")
                if visualize_context:
                    scheme_extraction_input = visualize_context
                    print(
                        f"[VisualizationExpert] 【任务分离】使用可视化专属子句: {visualize_context[:60]}..."
                    )
                else:
                    original_input = state.get("original_user_input")
                    scheme_extraction_input = original_input if original_input else user_input
                    print(
                        f"[VisualizationExpert] 使用用户输入: {scheme_extraction_input[:50] if scheme_extraction_input else '(空)'}..."
                    )

            superlative_scheme = select_performance_superlative(
                scheme_extraction_input,
                design_params,
                state.get("performance_by_scheme"),
            )
            llm = create_llm()
            if superlative_scheme is not None:
                selected_schemes = [superlative_scheme]
                print("[VisualizationExpert] 根据性能数据确定方案: " f"{superlative_scheme}")
            else:
                selected_schemes = extract_task_specific_schemes(
                    user_input=scheme_extraction_input,
                    task_type="visualize",
                    available_count=available_count,
                    llm=llm,
                )

            # 如果未指定方案，默认可视化全部方案
            if not selected_schemes:
                # 默认可视化所有方案
                selected_schemes = list(range(1, available_count + 1))
                print(f"[VisualizationExpert] 未指定方案，默认可视化全部 {available_count} 个方案")

            print(f"[VisualizationExpert] 选中方案: {selected_schemes}")

            # ✅ 成功提取方案后，清除反问状态
            clear_followup_state(state)

            # ==================== 【新增】版本识别 ====================
            version_info = _extract_version_info(scheme_extraction_input, llm, selected_schemes)
            print(f"[VisualizationExpert] 版本识别结果: {version_info}")

            # ==================== 调用可视化工具 ====================
            # 有设计身份时只能通过组件解析不可变版本；公共 URL 不参与文件操作。
            if task_id:
                print(f"[VisualizationExpert] 使用版本化设计引用: {task_id}")
                # 获取每个方案的版本（优先使用用户指定的版本）
                # 注意：version_info 现在是 {scheme_idx: [version_list]} 格式
                scheme_versions = {}
                legacy_references = {}
                for idx in selected_schemes:
                    if idx in version_info and version_info[idx]:
                        # 用户指定了版本（列表格式），取第一个版本
                        specified_versions = version_info[idx]
                        scheme_versions[idx] = (
                            specified_versions[0]
                            if isinstance(specified_versions, list)
                            else specified_versions
                        )
                        print(
                            f"[VisualizationExpert] 方案{idx}: 使用用户指定版本 v{scheme_versions[idx]}"
                        )
                    else:
                        scheme_versions[idx] = memory.get_current_scheme_version(task_id, idx)
                        print(
                            f"[VisualizationExpert] 方案{idx}: 使用当前版本 v{scheme_versions[idx]}"
                        )
                    legacy_references[idx] = memory.get_scheme_csv_path(
                        task_id, idx, scheme_versions[idx]
                    )

                viz_result = invoke_component_operation(
                    "compressor",
                    "visualize_schemes_versioned",
                    task_id,
                    selected_schemes,
                    scheme_versions,
                    legacy_references=legacy_references,
                    generation_id=visualization_generation_id,
                )
            else:
                raise ValueError("已有设计缺少可验证的 design_task_id")

            # ==================== 统一处理可视化结果 ====================
            if viz_result.get("status") == "error" or "error" in viz_result:
                error_msg = viz_result.get("message") or viz_result.get("error", "未知错误")
                state["error_message"] = error_msg
                state["final_result"] = f"❌ 可视化失败: {error_msg}"
                state["messages"].append(AIMessage(content=state["final_result"]))
                state["next_action"] = EdgeConditions.TO_END
                return state

            # 构建多方案响应
            visualization_generation_id = str(
                viz_result.get("generation_id") or visualization_generation_id
            )
            progress_events_emitted = bool(viz_result.get("progress_events_emitted"))
            if "visualizations" in viz_result:
                # 多方案或单方案（从CSV或版本化路径）
                visualizations = viz_result["visualizations"]

                if len(visualizations) == 1:
                    # 单方案
                    idx = list(visualizations.keys())[0]
                    viz_info = visualizations[idx]
                    state["visualization_path"] = viz_info.get("image_path", "")
                    state["visualization_json_path"] = viz_info.get("json_path", "")
                    state["_visualization_all_schemes"] = _geometry_gallery_entries(
                        int(idx), viz_info, visualization_generation_id
                    )

                    lang = get_lang_from_state(state)
                    scheme_label = f"Scheme {idx}" if lang == "en" else f"方案{idx}"
                    if not progress_events_emitted:
                        _report_visualization_progress(
                            "visualization_start",
                            0,
                            "Starting visualization" if lang == "en" else "开始生成可视化",
                            generation_id=visualization_generation_id,
                        )
                        _report_visualization_progress(
                            "visualization_image",
                            100,
                            label=scheme_label,
                            image_path=state["visualization_path"],
                            json_path=state["visualization_json_path"],
                            scheme_index=int(idx),
                            generation_id=visualization_generation_id,
                        )

                    response_msg = get_msg("viz_completed_scheme", lang, idx=idx) + "\n\n"
                    response_msg += get_msg("image_path", lang, path=state["visualization_path"])
                else:
                    # 多方案
                    all_paths = []

                    lang = get_lang_from_state(state)
                    start_msg = (
                        "Starting multi-scheme visualization"
                        if lang == "en"
                        else "开始生成多方案可视化"
                    )
                    if not progress_events_emitted:
                        _report_visualization_progress(
                            "visualization_start",
                            0,
                            start_msg,
                            generation_id=visualization_generation_id,
                        )

                    for idx, viz_info in visualizations.items():
                        img_path = viz_info.get("image_path", "")
                        json_path = viz_info.get("json_path", "")

                        all_paths.extend(
                            _geometry_gallery_entries(
                                int(idx), viz_info, visualization_generation_id
                            )
                        )

                        scheme_label = f"Scheme {idx}" if lang == "en" else f"方案{idx}"
                        if not progress_events_emitted:
                            _report_visualization_progress(
                                "visualization_image",
                                100,
                                label=scheme_label,
                                image_path=img_path,
                                json_path=json_path,
                                scheme_index=int(idx),
                                generation_id=visualization_generation_id,
                            )
                            print(f"[VisualizationExpert] Sent scheme {idx} image to frontend")

                    # 存储第一个方案的路径作为默认显示
                    first_idx = list(visualizations.keys())[0]
                    state["visualization_path"] = visualizations[first_idx].get("image_path", "")
                    state["visualization_json_path"] = visualizations[first_idx].get(
                        "json_path", ""
                    )
                    state["_visualization_all_schemes"] = all_paths  # 存储所有方案路径

                    response_msg = (
                        get_msg("viz_completed_multi", lang, count=len(visualizations)) + "\n\n"
                    )
                    scheme_header = "Scheme" if lang == "en" else "方案"
                    status_header = "Status" if lang == "en" else "状态"
                    generated_text = "✅ Generated" if lang == "en" else "✅ 已生成"
                    response_msg += f"| {scheme_header} | {status_header} |\n|:---:|:---:|\n"
                    for idx in visualizations.keys():
                        scheme_name = f"Scheme {idx}" if lang == "en" else f"方案{idx}"
                        response_msg += f"| {scheme_name} | {generated_text} |\n"
                    response_msg += "\n" + get_msg("hint_gallery_nav", lang)
            else:
                # 传统单方案方式（使用image_path和json_path）
                lang = get_lang_from_state(state)
                state["visualization_path"] = viz_result.get("image_path", "")
                state["visualization_json_path"] = viz_result.get("json_path", "")
                selected_scheme = int(selected_schemes[0]) if selected_schemes else 1
                state["_visualization_all_schemes"] = _geometry_gallery_entries(
                    selected_scheme, viz_result, visualization_generation_id
                )
                response_msg = get_msg("viz_completed_existing", lang) + "\n\n"
                response_msg += get_msg("image_path", lang, path=state["visualization_path"])

            # 存储结果
            store_task_result(state, "visualize")

            if task_id:
                update_active_design_selection(
                    state,
                    task_id,
                    selected_schemes,
                    scheme_versions,
                )
                visualized_scheme = int(
                    next(iter(viz_result.get("visualizations") or {}), selected_schemes[0])
                )
                _record_whole_engine_geometry_provenance(
                    state,
                    task_id=task_id,
                    scheme_index=visualized_scheme,
                    design_version=int(scheme_versions[visualized_scheme]),
                )

            # ==================== 记录到对话记忆 ====================
            memory = get_memory()
            viz_paths = []
            if state.get("_visualization_all_schemes"):
                viz_paths = state["_visualization_all_schemes"]
            else:
                viz_paths = [
                    {
                        "scheme": int(selected_schemes[0]) if selected_schemes else 1,
                        "image_path": state.get("visualization_path", ""),
                        "json_path": state.get("visualization_json_path", ""),
                    }
                ]
            memory.record_visualization_task(
                scheme_indices=selected_schemes if selected_schemes else [1],
                visualization_paths=viz_paths,
                turn_id=state.get("turn_id"),
            )

            state["final_result"] = response_msg

            # 检查多任务序列
            if state.get("task_mode") == "sequential":
                return _handle_next_task(
                    state,
                    "visualize",
                    response_msg,
                    image_path=state.get("visualization_path"),
                    json_path=state.get("visualization_json_path"),
                )

            state["messages"].append(AIMessage(content=response_msg))
            state["next_action"] = EdgeConditions.TO_END
            return state

        # ==================== 原有逻辑：参数提取与累积 ====================
        # 初始化 partial_blade_params（如果不存在）
        if "partial_blade_params" not in state:
            state["partial_blade_params"] = {}

        # 尝试从用户输入中提取参数（无论是否有design_params）
        if user_input:
            print(f"[VisualizationExpert] 尝试从用户输入提取参数...")
            llm = create_llm()
            extracted_params = parse_user_blade_params(user_input, llm)

            if extracted_params:
                print(f"[VisualizationExpert] 本次提取到 {len(extracted_params)} 个参数")

                # ✅ 新增：立即验证本次提取的参数
                is_valid, validation_errors = validate_blade_params(extracted_params)

                if not is_valid:
                    # 有不合理的参数 → 筛选出合理和不合理的部分
                    print(f"[VisualizationExpert] 检测到不合理参数，进行筛选")

                    valid_params = {}
                    invalid_info = []

                    for param_key, param_value in extracted_params.items():
                        if param_key in BLADE_22D_PARAMS:
                            param_info = BLADE_22D_PARAMS[param_key]
                            min_val, max_val = param_info["range"]

                            if min_val <= param_value <= max_val:
                                # 参数合理，保留
                                valid_params[param_key] = param_value
                            else:
                                # 参数不合理，记录
                                invalid_info.append(
                                    f"{param_info['name']}（{param_key}）= {param_value} {param_info['unit']} "
                                    f"超出合理范围（{min_val}-{max_val}）"
                                )

                    # 累积合理的参数
                    if valid_params:
                        state["partial_blade_params"].update(valid_params)
                        print(f"[VisualizationExpert] 保留 {len(valid_params)} 个合理参数")

                    # 立即反问不合理的参数
                    error_msg = "⚠️ **检测到参数不合理：**\n\n"
                    error_msg += "\n".join([f"  • {err}" for err in invalid_info])
                    error_msg += "\n\n请重新提供合理的参数值。"

                    # 显示已接受的合理参数
                    if valid_params:
                        error_msg += f"\n\n✅ **本次已接受的合理参数：**\n"
                        for key in valid_params.keys():
                            param_info = BLADE_22D_PARAMS[key]
                            error_msg += f"  • {param_info['name']}（{key}）\n"

                    # 显示当前累积进度
                    total_accumulated = len(state["partial_blade_params"])
                    error_msg += f"\n📊 **当前累积参数：{total_accumulated}/22**"

                    state["waiting_for_user"] = True
                    state["user_question"] = error_msg
                    state["pending_agent"] = AgentNames.VISUALIZATION_EXPERT
                    state["messages"].append(AIMessage(content=error_msg))

                    return state

                # 所有参数都合理，累积参数
                state["partial_blade_params"].update(extracted_params)
                print(
                    f"[VisualizationExpert] 当前累积参数数量: {len(state['partial_blade_params'])}/22"
                )
            else:
                print(f"[VisualizationExpert] 未能从输入中提取参数")

        # 从state中获取累积的参数（直接访问，因为已在TypedDict中定义）
        partial_params = state["partial_blade_params"]
        print(f"[VisualizationExpert] 当前state中的累积参数: {len(partial_params)}/22")

        # 情况1：用户提供了部分参数，需要继续补充
        if partial_params and len(partial_params) < 22:
            # 参数不完整 → 详细列出缺失参数
            print(f"[VisualizationExpert] 参数不完整（{len(partial_params)}/22），反问用户")

            question = format_missing_params_question(partial_params, "可视化")

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.VISUALIZATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        # 情况2：参数完整，需要验证
        if partial_params and len(partial_params) == 22:
            print(f"[VisualizationExpert] 参数完整，验证合理性...")
            is_valid, errors = validate_blade_params(partial_params)

            if not is_valid:
                # 参数不合理 → 反问用户
                error_msg = "⚠️ **检测到参数不合理：**\n\n"
                error_msg += "\n".join([f"  • {err}" for err in errors])
                error_msg += "\n\n请重新提供合理的参数值。"

                state["waiting_for_user"] = True
                state["user_question"] = error_msg
                state["pending_agent"] = AgentNames.VISUALIZATION_EXPERT
                state["messages"].append(AIMessage(content=error_msg))

                print(f"[VisualizationExpert] 参数不合理，反问用户")
                return state

            # 参数完整且合理 → 使用用户提供的参数
            print(f"[VisualizationExpert] 参数验证通过，准备可视化...")
            persist_manual_design(state, partial_params)
            viz_params = partial_params

        # ==================== 新增情况：明确要求新任务但没有提供完整参数 ====================
        elif state.get("use_existing_result") == False:
            # 用户明确说"新的"任务，不应使用已有结果
            print(f"[VisualizationExpert] 用户要求新任务，不使用已有结果，需要询问参数")

            question = """📋 **您要进行一次新的3D可视化**

请提供正式22维离心压气机参数进行可视化。您可以：
1. 逐项提供正式字段，例如：「span=0.angle_in_metal=-43.2」
2. 或者说「先设计一个叶片」，然后再可视化

**参数分组：** Span 0（11个）与 Span 1（11个），字段顺序以22维契约为准。"""

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.VISUALIZATION_EXPERT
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
            print(f"[VisualizationExpert] 缺少设计参数，询问用户")

            question = """❓ 3D可视化需要22维设计参数。

您可以：
1. **先生成设计** - 说「我需要设计一个叶片」
2. **提供已有参数** - 使用正式字段名直接提供完整22维参数

推荐您先生成设计，然后再进行可视化。"""

            state["waiting_for_user"] = True
            state["user_question"] = question
            state["pending_agent"] = AgentNames.VISUALIZATION_EXPERT
            state["messages"].append(AIMessage(content=question))

            return state

        print(f"[VisualizationExpert] 调用可视化工具...")

        viz_result = invoke_registered_tool(
            "compressor",
            "blade_visualization_tool",
            {"params_22d": [viz_params[name] for name in BLADE_22D_PARAMS_ORDER]},
            state=state,
        )

        if "error" in viz_result:
            state["error_message"] = viz_result["error"]
            state["final_result"] = f"❌ 可视化失败: {viz_result['error']}"
            state["messages"].append(AIMessage(content=state["final_result"]))
            state["next_action"] = EdgeConditions.TO_END
            return state

        print(f"[VisualizationExpert] 可视化完成")

        # 保存结果
        state["visualization_path"] = viz_result.get("image_path", "")
        state["visualization_json_path"] = viz_result.get("json_path", "")  # 新增：3D数据路径

        # ==================== 新增：存储任务结果 ====================
        store_task_result(state, "visualize")

        # ==================== 记录到对话记忆 ====================
        memory = get_memory()
        memory.record_visualization_task(
            scheme_indices=[1],
            visualization_paths=[
                {
                    "scheme": 1,
                    "image_path": state.get("visualization_path", ""),
                    "json_path": state.get("visualization_json_path", ""),
                }
            ],
            turn_id=state.get("turn_id"),
        )

        # 构建响应消息
        lang = get_lang_from_state(state)
        response_msg = get_msg("viz_completed_existing", lang) + "\n\n"
        response_msg += get_msg("image_path", lang, path=state["visualization_path"])

        state["final_result"] = response_msg
        state["messages"].append(AIMessage(content=response_msg))

        log_collaboration(
            state,
            from_agent=AgentNames.VISUALIZATION_EXPERT,
            to_agent="user",
            action="返回可视化结果" if lang == "zh" else "Return visualization result",
            details="可视化完成" if lang == "zh" else "Visualization completed",
        )

        # ==================== 检查是否有后续任务（在添加消息之前检查，避免重复）====================
        if state.get("task_mode") == "sequential" and len(state.get("task_queue", [])) > 1:
            return _handle_next_task(
                state,
                "visualize",
                response_msg,
                image_path=state.get("visualization_path"),
                json_path=state.get("visualization_json_path"),
            )

        # 非多任务序列，正常添加消息
        state["messages"].append(AIMessage(content=response_msg))
        state["next_action"] = EdgeConditions.TO_END

    except Exception as e:
        import traceback

        traceback.print_exc()
        print(f"[VisualizationExpert] 错误: {str(e)}")
        state["error_message"] = f"可视化专家执行失败: {str(e)}"
        state["final_result"] = f"❌ 可视化失败: {str(e)}"
        state["messages"].append(AIMessage(content=state["final_result"]))
        state["next_action"] = EdgeConditions.TO_END

    return state


__all__ = [
    "visualization_expert_node",
]


def visualization_expert_node(state: MultiAgentState) -> MultiAgentState:
    from .execution import execute_expert_stage

    return execute_expert_stage(state, _visualization_expert_node_body, "visualize")
