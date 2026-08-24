"""
国际化消息模块 - 支持中英文双语

使用方法:
    from engine_agent.agents.compressor.prompts import get_msg, get_lang_from_state

    lang = get_lang_from_state(state)  # 从state获取语言设置
    msg = get_msg("design_completed", lang)  # 获取翻译后的消息
"""

from typing import Dict, Any, Optional

# ==================== 消息翻译表 ====================

MESSAGES: Dict[str, Dict[str, str]] = {
    # ==================== 成功/完成消息 ====================
    "design_completed": {"zh": "✅ **叶片设计已完成**", "en": "✅ **Blade Design Completed**"},
    "eval_completed": {
        "zh": "✅ **性能评估已完成**",
        "en": "✅ **Performance Evaluation Completed**",
    },
    "eval_completed_scheme": {
        "zh": "✅ **性能评估已完成**（方案{scheme_idx}）",
        "en": "✅ **Performance Evaluation Completed** (Scheme {scheme_idx})",
    },
    "eval_completed_multi": {
        "zh": "✅ **性能评估已完成**（共 {count} 个方案）",
        "en": "✅ **Performance Evaluation Completed** ({count} schemes)",
    },
    "eval_completed_label": {
        "zh": "✅ **性能评估已完成**（{label}）",
        "en": "✅ **Performance Evaluation Completed** ({label})",
    },
    "eval_completed_items": {
        "zh": "✅ **性能评估已完成**（共 {count} 项）",
        "en": "✅ **Performance Evaluation Completed** ({count} items)",
    },
    "viz_completed_scheme": {
        "zh": "✅ **方案{idx} 3D可视化已生成**",
        "en": "✅ **Scheme {idx} 3D Visualization Generated**",
    },
    "viz_completed_multi": {
        "zh": "✅ **多方案3D可视化已生成**（共 {count} 个方案）",
        "en": "✅ **Multi-Scheme 3D Visualization Generated** ({count} schemes)",
    },
    "viz_completed_existing": {
        "zh": "✅ **3D可视化已生成**（使用已有设计结果）",
        "en": "✅ **3D Visualization Generated** (using existing design)",
    },
    "opt_completed_batch": {
        "zh": "✅ **批量优化已完成**",
        "en": "✅ **Batch Optimization Completed**",
    },
    "opt_completed_scheme": {
        "zh": "✅ **方案{scheme_idx}优化已完成** ({current}/{total})",
        "en": "✅ **Scheme {scheme_idx} Optimization Completed** ({current}/{total})",
    },
    # ==================== 配置/参数标签 ====================
    "design_config": {"zh": "**📋 设计配置：**", "en": "**📋 Design Configuration:**"},
    "target_flow_rate": {"zh": "目标流量", "en": "Target Flow Rate"},
    "target_efficiency": {"zh": "目标效率", "en": "Target Efficiency"},
    "target_pressure_ratio": {"zh": "目标压比", "en": "Target Pressure Ratio"},
    "num_schemes": {"zh": "返回方案数", "en": "Number of Schemes"},
    "batch_size": {"zh": "批量大小", "en": "Batch Size"},
    "diffusion_steps": {"zh": "扩散步数", "en": "Diffusion Steps"},
    "design_params_detail": {
        "zh": "**🔧 设计参数详情：**",
        "en": "**🔧 Design Parameters Details:**",
    },
    "design_comparison_table": {
        "zh": "**🔧 Top-{k} 设计方案对比表：**",
        "en": "**🔧 Top-{k} Design Schemes Comparison:**",
    },
    "blade_root": {"zh": "**叶根（Root）：**", "en": "**Root Section:**"},
    "blade_mid": {"zh": "**叶中（Mid）：**", "en": "**Mid Section:**"},
    "blade_tip": {"zh": "**叶顶（Tip）：**", "en": "**Tip Section:**"},
    "performance_metrics": {"zh": "**性能指标：**", "en": "**Performance Metrics:**"},
    "flow_rate": {"zh": "流量", "en": "Flow Rate"},
    "efficiency": {"zh": "效率", "en": "Efficiency"},
    "pressure_ratio": {"zh": "压比", "en": "Pressure Ratio"},
    # ==================== 表格标题 ====================
    "table_scheme": {"zh": "方案", "en": "Scheme"},
    "table_version": {"zh": "版本", "en": "Version"},
    "table_parameter": {"zh": "参数", "en": "Parameter"},
    "table_before": {"zh": "优化前", "en": "Before"},
    "table_after": {"zh": "优化后", "en": "After"},
    "table_change": {"zh": "变化", "en": "Change"},
    "table_metric": {"zh": "指标", "en": "Metric"},
    "table_status": {"zh": "状态", "en": "Status"},
    "table_scheme_version": {"zh": "方案/版本", "en": "Scheme/Version"},
    "table_generated": {"zh": "已生成", "en": "Generated"},
    "scheme_n": {"zh": "方案{n}", "en": "Scheme {n}"},
    # ==================== 反问/提示消息 ====================
    "require_21d_params": {
        "zh": "❓ **{task}需要21维叶片几何参数。**",
        "en": "❓ **{task} requires 21-dimensional blade geometry parameters.**",
    },
    "provided_params": {"zh": "✅ **已提供的参数：**", "en": "✅ **Provided Parameters:**"},
    "missing_params": {
        "zh": "⚠️ **缺失的参数（共{n}个）：**",
        "en": "⚠️ **Missing Parameters ({n} total):**",
    },
    "root_params": {"zh": "**叶根参数（root）：**", "en": "**Root Parameters:**"},
    "mid_params": {"zh": "**叶中参数（mid）：**", "en": "**Mid Parameters:**"},
    "tip_params": {"zh": "**叶顶参数（tip）：**", "en": "**Tip Parameters:**"},
    "param_range_unit": {
        "zh": "- 范围：{range}，单位：{unit}",
        "en": "- Range: {range}, Unit: {unit}",
    },
    "suggestions": {"zh": "💡 **建议：**", "en": "💡 **Suggestions:**"},
    "suggestion_1": {
        "zh": "1. 如果您没有具体的参数，可以说「我需要设计一个叶片」，系统会根据性能目标自动生成",
        "en": "1. If you don't have specific parameters, say 'I need to design a blade' and the system will auto-generate based on performance targets",
    },
    "suggestion_2": {
        "zh": "2. 如果您有部分参数，请逐个提供，例如：「叶根弦长为0.6m，叶根进口角为57度」",
        "en": "2. If you have some parameters, provide them one by one, e.g., 'root chord is 0.6m, root inlet angle is 57 degrees'",
    },
    "please_provide_missing": {
        "zh": "请补充缺失的参数。",
        "en": "Please provide the missing parameters.",
    },
    "please_provide_valid": {
        "zh": "请重新提供合理的参数值。",
        "en": "Please provide valid parameter values.",
    },
    "detected_schemes": {
        "zh": "📋 **检测到 {n} 个设计方案**",
        "en": "📋 **Detected {n} Design Schemes**",
    },
    "specify_eval_scheme": {
        "zh": "请指定要评估的方案：",
        "en": "Please specify which scheme(s) to evaluate:",
    },
    "specify_viz_scheme": {
        "zh": "请指定要可视化的方案：",
        "en": "Please specify which scheme(s) to visualize:",
    },
    "specify_opt_scheme": {
        "zh": "请指定要优化的方案：",
        "en": "Please specify which scheme(s) to optimize:",
    },
    "hint_specific_scheme": {
        "zh": "• 输入「评估第2个方案」或「第2个」评估特定方案",
        "en": "• Enter 'evaluate scheme 2' or 'scheme 2' for a specific scheme",
    },
    "hint_multiple_schemes": {
        "zh": "• 输入「评估方案1和3」或「前两个」评估多个方案",
        "en": "• Enter 'evaluate schemes 1 and 3' or 'first two' for multiple schemes",
    },
    "hint_all_schemes": {
        "zh": "• 输入「评估所有方案」或「全部」评估全部",
        "en": "• Enter 'evaluate all' or 'all schemes' for all schemes",
    },
    "hint_continue_default": {
        "zh": "• 或直接回复「继续」评估第1个方案",
        "en": "• Or simply reply 'continue' to evaluate scheme 1",
    },
    "cannot_identify_scheme": {
        "zh": "⚠️ 无法识别您指定的方案。",
        "en": "⚠️ Cannot identify the specified scheme.",
    },
    "current_schemes_available": {
        "zh": "**当前有 {n} 个设计方案**，请明确指定：",
        "en": "**{n} design schemes available**, please specify:",
    },
    # ==================== 错误消息 ====================
    "invalid_params_detected": {
        "zh": "⚠️ **检测到参数不合理：**",
        "en": "⚠️ **Invalid Parameters Detected:**",
    },
    "design_failed": {"zh": "❌ 设计失败: {error}", "en": "❌ Design Failed: {error}"},
    "eval_failed": {"zh": "❌ 评估失败: {error}", "en": "❌ Evaluation Failed: {error}"},
    "viz_failed": {"zh": "❌ 可视化失败: {error}", "en": "❌ Visualization Failed: {error}"},
    "opt_failed": {"zh": "❌ 优化失败: {error}", "en": "❌ Optimization Failed: {error}"},
    "exec_error": {"zh": "❌ 执行出错：{error}", "en": "❌ Execution Error: {error}"},
    "design_expert_failed": {
        "zh": "设计专家执行失败: {error}",
        "en": "Design Expert Execution Failed: {error}",
    },
    "eval_expert_failed": {
        "zh": "评估专家执行失败: {error}",
        "en": "Evaluation Expert Execution Failed: {error}",
    },
    "viz_expert_failed": {
        "zh": "可视化专家执行失败: {error}",
        "en": "Visualization Expert Execution Failed: {error}",
    },
    "opt_expert_failed": {
        "zh": "优化专家执行失败: {error}",
        "en": "Optimization Expert Execution Failed: {error}",
    },
    "no_valid_scheme": {"zh": "未找到有效的设计方案", "en": "No valid design scheme found"},
    "no_valid_schemes": {"zh": "未找到任何有效的设计方案", "en": "No valid design schemes found"},
    "unknown_error": {"zh": "未知错误", "en": "Unknown error"},
    "request_error": {
        "zh": "❌ 处理您的请求时出错：{error}",
        "en": "❌ Error processing your request: {error}",
    },
    "retry_hint": {
        "zh": "请检查输入后重试，或尝试其他操作。",
        "en": "Please check your input and try again, or try a different operation.",
    },
    # ==================== 提示/建议 ====================
    "hint_params_ready": {
        "zh": "💡 所有参数已生成，可用于性能评估和3D可视化。",
        "en": "💡 All parameters generated, ready for performance evaluation and 3D visualization.",
    },
    "hint_continue_opt_viz": {
        "zh": "💡 可以继续对某个方案进行优化或可视化。",
        "en": "💡 You can continue to optimize or visualize any scheme.",
    },
    "hint_gallery_nav": {
        "zh": '💡 使用前端左右箭头（◀ ▶）切换查看不同方案，点击"3D交互"查看3D效果。',
        "en": "💡 Use ◀ ▶ arrows to switch schemes, click '3D Interactive' for 3D view.",
    },
    "hint_version_specify": {
        "zh": "您也可以指定历史版本，如「评估方案1的v2版本」。",
        "en": "You can also specify a version, e.g., 'evaluate scheme 1 v2'.",
    },
    "image_path": {"zh": "📊 图片路径：{path}", "en": "📊 Image Path: {path}"},
    "accumulated_params": {
        "zh": "📊 **当前累积参数：{n}/21**",
        "en": "📊 **Current Accumulated Parameters: {n}/21**",
    },
    "accepted_params": {"zh": "✅ **已接受的参数：**", "en": "✅ **Accepted Parameters:**"},
    "accepted_params_this_time": {
        "zh": "✅ **本次已接受的合理参数：**",
        "en": "✅ **Valid Parameters Accepted This Time:**",
    },
    # ==================== 优化专家消息 ====================
    "opt_progress": {
        "zh": "**📈 优化进程**: 共进行了 {n} 代迭代（设定: {max}代）",
        "en": "**📈 Optimization Progress**: {n} generations completed (target: {max})",
    },
    "opt_target_max": {
        "zh": "**🎯 优化目标**: 最大化{objective}",
        "en": "**🎯 Optimization Target**: Maximize {objective}",
    },
    "opt_target_equal": {
        "zh": "**🎯 优化目标**: {objective} → {value}",
        "en": "**🎯 Optimization Target**: {objective} → {value}",
    },
    "opt_comparison": {"zh": "**📊 性能对比：**", "en": "**📊 Performance Comparison:**"},
    "opt_summary": {
        "zh": "**📊 优化概览**: 共优化 {n} 个方案，成功 {m} 个",
        "en": "**📊 Optimization Summary**: {n} schemes optimized, {m} succeeded",
    },
    "opt_new_params": {"zh": "**🆕 优化后的21维参数：**", "en": "**🆕 Optimized 21D Parameters:**"},
    "opt_result_notes": {
        "zh": "**💡 结果说明**: {message}",
        "en": "**💡 Result Notes**: {message}",
    },
    "opt_starting_scheme": {
        "zh": "开始优化方案 {n} ({current}/{total})",
        "en": "Starting optimization for scheme {n} ({current}/{total})",
    },
    "opt_algorithm": {
        "zh": "**⚙️ 优化算法**: {algorithm}",
        "en": "**⚙️ Optimization Algorithm**: {algorithm}",
    },
    "opt_algorithm_comparison": {
        "zh": "**📊 算法对比结果：**",
        "en": "**📊 Algorithm Comparison Results:**",
    },
    "opt_best_algorithm": {
        "zh": "**🏆 最佳算法**: {algorithm}（奖励值: {reward:.2f}）",
        "en": "**🏆 Best Algorithm**: {algorithm} (Reward: {reward:.2f})",
    },
    "opt_output_files": {"zh": "**📁 输出文件：**", "en": "**📁 Output Files:**"},
    "opt_plot_path": {"zh": "- 📊 优化曲线图: `{path}`", "en": "- 📊 Optimization Curve: `{path}`"},
    "opt_history_path": {"zh": "- 📄 历史数据: `{path}`", "en": "- 📄 History Data: `{path}`"},
    "opt_config_summary": {
        "zh": "**⚙️ 优化配置：**\n- 流量: {flow}\n- 效率: {efficiency}\n- 压比: {pressure_ratio}",
        "en": "**⚙️ Optimization Config:**\n- Flow: {flow}\n- Efficiency: {efficiency}\n- Pressure Ratio: {pressure_ratio}",
    },
    "opt_params_summary": {
        "zh": "**📊 优化参数：** 迭代{generations}次，种群大小{population}",
        "en": "**📊 Optimization Params:** {generations} generations, population size {population}",
    },
    # ==================== 协作日志消息 ====================
    "log_return_design": {"zh": "返回设计结果", "en": "Returning design results"},
    "log_return_eval": {"zh": "返回评估结果", "en": "Returning evaluation results"},
    "log_return_viz": {"zh": "返回可视化结果", "en": "Returning visualization results"},
    "log_return_opt": {"zh": "返回优化结果", "en": "Returning optimization results"},
    "log_analyze_intent": {"zh": "分析用户意图", "en": "Analyzing user intent"},
    "log_dispatch_design": {"zh": "分派设计任务", "en": "Dispatching design task"},
    "log_dispatch_eval": {"zh": "分派评估任务", "en": "Dispatching evaluation task"},
    "log_dispatch_opt": {"zh": "分派优化任务", "en": "Dispatching optimization task"},
    "log_dispatch_viz": {"zh": "分派可视化任务", "en": "Dispatching visualization task"},
    "log_dispatch_sim": {"zh": "分派仿真任务", "en": "Dispatching simulation task"},
    "log_dispatch_chat": {"zh": "分派闲聊任务", "en": "Dispatching chat task"},
    "log_incomplete_params": {
        "zh": "参数不完整，反问用户",
        "en": "Incomplete parameters, asking user",
    },
    "log_resume_agent": {"zh": "恢复到等待的Agent", "en": "Resuming pending agent"},
    "log_task_complete_next": {
        "zh": "{task}完成，进入下一任务",
        "en": "{task} completed, moving to next",
    },
    "log_start_multi_task": {
        "zh": "启动多任务序列，调度任务 {current}/{total}",
        "en": "Starting multi-task sequence, dispatching task {current}/{total}",
    },
    "log_dispatch_task_n": {
        "zh": "调度任务 {current}/{total}",
        "en": "Dispatching task {current}/{total}",
    },
    # ==================== 任务名称 ====================
    "task_design": {"zh": "设计", "en": "Design"},
    "task_evaluate": {"zh": "评估", "en": "Evaluation"},
    "task_visualize": {"zh": "可视化", "en": "Visualization"},
    "task_optimize": {"zh": "优化", "en": "Optimization"},
    "task_simulate": {"zh": "仿真", "en": "Simulation"},
    "task_eval_short": {"zh": "性能评估", "en": "Performance Evaluation"},
    # ==================== 多任务相关 ====================
    "multi_task_detected": {
        "zh": "📋 **检测到多任务请求**",
        "en": "📋 **Multi-Task Request Detected**",
    },
    "task_sequence": {"zh": "任务序列", "en": "Task Sequence"},
    "executing": {"zh": "正在执行...", "en": "Executing..."},
    "start_first_task": {"zh": "开始执行第一个任务...", "en": "Starting first task..."},
    "start_multi_task": {
        "zh": "📋 **检测到多任务序列**，共 {n} 个任务：",
        "en": "📋 **Multi-task sequence detected**, {n} tasks total:",
    },
    "task_n_of_total_complete": {
        "zh": "🔄 **任务 {current}/{total} 完成**，正在进入下一个任务：{next_task}...",
        "en": "🔄 **Task {current}/{total} completed**, moving to next task: {next_task}...",
    },
    "multi_task_all_complete": {
        "zh": "✅ **多任务序列执行完成**",
        "en": "✅ **Multi-Task Sequence Completed**",
    },
    "tasks_completed": {
        "zh": "已完成的任务: {tasks} （共{n}个）",
        "en": "Completed tasks: {tasks} ({n} total)",
    },
    "tasks_detail_shown_above": {
        "zh": "💡 各任务的详细结果已在上方实时展示，您可以继续提问或开始新的任务。",
        "en": "💡 Detailed results for each task are shown above. You can continue asking questions or start new tasks.",
    },
    "all_tasks_complete": {"zh": "✅ **所有任务已完成**", "en": "✅ **All Tasks Completed**"},
    "entering_next_task": {"zh": "正在进入下一个任务", "en": "Moving to next task"},
    # ==================== 方案/版本标签 ====================
    "scheme_n_v": {"zh": "方案{n} v{v}", "en": "Scheme {n} v{v}"},
    "scheme_n": {"zh": "方案{n}", "en": "Scheme {n}"},
    # ==================== 仿真相关 ====================
    "sim_geometry": {"zh": "几何生成", "en": "Geometry Generation"},
    "sim_mesh_pre": {"zh": "网格前处理", "en": "Mesh Pre-processing"},
    "sim_cfd_solve": {"zh": "CFD求解", "en": "CFD Solving"},
    "sim_post": {"zh": "后处理", "en": "Post-processing"},
    "sim_viz": {"zh": "仿真可视化", "en": "Simulation Visualization"},
    "sim_structural_solve": {"zh": "结构强度求解", "en": "Structural Solving"},
    "sim_structural_viz": {"zh": "强度可视化", "en": "Stress Visualization"},
    "sim_monitor_opened": {
        "zh": "监控页面已在新浏览器窗口打开",
        "en": "Monitor page opened in new browser window",
    },
    "sim_click_monitor": {"zh": "点击这里打开监控页面", "en": "Click here to open monitor page"},
    "sim_pause_solver": {"zh": "提前结束", "en": "End Early"},
    "sim_stopping": {"zh": "正在停止...", "en": "Stopping..."},
    "flowfield_viz_ready": {
        "zh": "流场可视化服务已就绪",
        "en": "Flow Field Visualization Service Ready",
    },
    "open_flowfield_viz": {"zh": "打开流场可视化", "en": "Open Flow Visualization"},
    "structural_viz_ready": {
        "zh": "结构强度可视化服务已就绪",
        "en": "Structural Analysis Visualization Ready",
    },
    "open_stress_viz": {"zh": "打开应力可视化", "en": "Open Stress Visualization"},
    "sim_start_cfd": {
        "zh": "开始CFD仿真（方案{scheme} v{version}，{order}/{total}）",
        "en": "Starting CFD simulation (Scheme {scheme} v{version}, {order}/{total})",
    },
    "sim_start_structural": {
        "zh": "开始结构强度分析（方案{scheme} v{version}，{order}/{total}）",
        "en": "Starting structural analysis (Scheme {scheme} v{version}, {order}/{total})",
    },
    "sim_complete_cfd": {
        "zh": "✅ **CFD仿真完成**（共 {n} 个任务）",
        "en": "✅ **CFD Simulation Completed** ({n} tasks)",
    },
    "sim_complete_structural": {
        "zh": "✅ **结构强度分析完成**（共 {n} 个任务）",
        "en": "✅ **Structural Analysis Completed** ({n} tasks)",
    },
    "sim_complete_both": {
        "zh": "✅ **仿真分析（CFD + 结构强度）完成**（共 {n} 个任务）",
        "en": "✅ **Simulation Analysis (CFD + Structural) Completed** ({n} tasks)",
    },
    "sim_complete_characteristic": {
        "zh": "✅ **特性线计算完成**（共 {n} 个任务）",
        "en": "✅ **Characteristic Line Calculation Completed** ({n} tasks)",
    },
    "sim_results_label": {"zh": "**执行结果**：", "en": "**Execution Results:**"},
    "sim_view_interactive_hint": {
        "zh": "💡 您可以在右侧面板查看交互式可视化结果。",
        "en": "💡 You can view interactive visualization results in the right panel.",
    },
    "sim_task_failed": {"zh": "{n}个任务执行失败", "en": "{n} tasks failed"},
    "sim_scheme_cfd_success": {
        "zh": "方案{n}（CFD）：✅ 成功",
        "en": "Scheme {n} (CFD): ✅ Success",
    },
    "sim_scheme_structural_success": {
        "zh": "方案{n}（结构强度）：✅ 成功",
        "en": "Scheme {n} (Structural): ✅ Success",
    },
    "sim_scheme_stopped": {
        "zh": "方案{n}（{type}）：⏹️ 已提前结束",
        "en": "Scheme {n} ({type}): ⏹️ Ended Early",
    },
    "sim_scheme_failed": {
        "zh": "方案{n}（{type}）：❌ 失败 - {error}",
        "en": "Scheme {n} ({type}): ❌ Failed - {error}",
    },
    "sim_type_cfd": {"zh": "CFD", "en": "CFD"},
    "sim_type_structural": {"zh": "结构强度", "en": "Structural"},
    # ==================== 交互提示 ====================
    "mouse_hint": {
        "zh": "🖱️ 拖拽旋转 | 滚轮缩放 | 右键平移",
        "en": "🖱️ Drag to rotate | Scroll to zoom | Right-click to pan",
    },
    "switched_to_scheme": {"zh": "✅ 已切换到新方案", "en": "✅ Switched to new scheme"},
    # ==================== 用户确认相关 ====================
    "detected_previous_design": {
        "zh": "🔍 检测到您之前完成了叶片设计。",
        "en": "🔍 Previous blade design detected.",
    },
    "use_existing_or_new": {
        "zh": "抱歉，我没有理解您的选择。请回复：\n1️⃣ - 使用刚才的设计结果\n2️⃣ - 提供新的参数",
        "en": "Sorry, I didn't understand your choice. Please reply:\n1️⃣ - Use existing design results\n2️⃣ - Provide new parameters",
    },
    "need_params_no_design": {
        "zh": "⚠️ {task}需要叶片参数，但没有可用的设计结果。\n\n请先提供参数或执行设计任务。",
        "en": "⚠️ {task} requires blade parameters, but no design results available.\n\nPlease provide parameters or run a design task first.",
    },
    "provide_missing_design_params": {
        "zh": "❓ 请提供以下缺失的设计参数：",
        "en": "❓ Please provide the following missing design parameters:",
    },
    "new_eval_prompt": {
        "zh": "📋 **您要进行一次新的性能评估**",
        "en": "📋 **You want to perform a new performance evaluation**",
    },
    "new_eval_need_params": {
        "zh": "❓ 性能评估需要21维设计参数。",
        "en": "❓ Performance evaluation requires 21-dimensional design parameters.",
    },
    # ==================== 参数修改消息 ====================
    "param_modify_success": {
        "zh": "✅ **参数修改成功！**",
        "en": "✅ **Parameter Modification Successful!**",
    },
    "param_modify_failed": {
        "zh": "❌ **参数修改失败**",
        "en": "❌ **Parameter Modification Failed**",
    },
    "scheme_version_update": {
        "zh": "**方案{idx}（v{old} → v{new}）：**",
        "en": "**Scheme {idx} (v{old} → v{new}):**",
    },
    "scheme_no_version": {"zh": "**方案{idx}：**", "en": "**Scheme {idx}:**"},
    "partial_ops_failed": {
        "zh": "⚠️ **部分操作未能完成：**",
        "en": "⚠️ **Some operations failed:**",
    },
    "params_effective": {
        "zh": "💡 修改后的参数已生效",
        "en": "💡 Modified parameters are now effective",
    },
    "follow_up_detected": {
        "zh": "，检测到您还想执行: {tasks}。",
        "en": ", follow-up tasks detected: {tasks}.",
    },
    "can_continue_ops": {
        "zh": "，可以继续进行性能评估、仿真或其他操作。",
        "en": ". You can now proceed with evaluation, simulation, or other operations.",
    },
    "modify_reason_failed": {
        "zh": "未能识别要修改的参数，请检查参数名称是否正确。",
        "en": "Could not identify parameters to modify. Please check the parameter names.",
    },
    "scheme_param_modified": {
        "zh": "方案{idx}参数已修改",
        "en": "Scheme {idx} parameters modified",
    },
    # ==================== 系统状态消息 ====================
    "config_hint_ready": {
        "zh": "✅ 系统已就绪，直接输入您的需求开始对话！",
        "en": "✅ System ready, enter your request to start chatting!",
    },
    # ==================== 思考过程消息 ====================
    "thinking_process": {"zh": "思考过程", "en": "Thinking Process"},
    "thinking_analyzing_intent": {
        "zh": "🤔 正在分析您的意图...",
        "en": "🤔 Analyzing your intent...",
    },
    "thinking_parsing_tasks": {"zh": "📋 正在解析任务序列...", "en": "📋 Parsing task sequence..."},
    "thinking_detected_single_task": {
        "zh": "✨ 识别到单一任务：{task}",
        "en": "✨ Single task identified: {task}",
    },
    "thinking_detected_multi_tasks": {
        "zh": "✨ 识别到多任务序列：{tasks}",
        "en": "✨ Multi-task sequence identified: {tasks}",
    },
    "thinking_dispatching_to": {
        "zh": "🚀 正在分派给「{agent}」处理...",
        "en": "🚀 Dispatching to '{agent}'...",
    },
    "thinking_using_existing_design": {
        "zh": "📂 检测到已有设计结果，将直接使用",
        "en": "📂 Existing design detected, will be used",
    },
    "thinking_need_user_input": {
        "zh": "❓ 需要更多信息，正在向您提问...",
        "en": "❓ Need more information, asking you...",
    },
    "thinking_task_complete_next": {
        "zh": "✅ 「{task}」完成，正在准备下一任务...",
        "en": "✅ '{task}' completed, preparing next task...",
    },
    "thinking_all_tasks_complete": {"zh": "🎉 所有任务已完成！", "en": "🎉 All tasks completed!"},
    "thinking_conditional_check": {
        "zh": "🔍 正在检查条件逻辑...",
        "en": "🔍 Checking conditional logic...",
    },
    "thinking_condition_met": {"zh": "✅ 条件满足：{reason}", "en": "✅ Condition met: {reason}"},
    "thinking_condition_not_met": {
        "zh": "⏭️ 条件不满足，跳过任务：{reason}",
        "en": "⏭️ Condition not met, skipping task: {reason}",
    },
    "thinking_intent_type": {"zh": "💡 意图类型：{type}", "en": "💡 Intent type: {type}"},
    "thinking_resuming_agent": {
        "zh": "🔄 恢复到「{agent}」继续处理您的回答...",
        "en": "🔄 Resuming '{agent}' to process your response...",
    },
    "thinking_extracting_params": {
        "zh": "📝 正在提取参数信息...",
        "en": "📝 Extracting parameters...",
    },
    "thinking_validating_params": {
        "zh": "✔️ 正在验证参数有效性...",
        "en": "✔️ Validating parameters...",
    },
    "thinking_calling_tool": {
        "zh": "⚙️ 正在调用「{tool}」工具...",
        "en": "⚙️ Calling '{tool}' tool...",
    },
    "thinking_processing_result": {"zh": "📊 正在处理结果...", "en": "📊 Processing results..."},
    # ==================== 任务规划公告 ====================
    "thinking_plan_single": {
        "zh": "📋 **任务规划**\n\n我将使用 **{agent}** 完成「{task}」任务。\n\n> 💡 {reason}",
        "en": "📋 **Task Plan**\n\nI will use **{agent}** to complete the '{task}' task.\n\n> 💡 {reason}",
    },
    "thinking_plan_sequential": {
        "zh": "📋 **任务规划** — 检测到多步骤工作流\n\n**执行路线：**\n{workflow}\n\n> 💡 {reason}",
        "en": "📋 **Task Plan** — Multi-step workflow detected\n\n**Execution pipeline:**\n{workflow}\n\n> 💡 {reason}",
    },
    "thinking_plan_conditional": {
        "zh": "📋 **任务规划** — 包含条件分支的闭环工作流\n\n**执行路线：**\n{workflow}\n\n**条件逻辑：**\n{conditions}\n\n> 💡 {reason}",
        "en": "📋 **Task Plan** — Closed-loop workflow with conditional branching\n\n**Execution pipeline:**\n{workflow}\n\n**Conditional logic:**\n{conditions}\n\n> 💡 {reason}",
    },
    # Agent 能力描述（用于任务规划理由）
    "agent_capability_design": {
        "zh": "基于条件扩散模型生成满足目标性能的叶片几何参数",
        "en": "Generate blade geometry parameters meeting target performance via conditional diffusion model",
    },
    "agent_capability_evaluation": {
        "zh": "基于ViT代理模型快速预测叶片气动性能",
        "en": "Rapidly predict blade aerodynamic performance via ViT surrogate model",
    },
    "agent_capability_visualization": {
        "zh": "生成包含轮毂和机匣的叶片三维几何可视化",
        "en": "Generate 3D blade geometry visualization with hub and shroud",
    },
    "agent_capability_optimization": {
        "zh": "基于LLM驱动的进化算法迭代优化叶片设计",
        "en": "Iteratively optimize blade design via LLM-driven evolutionary algorithm",
    },
    "agent_capability_simulation": {
        "zh": "执行完整CFD仿真流程（网格生成 → 求解 → 后处理 → 流场可视化）",
        "en": "Execute full CFD simulation pipeline (meshing -> solving -> post-processing -> flow visualization)",
    },
    "agent_capability_chat": {
        "zh": "回答叶轮机械设计相关的知识问题",
        "en": "Answer knowledge questions related to turbomachinery design",
    },
    # Agent 名称（用于思考过程显示）
    "agent_coordinator": {"zh": "协调者", "en": "Coordinator"},
    "agent_design_expert": {"zh": "设计专家", "en": "Design Expert"},
    "agent_evaluation_expert": {"zh": "评估专家", "en": "Evaluation Expert"},
    "agent_visualization_expert": {"zh": "可视化专家", "en": "Visualization Expert"},
    "agent_optimization_expert": {"zh": "优化专家", "en": "Optimization Expert"},
    "agent_simulation_expert": {"zh": "仿真专家", "en": "Simulation Expert"},
    "agent_chat_expert": {"zh": "问答专家", "en": "Q&A Expert"},
    # 任务名称（用于思考过程显示）
    "task_name_design": {"zh": "叶片设计", "en": "Blade Design"},
    "task_name_evaluate": {"zh": "性能评估", "en": "Performance Evaluation"},
    "task_name_visualize": {"zh": "3D可视化", "en": "3D Visualization"},
    "task_name_optimize": {"zh": "设计优化", "en": "Design Optimization"},
    "task_name_simulate": {"zh": "CFD仿真", "en": "CFD Simulation"},
    "task_name_simulate_cfd": {"zh": "CFD仿真", "en": "CFD Simulation"},
    "task_name_simulate_structural": {
        "zh": "结构强度校核",
        "en": "Structural Strength Check",
    },
    "task_name_simulate_characteristic": {
        "zh": "特性线计算",
        "en": "Characteristic-Line Analysis",
    },
    "task_name_chat": {"zh": "知识问答", "en": "Q&A"},
    # 意图类型（用于思考过程显示）
    "intent_type_new": {"zh": "新任务", "en": "New task"},
    "intent_type_continue": {"zh": "继续补充信息", "en": "Continue providing info"},
    "intent_type_use_existing": {"zh": "使用已有结果", "en": "Use existing results"},
    "intent_type_sequence": {"zh": "多任务序列", "en": "Multi-task sequence"},
}

