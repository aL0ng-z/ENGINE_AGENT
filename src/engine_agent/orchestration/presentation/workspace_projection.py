"""工作区投影与阶段标签（PLAN.md Phase 7，从 component_expert 原样下移）。

把普通阶段与整机管线阶段的结果写回共享 Web 工作区（copy-on-write 深拷贝，
``state["component_workspaces"]``），以及部件/动作的中英文展示标签；
不调用工具、不发送回调。依赖 AgentNames 的调度角色标签函数
（``_component_agent_for_action``/``_component_agent_label``）留在
``agents/component_expert``，与节点入口同批迁移。函数体原样下移；
``state`` 形参注解放宽为 ``Mapping[str, Any]``（调用方传
``MultiAgentState`` 依然成立，TypedDict 兼容 Mapping）。
"""

from __future__ import annotations
from engine_agent.core.provenance import SOURCE_FIELDS

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from engine_agent.engineering.compressor.contracts.blade import (
    BLADE_22D_PARAM_NAMES as BLADE_22D_PARAMS_ORDER,
)

from engine_agent.orchestration.domain.intent import DISPLAY_NAMES, DISPLAY_NAMES_EN
from engine_agent.orchestration.planning.whole_engine import WHOLE_ENGINE_STAGE_ACTIONS

from engine_agent.orchestration.presentation.action_summary import summary_message
from engine_agent.orchestration.presentation.common import display_number, result_performance
from engine_agent.orchestration.presentation.pipeline_projection import (
    artifact_id_from_url,
    compressor_evaluation_performance,
)

from engine_agent.orchestration.presentation.overall_summary import (
    bridge_simulation_requirements,
)

ACTION_LABELS = {
    "performance": {
        "design": ("总体多方案设计", "overall multi-scheme design"),
        "report": ("查询已有总体结果", "read saved overall results"),
        "integrated": ("整机设计与验证", "whole-engine workflow"),
        "multi_component": ("跨部件动态任务编排", "cross-component dynamic workflow"),
        "visualize": ("整机三部件几何装配", "whole-engine geometry assembly"),
        "status": ("总体运行状态查询", "overall run status"),
        "stop": ("停止总体运行", "stop overall run"),
        "optimize": ("总体优化能力检查", "overall optimization capability check"),
        "simulate": ("总体仿真能力检查", "overall simulation capability check"),
        "weak_coupling": ("总体 0D 弱耦合", "whole-engine 0-D weak coupling"),
        "chat": ("总体知识问答", "overall-engine question"),
    },
    "compressor": {
        "design": ("目标驱动生成式设计", "target-driven generative design"),
        "evaluate": ("代理模型性能评估", "surrogate performance evaluation"),
        "visualize": ("完整离心压气机几何可视化", "complete compressor visualization"),
        "simulate": (
            "NUMECA/CFX设计点仿真与后处理",
            "NUMECA/CFX design-point simulation and post-processing",
        ),
        "characteristic": ("100%转速特性计算", "100% speed characteristic calculation"),
        "structural": ("结构强度校核", "structural check"),
    },
    "turbine": {
        "design": ("目标驱动生成式设计", "target-driven generative design"),
        "evaluate": ("代理模型性能评估", "surrogate performance evaluation"),
        "optimize": ("66维方案优化", "66-D design optimization"),
        "visualize": ("完整两排全周几何可视化", "full-annulus two-row visualization"),
        "simulate": ("NUMECA/CFX设计点仿真", "NUMECA/CFX design-point simulation"),
        "characteristic": ("涡轮特性线", "turbine characteristic map"),
        "structural": ("转子结构强度分析", "rotor structural analysis"),
        "status": ("仿真状态查询", "simulation status"),
        "stop": ("停止仿真任务", "stop simulation"),
        "report": ("读取已有方案与性能", "read saved schemes and performance"),
        "postprocess": ("已有CFD结果二维叶高云图", "2-D span plot from saved CFD results"),
        "chat": ("涡轮知识问答", "turbine question"),
    },
    "combustion": {
        "design": ("目标驱动生成式设计", "target-driven generative design"),
        "report": ("读取已有方案参数与性能", "read saved schemes and performance"),
        "visualize": ("完整燃烧室几何可视化", "complete combustor visualization"),
        "simulate": ("设计点 Fluent 仿真", "design-point Fluent simulation"),
        "postprocess": ("读取已有 Fluent 流场图", "read saved Fluent field image"),
        "status": ("仿真状态查询", "simulation status"),
        "stop": ("停止仿真任务", "stop simulation"),
        "chat": ("燃烧室知识问答", "combustor question"),
    },
}


