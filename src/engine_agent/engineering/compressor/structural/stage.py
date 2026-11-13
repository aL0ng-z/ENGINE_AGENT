"""结构强度阶段编排：组合 step、适配状态并在失败时短路。"""

from __future__ import annotations

from dataclasses import dataclass
import datetime
import json
import math
import os
from pathlib import Path
import re
import shutil
from typing import Any, Callable, Mapping, Sequence

from engine_agent.tooling.contracts import ExecutionCancelled

from ..cfd.step_support import step_scope
from ..context import current_compressor_runtime, current_engineering_context
from ..contracts.simulation import STRUCTURAL_STAGES, stages_through
from ..geometry.status import detect_scheme_cfd_status, detect_scheme_structural_status
from ..paths import current_versioned_paths as VersionedPaths
from . import step

Step = Callable[..., dict[str, Any]]


@dataclass(frozen=True, slots=True)
class StructuralStageSteps:
    geometry: Step
    solve: Step
    visualization: Step


def _default_steps() -> StructuralStageSteps:
    return StructuralStageSteps(
        geometry=step.run_geometry_generation,
        solve=step.run_structural_strength_solve,
        visualization=step.run_structural_visualization,
    )


def _empty_result(task_id: str | None, version: int | None) -> dict[str, Any]:
    return {
        "status": "success",
        "completed_steps": [],
        "results": {},
        "message": "",
        "task_id": task_id,
        "version": version,
    }


def _report(stage_name: str, progress: int, message: str, **details: Any) -> None:
    context = current_engineering_context(required=False)
    if context is not None:
        context.report(stage=stage_name, progress=progress, message=message, **details)


def _versioned_state(task_id: str, scheme_index: int, version: int) -> dict[str, Any]:
    context = current_engineering_context(required=False)
    manifest_bound = context is not None and context.metadata.get("run_manager") is not None
    geometry_record = VersionedPaths.find_successful_geomturbo(task_id, scheme_index, version)
    structural_record = VersionedPaths.find_successful_structural_result(
        task_id, scheme_index, version
    )
    if geometry_record is not None:
        original = geometry_record[0]
    elif manifest_bound:
        original = ""
    else:
        original = VersionedPaths.get_versioned_geomturbo_path(task_id, scheme_index, version)
    scaled = original.replace(".geomTurbo", "_scaled.geomTurbo") if original else ""
    geomturbo_path = scaled if scaled and os.path.exists(scaled) else original
    structural_dir = structural_record[0] if structural_record is not None else None
    if structural_dir is None and not manifest_bound:
        structural_dir = VersionedPaths.get_versioned_structural_dir(
            task_id, scheme_index, version
        )
    has_geometry = os.path.exists(geomturbo_path)
    has_results = bool(structural_dir) and os.path.isdir(structural_dir) and any(
        name.endswith(".plt") for name in os.listdir(structural_dir)
    )
    return {
        "has_geomturbo": has_geometry,
        "geomturbo_path": geomturbo_path if has_geometry else None,
        "has_plt_files": has_results,
        "structural_dir": structural_dir if structural_dir and os.path.isdir(structural_dir) else None,
        "conditions": _published_conditions(context, structural_dir, task_id, scheme_index, version),
        "completed_steps": [
            name
            for present, name in (
                (has_geometry, "geometry"),
                (has_results, "structural_solve"),
            )
            if present
        ],
    }


def _published_conditions(context, structural_dir, task_id, scheme_index, version):
    """只读取选中结果目录所属 Run 的已验证 manifest，不猜测历史工况。"""
    manager = context.metadata.get("run_manager") if context is not None else None
    if manager is None or structural_dir is None:
        return {}
    repository = manager.repository
    selected = Path(structural_dir).resolve()
    for run in repository.list_runs(session_id=context.session_id, design_task_id=task_id, kind="structural"):
        if (run.get("status") not in {"succeeded", "recovered"}
            or run.get("scheme_index") != scheme_index or run.get("design_version") != version):
            continue
        artifacts = repository.list_artifacts(run_id=run["run_id"])
        if not any(item.get("is_directory") and
                   (manager.runtime_paths.data_dir / item["relative_path"]).resolve() == selected
                   for item in artifacts):
            continue
        manifests = [item for item in artifacts if item.get("name") == "result.json"
                     and not item.get("is_directory") and item.get("role") == "result"
                     and item.get("status") in {"ready", "published", "available"}]
        if len(manifests) != 1:
            return {}
        try:
            path = manager.verify_artifact_record(manifests[0])
            document = json.loads(Path(path).read_text(encoding="utf-8"))
            data = document.get("result", {}).get("data", {})
            value = data.get("conditions") or data.get("results", {}).get("structural_solve", {}).get("conditions")
            return dict(value) if isinstance(value, dict) else {}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}
    return {}