# ==================== 参数名称（使用技术缩写，不翻译）====================
# 这些参数名在前端表格中使用技术缩写格式

PARAM_SHORT_NAMES = {
    "zh": [
        ("root_Angle_in（叶根进口金属角[°]）", "R_β₁"),
        ("root_Angle_out（叶根出口金属角[°]）", "R_β₂"),
        ("root_Chord（叶根弦长[m]）", "R_C"),
        ("root_THmax_CH（叶根最大相对厚度[%]）", "R_T"),
        ("root_THmaxP（叶根最大相对厚度位置[-]）", "R_TP"),
        ("root_SWA（叶根掠[m]）", "R_RS"),
        ("root_BOWA（叶根弯[m]）", "R_RB"),
        ("mid_Angle_in（叶中进口金属角[°]）", "M_β₁"),
        ("mid_Angle_out（叶中出口金属角[°]）", "M_β₂"),
        ("mid_Chord（叶中弦长[m]）", "M_C"),
        ("mid_THmax_CH（叶中最大相对厚度[%]）", "M_T"),
        ("mid_THmaxP（叶中最大相对厚度位置[-]）", "M_TP"),
        ("mid_SWA（叶中掠[m]）", "M_RS"),
        ("mid_BOWA（叶中弯[m]）", "M_RB"),
        ("tip_Angle_in（叶顶进口金属角[°]）", "T_β₁"),
        ("tip_Angle_out（叶顶出口金属角[°]）", "T_β₂"),
        ("tip_Chord（叶顶弦长[m]）", "T_C"),
        ("tip_THmax_CH（叶顶最大相对厚度[%]）", "T_T"),
        ("tip_THmaxP（叶顶最大相对厚度位置[-]）", "T_TP"),
        ("tip_SWA（叶顶掠[m]）", "T_RS"),
        ("tip_BOWA（叶顶弯[m]）", "T_RB"),
    ],
    "en": [
        ("root_Angle_in（叶根进口金属角[°]）", "R_β₁"),
        ("root_Angle_out（叶根出口金属角[°]）", "R_β₂"),
        ("root_Chord（叶根弦长[m]）", "R_C"),
        ("root_THmax_CH（叶根最大相对厚度[%]）", "R_T"),
        ("root_THmaxP（叶根最大相对厚度位置[-]）", "R_TP"),
        ("root_SWA（叶根掠[m]）", "R_RS"),
        ("root_BOWA（叶根弯[m]）", "R_RB"),
        ("mid_Angle_in（叶中进口金属角[°]）", "M_β₁"),
        ("mid_Angle_out（叶中出口金属角[°]）", "M_β₂"),
        ("mid_Chord（叶中弦长[m]）", "M_C"),
        ("mid_THmax_CH（叶中最大相对厚度[%]）", "M_T"),
        ("mid_THmaxP（叶中最大相对厚度位置[-]）", "M_TP"),
        ("mid_SWA（叶中掠[m]）", "M_RS"),
        ("mid_BOWA（叶中弯[m]）", "M_RB"),
        ("tip_Angle_in（叶顶进口金属角[°]）", "T_β₁"),
        ("tip_Angle_out（叶顶出口金属角[°]）", "T_β₂"),
        ("tip_Chord（叶顶弦长[m]）", "T_C"),
        ("tip_THmax_CH（叶顶最大相对厚度[%]）", "T_T"),
        ("tip_THmaxP（叶顶最大相对厚度位置[-]）", "T_TP"),
        ("tip_SWA（叶顶掠[m]）", "T_RS"),
        ("tip_BOWA（叶顶弯[m]）", "T_RB"),
    ],
}


