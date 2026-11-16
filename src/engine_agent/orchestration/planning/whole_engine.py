"""整机计划编译与执行选项解析（PLAN.md Phase 6A/6B，从 component_expert 原样下移）。

包含：stage 顺序/动作映射/条件过滤/task 投影（6A）与整机运行的有界控制
参数解析（6B）。不改变正则、默认值或返回键名。
"""

from __future__ import annotations

import re
from typing import Any

from engine_agent.orchestration.parsing.common import negates
from engine_agent.orchestration.parsing.quantities import (
    requested_overall_candidate_count,
)
from engine_agent.orchestration.planning.solver_request import (
    requested_optimization_generations,
    requested_optimization_population,
    requested_optimization_tolerance,
    requested_solver_cores,
    requested_solver_iterations,
)


def whole_engine_execution_options(text: str, *, overall_candidate_count_default: int = 10) -> dict[str, Any]:
    """Extract bounded execution controls for the canonical whole-engine run."""

    requested_overall_count = requested_overall_candidate_count(text)
    overall_candidate_count = requested_overall_count or overall_candidate_count_default
    requests_multi_component_design = bool(
        re.search(
            r"(?:压气机|压缩机|燃烧室|燃烧器|涡轮|透平).{0,24}多方案|"
            r"多方案.{0,24}(?:压气机|压缩机|燃烧室|燃烧器|涡轮|透平)|"
            r"component.{0,16}(?:multiple|several).{0,16}(?:schemes?|designs?)",
            text,
            re.IGNORECASE,
        )
    )
    component_candidate_count = (
        min(requested_overall_count or 3, 10) if requests_multi_component_design else 1
    )
    requested_cores = requested_solver_cores(text, default=0)
    requested_iterations = requested_solver_iterations(text, default=0)
    normalized = text.casefold()
    optimization_tolerance = requested_optimization_tolerance(text)
    optimization_enabled = optimization_tolerance is not None or bool(
        re.search(r"优化|optimization|optimise|optimize", normalized, re.IGNORECASE)
        and not negates(normalized, r"优化|optimization|optimise|optimize")
    )
    structural_pattern = r"结构(?:强度)?|强度|structure|structural|strength"
    structural_enabled = bool(
        re.search(structural_pattern, normalized, re.IGNORECASE)
    ) and not negates(normalized, structural_pattern)
    weak_coupling_enabled = bool(
        re.search(r"弱耦合|weak[ -]?coupling", normalized, re.IGNORECASE)
    ) and not negates(
        normalized,
        r"弱耦合|weak[ -]?coupling",
    )
    characteristic_enabled = (
        weak_coupling_enabled
        or bool(re.search(r"特性线|特性图|characteristic(?: line| map)?", normalized))
        and not negates(
            normalized,
            r"特性线|特性图|characteristic(?: line| map)?",
        )
    )
    return {
        "overall_candidate_count": min(max(overall_candidate_count, 1), 100),
        "component_candidate_count": component_candidate_count,
        "requested_cores": requested_cores or None,
        "requested_iterations": requested_iterations or None,
        "optimization_enabled": optimization_enabled,
        "optimization_tolerance": optimization_tolerance or 0.03,
        "optimization_population_size": requested_optimization_population(text),
        "optimization_generations": requested_optimization_generations(text),
        "structural_enabled": structural_enabled,
        "characteristic_enabled": characteristic_enabled,
        "weak_coupling_enabled": weak_coupling_enabled,
    }


__all__ = [
    "WHOLE_ENGINE_STAGE_ACTIONS",
    "WHOLE_ENGINE_STAGE_ORDER",
    "filter_stage_order",
    "legacy_task_projection",
    "stage_component",
    "whole_engine_execution_options",
    "whole_engine_plan_projection",
]


# ---------------------------------------------------------------------------
# 计划编译（Phase 6A）
# ---------------------------------------------------------------------------

from collections.abc import Mapping  # noqa: E402

