"""执行策略端口：依赖可用性、暂停、失败后继续与汇总决策（PLAN.md Phase 3）。

策略应返回明确的决策值；执行器不再临时读取 ``data["error"]`` 猜测。旧判断
迁入 ``compatibility/legacy_execution_policy.py`` 由装配注入应用层；新应用
代码不直接导入兼容实现。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from engine_agent.core.workflow.model import ExecutionPlan, StageOutcome, StageStatus


class StageDecision:
    """单个阶段开始前的依赖判定结果。"""

    __slots__ = ("should_execute", "reason")

    def __init__(self, should_execute: bool, reason: str = "") -> None:
        self.should_execute = should_execute
        self.reason = reason


class FailureDecision:
    """一个阶段失败后的流程决策。"""

    __slots__ = ("should_continue", "reason")

    def __init__(self, should_continue: bool, reason: str = "") -> None:
        self.should_continue = should_continue
        self.reason = reason


@runtime_checkable
class ExecutionPolicy(Protocol):
    """所选流程（单部件/跨部件/整机）的策略合同。

    纯机制共用，策略差异不强行合并；兼容策略可以观察旧 payload 投影，
    但不得修改真实 ``StageOutcome.status``。
    """

    def stage_is_executable(
        self,
        plan: ExecutionPlan,
        stage_id: str,
        completed: dict[str, StageOutcome],
    ) -> StageDecision:
        """决定某阶段当前是否可执行（依赖可用性）。"""
        ...

    def should_pause_for_user(
        self,
        outcome: StageOutcome,
    ) -> bool:
        """决定某阶段结果是否暂停等待用户（状态查询的 RUNNING/PENDING 不自动等待）。"""
        ...

    def after_stage_failure(
        self,
        plan: ExecutionPlan,
        outcome: StageOutcome,
    ) -> FailureDecision:
        """决定某阶段失败后是否继续检查余下阶段。"""
        ...

    def summarize_outcome(
        self,
        plan: ExecutionPlan,
        stages: dict[str, StageOutcome],
    ) -> StageStatus:
        """按本流程策略汇总最终状态（不是全局优先级表）。"""
        ...


__all__ = [
    "ExecutionPolicy",
    "FailureDecision",
    "StageDecision",
]
