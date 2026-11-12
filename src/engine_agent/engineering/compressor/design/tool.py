"""Stable tool contract for centrifugal compressor design."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.platform.design_identity import design_task_id_for_execution
from engine_agent.tooling.contracts import (
    ExecutionCancelled,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)

from .service import blade_design

DESCRIPTION = """根据 IsEff2、MassOut、PressRatio 目标，使用 FM-CFG 生成并由 ViT
评估排序离心压气机 22 维设计。工具名称保持不变，但不接受旧轴流字段或参数契约。"""


class BladeDesignInput(BaseModel):
    model_config = ConfigDict(title="blade_design_tool", extra="forbid")

    IsEff2: float = Field(gt=0, le=1)
    MassOut: float = Field(gt=0)
    PressRatio: float = Field(gt=0)
    top_k: int = Field(default=1, ge=1, le=20)
    batch_size: int = Field(default=200, ge=1, le=10_000)
    timesteps: int = Field(default=200, ge=1, le=5_000)
    design_task_id: str | None = None
    random_seed: int | None = None


def build_tool_spec(runtime: Any) -> ToolSpec:
    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladeDesignInput.model_validate(payload)
        try:
            settings = context.metadata.get("settings")
            configured = settings is not None
            top_k = (
                values.top_k
                if "top_k" in values.model_fields_set or not configured
                else settings.design_top_k
            )
            batch_size = (
                values.batch_size
                if "batch_size" in values.model_fields_set or not configured
                else settings.design_batch_size
            )
            timesteps = (
                values.timesteps
                if "timesteps" in values.model_fields_set or not configured
                else settings.design_timesteps
            )
            batch_size = max(batch_size, top_k)
            task_id = (
                context.run_context.design_task_id
                if context.run_context is not None
                else values.design_task_id
                or design_task_id_for_execution(
                    context.execution_id, 1, tool_call_id=context.metadata.get("tool_call_id")
                )
            )
            result = blade_design(
                IsEff2=values.IsEff2,
                MassOut=values.MassOut,
                PressRatio=values.PressRatio,
                top_k=top_k,
                batch_size=batch_size,
                timesteps=timesteps,
                design_task_id=task_id,
                random_seed=values.random_seed,
                runtime=runtime,
                context=context,
            )
            result["_config"] = {
                "top_k": top_k,
                "batch_size": batch_size,
                "sampling_steps": timesteps,
            }
            return TaskResult(TaskStatus.SUCCESS, data=result)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            message = f"离心压气机设计失败: {exc}"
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
