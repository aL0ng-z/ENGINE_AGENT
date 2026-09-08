"""涡轮组件的入站适配器：Pydantic 输入模型与 ToolSpec。

从 ``component.py`` 原样下移九个输入模型；ToolSpec 由 ``build_tool_specs`` 构建，
handler 经参数注入（避免入站适配器反向导入应用层）。
"""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from engine_agent.engineering.turbine.design.contracts import validate_performance_target
from engine_agent.engineering.turbine.design.parameter_space import coerce_parameter_matrix
from engine_agent.engineering.turbine.domain.identity import COMPONENT_ID
from engine_agent.engineering.turbine.runtime import TurbineRuntime
from engine_agent.tooling.contracts import ToolSpec


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TurbineTargetInput(_StrictInput):
    mass_flow_kg_s: float = Field(default=0.8628, gt=0.0)
    expansion_ratio: float = Field(default=2.073, gt=1.0)
    isentropic_efficiency: float = Field(default=0.8743, gt=0.0, le=1.0)
    seed: int = Field(default=42, ge=0)

    def target(self) -> dict[str, float]:
        return validate_performance_target(
            self.mass_flow_kg_s,
            self.expansion_ratio,
            self.isentropic_efficiency,
        )


class TurbineDesignInput(TurbineTargetInput):
    candidate_count: int = Field(default=10, ge=1, le=100)
    batch_size: int = Field(default=200, ge=1, le=10_000)
    sampling_steps: int = Field(default=200, ge=1, le=10_000)


class TurbineParamsInput(_StrictInput):
    params_66d: list[float] = Field(min_length=66, max_length=66)

    @field_validator("params_66d")
    @classmethod
    def _validate_contract(cls, value: list[float]) -> list[float]:
        normalized, _ = coerce_parameter_matrix(value)
        return normalized[0].astype(float).tolist()


class TurbineOptimizationInput(TurbineTargetInput, TurbineParamsInput):
    algorithm: str = "pso"
    population_size: int = Field(default=40, ge=4, le=1000)
    generations: int = Field(default=30, ge=1, le=1000)
    relative_error_tolerance: float = Field(default=0.03, gt=0.0, le=1.0)


class TurbineGeometryInput(TurbineTargetInput, TurbineParamsInput):
    scheme_index: int = Field(default=1, ge=1, le=100)


class TurbineSimulationInput(TurbineTargetInput):
    params_66d: list[float] | None = None
    run_optimization: bool = False
    optimization_algorithm: str = "pso"
    optimization_population_size: int = Field(default=40, ge=4, le=1000)
    optimization_generations: int = Field(default=30, ge=1, le=1000)
    cores: int = Field(default=40, ge=1, le=256)
    maximum_iterations: int = Field(default=30, ge=1, le=10000)
    inlet_total_temperature_k: float | None = Field(default=None, gt=0.0)
    inlet_total_pressure_pa: float | None = Field(default=None, gt=0.0)
    outlet_static_pressure_pa: float | None = Field(default=None, gt=0.0)
    rotation_speed_rpm: float | None = Field(default=None, gt=0.0)
    reference_map_only: bool = False

    @field_validator("params_66d")
    @classmethod
    def _validate_optional_contract(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        normalized, _ = coerce_parameter_matrix(value)
        return normalized[0].astype(float).tolist()


class TurbineRunInput(_StrictInput):
    run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")


class TurbineStructuralInput(TurbineRunInput):
    rotation_speed_rpm: float | None = Field(default=None, gt=0.0)


def build_tool_specs(
    runtime: TurbineRuntime,
    *,
    design_handler: Callable[..., Any],
    evaluation_handler: Callable[..., Any],
    optimization_handler: Callable[..., Any],
    geometry_handler: Callable[..., Any],
    simulation_handler: Callable[..., Any],
    stop_handler: Callable[..., Any],
    status_handler: Callable[..., Any],
    structural_handler: Callable[..., Any],
) -> tuple[ToolSpec, ...]:
    """构建涡轮组件的十一个正式工具合同。"""

    return (
        ToolSpec(
            "turbine_design_tool",
            COMPONENT_ID,
            "design",
            TurbineDesignInput,
            lambda p, c: design_handler(p, c, runtime),
            "根据流量、膨胀比和等熵效率目标生成涡轮 66 维方案。",
        ),
        ToolSpec(
            "turbine_performance_evaluation_tool",
            COMPONENT_ID,
            "evaluation",
            TurbineParamsInput,
            lambda p, c: evaluation_handler(p, c, runtime),
            "使用涡轮代理模型评估 66 维方案。",
        ),
        ToolSpec(
            "turbine_optimization_tool",
            COMPONENT_ID,
            "optimization",
            TurbineOptimizationInput,
            lambda p, c: optimization_handler(p, c, runtime),
            "优化涡轮 66 维方案。",
        ),
        ToolSpec(
            "turbine_geometry_tool",
            COMPONENT_ID,
            "geometry",
            TurbineGeometryInput,
            lambda p, c: geometry_handler(p, c, runtime, kind="geometry"),
            "生成完整两排涡轮参数化几何。",
        ),
        ToolSpec(
            "turbine_visualization_tool",
            COMPONENT_ID,
            "visualization",
            TurbineGeometryInput,
            lambda p, c: geometry_handler(p, c, runtime, kind="visualization"),
            "生成完整两排涡轮全周几何可视化。",
        ),
        ToolSpec(
            "turbine_simulation_tool",
            COMPONENT_ID,
            "simulation",
            TurbineSimulationInput,
            lambda p, c: simulation_handler(p, c, runtime, run_characteristic=False),
            "使用 NUMECA 17.1 与 CFX 21.2 执行涡轮设计点仿真。",
        ),
        ToolSpec(
            "turbine_characteristic_line_tool",
            COMPONENT_ID,
            "simulation",
            TurbineSimulationInput,
            lambda p, c: simulation_handler(p, c, runtime, run_characteristic=True),
            "执行涡轮多工况特性线仿真。",
        ),
        ToolSpec(
            "turbine_solve_stop_tool",
            COMPONENT_ID,
            "simulation",
            TurbineRunInput,
            lambda p, c: stop_handler(p, c, runtime),
            "停止指定涡轮 CFX 求解。",
        ),
        ToolSpec(
            "turbine_status_check_tool",
            COMPONENT_ID,
            "simulation",
            TurbineRunInput,
            lambda p, c: status_handler(p, c, runtime),
            "查询涡轮任务状态。",
        ),
        ToolSpec(
            "turbine_structural_simulation_tool",
            COMPONENT_ID,
            "structural",
            TurbineStructuralInput,
            lambda p, c: structural_handler(p, c, runtime),
            "对涡轮转子执行热—离心结构计算。",
        ),
        ToolSpec(
            "turbine_structural_status_check_tool",
            COMPONENT_ID,
            "structural",
            TurbineRunInput,
            lambda p, c: status_handler(p, c, runtime),
            "查询涡轮结构任务状态。",
        ),
    )
