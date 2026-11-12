"""请求级正式工具调用入口（PLAN.md Phase 3）。

从 ``agents/tool_execution.py`` 原样提取实际调用 registry 的职责：同一请求内
共用 ``_CheckpointLifecycle``（planned 只写一次 + before_tool/after_tool 顺序）、
run ID 去重收集与异常优先级。本入口返回 :class:`~engine_agent.core.results.TaskResult`；
旧 ``invoke_registered_tool()`` 委托本入口后再转换 legacy payload，新旧入口共用
一次 handler 调用与同一套请求生命周期，不在两处各写一遍 checkpoint。

依赖方向：tooling adapter 层，可依赖 tooling 合同与 core；不依赖 agents/web。
``AgentToolExecution``/ContextVar 绑定仍由 ``agents.tool_execution`` 持有（兼容期），
本模块通过其传入的显式依赖执行，不读取全局状态。
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from dataclasses import replace
from typing import Any, Protocol

from engine_agent.core.identifiers import validate_run_id
from engine_agent.core.immutable import thaw
from engine_agent.application.ports.component_executor import ExecutionScope
from engine_agent.core.results import TaskResult
from engine_agent.tooling.contracts import ExecutionContext, ExecutionCancelled
from engine_agent.tooling.registry import ToolRegistry


class CheckpointCallback(Protocol):
    """既有六阶段 checkpoint 回调的形状（stage, state, summary）。"""

    def __call__(
        self, stage: str, state: Mapping[str, Any], summary: Mapping[str, str]
    ) -> None: ...


class RequestToolExecution:
    """一次请求绑定的正式工具执行依赖。

    持有请求级 bookkeeping 状态（planned 标记、run ID 收集锁）；模型、执行器
    与业务用例不直接读写 ``_turn_run_ids`` 或 checkpoint，仅经此入口产生副作用。
    """

    __slots__ = ("registry", "context", "_planned", "_state_lock", "_run_ids", "_tool_statuses")

    def __init__(self, registry: ToolRegistry, context: ExecutionContext) -> None:
        self.registry = registry
        self.context = context
        self._planned = False
        self._run_ids: list[str] = []
        self._tool_statuses = []
        from threading import RLock

        self._state_lock = RLock()

    # -- checkpoint lifecycle -------------------------------------------------

    def bind(self, state: MutableMapping[str, Any]) -> BoundToolExecution:
        return BoundToolExecution(self, state)

    def _before_tool(
        self,
        callback: CheckpointCallback,
        state: Mapping[str, Any],
        summary: Mapping[str, str],
    ) -> None:
        if not self._planned:
            callback("planned", state, {**summary, "status": "planned"})
            self._planned = True
        callback("before_tool", state, {**summary, "status": "running"})

    def _after_tool(
        self,
        callback: CheckpointCallback,
        state: Mapping[str, Any],
        summary: Mapping[str, str],
    ) -> None:
        callback("after_tool", state, summary)

    # -- run id collection ----------------------------------------------------

    @property
    def run_ids(self) -> tuple[str, ...]:
        with self._state_lock:
            return tuple(self._run_ids)

    @property
    def tool_statuses(self):
        with self._state_lock:
            return tuple(self._tool_statuses)

    def append_turn_run_id(
        self,
        state: Mapping[str, Any] | None,
        payload: Any,
    ) -> None:
        """Collect validated managed run IDs without trusting arbitrary payloads."""

        if not isinstance(state, MutableMapping) or not isinstance(payload, Mapping):
            return
        try:
            run_id = validate_run_id(payload.get("run_id"))
        except ValueError:
            return

        with self._state_lock:
            current = state.get("_turn_run_ids")
            normalized: list[str] = []
            if isinstance(current, (list, tuple)):
                for item in current:
                    try:
                        safe_item = validate_run_id(item)
                    except ValueError:
                        continue
                    if safe_item not in normalized:
                        normalized.append(safe_item)
            if run_id not in normalized:
                normalized.append(run_id)
            if run_id not in self._run_ids:
                self._run_ids.append(run_id)
            state["_turn_run_ids"] = normalized

    # -- formal entry point ---------------------------------------------------

    def source_candidate_facts(self, input_refs):
        """为明确总体来源读取已发布候选，工作区保留最新结果不限制历史引用。"""
        if not input_refs.get("overall_run_id") or input_refs.get("candidate_id") is None:
            return []
        loader = (
            self.context.metadata.get("component_operations", {})
            .get("performance", {})
            .get("load_candidate_facts")
        )
        return loader(input_refs=input_refs) if loader is not None else []

    def prepare_tool_input(self, component_id, tool_name, payload, *, input_refs=None):
        """在正式校验前用明确来源补齐参数；领域服务定位仅留在工具适配边界。"""
        spec = self.registry.get(component_id, tool_name)
        binder = (
            self.context.metadata.get("component_operations", {})
            .get(component_id, {})
            .get("bind_tool_inputs")
        )
        values = dict(payload)
        if binder is not None:
            values = binder(spec=spec, payload=values, input_refs=input_refs or {})
        spec.input_model.model_validate(values)
        return values

    def invoke_tool(
        self,
        component_id: str,
        tool_name: str,
        payload: Mapping[str, Any],
        *,
        state: Mapping[str, Any] | None = None,
        tool_call_id: str | None = None,
        input_refs: Mapping[str, Any] | None = None,
    ) -> TaskResult:
        """Invoke one registered tool and return its formal ``TaskResult``.

        前置 checkpoint（planned/before_tool）失败时禁止 handler 启动；handler
        失败后仍尝试记录 after_tool，其异常以 note 附加而不掩盖原始异常；
        成功后的 after_tool 失败按既有方式传播。
        """

        checkpoint_callback = self.context.metadata.get("checkpoint_callback")
        if checkpoint_callback is not None:
            if not callable(checkpoint_callback):
                raise TypeError("checkpoint_callback must be callable")
            if not isinstance(state, Mapping):
                raise TypeError("checkpointed tool execution requires a mapping state")
            self._before_tool(
                checkpoint_callback,
                state,
                {"tool": f"{component_id}/{tool_name}"},
            )

        try:
            context = self.context
            if tool_call_id is not None or input_refs is not None:
                context = replace(
                    context,
                    metadata={
                        **context.metadata,
                        **({"tool_call_id": tool_call_id} if tool_call_id is not None else {}),
                        **({"input_refs": dict(input_refs)} if input_refs is not None else {}),
                    },
                )
            result = self.registry.invoke(
                component_id,
                tool_name,
                payload,
                context,
            )
            if not isinstance(result, TaskResult):
                raise TypeError(
                    f"registry returned {type(result).__name__} for {tool_name}, expected TaskResult"
                )
        except BaseException as tool_error:
            completed = getattr(tool_error, "completed_result", None)
            if isinstance(tool_error, ExecutionCancelled) and isinstance(completed, TaskResult):
                self.append_turn_run_id(state, completed.data)
            if checkpoint_callback is not None:
                try:
                    self._after_tool(
                        checkpoint_callback,
                        state,
                        {
                            "tool": f"{component_id}/{tool_name}",
                            "status": "error",
                            "error": type(tool_error).__name__,
                        },
                    )
                except BaseException as checkpoint_error:
                    tool_error.add_note(
                        "after_tool checkpoint failed: " f"{type(checkpoint_error).__name__}"
                    )
            raise

        self.append_turn_run_id(state, result.data)
        with self._state_lock:
            self._tool_statuses.append(result.status)
        if checkpoint_callback is not None:
            self._after_tool(
                checkpoint_callback,
                state,
                {
                    "tool": f"{component_id}/{tool_name}",
                    "status": result.status.value,
                },
            )
        return result


class BoundToolExecution:
    """保留同一 RequestToolExecution 生命周期，把框架 state 留在 adapter。"""

    def __init__(self, execution: RequestToolExecution, state: MutableMapping[str, Any]):
        if not isinstance(state, MutableMapping):
            raise TypeError("bound tool execution requires a mutable request state")
        for name in ("session_id", "turn_id", "execution_id"):
            if name in state and state[name] != getattr(execution.context, name):
                raise ValueError(f"request state identity mismatch: {name}")
        self._execution = execution
        self._state = state

    def invoke(
        self, component: str, tool_name: str, payload: Mapping[str, Any], *, scope: ExecutionScope
    ) -> TaskResult:
        for name in ("session_id", "turn_id", "execution_id"):
            if getattr(scope, name) != getattr(self._execution.context, name):
                raise ValueError(f"execution scope identity mismatch: {name}")
        return self._execution.invoke_tool(component, tool_name, thaw(payload), state=self._state)


def invoke_registered_tool_as_result(
    execution: RequestToolExecution,
    component_id: str,
    tool_name: str,
    payload: Mapping[str, Any],
    *,
    state: Mapping[str, Any] | None = None,
) -> TaskResult:
    """Formal entry: invoke through ``execution`` and return the TaskResult."""

    return execution.invoke_tool(component_id, tool_name, payload, state=state)


__all__ = [
    "CheckpointCallback",
    "RequestToolExecution",
    "BoundToolExecution",
    "invoke_registered_tool_as_result",
]
