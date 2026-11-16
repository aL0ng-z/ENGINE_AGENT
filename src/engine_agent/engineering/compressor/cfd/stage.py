"""CFD 工程阶段编排。

本模块只组合可独立重跑的 step，并负责已有产物探测、失败适配和下游短路。
具体 NUMECA/CFX 动作留在 atomic 层。
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime
import os
import math
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

from engine_agent.platform.console import harden_console_streams
from engine_agent.tooling.contracts import ExecutionCancelled

from ..context import current_engineering_context
from ..contracts.simulation import CFD_STAGES, stages_through
from ..geometry.status import detect_scheme_cfd_status, is_geomturbo_based_on_cfx_seed
from ..paths import current_versioned_paths as VersionedPaths
from . import step_geometry, step_mesh, step_post, step_solve
from .step_support import step_scope
from .published_inputs import legacy_cfd_inputs, published_cfd_inputs

Step = Callable[..., dict[str, Any]]


@dataclass(frozen=True, slots=True)
class CfdStageSteps:
    """CFD stage 的显式 step 依赖，便于隔离测试和替换外部执行器。"""

    geometry: Step
    mesh: Step
    solve: Step
    post: Step
    visualization: Step


def _default_steps() -> CfdStageSteps:
    return CfdStageSteps(
        geometry=step_geometry.run_geometry_generation,
        mesh=step_mesh.run_mesh_preprocessing,
        solve=step_solve.run_cfd_solve,
        post=step_post.run_post_processing,
        visualization=step_post.run_cfd_visualization,
    )


def _report(stage: str, progress: int, message: str, **details: Any) -> None:
    context = current_engineering_context(required=False)
    if context is not None:
        context.report(stage=stage, progress=progress, message=message, **details)


def _empty_result(task_id: str | None, version: int | None) -> dict[str, Any]:
    return {
        "status": "success",
        "completed_steps": [],
        "results": {},
        "message": "",
        "task_id": task_id,
        "version": version,
    }


def _versioned_state(task_id: str, scheme_index: int, version: int) -> dict[str, Any]:
    context = current_engineering_context(required=False)
    manifest_bound = context is not None and context.metadata.get("run_manager") is not None
    geometry_record = VersionedPaths.find_successful_geomturbo(task_id, scheme_index, version)
    if geometry_record is not None:
        geomturbo_path = geometry_record[0]
    elif manifest_bound:
        geomturbo_path = ""
    else:
        geomturbo_path = VersionedPaths.get_versioned_geomturbo_path(task_id, scheme_index, version)

    inputs = published_cfd_inputs(context, task_id, scheme_index, version)
    if inputs is None:
        cfd_record = VersionedPaths.find_successful_cfd_result(task_id, scheme_index, version)
        if cfd_record is not None:
            inputs = legacy_cfd_inputs(Path(cfd_record[0]), scheme_index, version)
        elif not manifest_bound:
            solve_dir = VersionedPaths.get_versioned_cfd_solve_dir(task_id, scheme_index, version)
            inputs = legacy_cfd_inputs(Path(solve_dir), scheme_index, version)
            inputs["flowfield_dir"] = VersionedPaths.get_versioned_cfd_flowfield_dir(
                task_id, scheme_index, version
            )
        else:
            inputs = {}
    flowfield_dir = inputs.get("flowfield_dir")

    geometry_exists = os.path.exists(geomturbo_path)
    geometry_compatible = geometry_exists and is_geomturbo_based_on_cfx_seed(geomturbo_path)
    state: dict[str, Any] = {
        "has_geomturbo": geometry_compatible,
        "geomturbo_path": geomturbo_path if geometry_compatible else None,
        "has_def": bool(inputs.get("def_path")),
        "def_path": inputs.get("def_path"),
        "has_res": bool(inputs.get("res_path")),
        "res_path": inputs.get("res_path"),
        "config": dict(inputs.get("config") or {}),
        "has_flowfield": bool(flowfield_dir)
        and os.path.isdir(flowfield_dir)
        and bool(os.listdir(flowfield_dir)),
        "flowfield_dir": flowfield_dir if flowfield_dir and os.path.isdir(flowfield_dir) else None,
        "completed_steps": [],
    }
    for present, name in (
        (state["has_geomturbo"], "geometry"),
        (state["has_def"], "mesh_pre"),
        (state["has_res"], "solve"),
        (state["has_flowfield"], "post"),
    ):
        if present:
            state["completed_steps"].append(name)
    return state


def _legacy_state(
    csv_path: str,
    scheme_index: int,
    task_timestamp: str,
) -> dict[str, Any]:
    design_timestamp = None
    match = re.match(r"^(\d{8}_\d{6})", os.path.basename(csv_path)) if csv_path else None
    if match:
        design_timestamp = match.group(1)

    current_design = {"has_geomturbo": False, "geomturbo_path": None}
    if design_timestamp:
        current_design = detect_scheme_cfd_status(scheme_index, design_timestamp)

    state = dict(detect_scheme_cfd_status(scheme_index, task_timestamp))
    if current_design.get("has_geomturbo"):
        state["has_geomturbo"] = True
        state["geomturbo_path"] = current_design.get("geomturbo_path")
        completed = state.setdefault("completed_steps", [])
        if "geometry" not in completed:
            completed.insert(0, "geometry")
    return state


def _plan_tasks(
    target_task: str,
    state: Mapping[str, Any],
    *,
    force_recalculate: bool,
) -> tuple[str, ...]:
    required = stages_through(target_task, CFD_STAGES)
    target_index = CFD_STAGES.index(target_task)
    if force_recalculate and (state.get("has_res") or state.get("has_flowfield")):
        if state.get("has_def"):
            start_index = CFD_STAGES.index("solve")
        elif state.get("has_geomturbo"):
            start_index = CFD_STAGES.index("mesh_pre")
        else:
            start_index = 0
    elif state.get("has_flowfield") and target_task == "cfd_visualization":
        start_index = CFD_STAGES.index("cfd_visualization")
    elif state.get("has_res") and target_index >= CFD_STAGES.index("post"):
        start_index = CFD_STAGES.index("post")
    elif state.get("has_def") and target_index >= CFD_STAGES.index("solve"):
        start_index = CFD_STAGES.index("solve")
    elif state.get("has_geomturbo") and target_index >= CFD_STAGES.index("mesh_pre"):
        start_index = CFD_STAGES.index("mesh_pre")
    else:
        start_index = 0
    return tuple(required[start_index:])


def _same_solve_conditions(previous, settings, outlet_pressure, max_iterations):
    """仅工况一致的已发布结果可跳过求解，缺失旧工况不推断相同。"""
    from .solver_settings import resolve_iteration_limits

    minimum, maximum = resolve_iteration_limits(settings, max_iterations)
    if str(previous.get("turbulence_model", "")).strip().casefold() != settings.cfx_turbulence_model.strip().casefold():
        return False
    requested = {
        "outlet_pressure": outlet_pressure,
        "inlet_total_pressure_atm": settings.cfx_inlet_total_pressure_atm,
        "inlet_total_temperature_k": settings.cfx_inlet_total_temperature_k,
        "rotation_speed_rpm": settings.compressor_rotation_speed_rpm,
        "min_iterations": minimum,
        "max_iterations": maximum,
    }
    return all(
        key in previous and math.isclose(float(previous[key]), float(value), rel_tol=1e-10)
        for key, value in requested.items()
    )


def execute_cfd_tasks(
    tasks: Sequence[str],
    *,
    csv_path: str,
    scheme_index: int,
    task_timestamp: str,
    task_id: str | None,
    version: int | None,
    initial_state: Mapping[str, Any],
    outlet_pressure: float = 1.8010919,
    partition: int = 20,
    max_iterations: int | None = None,
    enable_web_monitor: bool = True,
    web_port: int = 5001,
    steps: CfdStageSteps | None = None,
    path_exists: Callable[[str], bool] = os.path.exists,
) -> dict[str, Any]:
    """执行已规划的 CFD steps，并保留可后处理的提前结束结果。"""

    selected = steps or _default_steps()
    result = _empty_result(task_id, version)
    result["config"] = dict(initial_state.get("config") or {})
    geomturbo_path = initial_state.get("geomturbo_path")
    def_path = initial_state.get("def_path")
    res_path = initial_state.get("res_path")
    flowfield_dir = initial_state.get("flowfield_dir")
    partial_stop = False

    for task in tasks:
        context = current_engineering_context(required=False)
        if context is not None:
            context.check_cancelled()

        if task == "geometry":
            step_result = selected.geometry(
                csv_path,
                scheme_index,
                task_timestamp,
                task_id=task_id,
                version=version,
            )
            if step_result.get("status") != "success":
                result.update(status="error", message=step_result.get("message", "几何生成失败"))
                return result
            geomturbo_path = step_result.get("geomturbo_path")

        elif task == "mesh_pre":
            step_result = selected.mesh(
                geomturbo_path,
                scheme_index,
                task_timestamp,
                outlet_pressure,
                task_id=task_id,
                version=version,
                max_iterations=max_iterations,
            )
            if step_result.get("status") != "success":
                result.update(status="error", message=step_result.get("message", "网格前处理失败"))
                result["results"][task] = step_result
                for key in ("failed_stage", "mesh_generated", "definition_generated"):
                    if key in step_result:
                        result[key] = step_result[key]
                return result
            def_path = step_result.get("def_path")
            result["config"] = dict(step_result.get("config") or {})

        elif task == "solve":
            step_result = selected.solve(
                def_path,
                scheme_index,
                task_timestamp,
                partition=partition,
                enable_web_monitor=enable_web_monitor,
                web_port=web_port,
                task_id=task_id,
                version=version,
                outlet_pressure=outlet_pressure,
                max_iterations=max_iterations,
            )
            result["results"][task] = step_result
            result["config"] = dict(step_result.get("config") or {})
            result["stop_confirm_timeout_seconds"] = step_result.get(
                "stop_confirm_timeout_seconds"
            )
            if (
                step_result.get("status") == "partial"
                and step_result.get("usable") is True
                and step_result.get("result_file_valid") is True
                and step_result.get("publish_partial") is True
            ):
                partial_stop = True
                res_path = step_result.get("res_path")
                result["completed_steps"].append(task)
                result.update(
                    status="partial",
                    usable=True,
                    publish_partial=True,
                    termination_reason=step_result.get(
                        "termination_reason",
                        "user_requested",
                    ),
                    stop_mode=step_result.get("stop_mode", "graceful"),
                    result_file_valid=bool(step_result.get("result_file_valid")),
                    convergence_gate_blocked=bool(step_result.get("convergence_gate_blocked")),
                    solver_status="partial",
                    message=step_result.get(
                        "message",
                        "CFX 已提前结束并保留可用结果",
                    ),
                )
                continue
            if step_result.get("status") == "partial":
                result["completed_steps"].append(task)
                result.update(
                    status="stopped",
                    usable=False,
                    publish_partial=False,
                    stop_mode=step_result.get("stop_mode", "graceful"),
                    termination_reason=step_result.get(
                        "termination_reason",
                        "user_requested",
                    ),
                    result_file_valid=False,
                    message=("CFX 已提前结束，但结果未通过完整有效性校验，" "不会发布或进入后处理"),
                )
                return result
            if step_result.get("status") == "stopped":
                result["completed_steps"].append(task)
                result.update(
                    status="stopped",
                    usable=False,
                    publish_partial=False,
                    stop_mode=step_result.get("stop_mode"),
                    termination_reason=step_result.get(
                        "termination_reason",
                        "user_requested",
                    ),
                    result_file_valid=bool(step_result.get("result_file_valid")),
                    message=step_result.get("message", "求解已被用户停止"),
                )
                return result
            if step_result.get("status") != "success":
                result.update(status="error", message=step_result.get("message", "CFD 求解失败"))
                return result
            if step_result.get("convergence_gate_blocked"):
                result["completed_steps"].append(task)
                result.update(
                    status="partial",
                    usable=step_result.get("usable") is True,
                    result_file_valid=bool(step_result.get("result_file_valid")),
                    publish_partial=True,
                    convergence_gate_blocked=True,
                    solver_status="success",
                    message="CFD 求解已正常结束，但收敛门控阻止自动进入后续工程步骤",
                )
                return result
            res_path = step_result.get("res_path")
            result["completed_steps"].append(task)
            continue

        elif task == "post":
            if not res_path or not path_exists(res_path):
                result.update(status="error", message="后处理失败：缺少有效的求解结果文件 (.res)")
                return result
            step_result = selected.post(
                res_path,
                scheme_index,
                task_timestamp,
                task_id=task_id,
                version=version,
            )
            if step_result.get("status") != "success":
                result["results"][task] = step_result
                if partial_stop:
                    warnings = list(result.get("warnings") or [])
                    warning = step_result.get("message", "提前结束结果的后处理失败")
                    warnings.append(str(warning))
                    result.update(
                        status="partial",
                        usable=True,
                        publish_partial=True,
                        postprocessing_succeeded=False,
                        warnings=warnings,
                        message=(
                            "CFX 已生成可恢复的提前结束结果，但性能后处理失败；"
                            "不会自动进入结构分析"
                        ),
                    )
                    return result
                result.update(status="error", message=step_result.get("message", "后处理失败"))
                return result
            flowfield_dir = step_result.get("flowfield_dir")
            if partial_stop:
                result["postprocessing_succeeded"] = True

        elif task == "cfd_visualization":
            if not flowfield_dir or not path_exists(flowfield_dir):
                if partial_stop:
                    warning = "提前结束结果缺少可用的流场数据目录"
                    result["results"][task] = {
                        "status": "error",
                        "message": warning,
                    }
                    result.update(
                        status="partial",
                        usable=True,
                        publish_partial=True,
                        warnings=[*(result.get("warnings") or []), warning],
                        message="提前结束结果及性能数据已保留，但无法生成流场可视化",
                    )
                    return result
                result.update(status="error", message="仿真可视化失败：缺少有效的流场数据目录")
                return result
            step_result = selected.visualization(
                flowfield_dir,
                scheme_index,
                task_id=task_id,
                version=version or 1,
            )
            if step_result.get("status") != "success":
                result["results"][task] = step_result
                if partial_stop:
                    warnings = list(result.get("warnings") or [])
                    warnings.append(str(step_result.get("message", "提前结束结果的流场可视化失败")))
                    result.update(
                        status="partial",
                        usable=True,
                        publish_partial=True,
                        warnings=warnings,
                        message="提前结束结果及性能数据已保留，但流场可视化失败",
                    )
                    return result
                result.update(status="error", message=step_result.get("message", "流场可视化失败"))
                return result

        else:
            raise ValueError(f"未知 CFD step: {task}")

        result["completed_steps"].append(task)
        result["results"][task] = step_result

    if partial_stop:
        result.update(
            status="partial",
            usable=True,
            publish_partial=True,
        )
        if result.get("postprocessing_succeeded"):
            result["message"] = "CFX 已提前结束，可用结果及性能后处理已发布"
    return result


def run_full_simulation(
    csv_path: str,
    scheme_index: int,
    target_task: str = "cfd_visualization",
    task_timestamp: str | None = None,
    task_id: str | None = None,
    version: int | None = None,
    outlet_pressure: float = 1.8010919,
    partition: int = 20,
    max_iterations: int | None = None,
    enable_web_monitor: bool = True,
    web_port: int = 5001,
    force_recalculate: bool = False,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    """探测已有产物并执行到指定 CFD 目标阶段。"""

    harden_console_streams()
    with step_scope(runtime, context):
        use_versioned_paths = task_id is not None
        if use_versioned_paths and version is None:
            version = 1
        if task_timestamp is None:
            task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        result = _empty_result(task_id, version)
        version_label = f" v{version}" if use_versioned_paths else ""
        try:
            _report(
                "simulation_start",
                0,
                f"开始仿真流程（方案{scheme_index}{version_label}），目标: {target_task}",
                target_task=target_task,
                scheme_index=scheme_index,
            )
            if use_versioned_paths:
                VersionedPaths.ensure_versioned_dirs(task_id, scheme_index, version)
                state = _versioned_state(task_id, scheme_index, version)
            else:
                state = _legacy_state(csv_path, scheme_index, task_timestamp)

            if target_task != "post" and (state.get("has_res") or state.get("has_flowfield")):
                from ..context import current_compressor_runtime

                force_recalculate = force_recalculate or not _same_solve_conditions(
                    state.get("config") or {}, current_compressor_runtime().settings,
                    outlet_pressure, max_iterations,
                )
            tasks = _plan_tasks(
                target_task,
                state,
                force_recalculate=force_recalculate,
            )
            _report("simulation_plan", 5, f"执行计划: {' → '.join(tasks)}")
            result = execute_cfd_tasks(
                tasks,
                csv_path=csv_path,
                scheme_index=scheme_index,
                task_timestamp=task_timestamp,
                task_id=task_id,
                version=version,
                initial_state=state,
                outlet_pressure=outlet_pressure,
                partition=partition,
                max_iterations=max_iterations,
                enable_web_monitor=enable_web_monitor,
                web_port=web_port,
            )
            if result["status"] == "success":
                result["message"] = (
                    f"仿真流程完成（方案{scheme_index}{version_label}），执行步骤: "
                    + " → ".join(result["completed_steps"])
                )
                _report(
                    "simulation_complete",
                    100,
                    result["message"],
                    scheme_index=scheme_index,
                    target_task=target_task,
                )
            return result
        except ExecutionCancelled:
            raise
        except Exception as exc:
            result.update(status="error", message=f"仿真流程异常: {exc}")
            _report("simulation_error", 0, result["message"])
            return result


__all__ = ["CfdStageSteps", "execute_cfd_tasks", "run_full_simulation"]
