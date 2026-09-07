"""整机计划执行用例（PLAN.md Phase 6B）。

复用 Phase 5A/6A 边界：选项解析与计划投影由装配层注入的 ``plan_builder``
提供（application 不导入 orchestration——依赖规则：application 位于
orchestration 之下）。本用例持有阶段调度；各阶段的具体执行（目标桥接、
条件优化、部件设计/仿真、弱耦合、装配、汇总）经注入的 ``stage_dispatcher``
完成——迁移期由旧 ``_pipeline_call`` 语义绑定，Phase 11 各部件迁移后逐步
替换为组件 stage executor。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any


class ExecuteWholeEnginePlan:
    """整机流程用例：计划装配与阶段调度（执行细节由注入的 dispatcher 提供）。"""

    __slots__ = ("_plan_builder", "_stage_dispatcher")

    def __init__(
        self,
        *,
        plan_builder: Callable[..., dict[str, Any]],
        stage_dispatcher: Callable[..., Any],
    ) -> None:
        self._plan_builder = plan_builder
        self._stage_dispatcher = stage_dispatcher

    def execute(
        self,
        *,
        request_text: str,
        target: Mapping[str, Any],
        component_state: Mapping[str, Any],
        state: Mapping[str, Any],
    ) -> Any:
        """装配计划并委托注入的 dispatcher 执行（保留旧执行语义）。"""

        plan = self._plan_builder(request_text=request_text, target=target)
        return self._stage_dispatcher(
            plan=plan["pipeline"],
            options=plan["options"],
            component_state=component_state,
            state=state,
            request_text=request_text,
        )


__all__ = ["ExecuteWholeEnginePlan"]
