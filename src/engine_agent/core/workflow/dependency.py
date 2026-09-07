"""计划阶段的依赖判定（纯函数）。

只回答“某阶段的直接依赖是否已在已完成结果中、且状态被该阶段声明的
``DependencyPolicy`` 接受”；是否暂停、是否继续与最终汇总由应用层的
``ExecutionPolicy``（Phase 3）按所选流程策略决定，本模块不写死新优先级。
"""

from __future__ import annotations

from .model import DependencyPolicy, ExecutionPlan, StageOutcome, StageStatus


def dependency_satisfied(
    plan: ExecutionPlan,
    stage_id: str,
    completed: dict[str, StageOutcome],
) -> bool:
    """Return True when every declared dependency of ``stage_id`` is usable."""

    stage = plan.stage_by_id(stage_id)
    for dependency in stage.dependencies:
        outcome = completed.get(dependency)
        if outcome is None:
            return False
        if outcome.status not in stage.dependency_policy.accepted_statuses:
            return False
    return True


def missing_dependencies(
    plan: ExecutionPlan,
    stage_id: str,
    completed: dict[str, StageOutcome],
) -> tuple[str, ...]:
    """Return the declared dependencies that currently block ``stage_id``."""

    stage = plan.stage_by_id(stage_id)
    blocking: list[str] = []
    for dependency in stage.dependencies:
        outcome = completed.get(dependency)
        if outcome is None or outcome.status not in stage.dependency_policy.accepted_statuses:
            blocking.append(dependency)
    return tuple(blocking)


def outcome_status_in_policy(outcome: StageOutcome, policy: DependencyPolicy) -> bool:
    """Return True when ``outcome.status`` is accepted by ``policy``."""

    return outcome.status in policy.accepted_statuses


def default_dependency_policy_for(status: StageStatus) -> DependencyPolicy:
    """Express a single-status acceptance policy without implying a global default."""

    return DependencyPolicy(frozenset({status}))


__all__ = [
    "default_dependency_policy_for",
    "dependency_satisfied",
    "missing_dependencies",
    "outcome_status_in_policy",
]
