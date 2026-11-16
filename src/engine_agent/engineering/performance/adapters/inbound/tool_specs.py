"""总体性能组件的入站适配器：Pydantic 输入模型与 ToolSpec。

从 ``component.py`` 原样下移四个 ``_StrictInput`` 输入模型；ToolSpec 由
``build_tool_specs`` 构建，handler 经参数注入（避免入站适配器反向导入应用层）。
"""

from __future__ import annotations

from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.engineering.performance.domain.target import (
    COMPONENT_ID,
    PIPELINE_VERSION,
)
from engine_agent.engineering.performance.runtime import PerformanceRuntime
from engine_agent.tooling.contracts import ToolSpec


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OverallDesignInput(_StrictInput):
    altitude_m: float = Field(default=10000.0, ge=8000.0, le=12000.0)
    mach: float = Field(default=0.8, ge=0.64, le=0.96)
    fuel_type: Literal["RP3"] = "RP3"
    target_thrust_n: float = Field(
        default=413.10980797848873,
        ge=176.51290893554688,
        le=557.0430908203125,
    )
    compressor_inlet_actual_mass_flow_kg_s: float = Field(
        default=0.88,
        ge=0.4739595651626587,
        le=0.8857882022857666,
    )
    candidate_count: int = Field(default=10, ge=1, le=100)
    top_k: int = Field(default=5, ge=1, le=20)
    batch_size: int = Field(default=200, ge=1, le=10_000)
    sampling_steps: int = Field(default=200, ge=1, le=10_000)
    seed: int = Field(default=20260830, ge=0)
    device: str | None = None


class OverallVisualizationInput(_StrictInput):
    title: str = Field(default="航空发动机总体方案", min_length=1, max_length=80)
    overall_run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")
    overall_scheme_index: int = Field(ge=1)
    compressor_json_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    combustion_json_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    turbine_json_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    compressor_image_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    combustion_image_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    turbine_image_artifact_id: str = Field(pattern=r"^a_[0-9a-f]{16}$")
    component_provenance: dict[str, Any]


class OverallWeakCouplingInput(_StrictInput):
    overall_run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")
    candidate_id: int = Field(ge=1)
    altitude_m: float = Field(default=10000.0, ge=0.0, le=30000.0)
    mach: float = Field(default=0.8, ge=0.0, le=3.0)
    shaft_speed_rpm: float = Field(default=61000.0, gt=0.0)
    control_steps: int = Field(default=5, ge=0, le=100)


class OverallPipelineSummaryInput(_StrictInput):
    pipeline_version: Literal["whole-engine-pipeline-v1"] = PIPELINE_VERSION
    pipeline_status: Literal["success", "partial", "failed"]
    overall_run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")
    target: dict[str, Any]
    target_bridge: dict[str, Any]
    component_runs: dict[str, list[str]]
    component_statuses: dict[str, str]
    component_performance: dict[str, dict[str, Any]]
    overall_candidates: list[dict[str, Any]] = Field(default_factory=list)
    selected_overall_design: dict[str, Any] = Field(default_factory=dict)
    component_designs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    component_evaluations: dict[str, dict[str, Any]] = Field(default_factory=dict)
    component_artifacts: dict[str, dict[str, str]] = Field(default_factory=dict)
    solver_policy: dict[str, Any]
    characteristic_executed: bool = False
    characteristic_results: dict[str, dict[str, Any]] = Field(default_factory=dict)
    weak_coupling_executed: bool = False
    weak_coupling: dict[str, Any] = Field(default_factory=dict)


def build_tool_specs(
    runtime: PerformanceRuntime,
    *,
    design_handler: Callable[..., Any],
    visualization_handler: Callable[..., Any],
    weak_coupling_handler: Callable[..., Any],
    pipeline_summary_handler: Callable[..., Any],
) -> tuple[ToolSpec, ...]:
    """构建总体性能组件的四个正式工具合同。"""

    return (
        ToolSpec(
            name="overall_design_tool",
            component=COMPONENT_ID,
            capability="design",
            input_model=OverallDesignInput,
            handler=lambda payload, context: design_handler(payload, context, runtime),
            description=(
                "根据高度、马赫数、RP3燃料、目标推力和压气机进口实际流量生成并评估"
                "总体方案；燃烧室出口总温由模型生成。"
            ),
        ),
        ToolSpec(
            name="overall_visualization_tool",
            component=COMPONENT_ID,
            capability="visualization",
            input_model=OverallVisualizationInput,
            handler=lambda payload, context: visualization_handler(payload, context, runtime),
            description="在工作区装配并展示压气机、燃烧室和涡轮整机三维几何。",
        ),
        ToolSpec(
            name="overall_weak_coupling_tool",
            component=COMPONENT_ID,
            capability="simulation",
            input_model=OverallWeakCouplingInput,
            handler=lambda payload, context: weak_coupling_handler(payload, context, runtime),
            description=(
                "对已有总体候选，按指定高度altitude_m、马赫数mach、转速shaft_speed_rpm"
                "执行0D非设计点弱耦合计算；使用已有压气机、涡轮特性，不启动商业求解器。"
            ),
        ),
        ToolSpec(
            name="overall_pipeline_summary_tool",
            component=COMPONENT_ID,
            capability="simulation",
            input_model=OverallPipelineSummaryInput,
            handler=lambda payload, context: pipeline_summary_handler(payload, context, runtime),
            description="发布总体到各部件的整机验收摘要。",
        ),
    )
