"""仅消费已发布 CFD 结果的 B2B 工具；绝不启动 CFD 求解。"""

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.tooling.contracts import ExecutionCancelled, TaskResult, TaskStatus, ToolSpec


class B2BInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")
    variable_keys: list[str] = Field(min_length=1)
    spans: list[float] = Field(min_length=1)


def build_tool_spec(runtime):
    from ..application.services import CompressorServices

    def handler(payload, context):
        try:
            data = CompressorServices(runtime).render_b2b_contour(
                context,
                task_id=None,
                scheme_index=1,
                version=1,
                source_run_id=payload.source_run_id,
                variable_keys=payload.variable_keys,
                spans=payload.spans,
            )
            return TaskResult(TaskStatus.SUCCESS, message=data.get("message", ""), data=data)
        except ExecutionCancelled:
            raise
        except Exception as exc:
            return TaskResult(
                TaskStatus.ERROR,
                message=str(exc),
                data={"error": str(exc), "solver_started": False},
            )

    return ToolSpec(
        "compressor_b2b_tool",
        "compressor",
        "visualization",
        B2BInput,
        handler,
        "从当前会话指定已完成CFD运行读取结果并绘制B2B云图；缺少结果返回错误，不启动求解。",
    )
