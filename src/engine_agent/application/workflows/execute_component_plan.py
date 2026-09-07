"""单部件计划执行用例（PLAN.md Phase 5A，总体独立设计首条调用链）。

用例编排：resolver 解析输入 → 组件执行器（经正式工具调用入口）→
WorkspaceProjector 写回 → observer 事件。不直接操作 Memory、checkpoint
或 Web payload；工具级 checkpoint 由 Phase 3 的正式调用入口负责，
阶段事件由 WorkflowObserver 负责。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine_agent.application.ports.component_executor import (
    ComponentExecutor,
    StageExecutionContext,
    StageInputResolver,
    WorkflowObserver,
)
from engine_agent.application.workspaces.model import workspace_snapshot
from engine_agent.application.workspaces.projector import WorkspaceProjector
from engine_agent.core.workflow.model import (
    ExecutionPlan,
    StageOutcome,
    StageSpec,
    StageStatus,
    WorkflowOutcome,
)
from engine_agent.application.workflows.execute_plan import ExecutePlan


class ExecuteComponentPlan:
    """Execute one component plan with workspace projection per stage."""

    __slots__ = ("_executor", "_policy", "_resolvers", "_observers", "_projector")

    def __init__(
        self,
        *,
        executor: ComponentExecutor,
        policy: Any,
        resolvers: Mapping[str, StageInputResolver] | None = None,
        observers: tuple[WorkflowObserver, ...] = (),
        projector: WorkspaceProjector | None = None,
    ) -> None:
        self._executor = executor
        self._policy = policy
        self._resolvers = dict(resolvers or {})
        self._observers = tuple(observers)
        self._projector = projector or WorkspaceProjector()

    def register_resolver(self, resolver_id: str, resolver: StageInputResolver) -> None:
        self._resolvers[resolver_id] = resolver

    def execute(
        self,
        plan: ExecutionPlan,
        context: StageExecutionContext,
    ) -> WorkflowOutcome:
        runner = ExecutePlan(
            executor=self._executor,
            policy=self._policy,
            resolvers=self._resolvers,
            observers=self._observers,
        )
        completed: dict[str, StageOutcome] = dict(context.completed)
        workspaces = dict(context.scope.workspace_snapshot or {})
        component_id = next((stage.component.value for stage in plan.stages), "performance")
        component_state = dict(
            workspace_snapshot(workspaces, component_id).get("component_state") or {}
        )
        outcome = runner.execute(plan, context, completed=completed)
        # 把已完成阶段的结果投影进工作区（旧节点在阶段结束时写回）。
        for stage_outcome in outcome.stages:
            if stage_outcome.status is StageStatus.SKIPPED:
                continue
            workspaces, _update = self._projector.apply(
                component_id,
                component_state,
                stage_outcome,
                workspaces,
            )
            component_state = dict(
                workspace_snapshot(workspaces, component_id).get("component_state") or {}
            )
        return outcome


__all__ = ["ExecuteComponentPlan"]
