"""单部件计划执行用例（PLAN.md Phase 5A，总体独立设计首条调用链）。

用例编排：resolver 解析输入 → 组件执行器（经正式工具调用入口）→
WorkspaceProjector 写回 → observer 事件。不直接操作 Memory、checkpoint
或 Web payload；工具级 checkpoint 由 Phase 3 的正式调用入口负责，
阶段事件由 WorkflowObserver 负责。
"""

from __future__ import annotations

from collections.abc import Mapping
from engine_agent.application.ports.component_executor import (
    ComponentExecutor,
    StageExecutionContext,
    StageInputResolver,
    WorkflowObserver,
)
from engine_agent.application.ports.execution_policy import ExecutionPolicy
from engine_agent.application.workflows.context import PlanExecutionResult
from engine_agent.application.workflows.execute_plan import ExecutePlan
from engine_agent.application.workspaces.projector import WorkspaceProjector
from engine_agent.core.workflow.model import ExecutionPlan, StageOutcome, WorkflowOutcome


class ExecuteComponentPlan:
    def __init__(
        self,
        *,
        executor: ComponentExecutor,
        policy: ExecutionPolicy,
        resolvers: Mapping[str, StageInputResolver] | None = None,
        observers: tuple[WorkflowObserver, ...] = (),
        projector: WorkspaceProjector | None = None,
    ):
        self._runner = ExecutePlan(
            executor=executor,
            policy=policy,
            resolvers=resolvers,
            observers=observers,
            projector=projector,
        )

    def register_resolver(self, resolver_id: str, resolver: StageInputResolver) -> None:
        self._runner.register_resolver(resolver_id, resolver)

    def execute(
        self,
        plan: ExecutionPlan,
        context: StageExecutionContext,
        *,
        completed: Mapping[str, StageOutcome] | WorkflowOutcome | None = None,
    ) -> PlanExecutionResult:
        return self._runner.execute(plan, context, completed=completed)


__all__ = ["ExecuteComponentPlan"]
