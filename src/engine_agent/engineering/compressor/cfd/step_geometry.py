"""Rerunnable CFD geometry materialization step."""

from __future__ import annotations

import datetime
from typing import Any, Dict

from .step_support import _report_progress, step_scope


def _run_geometry_generation(
    csv_path: str,
    scheme_index: int,
    task_timestamp: str = None,
    task_id: str = None,
    version: int = None,
) -> Dict[str, Any]:
    """
    执行几何生成（从CSV生成geomTurbo文件）

    支持版本化路径管理

    Args:
        csv_path: CSV文件路径
        scheme_index: 方案索引（1-indexed）
        task_timestamp: 任务时间戳（兼容旧版）
        task_id: 设计任务ID（版本化路径管理）
        version: 方案版本号（版本化路径管理）

    Returns:
        {
            "status": "success" | "error",
            "geomturbo_path": str,
            "dat_path": str,
            "message": str
        }
    """
    version_str = f" v{version}" if version else ""
    _report_progress("simulation_step", 10, f"开始几何生成（方案{scheme_index}{version_str}）...")

    if task_timestamp is None:
        task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    try:
        from ..geometry.step import generate_geometry_for_schemes

        # 根据是否使用版本化路径调用不同的参数
        if task_id is not None and version is not None:
            result = generate_geometry_for_schemes(
                csv_path, [scheme_index], task_timestamp, task_id=task_id, version=version
            )
        else:
            result = generate_geometry_for_schemes(csv_path, [scheme_index], task_timestamp)

        if result["status"] == "success" and scheme_index in result.get("geomturbo_files", {}):
            _report_progress(
                "simulation_step", 20, f"几何生成完成（方案{scheme_index}{version_str}）"
            )
            return {
                "status": "success",
                "geomturbo_path": result["geomturbo_files"][scheme_index],
                "dat_path": result["dat_files"].get(scheme_index, ""),
                "message": "几何生成成功",
            }
        else:
            return {
                "status": "error",
                "geomturbo_path": None,
                "dat_path": None,
                "message": result.get("message", "几何生成失败"),
            }
    except Exception as e:
        return {
            "status": "error",
            "geomturbo_path": None,
            "dat_path": None,
            "message": f"几何生成异常: {str(e)}",
        }


def run_geometry_generation(
    csv_path: str,
    scheme_index: int,
    task_timestamp: str | None = None,
    task_id: str | None = None,
    version: int | None = None,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    with step_scope(runtime, context):
        return _run_geometry_generation(
            csv_path, scheme_index, task_timestamp, task_id=task_id, version=version
        )


__all__ = ["run_geometry_generation"]