def _same_conditions(previous, requested):
    if not isinstance(previous, Mapping) or previous.get("material_mode") != requested["material_mode"]:
        return False
    if requested.keys() - previous.keys():
        return False
    keys = ["rotation_speed_rpm"]
    if requested["material_mode"] == "override":
        keys.extend(("density_kg_m3", "youngs_modulus_pa", "poisson_ratio"))
    try:
        return all(math.isclose(float(previous[key]), requested[key], rel_tol=1e-10)
                   for key in keys)
    except (KeyError, TypeError, ValueError):
        return False


def _legacy_state(
    csv_path: str,
    scheme_index: int,
    task_timestamp: str,
) -> dict[str, Any]:
    match = re.match(r"^(\d{8}_\d{6})", os.path.basename(csv_path)) if csv_path else None
    current_design = {"has_geomturbo": False, "geomturbo_path": None}
    if match:
        current_design = detect_scheme_cfd_status(scheme_index, match.group(1))
    state = dict(detect_scheme_structural_status(scheme_index, task_timestamp))
    if current_design.get("has_geomturbo"):
        state["has_geomturbo"] = True
        state["geomturbo_path"] = current_design.get("geomturbo_path")
    return state


def _plan_tasks(
    target_task: str,
    state: Mapping[str, Any],
    *,
    force_recalculate: bool,
) -> tuple[str, ...]:
    required = stages_through(target_task, STRUCTURAL_STAGES)
    target_index = STRUCTURAL_STAGES.index(target_task)
    if force_recalculate and state.get("has_plt_files"):
        start_index = (
            STRUCTURAL_STAGES.index("structural_solve") if state.get("has_geomturbo") else 0
        )
    elif state.get("has_plt_files") and target_task == "structural_visualization":
        start_index = STRUCTURAL_STAGES.index("structural_visualization")
    elif state.get("has_geomturbo") and target_index >= STRUCTURAL_STAGES.index("structural_solve"):
        start_index = STRUCTURAL_STAGES.index("structural_solve")
    else:
        start_index = 0
    return tuple(required[start_index:])