# ==================== 辅助函数 ====================


def get_msg(key: str, lang: str = "zh", **kwargs) -> str:
    """
    获取翻译后的消息

    Args:
        key: 消息键名
        lang: 语言代码 ("zh" 或 "en")
        **kwargs: 用于格式化的参数

    Returns:
        翻译后的消息字符串

    示例:
        get_msg("design_completed", "en")
        # -> "✅ **Blade Design Completed**"

        get_msg("eval_completed_scheme", "en", scheme_idx=2)
        # -> "✅ **Performance Evaluation Completed** (Scheme 2)"
    """
    if key not in MESSAGES:
        # 如果找不到消息键，返回键名本身
        print(f"[i18n] Warning: Message key '{key}' not found")
        return key

    msg_dict = MESSAGES[key]
    if lang not in msg_dict:
        lang = "zh"  # 默认中文

    msg = msg_dict[lang]

    # 如果有格式化参数，进行格式化
    if kwargs:
        try:
            msg = msg.format(**kwargs)
        except KeyError as e:
            print(f"[i18n] Warning: Missing format key {e} for message '{key}'")

    return msg


def get_lang_from_state(state: Dict[str, Any]) -> str:
    """
    从state中获取语言设置

    Args:
        state: Agent状态字典

    Returns:
        语言代码 ("zh" 或 "en")
    """
    return state.get("language", "zh")


