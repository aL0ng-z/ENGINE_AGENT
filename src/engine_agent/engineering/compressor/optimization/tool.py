"""Stable tool contract for compressor blade optimization."""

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

AlgorithmName = Literal["ga", "de", "pso", "es", "isres", "llm"]
LegacyAlgorithmName = Literal["ga", "de", "pso", "es", "isres", "llm", "all"]

DESCRIPTION = """优化叶片设计参数以提升性能

**功能说明**：
- 支持 pymoo GA/DE/PSO/ES/ISRES 与独立 LLM Opt
- 支持多目标优化：每个指标可独立设置 maximize/minimize/equal
- 支持 soft（默认）与 hard 约束，等值约束默认相对容差均为0.02（2%）
- 自动生成优化曲线图和历史数据文件

参数说明：
- initial_design: 21维初始设计参数列表
- initial_performance: 初始性能字典 {"flow", "efficiency", "pressure_ratio"}
- optimization_config: 优化配置，支持两种格式：
  新格式（推荐）：
    {
        "flow_target": "maximize/minimize/equal",
        "flow_value": 15.0,  # 当 target="equal" 时使用
        "efficiency_target": "maximize/minimize/equal",
        "efficiency_value": 0.9,
        "pressure_ratio_target": "maximize/minimize/equal",
        "pressure_ratio_value": 1.55,
        "constraint_mode": "soft/hard",
        "flow_tolerance": 0.02,
        "efficiency_tolerance": 0.02,
        "pressure_ratio_tolerance": 0.02,
        "flow_penalty_weight": 0.01,
        "efficiency_penalty_weight": 0.01,
        "pressure_ratio_penalty_weight": 0.01
    }
  旧格式（兼容）：
    {
        "primary_objective": "efficiency",
        "target_type": "maximize",
        ...
    }
- max_generations: 最大迭代代数（默认50）
- population_size: 每代种群大小（默认10）
- algorithm: 优化算法选择（默认"ga"）
  - "ga": 遗传算法，稳健通用【默认】
  - "de": 差分进化
  - "pso": 粒子群优化，收敛速度快
  - "es": 进化策略
  - "isres": 改进随机排序进化策略
  - "llm": LLM驱动优化，智能探索搜索空间
  - "all": 运行五种pymoo算法和LLM Opt，自动选择最优结果
- algorithms: 有序算法列表；非空时优先于 algorithm，自动按顺序去重，禁止包含 "all"
- task_id: 任务ID，用于文件命名

返回值：
包含优化后设计、性能对比、改进幅度、优化曲线图路径和历史数据路径的字典"""


class BladeOptimizationInput(BaseModel):
    """优化叶片设计参数以提升性能

    **功能说明**：
    - 支持 pymoo GA/DE/PSO/ES/ISRES 与独立 LLM Opt
    - 支持多目标优化：每个指标可独立设置 maximize/minimize/equal
    - 支持 soft（默认）与 hard 约束，等值约束默认相对容差均为0.02（2%）
    - 自动生成优化曲线图和历史数据文件

    参数说明：
    - initial_design: 21维初始设计参数列表
    - initial_performance: 初始性能字典 {"flow", "efficiency", "pressure_ratio"}
    - optimization_config: 优化配置，支持两种格式：
      新格式（推荐）：
        {
            "flow_target": "maximize/minimize/equal",
            "flow_value": 15.0,  # 当 target="equal" 时使用
            "efficiency_target": "maximize/minimize/equal",
            "efficiency_value": 0.9,
            "pressure_ratio_target": "maximize/minimize/equal",
            "pressure_ratio_value": 1.55,
            "constraint_mode": "soft/hard",
            "flow_tolerance": 0.02,
            "efficiency_tolerance": 0.02,
            "pressure_ratio_tolerance": 0.02,
            "flow_penalty_weight": 0.01,
            "efficiency_penalty_weight": 0.01,
            "pressure_ratio_penalty_weight": 0.01
        }
      旧格式（兼容）：
        {
            "primary_objective": "efficiency",
            "target_type": "maximize",
            ...
        }
    - max_generations: 最大迭代代数（默认50）
    - population_size: 每代种群大小（默认10）
    - algorithm: 优化算法选择（默认"ga"）
      - "ga": 遗传算法，稳健通用【默认】
      - "de": 差分进化
      - "pso": 粒子群优化，收敛速度快
      - "es": 进化策略
      - "isres": 改进随机排序进化策略
      - "llm": LLM驱动优化，智能探索搜索空间
      - "all": 运行五种pymoo算法和LLM Opt，自动选择最优结果
    - algorithms: 有序算法列表，非空时优先于 algorithm；禁止包含 "all"
    - task_id: 任务ID，用于文件命名

    返回值：
    包含优化后设计、性能对比、改进幅度、优化曲线图路径和历史数据路径的字典
    """

    model_config = ConfigDict(title="blade_optimization_tool")

    initial_design: list[float]
    initial_performance: dict[str, float]
    optimization_config: dict[str, Any] | None = None
    max_generations: int = 50
    population_size: int = 10
    algorithm: LegacyAlgorithmName = "ga"
    algorithms: list[AlgorithmName] | None = Field(default=None, max_length=6)
    task_id: str | None = None


def build_tool_spec(runtime: Any) -> ToolSpec:
    """Build an optimization tool bound to one compressor runtime."""

    def handler(payload: BaseModel, context: ExecutionContext) -> TaskResult:
        values = BladeOptimizationInput.model_validate(payload)
        try:
            token_reporter = context.metadata.get("optimization_token_reporter")
            result = blade_optimization(
                initial_design=values.initial_design,
                initial_performance=values.initial_performance,
                optimization_config=values.optimization_config,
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
            result_status = str(result.get("status", "")).strip().lower()
            if result_status == "partial" and result.get("success", False):
                result = {**result, "publish_partial": True}
                status = TaskStatus.PARTIAL
            else:
                status = TaskStatus.SUCCESS if result.get("success", False) else TaskStatus.ERROR
            return TaskResult(
                status,
                message=str(result.get("message", result.get("error", ""))),
                data=result,
            )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            message = f"优化失败: {exc}"
            return TaskResult(
                TaskStatus.ERROR,
                message=message,
                data={"success": False, "error": message, "message": "叶片优化过程中出错"},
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
    "LegacyAlgorithmName",
    "BladeOptimizationInput",
    "build_tool",
    "build_tool_spec",
]
