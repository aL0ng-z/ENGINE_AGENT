"""只展示已有压气机几何的正式工具合同。"""

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.tooling.contracts import ExecutionCancelled, TaskResult, TaskStatus, ToolSpec

from .service import visualize_existing_geometry


class BladeVisualizationInput(BaseModel):
    model_config = ConfigDict(title="blade_visualization_tool", extra="forbid")
    geometry_reference: str = Field(
        min_length=1, description="已生成/导入的geomTurbo Artifact引用或明确现有文件路径"
    )


def build_tool_spec(runtime):
    def handler(payload, context):
        try:
            result = visualize_existing_geometry(
                payload.geometry_reference, runtime=runtime, context=context
            )
            return TaskResult(TaskStatus.SUCCESS, message=result["message"], data=result)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            return TaskResult(
                TaskStatus.ERROR, message=f"几何展示失败：{exc}", data={"error": str(exc)}
            )

    return ToolSpec(
        "blade_visualization_tool",
        "compressor",
        "visualization",
        BladeVisualizationInput,
        handler,
        "读取已有geomTurbo并绘制二维真实叶型、子午面、全周三维PNG及交互JSON；不生成几何、不改变参数、不求解。",
    )


build_tool = build_tool_spec
__all__ = ["BladeVisualizationInput", "build_tool", "build_tool_spec"]
