"""跨部件动作汇总与工作区闲聊回复（PLAN.md Phase 7，从 component_expert 原样下移）。

``summary_message`` 按部件与动作分发到已迁移的部件展示簇；涡轮分支对未处理
动作经 ``fallback_summary`` 参数回退到自身的 ``_skip_turbine`` 路径（与旧
``_turbine_summary_message`` wrapper 的 fallback 递归逐字一致）。
``chat_message`` 渲染工作区闲聊回复。两者均不调用工具、不读 state。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from engine_agent.orchestration.domain.intent import DISPLAY_NAMES

from engine_agent.orchestration.presentation.common import (
    metrics_lines,
    result_performance,
)
from engine_agent.orchestration.presentation.combustion_results import (
    combustion_summary_message,
)
from engine_agent.orchestration.presentation.compressor_results import (
    compressor_summary_message,
)
from engine_agent.orchestration.presentation.overall_summary import (
    overall_candidate_summary_lines,
    overall_component_requirement_lines,
    requested_requirement_components,
)
from engine_agent.orchestration.presentation.turbine_results import (
    turbine_summary_message,
)
from engine_agent.orchestration.presentation.whole_engine_results import (
    existing_integrated_performance_lines,
    whole_engine_performance_lines,
)


def summary_message(
    component: str,
    action: str,
    result: Mapping[str, Any],
    *,
    _skip_turbine: bool = False,
    language: str = "zh",
) -> str:
    name = DISPLAY_NAMES[component]
    if component == "compressor":
        compressor_summary = compressor_summary_message(action, result)
        if compressor_summary is not None:
            return compressor_summary
    if component == "turbine" and not _skip_turbine:
        return turbine_summary_message(
            action,
            result,
            fallback_summary=summary_message("turbine", action, result, _skip_turbine=True),
        )
    if component == "combustion" and action in {
        "design",
        "report",
        "visualize",
        "simulate",
        "postprocess",
    }:
        return combustion_summary_message(action, result)
    if component == "performance" and action == "visualize" and result.get("error"):
        readiness = result.get("geometry_readiness")
        if isinstance(readiness, Mapping):
            lines = [
                (
                    "Whole-engine geometry cannot be assembled yet. "
                    + str(readiness.get("message") or result["error"])
                    if language == "en"
                    else "整机几何暂不能装配。" + str(readiness.get("message") or result["error"])
                )
            ]
            components = readiness.get("components")
            if isinstance(components, Mapping):
                labels = {
                    "compressor": "压气机",
                    "combustion": "燃烧室",
                    "turbine": "涡轮",
                }
                for component_id in ("compressor", "combustion", "turbine"):
                    status = components.get(component_id)
                    if not isinstance(status, Mapping):
                        continue
                    if status.get("ready"):
                        detail = "ready" if language == "en" else "已就绪"
                    else:
                        detail = str(status.get("reason") or "not ready")
                    label = component_id if language == "en" else labels[component_id]
                    lines.append(f"- {label}：{detail}")
            return "\n".join(lines)
    if component == "performance" and result.get("error"):
        return (
            f"Overall task failed: {result['error']}"
            if language == "en"
            else f"总体任务失败：{result['error']}"
        )
    if component == "performance" and action in {"design", "report"}:
        if result.get("integrated_report"):
            return "\n".join(existing_integrated_performance_lines(result, language=language))
        return "\n".join(overall_candidate_summary_lines(result, language=language))
    if component == "performance" and action == "status":
        if result.get("empty_workspace"):
            return (
                "There is no saved overall design or active overall task. No new run was started."
                if language == "en"
                else "当前没有已保存的总体设计，也没有运行中的总体任务；本次未启动新运行。"
            )
        run_id = result.get("referenced_run_id") or "—"
        if language == "en":
            return (
                "Latest overall state: the synchronous design task has finished; "
                f"{int(result.get('candidate_count') or 0)} candidates and "
                f"{int(result.get('valid_candidate_count') or 0)} valid schemes are saved.\n"
                f"- Current scheme: {int(result.get('selected_scheme_index') or 1)}\n"
                f"- Referenced design run: `{run_id}`\n"
                "- No recalculation was performed."
            )
        return (
            "最近总体状态：同步设计任务已经结束，"
            f"已保存 {int(result.get('candidate_count') or 0)} 个候选、"
            f"{int(result.get('valid_candidate_count') or 0)} 个有效方案。\n"
            f"- 当前方案：方案{int(result.get('selected_scheme_index') or 1)}\n"
            f"- 关联设计运行编号：`{run_id}`\n"
            "- 本次没有重新计算。"
        )
    if component == "performance" and action == "stop":
        return (
            "No active overall task is available to stop. Overall design requests are synchronous, and no new run was started."
            if language == "en"
            else "当前没有可停止的总体任务。总体设计请求为同步执行，本次没有启动任何新运行。"
        )
    if component == "performance" and action == "optimize":
        return (
            "No independent overall optimizer is configured, so no optimization or design run was started. The current overall workflow only generates candidates, calculates design points and ranks them."
            if language == "en"
            else "总体工作区当前未配置独立优化器，因此没有启动优化或设计运行。现有流程仅执行候选生成、设计点计算和综合排序。"
        )
    if component == "performance" and action == "simulate":
        return (
            "No standalone overall CFD solver is configured, so no solver was started. Use the explicit coupled whole-engine workflow when component simulations are required."
            if language == "en"
            else "总体工作区没有独立整机 CFD 求解器，因此没有启动求解。需要部件仿真时，请明确要求执行整机流程。"
        )
    if component == "performance" and action == "visualize":
        run_id = result.get("run_id") or result.get("referenced_run_id")
        lines = [
            (
                "The compressor, combustor and turbine geometry has been assembled into an interactive whole-engine scene in the workspace."
                if language == "en"
                else (
                    "压气机、燃烧室和涡轮几何已装配为整机三维场景并加载到工作区。"
                    "可切换部件显隐、聚焦部件并恢复整机视角；未虚构过渡机匣、轴、短舱或外涵道。"
                )
            )
        ]
        if run_id:
            lines.append(
                f"- Referenced run: `{run_id}`"
                if language == "en"
                else f"- 关联运行编号：`{run_id}`"
            )
        return "\n".join(lines)
    if action == "integrated":
        status_labels = {"success": "完成", "partial": "部分完成", "failed": "失败"}
        pipeline_status = str(result.get("pipeline_status") or "failed")
        execution_route = (
            "总体 → 压气机 → 燃烧室 → 涡轮 → 100%转速特性 → 弱耦合 → 整机装配 → 设计报告"
            if result.get("weak_coupling_executed")
            else (
                "总体 → 压气机 → 燃烧室 → 涡轮 → 100%转速特性 → 整机装配 → 设计报告"
                if result.get("characteristic_executed")
                else "总体 → 压气机 → 燃烧室 → 涡轮 → 整机装配 → 设计报告"
            )
        )
        lines = [
            f"整机流程{status_labels.get(pipeline_status, pipeline_status)}。",
            f"- 执行顺序：{execution_route}",
        ]
        component_statuses = result.get("component_statuses")
        if isinstance(component_statuses, Mapping):
            display_names = {
                "compressor": "压气机",
                "turbine": "涡轮",
                "combustion": "燃烧室",
            }
            for component_id in ("compressor", "turbine", "combustion"):
                status = str(component_statuses.get(component_id) or "failed")
                lines.append(
                    f"- {display_names[component_id]}：" f"{status_labels.get(status, status)}"
                )
        performances = result.get("component_performance")
        if isinstance(performances, Mapping):
            lines.extend(whole_engine_performance_lines(performances))
        pipeline = result.get("whole_engine_pipeline")
        policy = pipeline.get("solver_policy") if isinstance(pipeline, Mapping) else {}
        policy = policy if isinstance(policy, Mapping) else {}
        compressor_policy = policy.get("compressor")
        characteristics = result.get("characteristic_results") or {}
        if any(
            isinstance(item, Mapping) and item.get("source_kind") == "reference_map"
            for item in characteristics.values()
        ):
            lines.append(
                "- 特性数据包含内置 WP100 参考图；未对当前几何求解，不能作为本次 CFD 验收证据。"
            )
        compressor_policy = compressor_policy if isinstance(compressor_policy, Mapping) else {}
        cores = int(compressor_policy.get("cores") or 0)
        if cores:
            lines.append(
                f"- 求解配置：{cores} 核；"
                f"特性线{'已执行' if result.get('characteristic_executed') else '未执行'}，"
                f"弱耦合{'已执行' if result.get('weak_coupling_executed') else '未执行'}，"
                f"结构强度{'已执行' if policy.get('structural_enabled') else '未执行'}。"
            )
        report_path = result.get("design_report_path")
        if isinstance(report_path, str) and report_path:
            lines.append(f"- 完整 Markdown 设计报告：[打开/下载报告]({report_path})")
        if result.get("run_id"):
            lines.append(f"- 整机汇总运行编号：`{result['run_id']}`")
        if result.get("error"):
            lines.append(f"- 诊断：{result['error']}")
        return "\n".join(lines)
    if result.get("error"):
        return f"{name}任务失败：{result['error']}"
    labels = {
        "design": "目标驱动生成式设计完成",
        "evaluate": "性能评估完成",
        "optimize": "优化完成",
        "visualize": "完整几何已加载到工作区",
        "simulate": "设计点仿真任务完成",
        "characteristic": "特性线任务完成",
        "structural": "结构强度任务完成",
        "integrated": "整机流程完成",
        "stop": "停止请求已处理",
        "status": "状态查询完成",
    }
    lines = [f"{name}{labels.get(action, '任务完成')}。"]
    metrics = result_performance(result)
    lines.extend(metrics_lines(metrics or None))
    demo = result.get("demo_performance")
    if isinstance(demo, Mapping):
        lines.append("演示数据（不参与 CFD 验收）：")
        lines.extend(
            metrics_lines(
                {
                    key: value
                    for key, value in demo.items()
                    if isinstance(value, (int, float)) and not isinstance(value, bool)
                }
            )
        )
    if result.get("geometry_id"):
        lines.append(f"- 几何方案：{result['geometry_id']}")
    if result.get("run_id"):
        lines.append(f"- 运行编号：`{result['run_id']}`")
    if result.get("results_usable") is False:
        lines.append("- 当前未形成可用求解结果，诊断信息已保留。")
    return "\n".join(lines)


def chat_message(
    component: str,
    text: str = "",
    component_state: Mapping[str, Any] | None = None,
    language: str = "zh",
) -> str:
    if component == "performance":
        normalized = text.casefold()
        state = component_state or {}
        selected = int(state.get("selected_scheme_index") or 1)
        bridge = state.get("target_bridge")
        if isinstance(bridge, Mapping) and re.search(
            r"设计需求|设计目标|部件目标|进出口|入口条件|出口条件|"
            r"接口条件|边界条件|overall requirements?|component targets?|"
            r"inlet|outlet|interface|boundary conditions?",
            normalized,
        ):
            components = requested_requirement_components(text)
            heading = (
                f"Scheme {selected} is reused below; no redesign or solver was started."
                if language == "en"
                else f"以下复用当前总体方案{selected}，未重新设计，也未启动求解器。"
            )
            return "\n".join(
                [heading]
                + overall_component_requirement_lines(bridge, language, components=components)
            )
        if re.search(r"sfc|耗油率|燃油消耗", normalized):
            return (
                "SFC is thrust-specific fuel consumption: fuel mass consumed per unit thrust and time. "
                "This workspace reports it in kg/(h·N); lower is better when the other constraints are comparable."
                if language == "en"
                else "SFC 是单位推力燃油消耗率，表示单位推力、单位时间所消耗的燃油质量。本总体工作区使用 kg/(h·N)；在其他约束相近时，数值越低越好。"
            )
        if re.search(
            r"目标推力.{0,12}实际推力|实际推力.{0,12}目标推力|target thrust.{0,20}actual",
            normalized,
        ):
            return (
                "Target thrust is the requested design condition. Calculated thrust is the value returned by the thermodynamic design-point solver for a generated scheme. Their relative difference is used in ranking."
                if language == "en"
                else "目标推力是用户给定的设计要求；设计点计算推力是生成方案经过总体热力求解后得到的结果。两者的相对偏差会参与方案综合排序。"
            )
        if re.search(r"压气机.{0,8}压比|compressor pressure ratio", normalized):
            return (
                "Compressor pressure ratio is the compressor outlet total pressure divided by its inlet total pressure. It is one of the 12 overall cycle design parameters and affects cycle efficiency, temperature level and turbine work matching."
                if language == "en"
                else "压气机总压比是压气机出口总压与入口总压之比，是总体循环的12项设计参数之一，会影响循环效率、温度水平以及与涡轮功的匹配。"
            )
        return (
            f"This is the overall-engine workspace. You can generate multiple schemes, select or compare a scheme, inspect its 12 design parameters and design-point performance, or load the interactive compressor-combustor-turbine geometry assembly. The current scheme is scheme {selected}."
            if language == "en"
            else f"当前是总体工作区。可以生成多个方案、选择或比较指定方案、查看12项设计参数和设计点计算性能，也可以加载压气机—燃烧室—涡轮交互式整机几何。当前为方案{selected}。"
        )
    if component == "turbine":
        return "当前是涡轮工作区。可以执行 66 维目标驱动设计、性能评估、完整两排几何、设计点 CFD 和转子结构强度分析。"
    state = component_state or {}
    count = len(state.get("candidates") or [])
    selected = int(state.get("selected_scheme_index") or 1)
    saved = (
        f"当前会话已有 {count} 个方案，当前为方案{selected}。"
        if count
        else "当前会话还没有生成燃烧室方案。"
    )
    return (
        "当前是燃烧室工作区。可以按燃烧效率、总压损失、温升和空气流量目标，"
        "一次生成1–10个候选方案，随后查询或比较参数、切换当前方案、批量展示完整几何；"
        "只有明确要求仿真时才会使用固定设计点执行 Fluent。" + saved
    )


__all__ = [
    "summary_message",
    "chat_message",
]
