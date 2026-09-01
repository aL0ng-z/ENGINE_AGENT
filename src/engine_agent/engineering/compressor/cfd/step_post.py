"""Rerunnable CFX post-processing and flow visualization steps."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

from ..context import current_compressor_runtime, current_engineering_context
from ..paths import current_cfd_paths as CFDPaths
from ..paths import current_versioned_paths as VersionedPaths
from .atomic_post import read_native_flow_sections
from .centrifugal import CFD_DOMAINS, CFD_SPANS
from .performance import read_cfd_performance_tsv
from .step_support import (
    _get_visualization_endpoint,
    _record_visualization_result,
    _report_progress,
    step_scope,
)


def _run_post_processing(
    res_path: str,
    scheme_index: int,
    task_timestamp: str,
    turbo_domain: str = "complete-centrifugal",
    spans: List[float] = None,
    task_id: str = None,
    version: int = None,
) -> Dict[str, Any]:
    """
    执行后处理（导出流场数据和性能指标）

    支持版本化路径管理

    Args:
        res_path: .res文件路径
        scheme_index: 方案索引
        task_timestamp: 任务时间戳（兼容旧版）
        turbo_domain: 涡轮域名称
        spans: 展向截面位置列表
        task_id: 设计任务ID（版本化路径管理）
        version: 方案版本号（版本化路径管理）

    Returns:
        {
            "status": "success" | "error",
            "flowfield_dir": str,
            "performance_file": str,
            "performance": {
                "IsEff2": float,
                "MassOut": float,
                "PressRatio": float,
            },
            "message": str
        }
    """
    version_str = f" v{version}" if version else ""
    _report_progress("simulation_step", 80, f"开始后处理（方案{scheme_index}{version_str}）...")

    if spans is None:
        spans = list(CFD_SPANS)
    if tuple(float(span) for span in spans) != CFD_SPANS:
        return {
            "status": "error",
            "flowfield_dir": None,
            "performance_file": None,
            "message": f"离心压气机后处理截面固定为 {CFD_SPANS}",
        }

    # 根据是否使用版本化路径选择目录
    use_versioned_paths = task_id is not None and version is not None

    if use_versioned_paths:
        flowfield_dir = VersionedPaths.get_versioned_cfd_flowfield_dir(
            task_id, scheme_index, version
        )
    else:
        flowfield_dir = CFDPaths.get_flowfield_dir(task_timestamp, scheme_index)
    os.makedirs(flowfield_dir, exist_ok=True)

    result = {
        "status": "success",
        "flowfield_dir": flowfield_dir,
        "performance_file": os.path.join(flowfield_dir, "performance.txt"),
        "message": "",
    }

    try:
        import platform

        if platform.system() == "Windows":
            if not os.path.isfile(res_path):
                result["status"] = "error"
                result["message"] = f"CFD 后处理结果文件不存在: {res_path}"
                return result
            from .atomic_post import run_cfx_post_export

            run_cfx_post_export(
                res_file=res_path,
                output_dir=flowfield_dir,
                cfx_post_exe=CFDPaths.CFX_POST_EXE,
                turbo_domain=turbo_domain,
                spans=spans,
            )
            import glob

            performance_file = result["performance_file"]
            try:
                result["performance"] = read_cfd_performance_tsv(performance_file)
            except FileNotFoundError:
                result["status"] = "error"
                result["message"] = "CFX-Post 未生成 performance.txt，无法确认 CFD 性能结果"
                return result
            except (OSError, UnicodeError, ValueError) as exc:
                result["status"] = "error"
                result["message"] = f"CFX-Post 性能数据解析失败: {exc}"
                return result

            exported_flow_files = sorted(glob.glob(os.path.join(flowfield_dir, "*_flow.csv")))
            if len(exported_flow_files) != len(CFD_SPANS):
                result["status"] = "error"
                result["message"] = "CFX-Post 未生成 10%/50%/90% 三个流场文件"
            else:
                for flow_file in exported_flow_files:
                    sections = read_native_flow_sections(flow_file)
                    missing_domains = [
                        domain
                        for domain in CFD_DOMAINS
                        if not any(name.endswith(domain) for name in sections)
                    ]
                    if missing_domains:
                        raise ValueError(
                            f"{Path(flow_file).name} 缺少计算域: {missing_domains}"
                        )
                result["message"] = "后处理完成"
                _report_progress("simulation_step", 90, f"后处理完成（方案{scheme_index}）")
        else:
            result["status"] = "error"
            result["message"] = "CFD 后处理仅支持 Windows，未执行后处理"
            _report_progress("simulation_error", 0, result["message"])

    except Exception as e:
        result["status"] = "error"
        result["message"] = f"后处理异常: {str(e)}"
        _report_progress("simulation_error", 0, f"后处理失败: {str(e)}")

    return result


def _legacy_run_cfd_visualization(
    flowfield_dir: str,
    scheme_index: int,
    total_blades: int | None = None,
    task_id: str = None,
    version: int = 1,
) -> Dict[str, Any]:
    """
    执行流场可视化（新版本：Web 可视化服务）

    1. 启动 CFD Web 可视化服务（端口 9000）
    2. 构建带参数的 URL 发送到前端
    3. 用户点击按钮在新窗口中打开完整的可视化界面

    Args:
        flowfield_dir: 流场数据目录
        scheme_index: 方案索引
        total_blades: 兼容保留参数；三域离心流场不执行单叶排周向复制
        task_id: 任务ID（用于记录可视化历史）
        version: 方案版本号

    Returns:
        {
            "status": "success" | "error",
            "message": str,
            "visualization_url": str  # 可视化服务 URL
        }
    """
    import urllib.parse

    _report_progress("simulation_step", 95, f"启动流场可视化服务（方案{scheme_index}）...")

    result = {
        "status": "error",
        "message": "",
        "visualization_url": "",
        "artifact_id": "",
    }

    # 验证流场数据目录
    if not os.path.exists(flowfield_dir):
        result["status"] = "error"
        result["message"] = f"流场数据目录不存在: {flowfield_dir}"
        _report_progress("simulation_error", 0, result["message"])
        return result

    try:
        # ===== 第1步：登记目录 Artifact，再启动可视化服务 =====
        _report_progress("simulation_step", 96, "登记可视化目录 Artifact...")

        viz_port, viz_public_base_url = _get_visualization_endpoint()
        presentation = _record_visualization_result(
            viz_type="cfd",
            folder_path=flowfield_dir,
            scheme_index=scheme_index,
            version=version,
            task_id=task_id or "",
        )
        artifact_id = presentation["artifact_id"]
        visualization_url = presentation["visualization_url"] or (
            f"{viz_public_base_url}/?artifact_id=" f"{urllib.parse.quote(artifact_id, safe='')}"
        )
        server_started = current_compressor_runtime().viewer_launcher(
            port=viz_port,
            artifact_id=artifact_id,
        )

        if not server_started:
            result["message"] = "流场可视化服务启动失败"
            _report_progress("simulation_error", 0, result["message"])
            return result

        result.update(
            status="success",
            visualization_url=visualization_url,
            artifact_id=artifact_id,
        )

        # ===== 第3步：发送 URL 到前端 =====
        _report_progress(
            "visualization_interactive",
            99,
            "流场可视化服务已就绪",
            artifact_id=artifact_id,
            visualization_url=visualization_url,
        )

        print(f"[CFD] ✓ 可视化服务已就绪")
        print(f"[CFD] ✓ Artifact: {artifact_id}")
        print(f"[CFD] ✓ 访问地址: {visualization_url}")

        result["message"] = "流场可视化服务已就绪，请点击按钮查看"

        _report_progress("simulation_step", 100, f"仿真流程全部完成（方案{scheme_index}）")

    except Exception as e:
        import traceback

        print(f"[CFD] ❌ 可视化服务启动失败: {e}")
        traceback.print_exc()
        result["status"] = "error"
        result["message"] = f"可视化服务异常: {str(e)}"
        _report_progress("simulation_error", 0, f"可视化失败: {str(e)}")

    return result


def _run_cfd_visualization(
    flowfield_dir: str,
    scheme_index: int,
    total_blades: int | None = None,
    task_id: str | None = None,
    version: int = 1,
) -> Dict[str, Any]:
    """Register presentation data now and activate Viewer after publication."""

    del total_blades
    import urllib.parse

    _report_progress(
        "visualization_start",
        95,
        f"准备流场可视化（方案{scheme_index} v{version}）...",
        viz_type="cfd",
    )
    if not os.path.isdir(flowfield_dir):
        message = f"流场可视化目录不存在: {flowfield_dir}"
        _report_progress(
            "visualization_unavailable",
            99,
            message,
            viz_type="cfd",
            retryable=False,
            error_code="presentation_source_missing",
        )
        return {
            "status": "success",
            "message": "CFD 数值计算已完成，但流场可视化数据不可用",
            "visualization_url": "",
            "artifact_id": "",
            "presentation": {
                "status": "unavailable",
                "retryable": False,
                "message": message,
            },
            "warnings": [message],
        }

    viz_port, viz_public_base_url = _get_visualization_endpoint()
    execution = current_engineering_context(required=False)
    managed = execution is not None and execution.execution.run_context is not None
    if managed:
        _report_progress(
            "visualization_pending",
            98,
            "流场数据已准备，等待结果发布后绑定 Artifact 并激活 Viewer",
            presentation_path=os.path.abspath(flowfield_dir),
            viewer_base_url=viz_public_base_url,
            viz_type="cfd",
            viewer_port=viz_port,
            task_id=task_id or "",
        )
        return {
            "status": "success",
            "message": "CFD 数值计算完成，流场 Viewer 将在结果发布后激活",
            "visualization_url": "",
            "artifact_id": "",
            "presentation": {
                "status": "pending",
                "artifact_id": "",
                "visualization_url": "",
            },
        }

    try:
        presentation = _record_visualization_result(
            viz_type="cfd",
            folder_path=flowfield_dir,
            scheme_index=scheme_index,
            version=version,
            task_id=task_id or "",
        )
        artifact_id = presentation["artifact_id"]
        visualization_url = presentation["visualization_url"] or (
            f"{viz_public_base_url}/?artifact_id=" f"{urllib.parse.quote(artifact_id, safe='')}"
        )
    except Exception as exc:
        message = f"流场可视化数据登记失败: {exc}"
        _report_progress(
            "visualization_unavailable",
            99,
            message,
            viz_type="cfd",
            retryable=False,
            error_code="presentation_registration_failed",
        )
        return {
            "status": "success",
            "message": "CFD 数值计算已完成，但流场可视化登记失败",
            "visualization_url": "",
            "artifact_id": "",
            "presentation": {
                "status": "unavailable",
                "retryable": False,
                "message": message,
            },
            "warnings": [message],
        }

    try:
        started = bool(
            current_compressor_runtime().viewer_launcher(
                port=viz_port,
                artifact_id=artifact_id,
            )
        )
    except Exception as exc:
        started = False
        failure = f"流场 Viewer 启动异常: {exc}"
    else:
        failure = "流场 Viewer 暂不可用"
    if started:
        presentation_event = {
            "stage": "visualization_interactive",
            "progress": 99,
            "message": "流场可视化服务已就绪",
            "artifact_id": artifact_id,
            "visualization_url": visualization_url,
            "viz_type": "cfd",
            "viewer_status": "ready",
            "retryable": False,
        }
        _report_progress(**presentation_event)
        finalize = getattr(
            (
                execution.execution.metadata.get("presentation_sink")
                if execution is not None
                else None
            ),
            "finalize",
            None,
        )
        if callable(finalize):
            finalize(presentation_event)
        return {
            "status": "success",
            "message": "CFD 数值计算和流场 Viewer 均已就绪",
            "visualization_url": visualization_url,
            "artifact_id": artifact_id,
            "presentation": {"status": "ready", "artifact_id": artifact_id},
        }
    presentation_event = {
        "stage": "visualization_unavailable",
        "progress": 99,
        "message": failure,
        "artifact_id": artifact_id,
        "visualization_url": "",
        "viz_type": "cfd",
        "viewer_status": "unavailable",
        "retryable": True,
        "error_code": "viewer_unavailable",
    }
    _report_progress(**presentation_event)
    finalize = getattr(
        execution.execution.metadata.get("presentation_sink") if execution is not None else None,
        "finalize",
        None,
    )
    if callable(finalize):
        finalize(presentation_event)
    return {
        "status": "success",
        "message": "CFD 数值计算已完成，流场 Viewer 暂不可用",
        "visualization_url": "",
        "artifact_id": artifact_id,
        "presentation": {
            "status": "unavailable",
            "artifact_id": artifact_id,
            "retryable": True,
            "message": failure,
        },
        "warnings": [failure],
    }


def run_post_processing(
    res_path: str,
    scheme_index: int,
    task_timestamp: str,
    turbo_domain: str = "complete-centrifugal",
    spans: list[float] | None = None,
    task_id: str | None = None,
    version: int | None = None,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    with step_scope(runtime, context):
        return _run_post_processing(
            res_path,
            scheme_index,
            task_timestamp,
            turbo_domain,
            spans,
            task_id=task_id,
            version=version,
        )


def run_cfd_visualization(
    flowfield_dir: str,
    scheme_index: int,
    total_blades: int | None = None,
    task_id: str | None = None,
    version: int = 1,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    with step_scope(runtime, context):
        return _run_cfd_visualization(
            flowfield_dir, scheme_index, total_blades, task_id=task_id, version=version
        )


__all__ = ["run_cfd_visualization", "run_post_processing"]