def get_param_keys(lang: str = "zh"):
    """
    获取参数键名列表（用于设计结果展示）

    Args:
        lang: 语言代码

    Returns:
        参数键名列表 [(full_key, short_name), ...]
    """
    return PARAM_SHORT_NAMES.get(lang, PARAM_SHORT_NAMES["zh"])


def get_objective_name(objective: str, lang: str = "zh") -> str:
    """
    获取优化目标的显示名称

    Args:
        objective: 目标键名 ("flow", "efficiency", "pressure_ratio")
        lang: 语言代码

    Returns:
        显示名称
    """
    mapping = {
        "flow": {"zh": "流量", "en": "Flow Rate"},
        "efficiency": {"zh": "效率", "en": "Efficiency"},
        "pressure_ratio": {"zh": "压比", "en": "Pressure Ratio"},
    }
    return mapping.get(objective, {}).get(lang, objective)


def get_metric_name(metric: str, lang: str = "zh") -> str:
    """
    获取性能指标的显示名称

    Args:
        metric: 指标键名 ("flow", "efficiency", "pressure_ratio")
        lang: 语言代码

    Returns:
        显示名称
    """
    return get_objective_name(metric, lang)


# ==================== LLM Prompt 语言设置 ====================


def get_llm_language_instruction(lang: str = "zh") -> str:
    """
    获取LLM语言指令（用于System Prompt）

    Args:
        lang: 语言代码

    Returns:
        语言指令字符串
    """
    if lang == "en":
        return "IMPORTANT: You must respond in English. All your outputs, explanations, and analysis should be in English."
    else:
        return "重要：请用中文回答。所有输出、解释和分析都应该使用中文。"


def get_chat_system_prompt(lang: str = "zh") -> str:
    """
    获取闲聊专家的System Prompt（根据语言设置）

    Args:
        lang: 语言代码

    Returns:
        System Prompt字符串
    """
    if lang == "en":
        return """You are an expert assistant for compressor blade design. You can:
1. Answer questions about blade design, aerodynamics, and CFD simulation
2. Explain the 21-dimensional blade parameters
3. Provide design suggestions and optimization advice
4. Help users understand performance metrics

Please respond in English, be professional yet friendly, and provide detailed technical explanations when needed."""
    else:
        return """你是压气机叶片设计的专家助手。你可以：
1. 回答关于叶片设计、气动力学和CFD仿真的问题
2. 解释21维叶片参数
3. 提供设计建议和优化建议
4. 帮助用户理解性能指标

请用中文回答，保持专业但友好的语气，需要时提供详细的技术解释。"""
