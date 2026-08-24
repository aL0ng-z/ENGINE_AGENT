"""压气机几何、CFD 与结构产物的只读状态检查。"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from ..context import current_engineering_context
from ..paths import current_versioned_paths as VersionedPaths
from .atomic import (
    _blade_geometry_bounds,
    _find_cfx_seed_file,
    _template_blade_section_count,
    get_csv_scheme_count,
)


def is_geomturbo_based_on_cfx_seed(
    geomturbo_path: str,
    template_path: str | None = None,
) -> bool:
    """Check that an existing geometry uses the configured CFX seed skeleton."""

    def normalized(lines: List[str]) -> List[str]:
        return [line.rstrip("\r\n") for line in lines]

    try:
        resolved_template = template_path or _find_cfx_seed_file("1.5.geomTurbo")
        with open(resolved_template, "r", encoding="utf-8") as handle:
            template_lines = handle.readlines()
        with open(geomturbo_path, "r", encoding="utf-8") as handle:
            geometry_lines = handle.readlines()

        template_start, template_end = _blade_geometry_bounds(template_lines)
        geometry_start, geometry_end = _blade_geometry_bounds(geometry_lines)
        template_sections = _template_blade_section_count(
            template_lines,
            template_start,
        )
        geometry_sections = _template_blade_section_count(
            geometry_lines,
            geometry_start,
        )
        return (
            geometry_sections == template_sections
            and normalized(geometry_lines[:geometry_start])
            == normalized(template_lines[:template_start])
            and normalized(geometry_lines[geometry_end:])
            == normalized(template_lines[template_end:])
        )
    except (OSError, UnicodeError, ValueError):
        return False


# ================== 核心功能函数（供可视化智能体调用）==================


def latest_manifest_status(kind: str, scheme_index: int) -> dict[str, Any] | None:
    """Return a checksum-verified, path-free status view for production tools.

    ``None`` means no repository was bound and lets explicit low-level
    compatibility tests use the historical scanner.  A bound production request
    never falls back to directory discovery, including when no successful run
    exists.
    """

    context = current_engineering_context(required=False)
    if context is None:
        return None
    manager = context.metadata.get("run_manager")
    explicit_repository = context.metadata.get("session_repository")
    repository = explicit_repository or getattr(manager, "repository", None)
    if manager is None and repository is None:
        return None
    verifier = getattr(manager, "verify_artifact_record", None)
    list_runs = getattr(repository, "list_runs", None)
    list_artifacts = getattr(repository, "list_artifacts", None)
    if not callable(list_runs) or not callable(list_artifacts) or not callable(verifier):
        return {
            "source": "sqlite_manifest",
            "available": False,
            "artifacts": [],
        }
    runs = [
        run
        for run in list_runs(session_id=context.session_id, kind=kind)
        if run.get("status") in {"succeeded", "recovered"}
        and run.get("scheme_index") == scheme_index
    ]
    runs.sort(
        key=lambda run: (
            run.get("finished_at") or run.get("updated_at") or run.get("created_at") or "",
            int(run.get("design_version") or 0),
            int(run.get("attempt") or 1),
            str(run.get("run_id") or ""),
        ),
        reverse=True,
    )
    for run in runs:
        published: list[dict[str, Any]] = []
        for artifact in list_artifacts(run_id=run["run_id"]):
            if artifact.get("role") != "result" or artifact.get("status") not in {
                "ready",
                "published",
                "available",
            }:
                continue
            try:
                verifier(artifact)
            except (OSError, TypeError, ValueError):
                continue
            artifact_id = str(artifact["artifact_id"])
            published.append(
                {
                    "artifact_id": artifact_id,
                    "url": f"/api/artifacts/{artifact_id}",
                    "kind": artifact.get("kind"),
                    "name": artifact.get("name"),
                    "is_directory": bool(artifact.get("is_directory")),
                }
            )
        if published:
            return {
                "source": "sqlite_manifest",
                "available": True,
                "run_id": run["run_id"],
                "design_task_id": run.get("design_task_id"),
                "design_version": run.get("design_version"),
                "attempt": run.get("attempt"),
                "run_status": run.get("status"),
                "artifacts": published,
            }
    return {
        "source": "sqlite_manifest",
        "available": False,
        "artifacts": [],
    }


def get_latest_csv_file() -> Optional[str]:
    """
    获取最新的CSV文件路径

    通过文件名中的时间戳识别最新的设计任务CSV文件

    Returns:
        最新CSV文件的完整路径，如果没有则返回None
    """
    candidates = []
    for csv_dir in VersionedPaths.get_csv_read_dirs():
        if not os.path.isdir(csv_dir):
            continue
        candidates.extend(
            os.path.join(csv_dir, filename)
            for filename in os.listdir(csv_dir)
            if filename.startswith("design_") and filename.endswith(".csv")
        )
    if not candidates:
        return None

    # 时间戳在文件名中，所以文件名字典序等价于任务时间顺序；同名时
    # get_csv_read_dirs 的新目录候选先出现。
    candidates.sort(key=lambda path: os.path.basename(path), reverse=True)
    return candidates[0]


def detect_scheme_cfd_status(scheme_index: int, task_timestamp: str = None) -> Dict[str, any]:
    """
    检测指定方案的CFD相关文件状态

    用于仿真智能体判断从哪一步开始执行

    Args:
        scheme_index: 方案索引（1-indexed）
        task_timestamp: 任务时间戳（可选，用于查找特定任务的文件）

    Returns:
        {
            "scheme_index": int,
            "has_geomturbo": bool,
            "has_cgns": bool,
            "has_def": bool,
            "has_res": bool,
            "has_flowfield": bool,
            "geomturbo_path": str or None,
            "cgns_path": str or None,
            "def_path": str or None,
            "res_path": str or None,
            "flowfield_dir": str or None,
            "latest_task_dir": str or None,
            "ready_for": List[str],  # 可以直接开始的任务
            "completed_steps": List[str]  # 已完成的步骤
        }
    """
    result = {
        "scheme_index": scheme_index,
        "has_geomturbo": False,
        "has_cgns": False,
        "has_def": False,
        "has_res": False,
        "has_flowfield": False,
        "geomturbo_path": None,
        "cgns_path": None,
        "def_path": None,
        "res_path": None,
        "flowfield_dir": None,
        "latest_task_dir": None,
        "ready_for": [],
        "completed_steps": [],
    }

    # 1. 检查 geomTurbo 文件
    # 文件命名格式: {task_timestamp}_scheme{index}.geomTurbo
    for geomturbo_dir in VersionedPaths.get_geomturbo_read_dirs():
        if not os.path.isdir(geomturbo_dir):
            continue
        for f in os.listdir(geomturbo_dir):
            if f.endswith(".geomTurbo") and f"scheme{scheme_index}" in f:
                # 如果指定了 task_timestamp，需要匹配文件名前缀
                if task_timestamp:
                    expected_prefix = f"{task_timestamp}_scheme{scheme_index}"
                    if not f.startswith(expected_prefix):
                        continue  # 不是当前任务的文件，跳过
                result["has_geomturbo"] = True
                result["geomturbo_path"] = os.path.join(geomturbo_dir, f)
                result["completed_steps"].append("geometry")
                break
        if result["has_geomturbo"]:
            break

    # 2. 检查 CFD 结果目录
    task_paths = []
    for cfd_results_dir in VersionedPaths.get_cfd_read_dirs():
        if os.path.isdir(cfd_results_dir):
            task_paths.extend(
                os.path.join(cfd_results_dir, name)
                for name in os.listdir(cfd_results_dir)
                if name.startswith("task_") and os.path.isdir(os.path.join(cfd_results_dir, name))
            )
    task_paths.sort(key=lambda path: os.path.basename(path), reverse=True)

    if task_timestamp:
        target_dir = f"task_{task_timestamp}"
        task_paths = [path for path in task_paths if os.path.basename(path) == target_dir]

    for task_path in task_paths:
        result["latest_task_dir"] = task_path

        # 检查网格文件 (.cgns)
        mesh_dir = os.path.join(task_path, "mesh")
        if os.path.exists(mesh_dir):
            for f in os.listdir(mesh_dir):
                if f.endswith(".cgns") and f"scheme{scheme_index}" in f:
                    result["has_cgns"] = True
                    result["cgns_path"] = os.path.join(mesh_dir, f)
                    if "mesh_pre" not in result["completed_steps"]:
                        result["completed_steps"].append("mesh_pre")
                    break

        # 检查求解文件 (.def, .res)
        solve_dir = os.path.join(task_path, "solve")
        if os.path.exists(solve_dir):
            for f in os.listdir(solve_dir):
                if f"scheme{scheme_index}" in f:
                    if f.endswith(".def"):
                        result["has_def"] = True
                        result["def_path"] = os.path.join(solve_dir, f)
                    elif f.endswith(".res"):
                        result["has_res"] = True
                        result["res_path"] = os.path.join(solve_dir, f)
                        if "solve" not in result["completed_steps"]:
                            result["completed_steps"].append("solve")

        # 检查后处理文件 (flow_field目录)
        post_dir = os.path.join(task_path, "post", f"scheme{scheme_index}", "flow_field")
        if os.path.exists(post_dir):
            flow_files = [f for f in os.listdir(post_dir) if f.endswith("_flow.csv")]
            if flow_files:
                result["has_flowfield"] = True
                result["flowfield_dir"] = post_dir
                if "post" not in result["completed_steps"]:
                    result["completed_steps"].append("post")

        # 找到有效文件就停止搜索
        if any([result["has_cgns"], result["has_def"], result["has_res"], result["has_flowfield"]]):
            break

    # 3. 判断可以直接开始的任务
    if result["has_flowfield"]:
        result["ready_for"] = ["cfd_visualization"]  # 可以直接可视化
    elif result["has_res"]:
        result["ready_for"] = ["post", "cfd_visualization"]  # 可以后处理或完整可视化
    elif result["has_def"]:
        result["ready_for"] = ["solve", "post", "cfd_visualization"]  # 可以求解
    elif result["has_cgns"]:
        result["ready_for"] = [
            "mesh_pre",
            "solve",
            "post",
            "cfd_visualization",
        ]  # 可以继续前处理（CFX-Pre）
    elif result["has_geomturbo"]:
        result["ready_for"] = ["mesh_pre", "solve", "post", "cfd_visualization"]  # 可以完整前处理
    else:
        result["ready_for"] = [
            "geometry",
            "mesh_pre",
            "solve",
            "post",
            "cfd_visualization",
        ]  # 需要从头开始

    return result


# ================== 结构强度分析文件状态检测 ==================


def detect_scheme_structural_status(
    scheme_index: int, task_timestamp: str = None
) -> Dict[str, any]:
    """
    检测指定方案的结构强度分析相关文件状态

    用于仿真智能体判断从哪一步开始执行结构强度分析

    Args:
        scheme_index: 方案索引（1-indexed）
        task_timestamp: 任务时间戳（可选，用于查找特定任务的文件）

    Returns:
        {
            "scheme_index": int,
            "has_geomturbo": bool,
            "has_plt_files": bool,
            "has_stress_result": bool,
            "geomturbo_path": str or None,
            "structural_dir": str or None,
            "plt_files": List[str],
            "stress_result_file": str or None,
            "latest_task_dir": str or None,
            "ready_for": List[str],
            "completed_steps": List[str]
        }
    """
    result = {
        "scheme_index": scheme_index,
        "has_geomturbo": False,
        "has_plt_files": False,
        "has_stress_result": False,
        "geomturbo_path": None,
        "structural_dir": None,
        "plt_files": [],
        "stress_result_file": None,
        "latest_task_dir": None,
        "ready_for": [],
        "completed_steps": [],
    }

    # 1. 检查 geomTurbo 文件
    for geomturbo_dir in VersionedPaths.get_geomturbo_read_dirs():
        if not os.path.isdir(geomturbo_dir):
            continue
        for f in os.listdir(geomturbo_dir):
            if f.endswith(".geomTurbo") and f"scheme{scheme_index}" in f:
                if task_timestamp:
                    expected_prefix = f"{task_timestamp}_scheme{scheme_index}"
                    if not f.startswith(expected_prefix):
                        continue
                result["has_geomturbo"] = True
                result["geomturbo_path"] = os.path.join(geomturbo_dir, f)
                result["completed_steps"].append("geometry")
                break
        if result["has_geomturbo"]:
            break

    # 2. 检查结构强度结果目录
    task_paths = []
    for structural_results_dir in VersionedPaths.get_structural_read_dirs():
        if os.path.isdir(structural_results_dir):
            task_paths.extend(
                os.path.join(structural_results_dir, name)
                for name in os.listdir(structural_results_dir)
                if name.startswith("task_")
                and os.path.isdir(os.path.join(structural_results_dir, name))
            )
    task_paths.sort(key=lambda path: os.path.basename(path), reverse=True)
    if task_timestamp:
        target_dir = f"task_{task_timestamp}"
        task_paths = [path for path in task_paths if os.path.basename(path) == target_dir]

    for task_path in task_paths:
        scheme_dir = os.path.join(task_path, f"scheme{scheme_index}")

        if os.path.exists(scheme_dir):
            result["latest_task_dir"] = task_path
            result["structural_dir"] = scheme_dir

            # 检查 .plt 文件
            plt_files = [
                os.path.join(scheme_dir, f) for f in os.listdir(scheme_dir) if f.endswith(".plt")
            ]
            if plt_files:
                result["has_plt_files"] = True
                result["plt_files"] = plt_files
                if "structural_solve" not in result["completed_steps"]:
                    result["completed_steps"].append("structural_solve")

            # 检查应力结果文件
            stress_file = os.path.join(scheme_dir, "应力计算结果.dat")
            if os.path.exists(stress_file):
                result["has_stress_result"] = True
                result["stress_result_file"] = stress_file

            # 找到有效文件就停止搜索
            if result["has_plt_files"]:
                break

    # 3. 判断可以直接开始的任务
    if result["has_plt_files"]:
        result["ready_for"] = ["structural_visualization"]
    elif result["has_geomturbo"]:
        result["ready_for"] = ["structural_solve", "structural_visualization"]
    else:
        result["ready_for"] = ["geometry", "structural_solve", "structural_visualization"]

    return result


def get_all_schemes_status(csv_path: str = None) -> Dict[int, Dict]:
    """
    获取所有方案的CFD文件状态

    Args:
        csv_path: CSV文件路径（可选，用于确定方案数量）

    Returns:
        {
            1: {...},  # 方案1的状态
            2: {...},  # 方案2的状态
            ...
        }
    """
    # 确定方案数量
    if csv_path and os.path.exists(csv_path):
        total_schemes = get_csv_scheme_count(csv_path)
    else:
        # 从geomturbo_files目录推断
        indices = []
        for geomturbo_dir in VersionedPaths.get_geomturbo_read_dirs():
            if not os.path.isdir(geomturbo_dir):
                continue
            for f in os.listdir(geomturbo_dir):
                if not f.endswith(".geomTurbo"):
                    continue
                match = re.search(r"scheme(\d+)", f)
                if match:
                    indices.append(int(match.group(1)))
        total_schemes = max(indices) if indices else 0

    result = {}
    for i in range(1, total_schemes + 1):
        result[i] = detect_scheme_cfd_status(i)

    return result


# ================== 版本化几何生成（新增）==================


def detect_versioned_scheme_status(
    task_id: str, scheme_idx: int, version: int = None
) -> Dict[str, Any]:
    """
    检测指定方案版本的文件状态

    Args:
        task_id: 设计任务ID
        scheme_idx: 方案索引（1-indexed）
        version: 版本号（None表示检查所有版本，返回最新的）

    Returns:
        {
            "task_id": str,
            "scheme_idx": int,
            "current_version": int,
            "has_csv": bool,
            "has_geomturbo": bool,
            "has_cfd_result": bool,
            "has_structural_result": bool,
            "csv_path": str or None,
            "geomturbo_path": str or None,
            "cfd_flowfield_dir": str or None,
            "structural_dir": str or None,
            "versions_found": List[int]
        }
    """
    result = {
        "task_id": task_id,
        "scheme_idx": scheme_idx,
        "current_version": 1,
        "has_csv": False,
        "has_geomturbo": False,
        "has_cfd_result": False,
        "has_structural_result": False,
        "csv_path": None,
        "geomturbo_path": None,
        "cfd_flowfield_dir": None,
        "structural_dir": None,
        "versions_found": [],
    }

    # 查找所有版本
    versions_found = set()

    # Read the runtime layout first, then the untouched legacy layout.
    nested_pattern = re.compile(rf"scheme{scheme_idx}_v(\d+)")
    flat_pattern = re.compile(rf"{re.escape(task_id)}_scheme{scheme_idx}_v(\d+)\.geomTurbo")
    for geomturbo_dir in VersionedPaths.get_geomturbo_read_dirs():
        if not os.path.isdir(geomturbo_dir):
            continue
        task_dir = os.path.join(geomturbo_dir, task_id)
        if os.path.isdir(task_dir):
            for name in os.listdir(task_dir):
                match = nested_pattern.fullmatch(name)
                if match:
                    versions_found.add(int(match.group(1)))
        for name in os.listdir(geomturbo_dir):
            match = flat_pattern.fullmatch(name)
            if match:
                versions_found.add(int(match.group(1)))

    csv_pattern = re.compile(rf"scheme{scheme_idx}_v(\d+)\.csv")
    for csv_base_dir in VersionedPaths.get_csv_read_dirs():
        csv_task_dir = os.path.join(csv_base_dir, task_id)
        if not os.path.isdir(csv_task_dir):
            continue
        for name in os.listdir(csv_task_dir):
            match = csv_pattern.fullmatch(name)
            if match:
                versions_found.add(int(match.group(1)))

    result["versions_found"] = sorted(versions_found)

    # 确定要检查的版本
    if version is None:
        if versions_found:
            version = max(versions_found)
        else:
            version = 1

    result["current_version"] = version

    # 检查各类文件
    csv_path = VersionedPaths.find_existing_versioned_csv_path(task_id, scheme_idx, version)
    if csv_path:
        result["has_csv"] = True
        result["csv_path"] = csv_path

    geomturbo_path = VersionedPaths.find_existing_versioned_geomturbo_path(
        task_id, scheme_idx, version
    )
    if geomturbo_path:
        result["has_geomturbo"] = True
        result["geomturbo_path"] = geomturbo_path

    # 检查CFD结果
    cfd_flowfield = VersionedPaths.find_existing_versioned_cfd_flowfield_dir(
        task_id, scheme_idx, version
    )
    if cfd_flowfield and os.listdir(cfd_flowfield):
        result["has_cfd_result"] = True
        result["cfd_flowfield_dir"] = cfd_flowfield

    # 检查结构强度结果
    structural_dir = VersionedPaths.find_existing_versioned_structural_dir(
        task_id, scheme_idx, version
    )
    if structural_dir:
        plt_files = [f for f in os.listdir(structural_dir) if f.endswith(".plt")]
        if plt_files:
            result["has_structural_result"] = True
            result["structural_dir"] = structural_dir

    return result


def find_latest_result_version(task_id: str, scheme_idx: int, result_type: str) -> Optional[int]:
    """
    查找包含指定类型结果的最新版本号

    用于处理跨版本任务（如"可视化方案1的CFD结果"时，自动找到有CFD结果的版本）

    Args:
        task_id: 设计任务ID
        scheme_idx: 方案索引
        result_type: 结果类型 ("cfd", "structural", "geomturbo")

    Returns:
        最新版本号，如果未找到返回None
    """
    if result_type == "cfd":
        result = VersionedPaths.find_latest_cfd_result(task_id, scheme_idx)
    elif result_type == "structural":
        result = VersionedPaths.find_latest_structural_result(task_id, scheme_idx)
    elif result_type == "geomturbo":
        result = VersionedPaths.find_latest_geomturbo(task_id, scheme_idx)
    else:
        return None

    if result:
        return result[1]  # 返回版本号
    return None


__all__ = [
    "detect_scheme_cfd_status",
    "detect_scheme_structural_status",
    "detect_versioned_scheme_status",
    "find_latest_result_version",
    "get_all_schemes_status",
    "get_latest_csv_file",
    "is_geomturbo_based_on_cfx_seed",
    "latest_manifest_status",
]