WHOLE_ENGINE_STAGE_ORDER: tuple[str, ...] = (
    "overall.design",
    "compressor.design",
    "compressor.evaluation",
    "compressor.optimization",
    "compressor.optimized_evaluation",
    "compressor.visualization",
    "compressor.cfd",
    "compressor.characteristic",
    "compressor.structural",
    "combustion.design",
    "combustion.visualization",
    "combustion.cfd",
    "turbine.design",
    "turbine.evaluation",
    "turbine.optimization",
    "turbine.optimized_evaluation",
    "turbine.visualization",
    "turbine.pipeline",
    "turbine.characteristic",
    "turbine.structural",
    "overall.weak_coupling",
    "overall.visualization",
    "overall.summary",
)

WHOLE_ENGINE_STAGE_ACTIONS: Mapping[str, str] = {
    "overall.design": "design",
    "compressor.design": "design",
    "compressor.evaluation": "evaluate",
    "compressor.optimization": "optimize",
    "compressor.optimized_evaluation": "evaluate",
    "compressor.visualization": "visualize",
    "compressor.cfd": "simulate",
    "compressor.characteristic": "characteristic",
    "compressor.structural": "structural",
    "combustion.design": "design",
    "combustion.visualization": "visualize",
    "combustion.cfd": "simulate",
    "turbine.design": "design",
    "turbine.evaluation": "evaluate",
    "turbine.optimization": "optimize",
    "turbine.optimized_evaluation": "evaluate",
    "turbine.visualization": "visualize",
    "turbine.pipeline": "simulate",
    "turbine.characteristic": "characteristic",
    "turbine.structural": "structural",
    "overall.weak_coupling": "weak_coupling",
    "overall.visualization": "visualize",
    "overall.summary": "report",
}

_STAGE_COMPONENT_PREFIXES = {
    "overall": "performance",
    "compressor": "compressor",
    "combustion": "combustion",
    "turbine": "turbine",
}


def stage_component(stage_id: str) -> str:
    prefix = stage_id.split(".", 1)[0]
    return _STAGE_COMPONENT_PREFIXES.get(prefix, prefix)


def filter_stage_order(
    *,
    structural_enabled: bool,
    characteristic_enabled: bool,
    weak_coupling_enabled: bool,
    optimization_enabled: bool,
) -> list[str]:
    """原样提取旧 ``_run_whole_engine_pipeline`` 的阶段过滤规则。"""

    return [
        stage
        for stage in WHOLE_ENGINE_STAGE_ORDER
        if (structural_enabled or not stage.endswith(".structural"))
        and (characteristic_enabled or not stage.endswith(".characteristic"))
        and (weak_coupling_enabled or stage != "overall.weak_coupling")
        and (
            optimization_enabled
            or stage
            not in {
                "compressor.optimization",
                "compressor.optimized_evaluation",
                "turbine.optimization",
                "turbine.optimized_evaluation",
            }
        )
    ]


def legacy_task_projection(
    stage_order: list[str] | tuple[str, ...] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(stage_task_ids, task_subtypes)`` identical to the legacy pipeline."""

    from engine_agent.orchestration.domain.task_plan import normalized_component_tasks

    order = list(stage_order or WHOLE_ENGINE_STAGE_ORDER)
    stage_actions = [WHOLE_ENGINE_STAGE_ACTIONS[stage] for stage in order]
    stage_task_ids_list, task_subtypes, _ = normalized_component_tasks(stage_actions)
    stage_task_ids = dict(zip(order, stage_task_ids_list, strict=True))
    return stage_task_ids, task_subtypes


def whole_engine_plan_projection(
    *,
    stage_order: list[str] | tuple[str, ...] | None = None,
    solver_policy: Mapping[str, Any] | None = None,
    target: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """整机计划的声明式投影（无副作用）。"""

    order = list(stage_order or WHOLE_ENGINE_STAGE_ORDER)
    stage_task_ids, task_subtypes = legacy_task_projection(order)
    return {
        "pipeline_version": "whole-engine-pipeline-v1",
        "stage_order": list(order),
        "stage_task_ids": stage_task_ids,
        "task_subtypes": task_subtypes,
        "target": dict(target or {}),
        "solver_policy": dict(solver_policy or {}),
    }