def component_name(component: str, language: str = "zh") -> str:
    if language == "en":
        return DISPLAY_NAMES_EN.get(component, component)
    return DISPLAY_NAMES.get(component, component)


def component_action_label(component: str, action: str, language: str = "zh") -> str:
    labels = ACTION_LABELS.get(component, {}).get(action)
    if labels is None:
        return action
    return labels[1] if language == "en" else labels[0]


def pipeline_state_projection(
    state: Mapping[str, Any],
    component_state: Mapping[str, Any],
    pipeline: Mapping[str, Any],
) -> None:
    return {
        "component_state": {
            **deepcopy(dict(component_state)),
            "whole_engine_pipeline": deepcopy(dict(pipeline)),
            "last_action": "integrated",
        }
    }


def component_stage_workspace_projection(
    state: Mapping[str, Any],
    component: str,
    component_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Publish one ordinary component stage to its shared Web workspace."""

    workspaces = deepcopy(state.get("component_workspaces") or {})
    workspace = deepcopy(workspaces.get(component) or {})
    snapshot = deepcopy(dict(component_state))
    workspace["component_state"] = snapshot
    design_params = snapshot.get("design_params")
    if isinstance(design_params, Mapping):
        workspace["design_params"] = deepcopy(dict(design_params))
    target = snapshot.get("target")
    if isinstance(target, Mapping):
        workspace["performance_targets"] = deepcopy(dict(target))
    workspaces[component] = workspace
    return {"component_workspaces": workspaces}, {
        "component_id": component,
        "component_state": snapshot,
        "design_params": deepcopy(workspace.get("design_params")),
    }


def pipeline_stage_workspace_projection(
    state: Mapping[str, Any],
    pipeline: Mapping[str, Any],
    *,
    stage: str,
    component: str,
    result: Mapping[str, Any],
) -> dict[str, Any]:
    """Project a completed whole-engine stage into its right-hand workspace."""

    workspaces = deepcopy(state.get("component_workspaces") or {})
    workspace = deepcopy(workspaces.get(component) or {})
    child_state = deepcopy(workspace.get("component_state") or {})
    action = WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    bridge = pipeline.get("target_bridge")
    bridge = bridge if isinstance(bridge, Mapping) else {}

    if component == "performance":
        target = pipeline.get("target")
    else:
        target = bridge.get(component)
    if isinstance(target, Mapping):
        child_state["target"] = deepcopy(dict(target))

    run_id = result.get("run_id")
    if isinstance(run_id, str) and run_id:
        child_state["last_run_id"] = run_id
        if action == "design":
            child_state["last_design_run_id"] = run_id
        if action == "simulate":
            child_state["simulation_run_id"] = run_id
            child_state["cfd_simulation_run_id"] = run_id
        elif action == "characteristic":
            child_state["characteristic_run_id"] = run_id
        elif action == "weak_coupling":
            child_state["weak_coupling_run_id"] = run_id
        elif action == "structural":
            child_state["structural_run_id"] = run_id
        elif action == "optimize":
            child_state["last_optimization_run_id"] = run_id

    if action == "design":
        if result.get("task_id"):
            child_state["design_task_id"] = result["task_id"]
            if component == "compressor":
                workspace["active_design_ref"] = {
                    "design_task_id": result["task_id"],
                    "schemes": [
                        {
                            "scheme_index": 1,
                            "design_version": 1,
                            "version": 1,
                        }
                    ],
                }
                workspace["selected_scheme_indices"] = [1]
        candidates = result.get("candidates")
        selected: Mapping[str, Any] | None = None
        if component == "compressor":
            designs = result.get("designs")
            if isinstance(designs, list):
                candidates = designs
        if isinstance(candidates, list) and candidates:
            selected = next(
                (item for item in candidates if isinstance(item, Mapping) and item.get("selected")),
                None,
            )
            if selected is None:
                selected = next(
                    (item for item in candidates if isinstance(item, Mapping)),
                    None,
                )
            child_state["candidates"] = deepcopy(candidates)
            child_state["candidate_count"] = len(candidates)
        if component == "performance":
            best = result.get("best_design")
            if isinstance(best, Mapping):
                selected = best
                child_state["best_design"] = deepcopy(dict(best))
            child_state["overall_run_id"] = run_id
        if selected is not None:
            selected_index = int(
                selected.get("rank")
                or selected.get("scheme_index")
                or selected.get("candidate_id")
                or 1
            )
            child_state["selected_scheme_index"] = selected_index
            params = selected.get("params_by_name") or selected.get("design_params")
            if isinstance(params, Mapping):
                child_state["design_params"] = deepcopy(dict(params))
                workspace["design_params"] = deepcopy(dict(params))
            for key in ("params_22d", "params_66d", "geometry_id"):
                if selected.get(key) is not None:
                    child_state[key] = deepcopy(selected[key])
        direct_params = result.get("design_params")
        if isinstance(direct_params, Mapping) and direct_params:
            child_state["design_params"] = deepcopy(dict(direct_params))
            workspace["design_params"] = deepcopy(dict(direct_params))
        for key in ("params_66d", "geometry_id"):
            if result.get(key) is not None:
                child_state[key] = deepcopy(result[key])

    if action == "optimize" and not result.get("skipped"):
        optimization_plot_path = (
            result.get("plot_path") or result.get("visualization_path") or result.get("image_path")
        )
        if optimization_plot_path:
            child_state["optimization_plot_path"] = optimization_plot_path
            workspace["optimization_plot_path"] = optimization_plot_path
        direct_params = result.get("design_params")
        if isinstance(direct_params, Mapping) and direct_params:
            child_state["design_params"] = deepcopy(dict(direct_params))
            workspace["design_params"] = deepcopy(dict(direct_params))
        optimized_params = result.get("params_22d") or result.get("optimized_design")
        if isinstance(optimized_params, list) and len(optimized_params) == 22:
            child_state["params_22d"] = deepcopy(optimized_params)
            compressor_params = dict(zip(BLADE_22D_PARAMS_ORDER, optimized_params, strict=True))
            child_state["design_params"] = deepcopy(compressor_params)
            workspace["design_params"] = deepcopy(compressor_params)
        turbine_params = result.get("params_66d")
        if isinstance(turbine_params, list) and len(turbine_params) == 66:
            child_state["params_66d"] = deepcopy(turbine_params)
        active_params = optimized_params if component == "compressor" else turbine_params
        if isinstance(active_params, list):
            updated_candidates = deepcopy(child_state.get("candidates") or [])
            selected_index = int(child_state.get("selected_scheme_index") or 1)
            for index, candidate in enumerate(updated_candidates, start=1):
                if not isinstance(candidate, dict):
                    continue
                scheme_index = int(
                    candidate.get("rank")
                    or candidate.get("scheme_index")
                    or candidate.get("candidate_id")
                    or index
                )
                if scheme_index != selected_index:
                    continue
                parameter_key = "params_22d" if component == "compressor" else "params_66d"
                candidate[parameter_key] = deepcopy(active_params)
                if isinstance(child_state.get("design_params"), Mapping):
                    candidate["design_params"] = deepcopy(child_state["design_params"])
                    if component == "compressor":
                        candidate["params_by_name"] = deepcopy(child_state["design_params"])
                optimized_performance = result_performance(result)
                if optimized_performance:
                    candidate["performance"] = deepcopy(optimized_performance)
                    candidate["predicted_performance"] = deepcopy(optimized_performance)
                candidate["optimized"] = True
                break
            if updated_candidates:
                child_state["candidates"] = updated_candidates
        design_version = result.get("design_version")
        if component == "compressor" and isinstance(design_version, int):
            child_state["design_version"] = design_version
            active_ref = deepcopy(workspace.get("active_design_ref") or {})
            active_ref["design_task_id"] = child_state.get("design_task_id")
            active_ref["schemes"] = [
                {
                    "scheme_index": int(result.get("scheme_index") or 1),
                    "design_version": design_version,
                    "version": design_version,
                }
            ]
            workspace["active_design_ref"] = active_ref
        child_state["optimization_result"] = {
            key: deepcopy(result[key])
            for key in (
                "run_id",
                "algorithm",
                "optimization_triggered",
                "target_assessment_before",
                "target_assessment_after",
                "population_size",
                "generations",
                "plot_path",
                "visualization_path",
            )
            if result.get(key) is not None
        }

    metrics = (
        compressor_evaluation_performance(result)
        if component == "compressor" and action == "evaluate"
        else result_performance(result)
    )
    if metrics:
        metric_key = (
            "cfd_performance" if action in {"simulate", "structural"} else "predicted_performance"
        )
        child_state[metric_key] = deepcopy(dict(metrics))
        child_state["performance"] = deepcopy(dict(metrics))
        workspace["evaluation_results"] = deepcopy(dict(metrics))

    if action == "visualize":
        for key in ("visualization_path", "visualization_json_path", "json_path"):
            if result.get(key):
                child_state[key] = result[key]
                workspace[key] = result[key]
        image_path = result.get("visualization_path") or result.get("image_path")
        if image_path:
            child_state["visualization_path"] = image_path
            workspace["visualization_path"] = image_path
        source = child_state.get("overall_requirement_source")
        json_path = result.get("visualization_json_path") or result.get("json_path")
        if (
            component in {"compressor", "combustion", "turbine"}
            and isinstance(source, Mapping)
            and artifact_id_from_url(json_path) is not None
        ):
            provenance = {
                "component_id": component,
                "overall_run_id": source.get("overall_run_id"),
                "overall_scheme_index": int(source.get("overall_scheme_index") or 1),
                "component_design_run_id": child_state.get("last_design_run_id"),
                "component_scheme_index": int(child_state.get("selected_scheme_index") or 1),
                "geometry_run_id": result.get("run_id"),
                "visualization_path": image_path,
                "visualization_json_path": json_path,
            }
            if component == "compressor":
                provenance.update(
                    {
                        "design_task_id": child_state.get("design_task_id"),
                        "design_version": int(child_state.get("design_version") or 1),
                    }
                )
            if component == "combustion":
                provenance["geometry_id"] = child_state.get("geometry_id")
            child_state["geometry_provenance"] = provenance
            workspace["geometry_provenance"] = deepcopy(provenance)
    if action == "characteristic":
        characteristic_plot = (
            result.get("visualization_path")
            or result.get("image_path")
            or result.get("multi_speed_plot")
        )
        if characteristic_plot:
            child_state["characteristic_plot_path"] = characteristic_plot
            workspace["characteristic_plot_path"] = characteristic_plot
        child_state["characteristic_result"] = deepcopy(dict(result))
        workspace["characteristic_result"] = deepcopy(dict(result))
    if action == "weak_coupling":
        child_state["weak_coupling_result"] = deepcopy(dict(result))
        workspace["weak_coupling_result"] = deepcopy(dict(result))
    if action == "structural":
        structural_result = {
            key: deepcopy(result[key])
            for key in (
                "run_id",
                "status",
                "results_usable",
                "performance",
                "stress",
                "conditions",
            )
            if result.get(key) is not None
        }
        nested_results = result.get("results")
        structural_solve = (
            nested_results.get("structural_solve") if isinstance(nested_results, Mapping) else None
        )
        if isinstance(structural_solve, Mapping):
            for key in ("stress", "conditions", "stress_result_file", "plt_files"):
                if structural_solve.get(key) is not None:
                    structural_result[key] = deepcopy(structural_solve[key])
        child_state["structural_result"] = structural_result
    if stage == "overall.summary":
        for key in ("summary_path", "design_report_path", "visualization_path"):
            if result.get(key):
                child_state[key] = result[key]
                workspace[key] = result[key]

    child_state["last_action"] = action
    for key in (*SOURCE_FIELDS, "demo_performance", "performance_adjustment", "raw_performance"):
        if key in result:
            child_state[key] = deepcopy(result[key])
    workspace["component_state"] = child_state
    if isinstance(target, Mapping):
        workspace["performance_targets"] = deepcopy(dict(target))
    workspaces[component] = workspace
    return {"component_workspaces": workspaces}, {
        "component_id": component,
        "component_state": deepcopy(child_state),
        "design_params": deepcopy(workspace.get("design_params")),
    }


def pipeline_stage_summary(
    stage: str,
    component: str,
    result: Mapping[str, Any],
) -> str:
    action = WHOLE_ENGINE_STAGE_ACTIONS.get(stage, "simulate")
    if result.get("skipped"):
        return f"{component_action_label(component, action)}已跳过：{result.get('error') or '无需执行'}"
    if stage == "overall.summary":
        if result.get("error"):
            return f"完整设计报告生成失败：{result['error']}"
        lines = ["整机结果汇总与 Markdown 设计报告已生成。"]
        report_path = result.get("design_report_path")
        if isinstance(report_path, str) and report_path:
            lines.append(f"- [打开/下载完整设计报告]({report_path})")
        if result.get("run_id"):
            lines.append(f"- 汇总运行编号：`{result['run_id']}`")
        return "\n".join(lines)
    if stage == "overall.weak_coupling":
        if result.get("error"):
            return f"总体 0D 弱耦合失败：{result['error']}"
        performance = result.get("performance")
        performance = performance if isinstance(performance, Mapping) else {}
        condition = result.get("condition")
        condition = condition if isinstance(condition, Mapping) else {}
        lines = [
            "总体 0D 弱耦合计算完成。",
            "",
            "| 工况/性能 | 数值 |",
            "|---|---:|",
            f"| 飞行高度 | {display_number(condition.get('altitude_m'))} m |",
            f"| 马赫数 | {display_number(condition.get('mach'))} |",
            f"| 轴转速 | {display_number(condition.get('shaft_speed_rpm'))} rpm |",
            f"| 压气机进口实际流量 | {display_number(result.get('compressor_inlet_mass_flow_kg_s'))} kg/s |",
            f"| 涡轮膨胀比 | {display_number(performance.get('ExpanRatio_Turb'))} |",
            f"| 实际推力 | {display_number(performance.get('Actual_Thrust'))} N |",
            f"| SFC | {display_number(performance.get('SFC'))} kg/(h·N) |",
            f"| 单位流量推力 | {display_number(performance.get('Thrust_Specific'))} N·s/kg |",
            f"| 平衡残差 | {display_number(result.get('error_total'))} |",
        ]
        if result.get("run_id"):
            lines.append(f"\n- 弱耦合运行编号：`{result['run_id']}`")
        return "\n".join(lines)
    return summary_message(component, action, result)


def project_performance_by_scheme(
    component: str,
    result: Mapping[str, Any],
    previous: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if component == "combustion" and isinstance(result.get("cfd_performance_by_scheme"), Mapping):
        return deepcopy(dict(result["cfd_performance_by_scheme"]))
    if component == "combustion" and isinstance(result.get("candidates"), list):
        return {}
    if component in {"performance", "turbine"} and isinstance(result.get("candidates"), list):
        projected: dict[str, Any] = {}
        for item in result["candidates"]:
            if not isinstance(item, Mapping) or item.get("rank") is None:
                continue
            performance = item.get("performance")
            if isinstance(performance, Mapping):
                projected[str(int(item["rank"]))] = dict(performance)
        if projected:
            return projected
    performance = result.get("performance")
    if isinstance(performance, Mapping):
        return {"1": dict(performance)}
    return deepcopy(dict(previous or {}))


def propagate_overall_requirements(
    state: Mapping[str, Any],
    component_state: Mapping[str, Any],
) -> dict[str, Any]:
    workspaces = deepcopy(state.get("component_workspaces") or {})
    bridge = component_state.get("target_bridge")
    if not isinstance(bridge, Mapping) or not bridge:
        return workspaces
    interfaces = bridge.get("component_interfaces")
    interfaces = interfaces if isinstance(interfaces, Mapping) else {}
    simulation_requirements = bridge_simulation_requirements(bridge)
    boundaries = simulation_requirements["boundaries"]
    controls = simulation_requirements["controls"]
    boundary_sources = simulation_requirements["sources"]
    source = {
        "overall_run_id": component_state.get("last_design_run_id")
        or component_state.get("overall_run_id")
        or component_state.get("last_run_id"),
        "overall_scheme_index": int(component_state.get("selected_scheme_index") or 1),
        "bridge_version": bridge.get("bridge_version"),
    }
    for component in ("compressor", "turbine", "combustion"):
        target = bridge.get(component)
        if not isinstance(target, Mapping):
            continue
        workspace = deepcopy(workspaces.get(component) or {})
        child_state = deepcopy(workspace.get("component_state") or {})
        previous_target = child_state.get("target")
        child_state.update(
            {
                "target": deepcopy(dict(target)),
                "overall_design_requirements": deepcopy(dict(target)),
                "overall_interface_conditions": deepcopy(dict(interfaces.get(component) or {})),
                "overall_simulation_boundaries": deepcopy(dict(boundaries.get(component) or {})),
                "overall_simulation_controls": deepcopy(dict(controls.get(component) or {})),
                "overall_simulation_boundary_source": boundary_sources.get(component),
                "overall_requirement_source": deepcopy(source),
                "upstream_requirements_changed": bool(
                    child_state.get("upstream_requirements_changed")
                    or (
                        isinstance(previous_target, Mapping)
                        and dict(previous_target) != dict(target)
                    )
                    or (
                        workspace.get("design_params") is not None
                        and not isinstance(previous_target, Mapping)
                    )
                ),
            }
        )
        if component == "combustion" and isinstance(bridge.get("combustion_fixed_cfd"), Mapping):
            child_state["overall_fixed_cfd"] = deepcopy(dict(bridge["combustion_fixed_cfd"]))
        workspace.update(
            {
                "component_state": child_state,
                "performance_targets": deepcopy(dict(target)),
            }
        )
        workspaces[component] = workspace
    return workspaces


__all__ = [
    "ACTION_LABELS",
    "component_name",
    "component_action_label",
    "pipeline_state_projection",
    "component_stage_workspace_projection",
    "pipeline_stage_workspace_projection",
    "pipeline_stage_summary",
    "project_performance_by_scheme",
    "propagate_overall_requirements",
]
