"""通用计划执行器（PLAN.md Phase 3 第一版）。

顺序执行 ``ExecutionPlan``：显式 resolver 注册与动态输入解析、按所选策略
检查依赖与逐 stage partial 可用性、计划级 failure policy 及 stage 覆盖、
observer 事件、outcome 身份校验；支持接收/返回已完成结果与游标（waiting
恢复），不自动重放工具。不直接操作 Memory、checkpoint 或 Web payload；
工具级 checkpoint 由 Phase 3 的正式调用入口负责。

本阶段只用 fake executor 验证；真实组件执行经
:class:`~engine_agent.tooling.adapters.component_executor.RegistryComponentExecutor`
在 Phase 5 接入。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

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

    __slots__ = ("_executor", "_policy", "_resolvers", "_observers")

    def __init__(
        self,
        *,
        executor: ComponentExecutor,
        policy: ExecutionPolicy,
        resolvers: Mapping[str, StageInputResolver] | None = None,
        observers: tuple[WorkflowObserver, ...] = (),
    ) -> None:
        self._executor = executor
        self._policy = policy
        self._resolvers = dict(resolvers or {})
        self._observers = tuple(observers)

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
            return dict(stage.parameters)
        payload = resolver.resolve(stage, context)
        return dict(payload)

    def execute(
        self,
        plan: ExecutionPlan,
        context: StageExecutionContext,
        *,
        completed: dict[str, StageOutcome] | None = None,
    ) -> WorkflowOutcome:
        """执行计划；``completed`` 为既有 waiting 恢复的已完成结果（不重放）。"""

        results: dict[str, StageOutcome] = dict(completed or {})
        for stage in plan.stages:
            if stage.stage_id in results:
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
                    observer.stage_finished(stage, skipped, context)
                continue
            for observer in self._observers:
                observer.stage_started(stage, context)
            payload = self._resolve_payload(stage, context)
            outcome = self._executor.execute(stage, context, payload)  # type: ignore[call-arg]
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
            for observer in self._observers:
                observer.stage_finished(stage, outcome, context)
            if self._policy.should_pause_for_user(outcome):
                break
            if outcome.status is StageStatus.FAILED:
                failure = self._policy.after_stage_failure(plan, outcome)
                if not failure.should_continue:
                    break
        status = self._policy.summarize_outcome(plan, results)
        return WorkflowOutcome(plan=plan, stages=tuple(results.values()), status=status)


__all__ = ["ExecutePlan"]
