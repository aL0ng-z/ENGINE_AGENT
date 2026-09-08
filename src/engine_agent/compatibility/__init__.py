"""兼容层：保留旧流程状态推断与继续/暂停判断的兼容策略。

旧流程的状态推断与继续/暂停判断按原语义保留在此，由装配注入应用层；
后续状态修复（PLAN.md 第十一节第 1/3 项）完成前不收敛这些差异。
Phase 12 后本包仅保留 ``legacy_execution_policy``；新应用代码不得导入本包，
仅 composition 装配经 ``legacy_execution_policy`` 注入兼容策略。
"""

from __future__ import annotations

__all__: list[str] = []
