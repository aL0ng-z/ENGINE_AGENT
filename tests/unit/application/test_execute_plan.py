"""ExecutePlan 合同：顺序执行、策略决策、恢复与身份校验（fake executor）。"""

from __future__ import annotations

from typing import Any, Mapping

import pytest

from engine_agent.application.workflows.execute_plan import ExecutePlan
from engine_agent.compatibility.legacy_execution_policy import LegacyExecutionPolicy
from engine_agent.core.workflow.model import (
    Action,
    ComponentId,
    DependencyPolicy,
    ExecutionPlan,
    FailurePolicy,
    StageOutcome,
    StageSpec,
    StageStatus,
)

COMPONENT = ComponentId.PERFORMANCE
ACTION = Action.DESIGN


def _stage(stage_id: str, **overrides) -> StageSpec:
    defaults = dict(
        stage_id=stage_id,
        component=COMPONENT,
        action=ACTION,
        request_text=f"request {stage_id}",
    )
    defaults.update(overrides)
    return StageSpec(**defaults)


class _Scope:
    session_id = "session-plan"
    turn_id = "turn-plan"
    execution_id = "task_20260724_plan"
    language = "zh"
    planning_mode = "deep"
    full_access_mode = False
    workspace_snapshot: Mapping[str, Any] = {}


class _Context:
    def __init__(self, completed: dict[str, StageOutcome] | None = None):
        self.scope = _Scope()
        self.completed: dict[str, StageOutcome] = dict(completed or {})

    @property
    def component_workspace(self) -> Mapping[str, Any]:
        return {}


class _FakeExecutor:
    """按脚本返回结果；记录每个阶段的 payload 供断言。"""

    def __init__(self, results: dict[str, StageOutcome]):
        self.results = results
        self.calls: list[tuple[str, Mapping[str, Any]]] = []

    def execute(self, stage: StageSpec, context: Any, payload: Mapping[str, Any]) -> StageOutcome:
        del context
        self.calls.append((stage.stage_id, dict(payload)))
        return self.results[stage.stage_id]


class _RecordingObserver:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[tuple[str, StageStatus]] = []

    def stage_started(self, stage: StageSpec, context: Any) -> None:
        self.started.append(stage.stage_id)

    def stage_finished(self, stage: StageSpec, outcome: StageOutcome, context: Any) -> None:
        self.finished.append((stage.stage_id, outcome.status))


def _outcome(stage_id: str, status: StageStatus) -> StageOutcome:
    return StageOutcome(
        stage_id=stage_id,
        component=COMPONENT,
        action=ACTION,
        status=status,
    )


def test_sequential_success_executes_every_stage_with_observer_events():
    plan = ExecutionPlan(stages=(_stage("s1"), _stage("s2"), _stage("s3")))
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.SUCCESS),
            "s2": _outcome("s2", StageStatus.SUCCESS),
            "s3": _outcome("s3", StageStatus.SUCCESS),
        }
    )
    observer = _RecordingObserver()
    runner = ExecutePlan(
        executor=executor,
        policy=LegacyExecutionPolicy(),
        observers=(observer,),
    )
    outcome = runner.execute(plan, _Context()).outcome
    assert [stage_id for stage_id, _ in executor.calls] == ["s1", "s2", "s3"]
    assert observer.started == ["s1", "s2", "s3"]
    assert [status for _, status in observer.finished] == [
        StageStatus.SUCCESS,
        StageStatus.SUCCESS,
        StageStatus.SUCCESS,
    ]
    assert outcome.status is StageStatus.SUCCESS


def test_failure_policy_stop_plan_halts_remaining_stages():
    plan = ExecutionPlan(stages=(_stage("s1"), _stage("s2"), _stage("s3")))
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.FAILED),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    outcome = runner.execute(plan, _Context()).outcome
    assert [stage_id for stage_id, _ in executor.calls] == ["s1"]
    assert outcome.status is StageStatus.FAILED


def test_stage_level_continue_independent_runs_remaining_stages():
    plan = ExecutionPlan(
        stages=(
            _stage("s1", failure_policy=FailurePolicy.CONTINUE_INDEPENDENT),
            _stage("s2"),
        )
    )
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.FAILED),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    outcome = runner.execute(plan, _Context()).outcome
    assert [stage_id for stage_id, _ in executor.calls] == ["s1", "s2"]
    # 汇总仍按策略：任一 failed → failed（真实状态不被兼容汇总掩盖）。
    assert outcome.status is StageStatus.FAILED


def test_waiting_for_user_pauses_without_dispatching_later_tools():
    plan = ExecutionPlan(stages=(_stage("s1"), _stage("s2")))
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.WAITING_FOR_USER),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    outcome = runner.execute(plan, _Context()).outcome
    assert [stage_id for stage_id, _ in executor.calls] == ["s1"]
    assert outcome.status is StageStatus.WAITING_FOR_USER


