from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any, Mapping

import pytest
from pydantic import BaseModel

from engine_agent.agents.tool_execution import (
    bind_tool_execution,
    current_tool_execution,
    invoke_registered_tool,
    new_execution_task_id,
)
from engine_agent.engineering.compressor.contracts import TASK_ID_PATTERN
from engine_agent.tooling import (
    CancellationToken,
    ExecutionCancelled,
    ExecutionContext,
    TaskResult,
    TaskStatus,
)
from engine_agent.tooling.contracts import ToolSpec
from engine_agent.tooling.registry import ToolRegistry


class _Input(BaseModel):
    value: int


class _Sink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit(self, event: Mapping[str, Any]) -> None:
        self.events.append(dict(event))


@dataclass
class _Container:
    tool_registry: ToolRegistry
    artifact_store: Any

    def execution_context(self, **kwargs) -> ExecutionContext:
        return ExecutionContext(artifact_store=self.artifact_store, **kwargs)


def _container(handler) -> _Container:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="blade_design_tool",
            component="compressor",
            capability="design",
            input_model=_Input,
            handler=handler,
        )
    )
    return _Container(registry, object())


def _bind(container, session_id, task_id, sink, cancellation_token):
    return bind_tool_execution(
        container.tool_registry,
        container.execution_context(
            session_id=session_id,
            task_id=task_id,
            progress_sink=sink,
            cancellation_token=cancellation_token,
        ),
    )


def test_bound_agent_tool_uses_every_execution_context_dependency_and_unwraps_payload():
    captured = {}

    def handler(payload, context):
        captured["payload"] = payload
        captured["context"] = context
        context.report(stage="probe", progress=50, message="through registry")
        return TaskResult(
            TaskStatus.SUCCESS,
            data={"value": payload.value, "status": "success"},
            artifacts={"plot": "/static/images/plot.png"},
        )

    container = _container(handler)
    sink = _Sink()
    cancellation = CancellationToken()
    task_id = new_execution_task_id("unit")
    assert TASK_ID_PATTERN.fullmatch(task_id)

    with _bind(
        container,
        "session-unit",
        task_id,
        sink,
        cancellation,
    ) as execution:
        assert current_tool_execution() is execution
        result = invoke_registered_tool(
            "compressor",
            "blade_design_tool",
            {"value": 7},
            state={"session_id": "ignored-when-bound"},
        )

    assert current_tool_execution() is None
    assert result == {
        "value": 7,
        "status": "success",
        "artifacts": {"plot": "/static/images/plot.png"},
    }
    assert isinstance(captured["payload"], _Input)
    context = captured["context"]
    assert context.session_id == "session-unit"
    assert context.task_id == task_id
    assert context.progress_sink is sink
    assert context.cancellation_token is cancellation
    assert context.artifact_store is container.artifact_store
    assert sink.events == [{"stage": "probe", "progress": 50, "message": "through registry"}]


def test_returned_run_ids_are_validated_deduplicated_and_collected_in_turn_state():
    run_ids = {
        1: "r_1111111111111111",
        2: "r_2222222222222222",
        3: "../not-a-run-id",
    }
    container = _container(
        lambda payload, _context: TaskResult(
            TaskStatus.SUCCESS,
            data={"run_id": run_ids[payload.value]},
        )
    )
    state = {
        "_turn_run_ids": [
            "invalid",
            "r_0000000000000000",
            "r_0000000000000000",
        ]
    }

    with _bind(
        container,
        "session-run-ids",
        "task_20260724_010000_run_ids",
        _Sink(),
        CancellationToken(),
    ):
        for value in (1, 1, 2, 3):
            invoke_registered_tool(
                "compressor",
                "blade_design_tool",
                {"value": value},
                state=state,
            )

    assert state["_turn_run_ids"] == [
        "r_0000000000000000",
        "r_1111111111111111",
        "r_2222222222222222",
    ]


@pytest.mark.parametrize("prefix", ["", "../escape", "_hidden", "a" * 65])
def test_execution_task_id_rejects_unsafe_or_oversized_prefixes(prefix):
    with pytest.raises(ValueError, match="invalid execution task prefix"):
        new_execution_task_id(prefix)


