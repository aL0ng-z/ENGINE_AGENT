"""Stable tool contract for centrifugal 22D optimization."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.tooling.contracts import (
    ExecutionCancelled,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)

from .service import blade_optimization
from .publication import publish_optimization_versions
from .config import OptimizationConfig

AlgorithmName = Literal["ga", "de", "pso", "es", "isres", "llm"]
AlgorithmSelection = Literal["ga", "de", "pso", "es", "isres", "llm", "all"]

DESCRIPTION = """在正式 22 维离心参数边界内使用 GA、DE、PSO、ES、ISRES
或 LLM 优化。initial_performance 仅描述起点性能，不能传递优化目标。
optimization_config 使用 MassOut_value、PressRatio_value 等平铺字段；效率默认最大化，
流量/压比默认保持目标值。总体候选引用可补齐缺省目标，显式配置优先，不接受 target_performance 嵌套键。"""


class BladeOptimizationInput(BaseModel):
    model_config = ConfigDict(title="blade_optimization_tool", extra="forbid")

    params_22d: list[float]
    initial_performance: dict[str, float] | None = None
    optimization_config: OptimizationConfig | None = None
    max_generations: int = Field(default=50, ge=1)
    population_size: int = Field(default=10, ge=2)
    algorithm: AlgorithmSelection = "ga"
    algorithms: list[AlgorithmName] | None = Field(default=None, max_length=6)
    design_task_id: str | None = None
    scheme_index: int = Field(default=1, ge=1)
    design_version: int = Field(default=1, ge=1)
    task_id: str | None = None


def build_tool_spec(runtime: Any) -> ToolSpec:
    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladeOptimizationInput.model_validate(payload)
        try:
            token_reporter = context.metadata.get("optimization_token_reporter")
            result = blade_optimization(
                initial_design=values.params_22d,
                initial_performance=values.initial_performance,
                optimization_config=(
                    values.optimization_config.model_dump(exclude_unset=True)
                    if values.optimization_config is not None else None
                ),
                max_generations=values.max_generations,
                population_size=values.population_size,
                algorithm=values.algorithm,
                algorithms=values.algorithms,
                task_id=values.task_id or context.task_id,
                verbose=True,
                runtime=runtime,
                context=context,
                token_reporter=token_reporter if callable(token_reporter) else None,
            )
            result = publish_optimization_versions(runtime, context, values, result)
            if result.get("success") and result.get("status") == "partial":
                result = {**result, "publish_partial": True}
                status = TaskStatus.PARTIAL
            else:
                status = TaskStatus.SUCCESS if result.get("success") else TaskStatus.ERROR
            return TaskResult(
                status,
                message=str(result.get("message", result.get("error", ""))),
                data=result,
            )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            message = f"离心压气机优化失败: {exc}"
            return TaskResult(
                TaskStatus.ERROR,
                message=message,
                data={"success": False, "status": "error", "error": message},
            )

    return ToolSpec(
        name="blade_optimization_tool",
        component="compressor",
        capability="optimization",
        input_model=BladeOptimizationInput,
        handler=handler,
        description=DESCRIPTION,
    )


build_tool = build_tool_spec

__all__ = [
    "AlgorithmName",
    "AlgorithmSelection",
    "BladeOptimizationInput",
    "build_tool",
    "build_tool_spec",
]
