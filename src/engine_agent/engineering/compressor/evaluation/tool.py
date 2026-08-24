"""Stable tool contract for compressor performance evaluation."""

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

from ..tool_support import payload_to_task_result
from .service import blade_performance_evaluation

DESCRIPTION = """根据21维设计参数评估叶片气动性能

**修改说明**：
- 这是对原有blade_performance_evaluation函数的包装器
- 原有函数逻辑完全保留，位于Tools/blade_performance_evaluation.py
- 仅添加@tool装饰器使其兼容LangChain

**为什么这样做**：
- 原函数包含ViT性能预测模型，是核心功能模块
- 不应修改经过训练和验证的模型推理代码
- 保持与现有系统的完全兼容性

参数说明：
- design_params: 二维列表 (b, 21)，每个子列表是一个设计的21维参数
  包括：叶根/叶中/叶尖的进出口角、弦长、厚度等参数

返回值：
包含预测的流量、效率、压比的字典"""


class BladePerformanceEvaluationInput(BaseModel):
    """根据21维设计参数评估叶片气动性能

    **修改说明**：
    - 这是对原有blade_performance_evaluation函数的包装器
    - 原有函数逻辑完全保留，位于Tools/blade_performance_evaluation.py
    - 仅添加@tool装饰器使其兼容LangChain

    **为什么这样做**：
    - 原函数包含ViT性能预测模型，是核心功能模块
    - 不应修改经过训练和验证的模型推理代码
    - 保持与现有系统的完全兼容性

    参数说明：
    - design_params: 二维列表 (b, 21)，每个子列表是一个设计的21维参数
      包括：叶根/叶中/叶尖的进出口角、弦长、厚度等参数

    返回值：
    包含预测的流量、效率、压比的字典
    """

    model_config = ConfigDict(title="blade_performance_evaluation_tool")

    design_params: list[list[float]]


def build_tool_spec(runtime: Any) -> ToolSpec:
    """Build an evaluation tool bound to one compressor runtime."""

    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladePerformanceEvaluationInput.model_validate(payload)
        try:
            result = blade_performance_evaluation(
                values.design_params,
                runtime=runtime,
                context=context,
            )
            return payload_to_task_result(result)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            message = f"性能评估失败: {exc}"
            return TaskResult(
                TaskStatus.ERROR,
                message=message,
                data={"error": message, "status": "failed"},
            )

    return ToolSpec(
        name="blade_performance_evaluation_tool",
        component="compressor",
        capability="evaluation",
        input_model=BladePerformanceEvaluationInput,
        handler=handler,
        description=DESCRIPTION,
    )


build_tool = build_tool_spec

__all__ = ["BladePerformanceEvaluationInput", "build_tool", "build_tool_spec"]
