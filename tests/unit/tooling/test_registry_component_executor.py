"""RegistryComponentExecutor 合同：TaskResult 无损映射为 StageOutcome。"""

from __future__ import annotations

from typing import Any, Mapping

import pytest
from pydantic import BaseModel

from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.core.workflow.model import Action, ComponentId, StageStatus, StageSpec
from engine_agent.tooling.adapters.component_executor import RegistryComponentExecutor
from engine_agent.tooling.adapters.request_execution import RequestToolExecution
from engine_agent.tooling.contracts import ExecutionContext, ToolSpec
from engine_agent.tooling.registry import ToolRegistry


from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot


def _execute(request, *, stage_id, component, action, tool_name, payload, state=None):
    stage = StageSpec(stage_id, component, action, "test", metadata={"tool_name": tool_name})
    identity = request.context
    context = StageContextSnapshot(
        ExecutionScopeSnapshot(identity.session_id, identity.turn_id, identity.execution_id)
    )
    return RegistryComponentExecutor(request.bind({} if state is None else state)).execute(
        stage, context, payload
    )


class _Input(BaseModel):
    value: int


def _registry(handler, component: str = "compressor") -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="blade_design_tool",
            component=component,
            capability="design",
            input_model=_Input,
            handler=handler,
        )
    )
    return registry


def _context(metadata: Mapping[str, Any] | None = None) -> ExecutionContext:
    return ExecutionContext(
        session_id="session-executor",
        execution_id="task_20260724_executor",
        turn_id="turn-executor",
        metadata=metadata,
    )


@pytest.mark.parametrize(
    "task_status, expected",
    [
        (TaskStatus.PENDING, StageStatus.PENDING),
        (TaskStatus.RUNNING, StageStatus.RUNNING),
        (TaskStatus.SUCCESS, StageStatus.SUCCESS),
        (TaskStatus.PARTIAL, StageStatus.PARTIAL),
        (TaskStatus.ERROR, StageStatus.FAILED),
        (TaskStatus.STOPPED, StageStatus.STOPPED),
        (TaskStatus.WAITING_FOR_USER, StageStatus.WAITING_FOR_USER),
    ],
)
def test_every_task_status_maps_losslessly_to_stage_outcome(task_status, expected):
    handler = lambda payload, _context: TaskResult(  # noqa: E731
        task_status,
        message=f"msg {task_status.value}",
        data={"raw": "kept", "run_id": "r_1111111111111111"},
        artifacts={"plot": "/api/artifacts/a_1111111111111111"},
    )
    request = RequestToolExecution(_registry(handler), _context())
    outcome = _execute(
        request,
        stage_id="compressor.design",
        component=ComponentId.COMPRESSOR,
        action=Action.DESIGN,
        tool_name="blade_design_tool",
        payload={"value": 1},
    )
    assert outcome.status is expected
    assert outcome.message == f"msg {task_status.value}"
    assert dict(outcome.data) == {"raw": "kept", "run_id": "r_1111111111111111"}
    assert dict(outcome.artifacts) == {"plot": "/api/artifacts/a_1111111111111111"}


def test_outcome_identity_comes_from_caller_and_data_is_not_flattened():
    captured = {}

    def handler(payload, context):
        captured["payload"] = payload
        captured["context"] = context
        return TaskResult(TaskStatus.SUCCESS, data={"status": "inner-value"})

    request = RequestToolExecution(_registry(handler, component="turbine"), _context())
    outcome = _execute(
        request,
        stage_id="stage-9",
        component=ComponentId.TURBINE,
        action=Action.OPTIMIZE,
        tool_name="blade_design_tool",
        payload={"value": 5},
    )
    assert outcome.stage_id == "stage-9"
    assert outcome.component is ComponentId.TURBINE
    assert outcome.action is Action.OPTIMIZE
    # 不调用 legacy payload 转换：data 原样保留，TaskResult 不被平铺。
    assert dict(outcome.data) == {"status": "inner-value"}
    assert isinstance(captured["payload"], _Input)


def test_executor_does_not_call_task_result_to_legacy_payload(monkeypatch):
    from engine_agent.tooling import langchain

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("legacy payload conversion must not run inside the executor")

    monkeypatch.setattr(langchain, "task_result_to_legacy_payload", _forbidden)
    handler = lambda payload, _context: TaskResult(TaskStatus.SUCCESS, data={})  # noqa: E731
    request = RequestToolExecution(_registry(handler), _context())
    outcome = _execute(
        request,
        stage_id="s1",
        component=ComponentId.COMPRESSOR,
        action=Action.DESIGN,
        tool_name="blade_design_tool",
        payload={"value": 1},
    )
    assert outcome.status is StageStatus.SUCCESS


def test_checkpoint_lifecycle_runs_through_the_formal_entry():
    events: list[tuple[str, dict]] = []

    def checkpoint(stage, _state, summary):
        events.append((stage, dict(summary)))

    handler = lambda payload, _context: TaskResult(  # noqa: E731
        TaskStatus.SUCCESS, data={"run_id": "r_1111111111111111"}
    )
    state = {"session_id": "session-executor"}
    request = RequestToolExecution(
        _registry(handler),
        _context({"checkpoint_callback": checkpoint}),
    )
    _execute(
        request,
        stage_id="s1",
        component=ComponentId.COMPRESSOR,
        action=Action.DESIGN,
        tool_name="blade_design_tool",
        payload={"value": 1},
        state=state,
    )

    assert [stage for stage, _ in events] == ["planned", "before_tool", "after_tool"]
    assert events[0][1] == {
        "tool": "compressor/blade_design_tool",
        "status": "planned",
    }
    assert events[1][1] == {
        "tool": "compressor/blade_design_tool",
        "status": "running",
    }
    assert events[2][1] == {
        "tool": "compressor/blade_design_tool",
        "status": "success",
    }
    assert state["_turn_run_ids"] == ["r_1111111111111111"]


def test_legacy_facade_and_formal_entry_share_one_request_lifecycle():
    """新旧入口共用同一 RequestToolExecution：planned 只写一次、只调一次 handler。"""

    from engine_agent.agents.tool_execution import (
        AgentToolExecution,
        bind_tool_execution,
        invoke_registered_tool,
    )

    calls: list[int] = []

    def handler(payload, _context):
        calls.append(payload.value)
        return TaskResult(TaskStatus.SUCCESS, data={"value": payload.value})

    events: list[str] = []

    def checkpoint(stage, _state, _summary):
        events.append(stage)

    state = {"session_id": "session-shared"}
    context = _context({"checkpoint_callback": checkpoint})
    with bind_tool_execution(_registry(handler), context) as agent_execution:
        # 新入口（TaskResult）
        request = agent_execution.request_execution
        assert isinstance(agent_execution, AgentToolExecution)
        result = request.invoke_tool(
            "compressor",
            "blade_design_tool",
            {"value": 1},
            state=state,
        )
        assert isinstance(result, TaskResult)
        # 旧入口（legacy payload），共用同一实例
        payload = invoke_registered_tool(
            "compressor",
            "blade_design_tool",
            {"value": 2},
            state=state,
        )
        assert payload == {"value": 2}

    assert calls == [1, 2]
    assert events == [
        "planned",
        "before_tool",
        "after_tool",
        "before_tool",
        "after_tool",
    ]