def execute_structural_tasks(
    tasks: Sequence[str],
    *,
    csv_path: str,
    scheme_index: int,
    task_timestamp: str,
    task_id: str | None,
    version: int | None,
    initial_state: Mapping[str, Any],
    rotation_speed: float | None = None,
    density: float | None = None,
    youngs_modulus: float | None = None,
    poisson_ratio: float | None = None,
    steps: StructuralStageSteps | None = None,
    path_exists: Callable[[str], bool] = os.path.exists,
) -> dict[str, Any]:
    """执行结构 steps，并确保失败/停止后不再调用后续步骤。"""

    selected = steps or _default_steps()
    result = _empty_result(task_id, version)
    geomturbo_path = initial_state.get("geomturbo_path")
    structural_dir = initial_state.get("structural_dir")
    if "structural_solve" not in tasks and initial_state.get("conditions"):
        result["conditions"] = dict(initial_state["conditions"])
        context = current_engineering_context(required=False)
        run_context = context.execution.run_context if context is not None else None
        if "structural_visualization" in tasks and run_context is not None and structural_dir:
            # Viewer 的延迟发布事件必须引用本次私有发布目录；保留源 Run 不变。
            destination = Path(VersionedPaths.get_versioned_structural_dir(
                task_id or run_context.design_task_id, scheme_index,
                version or run_context.design_version))
            source = Path(structural_dir)
            if source.resolve() != destination.resolve():
                for item in source.iterdir():
                    if item.is_file() and (
                        item.suffix.lower() in {".plt", ".geomturbo"}
                        or item.name in {"应力计算结果.dat", "structural-result.json"}
                    ):
                        shutil.copy2(item, destination / item.name)
            structural_dir = str(destination)

    for task_name in tasks:
        context = current_engineering_context(required=False)
        if context is not None:
            context.check_cancelled()

        if task_name == "geometry":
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
            if geomturbo_path:
                scaled = geomturbo_path.replace(".geomTurbo", "_scaled.geomTurbo")
                if path_exists(scaled):
                    geomturbo_path = scaled

        elif task_name == "structural_solve":
            if not geomturbo_path or not path_exists(geomturbo_path):
                result.update(status="error", message="结构强度分析失败：缺少有效的几何文件")
                return result
            step_result = selected.solve(
                geomturbo_path=geomturbo_path,
                scheme_index=scheme_index,
                task_timestamp=task_timestamp,
                task_id=task_id,
                version=version,
                rotation_speed=rotation_speed,
                density=density,
                youngs_modulus=youngs_modulus,
                poisson_ratio=poisson_ratio,
            )
            if step_result.get("status") != "success":
                result.update(
                    status="error", message=step_result.get("message", "结构强度求解失败")
                )
                return result
            structural_dir = step_result.get("output_dir")
            if step_result.get("conditions"):
                result["conditions"] = dict(step_result["conditions"])

        elif task_name == "structural_visualization":
            if not structural_dir or not path_exists(structural_dir):
                result.update(status="error", message="结构强度可视化失败：缺少有效的结果目录")
                return result
            step_result = selected.visualization(
                structural_dir,
                scheme_index,
                task_id=task_id,
                version=version or 1,
            )
            if step_result.get("status") != "success":
                result.update(status="error", message=step_result.get("message", "结构可视化失败"))
                return result

        else:
            raise ValueError(f"未知结构 step: {task_name}")

        result["completed_steps"].append(task_name)
        result["results"][task_name] = step_result
    return result


def run_full_structural_analysis(
    csv_path: str,
    scheme_index: int,
    target_task: str = "structural_visualization",
    task_timestamp: str | None = None,
    task_id: str | None = None,
    version: int | None = None,
    rotation_speed: float | None = None,
    density: float | None = None,
    youngs_modulus: float | None = None,
    poisson_ratio: float | None = None,
    force_recalculate: bool = False,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    """探测已有产物并执行到指定结构强度目标阶段。"""

    with step_scope(runtime, context):
        use_versioned_paths = task_id is not None
        if use_versioned_paths and version is None:
            version = 1
        if task_timestamp is None:
            task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        result = _empty_result(task_id, version)
        try:
            _report(
                "simulation_start",
                0,
                f"开始结构强度分析流程（方案{scheme_index}），目标: {target_task}",
                target_task=target_task,
                scheme_index=scheme_index,
            )
            if use_versioned_paths:
                VersionedPaths.ensure_versioned_dirs(task_id, scheme_index, version)
                state = _versioned_state(task_id, scheme_index, version)
            else:
                state = _legacy_state(csv_path, scheme_index, task_timestamp)
            if state.get("has_plt_files") and target_task != "geometry":
                conditions = step.resolve_structural_conditions(current_compressor_runtime().settings,
                    rotation_speed=rotation_speed, density=density,
                    youngs_modulus=youngs_modulus, poisson_ratio=poisson_ratio)
                force_recalculate = force_recalculate or not _same_conditions(
                    state.get("conditions"), conditions)
            tasks = _plan_tasks(
                target_task,
                state,
                force_recalculate=force_recalculate,
            )
            _report("simulation_plan", 5, f"执行计划: {' → '.join(tasks)}")
            result = execute_structural_tasks(
                tasks,
                csv_path=csv_path,
                scheme_index=scheme_index,
                task_timestamp=task_timestamp,
                task_id=task_id,
                version=version,
                initial_state=state,
                rotation_speed=rotation_speed,
                density=density,
                youngs_modulus=youngs_modulus,
                poisson_ratio=poisson_ratio,
            )
            if result["status"] == "success":
                result["message"] = "结构强度分析流程完成，执行步骤: " + " → ".join(
                    result["completed_steps"]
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
            result.update(status="error", message=f"结构强度分析流程异常: {exc}")
            _report("simulation_error", 0, result["message"])
            return result


__all__ = [
    "StructuralStageSteps",
    "execute_structural_tasks",
    "run_full_structural_analysis",
]