def test_error_message_is_added_only_when_original_payload_has_no_error():
    missing = _container(
        lambda _payload, _context: TaskResult(
            TaskStatus.ERROR,
            message="solver failed",
            data={"exception_type": "RuntimeError"},
        )
    )
    existing = _container(
        lambda _payload, _context: TaskResult(
            TaskStatus.ERROR,
            message="outer",
            data={"error": "original", "artifacts": {"kept": "yes"}},
            artifacts={"replacement": "no"},
        )
    )
    sink = _Sink()

    with _bind(
        missing,
        "session-error",
        "task_20260712_010000_missing",
        sink,
        CancellationToken(),
    ):
        assert invoke_registered_tool("compressor", "blade_design_tool", {"value": 1}) == {
            "exception_type": "RuntimeError",
            "error": "solver failed",
        }

    with _bind(
        existing,
        "session-error",
        "task_20260712_010001_existing",
        sink,
        CancellationToken(),
    ):
        assert invoke_registered_tool("compressor", "blade_design_tool", {"value": 1}) == {
            "error": "original",
            "artifacts": {"kept": "yes"},
        }

    sole_result = _container(
        lambda _payload, _context: TaskResult(
            TaskStatus.SUCCESS,
            data={"result": "mapping value"},
        )
    )
    with _bind(
        sole_result,
        "session-result",
        "task_20260712_010005_result",
        sink,
        CancellationToken(),
    ):
        assert invoke_registered_tool("compressor", "blade_design_tool", {"value": 1}) == {
            "result": "mapping value"
        }


def test_unbound_or_cancelled_execution_never_reaches_a_handler():
    with pytest.raises(RuntimeError, match="not bound"):
        invoke_registered_tool("compressor", "blade_design_tool", {"value": 1})

    calls = []
    container = _container(
        lambda payload, _context: calls.append(payload) or TaskResult(TaskStatus.SUCCESS, data={})
    )
    cancellation = CancellationToken()
    cancellation.cancel()
    with _bind(
        container,
        "session-cancelled",
        "task_20260712_010002_cancelled",
        _Sink(),
        cancellation,
    ):
        with pytest.raises(ExecutionCancelled):
            invoke_registered_tool("compressor", "blade_design_tool", {"value": 1})
    assert calls == []


def test_checkpoint_hooks_emit_planned_once_and_bounded_tool_summaries():
    events = []

    def checkpoint(stage, state, summary):
        events.append((stage, state, dict(summary)))

    container = _container(
        lambda payload, _context: TaskResult(
            TaskStatus.SUCCESS,
            data={"value": payload.value, "private_result": "must-not-be-checkpointed"},
        )
    )
    state = {
        "session_id": "session-checkpoint",
        "turn_id": "turn-checkpoint",
        "execution_id": "task_20260721_checkpoint",
    }
    context = container.execution_context(
        session_id=state["session_id"],
        execution_id=state["execution_id"],
        turn_id=state["turn_id"],
        metadata={"checkpoint_callback": checkpoint},
    )

    with bind_tool_execution(container.tool_registry, context):
        for value in (11, 12):
            invoke_registered_tool(
                "compressor",
                "blade_design_tool",
                {"value": value, "private_payload": "must-not-be-checkpointed"},
                state=state,
            )

    assert [stage for stage, _state, _summary in events] == [
        "planned",
        "before_tool",
        "after_tool",
        "before_tool",
        "after_tool",
    ]
    assert all(callback_state is state for _stage, callback_state, _summary in events)
    assert [summary["status"] for _stage, _state, summary in events] == [
        "planned",
        "running",
        "success",
        "running",
        "success",
    ]
    assert all(
        summary["tool"] == "compressor/blade_design_tool" for _stage, _state, summary in events
    )
    summaries = repr([summary for _stage, _state, summary in events])
    assert "private_payload" not in summaries
    assert "private_result" not in summaries


@pytest.mark.parametrize(
    ("failing_stage", "expected_stages"),
    [
        ("planned", ["planned"]),
        ("before_tool", ["planned", "before_tool"]),
    ],
)
def test_checkpoint_failure_before_tool_prevents_handler_start(
    failing_stage,
    expected_stages,
):
    stages = []
    handler_calls = []

    def checkpoint(stage, _state, _summary):
        stages.append(stage)
        if stage == failing_stage:
            raise RuntimeError(f"{stage} persistence failed")

    container = _container(
        lambda payload, _context: handler_calls.append(payload) or TaskResult(TaskStatus.SUCCESS)
    )
    context = container.execution_context(
        session_id="session-checkpoint-failure",
        execution_id="task_20260721_checkpoint_failure",
        turn_id="turn-checkpoint-failure",
        metadata={"checkpoint_callback": checkpoint},
    )

    with bind_tool_execution(container.tool_registry, context):
        with pytest.raises(RuntimeError, match="persistence failed"):
            invoke_registered_tool(
                "compressor",
                "blade_design_tool",
                {"value": 1},
                state={"session_id": "session-checkpoint-failure"},
            )

    assert stages == expected_stages
    assert handler_calls == []