def test_status_query_running_and_pending_do_not_pause_the_plan():
    plan = ExecutionPlan(stages=(_stage("s1"), _stage("s2")))
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.RUNNING),
            "s2": _outcome("s2", StageStatus.PENDING),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    outcome = runner.execute(plan, _Context()).outcome
    assert [stage_id for stage_id, _ in executor.calls] == ["s1", "s2"]


def test_dependency_not_accepted_produces_explicit_skipped():
    strict = DependencyPolicy(frozenset({StageStatus.SUCCESS}))
    plan = ExecutionPlan(
        stages=(
            _stage("s1"),
            _stage("s2", dependencies=("s1",), dependency_policy=strict),
        )
    )
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.PARTIAL),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    observer = _RecordingObserver()
    runner = ExecutePlan(
        executor=executor,
        policy=LegacyExecutionPolicy(),
        observers=(observer,),
    )
    outcome = runner.execute(plan, _Context()).outcome
    # partial 不被 strict 策略接受 → s2 显式 skipped，不调用工具。
    assert [stage_id for stage_id, _ in executor.calls] == ["s1"]
    assert outcome.outcome_by_id("s2").status is StageStatus.SKIPPED
    assert observer.started == ["s1"]  # skipped 只有 finished 事件
    assert ("s2", StageStatus.SKIPPED) in observer.finished


def test_partial_dependency_accepted_by_policy_executes_downstream():
    accept_partial = DependencyPolicy(frozenset({StageStatus.SUCCESS, StageStatus.PARTIAL}))
    plan = ExecutionPlan(
        stages=(
            _stage("s1"),
            _stage("s2", dependencies=("s1",), dependency_policy=accept_partial),
        )
    )
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.PARTIAL),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    outcome = runner.execute(plan, _Context()).outcome
    assert [stage_id for stage_id, _ in executor.calls] == ["s1", "s2"]
    assert outcome.status is StageStatus.PARTIAL  # partial 阶段影响汇总


def test_completed_results_are_restored_without_replaying_tools():
    plan = ExecutionPlan(stages=(_stage("s1"), _stage("s2")))
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.SUCCESS),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    restored = {"s1": _outcome("s1", StageStatus.SUCCESS)}
    outcome = runner.execute(plan, _Context(), completed=restored).outcome
    # 恢复：s1 不重放，只有 s2 调用工具。
    assert [stage_id for stage_id, _ in executor.calls] == ["s2"]
    assert outcome.outcome_by_id("s1").status is StageStatus.SUCCESS


def test_resolver_registry_supplies_stage_payload():
    class _Resolver:
        def resolve(self, stage: StageSpec, context: Any) -> Mapping[str, Any]:
            return {"from": "resolver", "stage": stage.stage_id}

    plan = ExecutionPlan(
        stages=(
            _stage("s1", input_resolver_id="design-resolver"),
            _stage("s2", parameters={"from": "declared"}),
        )
    )
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.SUCCESS),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    runner.register_resolver("design-resolver", _Resolver())
    runner.execute(plan, _Context())
    assert dict(executor.calls[0][1]) == {"from": "resolver", "stage": "s1"}
    assert dict(executor.calls[1][1]) == {"from": "declared"}


def test_executor_identity_mismatch_is_rejected():
    plan = ExecutionPlan(stages=(_stage("s1"),))

    class _Mismatched:
        def execute(self, stage, context, payload):
            return StageOutcome(
                stage_id="other",
                component=ComponentId.COMPRESSOR,
                action=Action.DESIGN,
                status=StageStatus.SUCCESS,
            )

    runner = ExecutePlan(executor=_Mismatched(), policy=LegacyExecutionPolicy())
    with pytest.raises(ValueError, match="mismatched outcome identity"):
        runner.execute(plan, _Context())


def test_empty_plan_summarizes_as_pending_without_dispatching_tools():
    executor = _FakeExecutor({})
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    outcome = runner.execute(ExecutionPlan(), _Context()).outcome
    assert executor.calls == []
    assert outcome.status is StageStatus.PENDING


def test_skipped_stage_keeps_success_summary_semantics():
    plan = ExecutionPlan(stages=(_stage("s1"), _stage("s2")))
    executor = _FakeExecutor(
        {
            "s1": _outcome("s1", StageStatus.SUCCESS),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        }
    )
    runner = ExecutePlan(executor=executor, policy=LegacyExecutionPolicy())
    # s1 失败但 s2 无依赖且 stage 覆盖 continue → s2 执行；
    # 直接验证 skipped 与 success 混合的汇总：
    outcome = runner.execute(
        ExecutionPlan(stages=(_stage("s1"), _stage("s2"))),
        _Context(),
        completed={
            "s1": _outcome("s1", StageStatus.SKIPPED),
            "s2": _outcome("s2", StageStatus.SUCCESS),
        },
    ).outcome
    assert outcome.status is StageStatus.SUCCESS  # skipped 按成功汇总（整机语义）
