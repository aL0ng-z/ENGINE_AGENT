"""Stable tool contract for centrifugal performance evaluation."""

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

from ..tool_support import payload_to_task_result
from .service import blade_performance_evaluation

DESCRIPTION = """使用离心压气机 22-token ViT 对一批 params_22d 进行评估，
直接返回 IsEff2、MassOut 和 PressRatio，不接受旧轴流参数契约。"""


class BladePerformanceEvaluationInput(BaseModel):
    model_config = ConfigDict(title="blade_performance_evaluation_tool", extra="forbid")

    params_22d: list[list[float]] = Field(min_length=1)


def build_tool_spec(runtime: Any) -> ToolSpec:
    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladePerformanceEvaluationInput.model_validate(payload)
        try:
            result = blade_performance_evaluation(
                values.params_22d,
                runtime=runtime,
                context=context,
            )
            return payload_to_task_result(result)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            message = f"离心性能评估失败: {exc}"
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