def test_after_tool_checkpoint_failure_does_not_mask_original_tool_error():
    original_error = LookupError("original tool failure")
    stages = []

    def handler(_payload, _context):
        raise original_error

    def checkpoint(stage, _state, summary):
        stages.append((stage, dict(summary)))
        if stage == "after_tool":
            raise RuntimeError("checkpoint unavailable")

    container = _container(handler)
    context = container.execution_context(
        session_id="session-tool-failure",
        execution_id="task_20260721_tool_failure",
        turn_id="turn-tool-failure",
        metadata={"checkpoint_callback": checkpoint},
    )

    with bind_tool_execution(container.tool_registry, context):
        with pytest.raises(LookupError) as captured:
            invoke_registered_tool(
                "compressor",
                "blade_design_tool",
                {"value": 1},
                state={"session_id": "session-tool-failure"},
            )

    assert captured.value is original_error
    assert stages[-1] == (
        "after_tool",
        {
            "tool": "compressor/blade_design_tool",
            "status": "error",
            "error": "LookupError",
        },
    )
    assert getattr(original_error, "__notes__", []) == [
        "after_tool checkpoint failed: RuntimeError"
    ]


def test_after_tool_checkpoint_failure_after_success_is_propagated():
    handler_calls = []

    def checkpoint(stage, _state, _summary):
        if stage == "after_tool":
            raise RuntimeError("after_tool persistence failed")

    container = _container(
        lambda payload, _context: handler_calls.append(payload) or TaskResult(TaskStatus.SUCCESS)
    )
    context = container.execution_context(
        session_id="session-after-failure",
        execution_id="task_20260721_after_failure",
        turn_id="turn-after-failure",
        metadata={"checkpoint_callback": checkpoint},
    )

    with bind_tool_execution(container.tool_registry, context):
        with pytest.raises(RuntimeError, match="after_tool persistence failed"):
            invoke_registered_tool(
                "compressor",
                "blade_design_tool",
                {"value": 1},
                state={"session_id": "session-after-failure"},
            )

    assert len(handler_calls) == 1


def test_nested_and_parallel_copied_contexts_restore_without_container_leakage():
    seen = []

    def make(label):
        return _container(
            lambda payload, context: seen.append(
                (label, payload.value, context.session_id, context.task_id)
            )
            or TaskResult(TaskStatus.SUCCESS, data={"label": label})
        )

    first = make("first")
    second = make("second")
    sink = _Sink()
    token = CancellationToken()
    with _bind(
        first,
        "session-first",
        "task_20260712_010003_first",
        sink,
        token,
    ) as outer:
        with _bind(
            second,
            "session-second",
            "task_20260712_010004_second",
            sink,
            token,
        ):
            assert invoke_registered_tool("compressor", "blade_design_tool", {"value": 2}) == {
                "label": "second"
            }
        assert current_tool_execution() is outer

        contexts = [copy_context(), copy_context()]
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [
                executor.submit(
                    context.run,
                    invoke_registered_tool,
                    "compressor",
                    "blade_design_tool",
                    {"value": value},
                )
                for context, value in zip(contexts, (3, 4))
            ]
            assert [future.result() for future in results] == [
                {"label": "first"},
                {"label": "first"},
            ]

    assert current_tool_execution() is None
    assert seen[0] == (
        "second",
        2,
        "session-second",
        "task_20260712_010004_second",
    )
    assert set(seen[1:]) == {
        ("first", 3, "session-first", "task_20260712_010003_first"),
        ("first", 4, "session-first", "task_20260712_010003_first"),
    }


def test_simulation_parallel_executor_explicitly_propagates_contextvars():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "engine_agent"
        / "orchestration"
        / "adapters"
        / "langgraph"
        / "compressor"
        / "simulation.py"
    ).read_text(encoding="utf-8")
    assert "executor.submit(copy_context().run, _run_single_sim_task, params)" in source
