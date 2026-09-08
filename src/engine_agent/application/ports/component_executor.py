"""组件执行器端口：应用层对单个阶段执行的唯一合同（PLAN.md Phase 3）。

执行器接收显式 :class:`StageExecutionContext`，可以访问已完成结果与组件
工作区投影，但不得访问 LangGraph state、Flask request 或全局回调。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from engine_agent.core.workflow.model import StageOutcome, StageSpec


@runtime_checkable
class ExecutionScope(Protocol):
    """一次计划执行的请求级标识与只读工作区快照。"""

    @property
    def session_id(self) -> str: ...

    @property
    def turn_id(self) -> str: ...

    @property
    def execution_id(self) -> str: ...

    @property
    def language(self) -> str: ...

    @property
    def planning_mode(self) -> str: ...

    @property
    def full_access_mode(self) -> bool: ...

    @property
    def workspace_snapshot(self) -> Mapping[str, Any]: ...


@runtime_checkable
class StageExecutionContext(Protocol):
    """单个阶段执行时可用的上下文。

    ``completed`` 保存本轮已经返回的结果，包含状态查询返回的 RUNNING/PENDING；
    它不表示关联工程 run 已终结。workspace 是按阶段投影后的新 snapshot。
    """

    @property
    def scope(self) -> ExecutionScope: ...

    @property
    def completed(self) -> Mapping[str, StageOutcome]: ...

    @property
    def component_workspace(self) -> Mapping[str, Any]: ...


@runtime_checkable
class ComponentExecutor(Protocol):
    """执行一个阶段并返回无损结果。"""

    def execute(
        self,
        stage: StageSpec,
        context: StageExecutionContext,
        resolved_payload: Mapping[str, Any],
    ) -> StageOutcome: ...


@runtime_checkable
class StageInputResolver(Protocol):
    """把阶段声明与已完成结果解析为该阶段工具 payload。"""

    def resolve(
        self,
        stage: StageSpec,
        context: StageExecutionContext,
    ) -> Mapping[str, Any]: ...


@runtime_checkable
class WorkflowObserver(Protocol):
    """阶段事件观察者；不负责工具级 checkpoint（由正式调用入口持有）。"""

    def stage_started(self, stage: StageSpec, context: StageExecutionContext) -> None: ...

    def stage_finished(
        self,
        stage: StageSpec,
        outcome: StageOutcome,
        context: StageExecutionContext,
    ) -> None: ...


__all__ = [
    "ComponentExecutor",
    "ExecutionScope",
    "StageExecutionContext",
    "StageInputResolver",
    "WorkflowObserver",
]
