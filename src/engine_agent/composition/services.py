"""服务装配（Phase 3/6）。

由 composition（可导入全部层）把 orchestration 计划编译注入应用用例；
新应用代码不直接导入 ``compatibility`` 或 ``orchestration``。三个工作流
用例复用统一执行和恢复入口，不再注入旧 dispatcher。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from engine_agent.application.ports.execution_policy import ExecutionPolicy
from engine_agent.application.ports.component_executor import (
    ComponentExecutor,
    StageInputResolver,
    WorkflowObserver,
)
from engine_agent.application.workspaces.projector import WorkspaceProjector
from engine_agent.application.workflows.execute_cross_component_plan import (
    ExecuteCrossComponentPlan,
)
from engine_agent.application.workflows.execute_whole_engine_plan import (
    ExecuteWholeEnginePlan,
)
from engine_agent.compatibility.legacy_execution_policy import LegacyExecutionPolicy
from engine_agent.orchestration.domain.task_plan import (
    component_task_contract,
    normalized_component_tasks,
)
from engine_agent.orchestration.planning.cross_component import cross_component_stage_plan


def build_execution_policy() -> ExecutionPolicy:
    """Return the request-scoped legacy-compatible execution policy."""

    return LegacyExecutionPolicy()


def build_cross_component_stage_planner(
    *,
    compressor_plan: Callable[..., Any],
    combustion_plan: Callable[..., Any],
    turbine_plan: Callable[..., Any],
) -> Callable[[str], list[dict[str, Any]]]:
    """Return a stage planner that carries the full legacy task projection.

    每个阶段含 ``component_id``/``action``/``request_text``/``task_id``/
    ``task_type``/``subtype``/``task_subtypes``（整体投影一次）。
    """

    def plan_stages(request_text: str) -> list[dict[str, Any]]:
        stages = cross_component_stage_plan(
            request_text,
            compressor_plan=compressor_plan,
            combustion_plan=combustion_plan,
            turbine_plan=turbine_plan,
        )
        actions = [stage["action"] for stage in stages]
        task_ids, task_subtypes, _ = normalized_component_tasks(actions)
        projected: list[dict[str, Any]] = []
        for stage, task_id in zip(stages, task_ids, strict=True):
            task_type, subtype = component_task_contract(stage["action"])
            projected.append(
                {
                    **stage,
                    "task_id": task_id,
                    "task_type": task_type,
                    "subtype": subtype,
                    "task_subtypes": dict(task_subtypes),
                }
            )
        return projected

    return plan_stages


def build_whole_engine_plan(
    *,
    compressor_default_iterations: int = 30,
    solver_partitions: int = 20,
) -> Callable[..., dict[str, Any]]:
    """Return the whole-engine plan builder bound to orchestration planning."""

    from engine_agent.orchestration.planning.whole_engine import (
        filter_stage_order,
        legacy_task_projection,
        whole_engine_execution_options,
    )

    def build_plan(
        *,
        request_text: str,
        target: Mapping[str, Any],
    ) -> dict[str, Any]:
        options = whole_engine_execution_options(request_text)
        requested_cores = options["requested_cores"]
        requested_iterations = options["requested_iterations"]
        structural_enabled = bool(options["structural_enabled"])
        optimization_enabled = bool(options["optimization_enabled"])
        characteristic_enabled = bool(options["characteristic_enabled"])
        weak_coupling_enabled = bool(options["weak_coupling_enabled"])
        stage_order = filter_stage_order(
            structural_enabled=structural_enabled,
            characteristic_enabled=characteristic_enabled,
            weak_coupling_enabled=weak_coupling_enabled,
            optimization_enabled=optimization_enabled,
        )
        stage_task_ids, stage_task_subtypes = legacy_task_projection(stage_order)
        return {
            "options": options,
            "pipeline": {
                "pipeline_version": "whole-engine-pipeline-v1",
                "stage_order": stage_order,
                "stage_task_ids": stage_task_ids,
                "task_subtypes": dict(stage_task_subtypes),
                "target": dict(target),
                "stages": {},
                "characteristic_executed": False,
                "weak_coupling_executed": False,
                "solver_policy": {
                    "overall_candidate_count": options["overall_candidate_count"],
                    "component_candidate_count": options["component_candidate_count"],
                    "compressor": {
                        "cores": requested_cores or solver_partitions,
                        "maximum_iterations": (
                            requested_iterations or compressor_default_iterations
                        ),
                    },
                    "turbine": {
                        "cores": requested_cores or solver_partitions,
                        "maximum_iterations": requested_iterations or compressor_default_iterations,
                    },
                    "combustion": {
                        "cores": requested_cores or 24,
                        "iterations": requested_iterations or 50,
                    },
                    "conditional_optimization": {
                        "enabled": optimization_enabled,
                        "target_source": "overall_selected_design",
                        "relative_error_tolerance": options["optimization_tolerance"],
                        "population_size": options["optimization_population_size"],
                        "generations": options["optimization_generations"],
                        "compressor_algorithm": "ga",
                        "turbine_algorithm": "pso",
                    },
                    "structural_enabled": structural_enabled,
                    "characteristic_requested": characteristic_enabled,
                    "characteristic_speed_fraction": 1.0,
                    "characteristic_source": "precomputed_cfd_characteristic_map",
                    "weak_coupling_requested": weak_coupling_enabled,
                    "commercial_solver_license_precheck": False,
                    "real_characteristic_line": False,
                },
            },
        }

    return build_plan


def build_cross_component_use_case(
    *,
    executor: ComponentExecutor,
    resolvers: Mapping[str, StageInputResolver] | None = None,
    observers: tuple[WorkflowObserver, ...] = (),
    projector: WorkspaceProjector | None = None,
) -> ExecuteCrossComponentPlan:
    return ExecuteCrossComponentPlan(
        executor=executor,
        policy=build_execution_policy(),
        resolvers=resolvers,
        observers=observers,
        projector=projector,
    )


def build_whole_engine_use_case(
    *,
    executor: ComponentExecutor,
    resolvers: Mapping[str, StageInputResolver] | None = None,
    observers: tuple[WorkflowObserver, ...] = (),
    projector: WorkspaceProjector | None = None,
) -> ExecuteWholeEnginePlan:
    return ExecuteWholeEnginePlan(
        executor=executor,
        policy=build_execution_policy(),
        resolvers=resolvers,
        observers=observers,
        projector=projector,
    )


__all__ = [
    "build_cross_component_stage_planner",
    "build_cross_component_use_case",
    "build_execution_policy",
    "build_whole_engine_plan",
    "build_whole_engine_use_case",
]
