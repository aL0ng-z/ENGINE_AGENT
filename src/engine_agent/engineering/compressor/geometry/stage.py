"""将几何步骤异常适配为既有结构化结果的 stage。"""

from __future__ import annotations

from engine_agent.tooling.contracts import ExecutionCancelled

from . import step


def preprocess_geometry(
    design_csv_path: str,
    output_folder: str = "",
    *,
    runtime=None,
    context=None,
) -> dict:
    try:
        if runtime is not None or context is not None:
            if runtime is None or context is None:
                raise ValueError("runtime 与 context 必须同时提供")
            with runtime.bind(context):
                context.check_cancelled()
                return step.preprocess_geometry(design_csv_path, output_folder)
        return step.preprocess_geometry(design_csv_path, output_folder)
    except ExecutionCancelled:
        raise
    except Exception as exc:
        return {
            "error": f"几何前处理失败: {exc}",
            "status": "failed",
        }


__all__ = ["preprocess_geometry"]
