"""总体计划与统一对话的计划预告消息（PLAN.md Phase 7，从 component_expert 原样下移）。

渲染"即将执行的总体/整机/跨部件计划"的中英文预告文本与统一对话的计划提示；
不调用工具、不发送回调、不读写 state。函数体原样下移；
跨部件阶段计划经 ``cross_component_plan`` 参数注入（默认空计划，
旧位置 wrapper 传入本地 ``_cross_component_stage_plan``，行为一致）。
"""

from __future__ import annotations
from engine_agent.core.component_contracts import COMBUSTION_SECTOR_COUNT

from collections.abc import Callable, Mapping
from typing import Any

from engine_agent.orchestration.parsing.quantities import (
    overall_report_mode,
    requested_overall_candidate_count,
)
from engine_agent.orchestration.planning.whole_engine import whole_engine_execution_options

from engine_agent.orchestration.presentation.workspace_projection import (
    component_action_label,
    component_name,
)


def overall_plan_message(
    action: str,
    text: str,
    component_state: Mapping[str, Any],
    *,
    cross_component_plan: Callable[[str], list[Mapping[str, str]]] | None = None,
    language: str = "zh",
) -> str | None:
    is_en = language == "en"
    if action == "design":
        requested_count = requested_overall_candidate_count(text)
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
        mode = overall_report_mode(text)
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
        stages = (cross_component_plan or (lambda _t: []))(text)
        if not stages:
            return None
        route = " → ".join(
            f"{component_name(stage['component_id'], language)} · "
            f"{component_action_label(stage['component_id'], stage['action'], language)}"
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
        options = whole_engine_execution_options(text)
        overall_count = int(options["overall_candidate_count"])
        component_count = int(options["component_candidate_count"])
        cores = options["requested_cores"]
        optimization_enabled = bool(options["optimization_enabled"])
        optimization_tolerance_pct = float(options["optimization_tolerance"]) * 100.0
        optimization_population = int(options["optimization_population_size"])
        optimization_generations = int(options["optimization_generations"])
        controls = (
            f"{cores} cores"
            if is_en and cores
            else f"{cores} 核" if cores else "component defaults" if is_en else "各部件默认求解设置"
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
            ", then run the structural check" if options["structural_enabled"] else ""
        )
        turbine_structural_en = (
            ", then run the rotor structural check" if options["structural_enabled"] else ""
        )
        compressor_structural_zh = "、结构强度校核" if options["structural_enabled"] else ""
        turbine_structural_zh = "、转子结构强度校核" if options["structural_enabled"] else ""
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
            "⑤ **总体智能体：**执行 0D 弱耦合匹配 → " if options["weak_coupling_enabled"] else ""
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


def unified_chat_plan_message(component: str, language: str, planning_mode: str = "deep") -> str:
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


__all__ = [
    "overall_plan_message",
    "unified_chat_plan_message",
]


def _turbine_boundary_confirmation_message(
    target: Mapping[str, Any],
    boundaries: Mapping[str, Any],
    component_state: Mapping[str, Any],
    task_plan: list[str],
    controls: Mapping[str, Any] | None = None,
) -> str:
    scheme = int(component_state.get("selected_scheme_index") or 1)
    optimization = "是" if "optimize" in task_plan else "否"
    cores = (controls or {}).get("cores")
    cores_label = f"{int(cores)}核" if cores else "项目默认核数"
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
        f"- 求解配置：{cores_label}\n"
        f"- 本次是否先优化：{optimization}\n"
        "- 特性线：不执行\n\n"
        "请回复“确认”开始；如需修改，请按 K、Pa、rpm 给出，例如："
        "“入口总温改为1130 K，出口静压改为73500 Pa”。回复“取消”则不启动仿真。"
    )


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


def _component_workflow_completion_message(
    component: str,
    completed_actions: list[str],
    *,
    language: str,
    failed: bool,
) -> str:
    labels = [component_action_label(component, action, language) for action in completed_actions]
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
        return "⚠️ **任务序列提前结束**\n\n" f"已执行：{route}。各步骤详细结果已在上方显示。"
    return (
        "✅ **所有任务已完成**\n\n"
        f"已完成 {len(labels)} 个任务：{route}。\n\n"
        "各步骤详细结果已在上方显示。"
    )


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
        return f"Returning {task_label} result" if returning else f"Dispatching {task_label} task"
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
