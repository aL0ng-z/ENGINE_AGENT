"""Stable tool contract for compressor blade design."""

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

from .service import blade_design
from engine_agent.platform.design_identity import design_task_id_for_execution

DESCRIPTION = """基于目标性能参数生成并排序涡轮叶片几何设计

**功能说明**：
- 扩散模型按 batch_size 生成完整候选集合
- 独立批量性能预测按流量/压比目标偏差排序，效率作为次排序
- 返回排序后的 Top-k 方案，不使用三指标归一化 MSE

参数说明：
- flow_rate (float): 目标流量（kg/s）
- efficiency (float): 目标等熵效率（0-1）
- pressure_ratio (float): 目标压比（>1）
- top_k (int): 返回设计方案数量（默认1）
- batch_size (int): 批量大小（默认50，必须 >= top_k）
- timesteps (int): 扩散步数（默认100，范围10-500）

返回值：
包含21维设计参数（叶根/叶中/叶尖）和预测性能的字典"""


class BladeDesignInput(BaseModel):
    """基于目标性能参数生成并排序涡轮叶片几何设计

    **功能说明**：
    - 扩散模型按 batch_size 生成完整候选集合
    - 独立批量性能预测按流量/压比目标偏差排序，效率作为次排序
    - 返回排序后的 Top-k 方案，不使用三指标归一化 MSE

    参数说明：
    - flow_rate (float): 目标流量（kg/s）
    - efficiency (float): 目标等熵效率（0-1）
    - pressure_ratio (float): 目标压比（>1）
    - top_k (int): 返回设计方案数量（默认1）
    - batch_size (int): 批量大小（默认50，必须 >= top_k）
    - timesteps (int): 扩散步数（默认100，范围10-500）

    返回值：
    包含21维设计参数（叶根/叶中/叶尖）和预测性能的字典
    """

    model_config = ConfigDict(title="blade_design_tool")

    flow_rate: float
    efficiency: float
    pressure_ratio: float
    top_k: int = 1
    batch_size: int = 50
    timesteps: int = 100
    design_task_id: str | None = None


def build_tool_spec(runtime: Any) -> ToolSpec:
    """Build a design tool bound to one compressor runtime."""

    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladeDesignInput.model_validate(payload)
        try:
            settings = context.metadata.get("settings")
            configured_defaults = settings is not None
            top_k = (
                values.top_k
                if "top_k" in values.model_fields_set or not configured_defaults
                else settings.design_top_k
            )
            batch_size = (
                values.batch_size
                if "batch_size" in values.model_fields_set or not configured_defaults
                else settings.design_batch_size
            )
            timesteps = (
                values.timesteps
                if "timesteps" in values.model_fields_set or not configured_defaults
                else settings.design_timesteps
            )
            actual_batch_size = max(batch_size, top_k)
            design_task_id = values.design_task_id or design_task_id_for_execution(
                context.execution_id, 1
            )
            result = blade_design(
                flow_rate=values.flow_rate,
                efficiency=values.efficiency,
                pressure_ratio=values.pressure_ratio,
                top_k=top_k,
                batch_size=actual_batch_size,
                timesteps=timesteps,
                design_task_id=design_task_id,
                device=None,
                runtime=runtime,
                context=context,
            )
            result["_config"] = {
                "top_k": top_k,
                "batch_size": actual_batch_size,
                "timesteps": timesteps,
            }
            return TaskResult(TaskStatus.SUCCESS, data=result)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            message = f"叶片设计失败: {exc}"
            return TaskResult(
                TaskStatus.ERROR,
                message=message,
                data={"error": message, "status": "failed"},
            )

    return ToolSpec(
        name="blade_design_tool",
        component="compressor",
        capability="design",
        input_model=BladeDesignInput,
        handler=handler,
        description=DESCRIPTION,
    )


build_tool = build_tool_spec

__all__ = ["BladeDesignInput", "build_tool", "build_tool_spec"]
