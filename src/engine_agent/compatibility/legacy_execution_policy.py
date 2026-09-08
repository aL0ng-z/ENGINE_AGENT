"""既有流程的状态推断与继续/暂停判断（兼容策略，PLAN.md Phase 3）。

以下函数从 ``agents/component_expert.py`` 的 ``_stage_status`` /
``_component_task_result_phase`` 按原语义提取：旧 payload 投影
（``skipped``/``error``/``status``/``pipeline_status``/``results_usable``/
``publish_partial``）→ 公开 phase。这些是“兼容决策”，观察旧 payload 投影，
但不得修改真实 :class:`~engine_agent.core.workflow.model.StageOutcome.status`。

兼容边界按相同策略保留公开 phase、最终文本、state patch 与控制流；
后续状态修复（PLAN.md 第十一节第 1/3 项）完成前不收敛策略差异。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine_agent.application.ports.execution_policy import (
    ExecutionPolicy,
    FailureDecision,
    StageDecision,
)
from engine_agent.core.workflow.dependency import dependency_satisfied
from engine_agent.core.workflow.model import ExecutionPlan, StageOutcome, StageStatus

_LEGACY_FAILURE_STATUSES = frozenset({"error", "failed", "failure", "cancelled", "stopped"})
_LEGACY_PARTIAL_STATUSES = frozenset({"partial", "not_converged", "completed_with_warnings"})


def legacy_stage_status(result: Mapping[str, Any]) -> str:
    """兼容投影：旧 payload 到公开 success/partial/failed 的原语义。"""

    if result.get("skipped"):
        return "success"
    if result.get("error"):
        return "failed"
    raw_status = str(result.get("status") or result.get("pipeline_status") or "").casefold()
    if raw_status in _LEGACY_FAILURE_STATUSES:
        return "failed"
    if result.get("results_usable") is False:
        return "failed"
    if result.get("publish_partial") or raw_status in _LEGACY_PARTIAL_STATUSES:
        return "partial"
    return "success"


def legacy_task_result_phase(result: Mapping[str, Any]) -> str:
    """兼容投影：旧 payload 到公开 completed/partial/failed phase。"""

    status = legacy_stage_status(result)
    return {"success": "completed", "partial": "partial"}.get(status, "failed")


def legacy_expert_stage_status(state: Mapping[str, Any], tool_statuses=()) -> StageStatus:
    """专家节点保留旧公开控制流；计划内部保留工具的真实终态。"""
    if state.get("waiting_for_user"):
        return StageStatus.WAITING_FOR_USER
    if state.get("error_message"):
        return StageStatus.FAILED
    if tool_statuses:
        value = tool_statuses[-1].value
        return StageStatus.FAILED if value == "error" else StageStatus(value)
    return StageStatus.SUCCESS


class LegacyExecutionPolicy:
    """单部件/通用流程的默认兼容策略（依赖可用性 + 旧汇总规则）。

    - 阶段可执行：按阶段声明的 ``DependencyPolicy`` 判定已完成结果。
    - 暂停：仅 ``WAITING_FOR_USER`` 状态暂停；状态查询返回的 RUNNING/PENDING
      是正常完成的一次查询，不自动等待。
    - 失败后继续：计划级 STOP_PLAN / stage 覆盖 CONTINUE_INDEPENDENT，兼容
      旧整机 skipped 的成功汇总语义保留在 ``summarize_outcome``。
    - 汇总：任一阶段 failed → failed；否则有 partial → partial；skipped 不
      拉低结果（与整机 skipped 按成功处理的既有语义一致）；无阶段 → pending。
    """

    def stage_is_executable(
        self,
        plan: ExecutionPlan,
        stage_id: str,
        completed: dict[str, StageOutcome],
    ) -> StageDecision:
        if dependency_satisfied(plan, stage_id, completed):
            return StageDecision(True, "dependencies accepted")
        return StageDecision(False, "dependencies not satisfied or not accepted")

    def should_pause_for_user(self, outcome: StageOutcome) -> bool:
        return outcome.status is StageStatus.WAITING_FOR_USER

    def after_stage_failure(
        self,
        plan: ExecutionPlan,
        outcome: StageOutcome,
    ) -> FailureDecision:
        stage = plan.stage_by_id(outcome.stage_id)
        policy = stage.failure_policy or plan.failure_policy
        if policy.value == "continue_independent":
            return FailureDecision(True, "stage policy continues independent stages")
        return FailureDecision(False, "plan stops on failure")

    def summarize_outcome(
        self,
        plan: ExecutionPlan,
        stages: dict[str, StageOutcome],
    ) -> StageStatus:
        if not stages:
            return StageStatus.PENDING
        statuses = [outcome.status for outcome in stages.values()]
        if any(status is StageStatus.FAILED for status in statuses):
            return StageStatus.FAILED
        if any(status is StageStatus.WAITING_FOR_USER for status in statuses):
            return StageStatus.WAITING_FOR_USER
        if any(status is StageStatus.STOPPED for status in statuses):
            return StageStatus.STOPPED
        if any(status is StageStatus.PARTIAL for status in statuses):
            return StageStatus.PARTIAL
        # skipped 与 success 一同按成功汇总（整机既有语义）。
        if all(status in (StageStatus.SUCCESS, StageStatus.SKIPPED) for status in statuses):
            return StageStatus.SUCCESS
        return StageStatus.RUNNING


# 结构性 isinstance 检查用（Protocol 为 runtime_checkable）。
_assert_policy_protocol: ExecutionPolicy = LegacyExecutionPolicy()


__all__ = [
    "LegacyExecutionPolicy",
    "legacy_stage_status",
    "legacy_task_result_phase",
]
