"""Stable tool contract for fast compressor blade visualization."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from engine_agent.tooling.contracts import (
    ExecutionCancelled,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)

from .service import visualize_blade

DESCRIPTION = """根据 21 维参数生成压气机叶片 3D 可视化。

**功能说明**：
- 使用 Tools/blade_visualization.py 的参数化曲面生成器
- 输出 PNG 和供 Three.js 使用的 JSON

参数说明：
21个参数分为3组（叶根/叶中/叶尖），每组7个参数
当使用用户输入参数时，会先通过几何生成模块生成DAT文件

返回值：
包含图像路径和描述信息的字典"""


class BladeVisualizationInput(BaseModel):
    """根据 21 维参数生成压气机叶片 3D 可视化。

    **功能说明**：
    - 使用 Tools/blade_visualization.py 的参数化曲面生成器
    - 输出 PNG 和供 Three.js 使用的 JSON

    参数说明：
    21个参数分为3组（叶根/叶中/叶尖），每组7个参数
    当使用用户输入参数时，会先通过几何生成模块生成DAT文件

    返回值：
    包含图像路径和描述信息的字典
    """

    model_config = ConfigDict(title="blade_visualization_tool")

    root_Angle_in: float = 57
    root_Angle_out: float = -33
    root_Chord: float = 0.17
    root_THmax_CH: float = 15.73
    root_THmaxP: float = 0.76
    root_SWA: float = 0.01
    root_BOWA: float = 0.01
    mid_Angle_in: float = 55
    mid_Angle_out: float = 25
    mid_Chord: float = 0.2
    mid_THmax_CH: float = 6.7
    mid_THmaxP: float = 0.6
    mid_SWA: float = 0.02
    mid_BOWA: float = 0.01
    tip_Angle_in: float = 68
    tip_Angle_out: float = 61
    tip_Chord: float = 0.13
    tip_THmax_CH: float = 6.3
    tip_THmaxP: float = 0.6
    tip_SWA: float = -0.01
    tip_BOWA: float = 0.02


def build_tool_spec(runtime: Any) -> ToolSpec:
    """Build a visualization tool bound to one compressor runtime."""

    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladeVisualizationInput.model_validate(payload)
        try:
            result = visualize_blade(
                **values.model_dump(mode="python"),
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
            message = f"高级可视化失败: {exc}"
            return TaskResult(
                TaskStatus.ERROR,
                message=message,
                data={
                    "error": message,
                    "image_path": "",
                    "description": "3D叶片高级可视化失败",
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
