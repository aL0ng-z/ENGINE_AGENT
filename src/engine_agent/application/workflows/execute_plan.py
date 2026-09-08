"""通用计划执行器（PLAN.md Phase 3 第一版）。

顺序执行 ``ExecutionPlan``：显式 resolver 注册与动态输入解析、按所选策略
检查依赖与逐 stage partial 可用性、计划级 failure policy 及 stage 覆盖、
observer 事件、outcome 身份校验；支持接收/返回已完成结果与游标（waiting
恢复），不自动重放工具。不直接操作 Memory、checkpoint 或 Web payload；
工具级 checkpoint 由 Phase 3 的正式调用入口负责。

生产组件执行器、压气机专家、跨部件与整机入口均委托本执行机制。
真实组件经请求绑定的正式工具入口调用 registry；当前模块不持有框架 state。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from engine_agent.core.immutable import thaw
from engine_agent.application.workflows.context import (
    ExecutionScopeSnapshot,
    StageContextSnapshot,
    PlanExecutionResult,
)
from engine_agent.application.workspaces.projector import WorkspaceProjector

from engine_agent.application.ports.component_executor import (
    ComponentExecutor,
    StageInputResolver,
    StageExecutionContext,
    WorkflowObserver,
)
from engine_agent.application.ports.execution_policy import ExecutionPolicy
from engine_agent.core.workflow.model import (
    ExecutionPlan,
    FailurePolicy,
    StageOutcome,
    StageSpec,
    StageStatus,
    WorkflowOutcome,
)


class ExecutePlan:
    """按顺序执行一个计划并汇总 ``WorkflowOutcome``。"""

    __slots__ = ("_executor", "_policy", "_resolvers", "_observers", "_projector")

    def __init__(
        self,
        *,
        executor: ComponentExecutor,
        policy: ExecutionPolicy,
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
        """注册显式命名输入解析器（``StageSpec.input_resolver_id`` 引用）。"""

        self._resolvers[resolver_id] = resolver

    def _resolve_payload(
        self,
        stage: StageSpec,
        context: StageExecutionContext,
    ) -> Mapping[str, Any]:
        resolver = self._resolvers.get(stage.input_resolver_id)
        if resolver is None:
            if stage.input_resolver_id != "default":
                raise ValueError(f"unknown input resolver: {stage.input_resolver_id}")
            return thaw(stage.parameters)
        payload = resolver.resolve(stage, context)
        return thaw(payload)

    def execute(
        self,
        plan: ExecutionPlan,
        context: StageExecutionContext,
        *,
        completed: Mapping[str, StageOutcome] | WorkflowOutcome | None = None,
    ) -> PlanExecutionResult:
        """执行计划；``completed`` 为既有 waiting 恢复的已完成结果（不重放）。"""

        if isinstance(completed, WorkflowOutcome):
            if completed.plan != plan:
                raise ValueError("restored plan does not match the current plan")
            completed = {item.stage_id: item for item in completed.stages}
        results: dict[str, StageOutcome] = dict(
            context.completed if completed is None else completed
        )
        for stage_id, outcome in results.items():
            if stage_id not in plan.stage_ids or not isinstance(outcome, StageOutcome):
                raise ValueError(f"unknown restored stage: {stage_id}")
            declared = plan.stage_by_id(stage_id)
            if (outcome.stage_id, outcome.component, outcome.action) != (
                stage_id,
                declared.component,
                declared.action,
            ):
                raise ValueError(f"restored stage identity mismatch: {stage_id}")
        workspaces = thaw(context.scope.workspace_snapshot)

        def snapshot(stage):
            return StageContextSnapshot(
                ExecutionScopeSnapshot.from_scope(context.scope, workspaces),
                results,
                workspaces.get(stage.component.value, {}),
                plan,
            )

        for stage in plan.stages:
            if stage.stage_id in results:
                restored = results[stage.stage_id]
                if self._policy.should_pause_for_user(restored):
                    break
                if (
                    restored.status is StageStatus.FAILED
                    and not self._policy.after_stage_failure(plan, restored).should_continue
                ):
                    break
                continue  # 恢复路径：已完成阶段不重放
            decision = self._policy.stage_is_executable(plan, stage.stage_id, results)
            if not decision.should_execute:
                skipped = StageOutcome(
                    stage_id=stage.stage_id,
                    component=stage.component,
                    action=stage.action,
                    status=StageStatus.SKIPPED,
                    message=decision.reason,
                )
                results[stage.stage_id] = skipped
                for observer in self._observers:
                    observer.stage_finished(stage, skipped, snapshot(stage))
                continue
            current = snapshot(stage)
            for observer in self._observers:
                observer.stage_started(stage, current)
            payload = self._resolve_payload(stage, current)
            outcome = self._executor.execute(stage, current, payload)
            # 身份一致性：executor 必须按 stage 声明返回结果。
            if (
                outcome.stage_id != stage.stage_id
                or outcome.component != stage.component
                or outcome.action != stage.action
            ):
                raise ValueError(
                    f"executor returned mismatched outcome identity: expected "
                    f"({stage.stage_id}, {stage.component}, {stage.action}), got "
                    f"({outcome.stage_id}, {outcome.component}, {outcome.action})"
                )
            results[stage.stage_id] = outcome
            component_state = workspaces.get(stage.component.value, {}).get("component_state", {})
            workspaces, _update = self._projector.apply(
                stage.component.value, component_state, outcome, workspaces
            )
            for observer in self._observers:
                observer.stage_finished(stage, outcome, snapshot(stage))
            if self._policy.should_pause_for_user(outcome):
                break
            if outcome.status is StageStatus.FAILED:
                failure = self._policy.after_stage_failure(plan, outcome)
                if not failure.should_continue:
                    break
        status = self._policy.summarize_outcome(plan, results)
        return PlanExecutionResult(
            WorkflowOutcome(
                plan=plan,
                stages=tuple(results[sid] for sid in plan.stage_ids if sid in results),
                status=status,
            ),
            workspaces,
        )


__all__ = ["ExecutePlan"]
