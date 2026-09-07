"""core.workflow.model 合同：不可变模型、计划验证与身份校验。"""

from __future__ import annotations

import pytest

from engine_agent.core.workflow.model import (
    Action,
    ComponentId,
    DependencyPolicy,
    ExecutionPlan,
    FailurePolicy,
    StageOutcome,
    StageSpec,
    StageStatus,
    WorkflowOutcome,
)


def _stage(stage_id: str, **overrides) -> StageSpec:
    defaults = dict(
        stage_id=stage_id,
        component=ComponentId.PERFORMANCE,
        action=Action.DESIGN,
        request_text=f"request for {stage_id}",
    )
    defaults.update(overrides)
    return StageSpec(**defaults)


def test_empty_plan_is_expressible_without_a_new_global_success_default():
    plan = ExecutionPlan()
    assert plan.stages == ()
    assert plan.failure_policy is FailurePolicy.STOP_PLAN
    outcome = WorkflowOutcome(plan=plan)
    assert outcome.status is StageStatus.PENDING
    assert outcome.stages == ()


def test_duplicate_stage_ids_are_rejected():
    with pytest.raises(ValueError, match="unique"):
        ExecutionPlan(stages=(_stage("s1"), _stage("s1")))


def test_unknown_dependency_is_rejected():
    with pytest.raises(ValueError, match="unknown dependency"):
        ExecutionPlan(stages=(_stage("s1", dependencies=("missing",)),))


def test_self_dependency_is_rejected():
    with pytest.raises(ValueError, match="depend on itself"):
        ExecutionPlan(stages=(_stage("s1", dependencies=("s1",)),))


def test_forward_dependency_is_rejected_but_backward_is_allowed():
    # 依赖只允许引用前序 stage：s2 依赖 s1（s1 在前）合法。
    plan = ExecutionPlan(stages=(_stage("s1"), _stage("s2", dependencies=("s1",))))
    assert plan.stage_ids == ("s1", "s2")
    # s1 依赖 s2（s2 在后）是前向依赖，必须拒绝。
    with pytest.raises(ValueError, match="later stage"):
        ExecutionPlan(stages=(_stage("s1", dependencies=("s2",)), _stage("s2")))


def test_failure_policy_plan_default_and_stage_override_are_expressible():
    plan = ExecutionPlan(
        stages=(_stage("s1"), _stage("s2", failure_policy=FailurePolicy.CONTINUE_INDEPENDENT)),
        failure_policy=FailurePolicy.STOP_PLAN,
    )
    assert plan.stages[0].failure_policy is None  # 继承计划策略
    assert plan.stages[1].failure_policy is FailurePolicy.CONTINUE_INDEPENDENT


def test_per_stage_partial_dependency_policy_is_expressible():
    accept_partial = DependencyPolicy(frozenset({StageStatus.SUCCESS, StageStatus.PARTIAL}))
    strict = DependencyPolicy(frozenset({StageStatus.SUCCESS}))
    plan = ExecutionPlan(
        stages=(
            _stage("s1"),
            _stage("s2", dependencies=("s1",), dependency_policy=accept_partial),
            _stage("s3", dependencies=("s1",), dependency_policy=strict),
        )
    )
    assert plan.stages[1].dependency_policy.accepted_statuses == frozenset(
        {StageStatus.SUCCESS, StageStatus.PARTIAL}
    )
    assert plan.stages[2].dependency_policy.accepted_statuses == frozenset({StageStatus.SUCCESS})


def test_parameter_and_metadata_mappings_are_not_mutated_from_outside():
    parameters = {"top_k": 3}
    metadata = {"source": "test"}
    stage = _stage("s1", parameters=parameters, metadata=metadata)
    parameters["top_k"] = 99
    metadata["source"] = "mutated"
    assert dict(stage.parameters) == {"top_k": 3}
    assert dict(stage.metadata) == {"source": "test"}
    with pytest.raises(TypeError):
        stage.parameters["top_k"] = 5  # type: ignore[index]


def test_workflow_outcome_validates_stage_identity_against_the_plan():
    plan = ExecutionPlan(stages=(_stage("s1"),))
    matching = StageOutcome(
        stage_id="s1",
        component=ComponentId.PERFORMANCE,
        action=Action.DESIGN,
        status=StageStatus.SUCCESS,
    )
    outcome = WorkflowOutcome(plan=plan, stages=(matching,), status=StageStatus.SUCCESS)
    assert outcome.outcome_by_id("s1") is matching
    assert outcome.outcome_by_id("missing") is None

    mismatched = StageOutcome(
        stage_id="s1",
        component=ComponentId.COMPRESSOR,
        action=Action.DESIGN,
        status=StageStatus.SUCCESS,
    )
    with pytest.raises(ValueError, match="identity mismatch"):
        WorkflowOutcome(plan=plan, stages=(mismatched,))


def test_stage_outcome_preserves_all_seven_tool_statuses_and_skipped():
    statuses = [
        StageStatus.PENDING,
        StageStatus.RUNNING,
        StageStatus.SUCCESS,
        StageStatus.PARTIAL,
        StageStatus.FAILED,
        StageStatus.STOPPED,
        StageStatus.WAITING_FOR_USER,
        StageStatus.SKIPPED,
    ]
    for status in statuses:
        outcome = StageOutcome(
            stage_id="s1",
            component=ComponentId.TURBINE,
            action=Action.SIMULATE,
            status=status,
            message=f"msg {status.value}",
            data={"raw": "kept"},
        )
        assert outcome.status is status
        assert outcome.message == f"msg {status.value}"
        assert dict(outcome.data) == {"raw": "kept"}


def test_stage_outcome_does_not_guess_status_from_data():
    outcome = StageOutcome(
        stage_id="s1",
        component=ComponentId.COMBUSTION,
        action=Action.STATUS,
        status=StageStatus.RUNNING,
        data={"error": "still running"},
    )
    assert outcome.status is StageStatus.RUNNING
