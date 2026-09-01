"""Stable tool contract for complete centrifugal-compressor visualization."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.tooling.contracts import (
    ExecutionCancelled,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)

from .service import visualize_blade

DESCRIPTION = """根据正式 params_22d 生成完整离心压气机 geomTurbo，并输出全周装配
PNG 与 centrifugal-assembly-v1 交互 JSON。范围包括叶轮主/分流叶片、径向/轴向扩压器、
轮毂和半透明机匣；当前几何不包含蜗壳。"""


class BladeVisualizationInput(BaseModel):
    model_config = ConfigDict(title="blade_visualization_tool", extra="forbid")

    params_22d: list[float] = Field(min_length=22, max_length=22)


def build_tool_spec(runtime: Any) -> ToolSpec:
    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladeVisualizationInput.model_validate(payload)
        try:
            result = visualize_blade(
                values.params_22d,
                send_sse=True,
                runtime=runtime,
                context=context,
            )
            status = TaskStatus.SUCCESS if result.get("status") == "success" else TaskStatus.ERROR
            return TaskResult(
                status,
                message=str(result.get("message", result.get("error", ""))),
                data=result,
            )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            message = f"完整离心压气机可视化失败: {exc}"
            return TaskResult(
                TaskStatus.ERROR,
                message=message,
                data={
                    "error": message,
                    "image_path": "",
                    "json_path": "",
                    "status": "failed",
                },
            )

    return ToolSpec(
        name="blade_visualization_tool",
        component="compressor",
        capability="visualization",
        input_model=BladeVisualizationInput,
        handler=handler,
        description=DESCRIPTION,
    )


build_tool = build_tool_spec

__all__ = ["BladeVisualizationInput", "build_tool", "build_tool_spec"]
