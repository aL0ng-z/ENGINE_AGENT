"""燃烧室组件的入站适配器：Pydantic 输入模型与 ToolSpec。

从 ``component.py`` 原样下移五个输入模型；ToolSpec 由 ``build_tool_specs`` 构建，
handler 经参数注入（避免入站适配器反向导入应用层）。
"""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from engine_agent.engineering.combustion.common import GEOMETRY_ID_SET
from engine_agent.engineering.combustion.domain.flow_contract import COMPONENT_ID
from engine_agent.engineering.combustion.runtime import CombustionRuntime
from engine_agent.tooling.contracts import ToolSpec


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CombustionDesignInput(_StrictInput):
    efficiency_target: float = Field(default=0.98, gt=0.0, le=1.0)
    pressure_loss_target_pct: float = Field(default=5.0, ge=0.0)
    temperature_rise_target_k: float = Field(default=900.0, gt=0.0)
    air_mass_flow_kg_s: float = Field(default=0.17, gt=0.0)
    candidate_count: int = Field(default=1, ge=1, le=10)
    seed: int | None = Field(default=None, ge=0)


class CombustionVisualizationInput(_StrictInput):
    geometry_id: str
    scheme_index: int = Field(default=1, ge=1, le=10)

    @field_validator("geometry_id")
    @classmethod
    def _known_geometry(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in GEOMETRY_ID_SET:
            raise ValueError("geometry_id must be scheme_01 through scheme_10")
        return normalized


class CombustionSimulationInput(CombustionVisualizationInput):
    air_mass_flow_kg_s: float = Field(default=0.17, gt=0.0)
    fuel_mass_flow_kg_s: float = Field(default=0.0032, gt=0.0)
    operating_pressure_pa: float = Field(default=183559.0, gt=0.0)
    fuel_temperature_k: float = Field(default=700.0, gt=0.0)
    air_temperature_k: float = Field(default=424.0, gt=0.0)
    fuel_lower_heating_value_j_kg: float = Field(default=43_200_000.0, gt=0.0)
    iterations: int = Field(default=10, ge=1, le=10000)
    cores: int = Field(default=24, ge=1, le=256)


class CombustionRunInput(_StrictInput):
    run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")


def build_tool_specs(
    runtime: CombustionRuntime,
    *,
    design_handler: Callable[..., Any],
    geometry_handler: Callable[..., Any],
    visualization_handler: Callable[..., Any],
    simulation_handler: Callable[..., Any],
    preflight_handler: Callable[..., Any],
    stop_handler: Callable[..., Any],
    status_handler: Callable[..., Any],
) -> tuple[ToolSpec, ...]:
    """构建燃烧室组件的五个正式工具合同。"""

    return (
        ToolSpec(
            "combustion_design_tool",
            COMPONENT_ID,
            "design",
            CombustionDesignInput,
            lambda payload, context: design_handler(payload, context, runtime),
            "依据目标从现有燃烧室几何库选型；不是参数化生成或代理性能评估。",
        ),
        ToolSpec(
            "combustion_geometry_tool",
            COMPONENT_ID,
            "geometry",
            CombustionVisualizationInput,
            lambda payload, context: geometry_handler(payload, context, runtime),
            "导出所选几何库方案的现有STEP文件为Artifact；不生成新几何，不启动求解。",
        ),
        ToolSpec(
            "combustion_visualization_tool",
            COMPONENT_ID,
            "visualization",
            CombustionVisualizationInput,
            lambda payload, context: visualization_handler(payload, context, runtime),
            "读取所选库方案已有STEP并绘制完整燃烧室环形预览；不生成几何、不启动求解。",
        ),
        ToolSpec(
            "combustion_simulation_tool",
            COMPONENT_ID,
            "simulation",
            CombustionSimulationInput,
            lambda payload, context: simulation_handler(payload, context, runtime),
            "使用固定设计点网格执行 Fluent 21.2 仿真和后处理。",
        ),
        ToolSpec(
            "combustion_solve_stop_tool",
            COMPONENT_ID,
            "simulation",
            CombustionRunInput,
            lambda payload, context: stop_handler(payload, context, runtime),
            "停止指定燃烧室 Fluent 任务。",
        ),
        ToolSpec(
            "combustion_status_check_tool",
            COMPONENT_ID,
            "simulation",
            CombustionRunInput,
            lambda payload, context: status_handler(payload, context, runtime),
            "查询已有燃烧室 Fluent 任务状态；不代表环境预检，环境检查请用combustion_preflight_tool。",
        ),
        ToolSpec(
            "combustion_preflight_tool",
            COMPONENT_ID,
            "simulation",
            CombustionSimulationInput,
            lambda payload, context: preflight_handler(payload, context, runtime),
            "只读检查Fluent程序文件、固定Case/Data、Journal、库几何和1/5扇区输入；不创建Run、不启动程序；许可证与周期网格标未验证。",
        ),
    )
