"""原生生产包装层的 REVIEW 回归；模型、工程工具均为替身。"""

import json
from types import SimpleNamespace

import pytest
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel

from engine_agent.orchestration.adapters.langgraph.native_context import (
    NativeContextBudget,
    compact_tasks,
    compact_workspaces,
)
from engine_agent.orchestration.adapters.langgraph.native_graph import (
    HandoffResult,
    NativeAgentWorkflow,
    NativeWorkflowError,
    TurnResult,
)
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus, ToolSpec
from engine_agent.tooling.registry import ToolRegistry
from test_native_graph import ScriptedModel, call, report, run, setup_graph, state, turn_report


def test_frontend_stops_after_two_report_reminders(tmp_path):
    model = ScriptedModel(responses=[AIMessage(content="plain")] * 3)
    workflow = NativeAgentWorkflow(
        settings=None,
        checkpoint_path=tmp_path / "front.sqlite3",
        model_factory=lambda *_: model,
    )
    try:
        answer = workflow.converse(
            {},
            history=[{"role": "user", "content": "hello"}],
            submit_task=lambda *_: {},
            list_tasks=lambda: [],
            reply_to_task=lambda *_: {},
        )
        assert model.cursor == 3
        assert isinstance(answer, TurnResult)
        assert answer.status == "failed"
        assert "已停止重试" in answer.summary
    finally:
        workflow.close()


def test_nested_report_failure_keeps_completed_facts(tmp_path):
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "geometry"}),
                turn_report(status="partial"),
            ],
            "compressor": [
                call("delegate_compressor_geometry", {"goal": "geometry"}),
                report(status="failed"),
            ],
            "compressor.geometry": [
                call("compressor_geometry_tool"),
                *[AIMessage(content="plain")] * 3,
            ],
        },
    )
    try:
        result = run(workflow, registry)
        assert models["compressor.geometry"].cursor == 4
        assert result["tool_results"][0]["status"] == "success"
        handoff = json.loads(models["compressor"].seen[-1][-1].content)
        assert handoff["status"] == "failed"
        assert handoff["facts"][0]["data"] == {"value": 1}
    finally:
        workflow.close()


def test_recursion_limit_bounds_repeated_delegation(tmp_path):
    scripts = {
        "chief": [call("delegate_compressor", {"goal": "repeat"}) for _ in range(200)],
        "compressor": [report() for _ in range(200)],
    }
    workflow, registry, models = setup_graph(tmp_path, scripts)
    try:
        with pytest.raises(NativeWorkflowError, match="Recursion limit of 128"):
            run(workflow, registry)
        assert models["chief"].cursor < 128
    finally:
        workflow.close()


def test_context_budget_trims_old_turns_without_mutating_facts():
    fact = {
        "component": "compressor",
        "tool": "design",
        "status": "success",
        "data": {
            "run_id": "r_source",
            "params_22d": list(range(22)),
            "candidates": [list(range(22))] * 100,
        },
    }
    tool_reply = ToolMessage(content=json.dumps({"tool_fact": fact}), tool_call_id="c1")
    messages = [
        HumanMessage(content="old " * 20000),
        AIMessage(content="old answer"),
        HumanMessage(content="current constraints: do not solve"),
        AIMessage(
            content="", tool_calls=[{"name": "design", "args": {}, "id": "c1", "type": "tool_call"}]
        ),
        tool_reply,
    ]
    request = ModelRequest(
        model=object(), messages=messages, system_message=SystemMessage(content="system")
    )
    projected = NativeContextBudget(3000).wrap_model_call(request, lambda value: value.messages)
    assert len(projected) == 3
    assert projected[0].content == messages[2].content
    assert projected[1].tool_calls[0]["id"] == projected[2].tool_call_id
    assert json.loads(projected[2].content)["tool_fact"]["data"]["candidates"] == []
    assert json.loads(tool_reply.content)["tool_fact"] == fact
    assert len(request.messages) == 5


def test_context_budget_rejects_oversized_current_constraints():
    request = ModelRequest(model=object(), messages=[HumanMessage(content="约束" * 3000)])
    with pytest.raises(ValueError, match="超过配置的上下文预算"):
        NativeContextBudget(1000).wrap_model_call(
            request, lambda value: pytest.fail("must not call model")
        )


def test_context_budget_counts_tool_schema():
    request = ModelRequest(
        model=object(),
        messages=[HumanMessage(content="current")],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "test",
                    "description": "说明" * 2000,
                    "parameters": {"type": "object"},
                },
            }
        ],
    )
    with pytest.raises(ValueError, match="上下文预算"):
        NativeContextBudget(1000).wrap_model_call(
            request, lambda value: pytest.fail("must not call model")
        )


def test_workspaces_and_task_history_have_bounded_model_projection():
    source = {
        "active_design_ref": {"version": 2},
        "component_state": {"large": "x" * 100000},
        "tool_results": {
            "design": {
                "status": "success",
                "data": {"run_id": "r1", "candidates": list(range(1000))},
            }
        },
    }
    projected = compact_workspaces({"compressor": source})
    assert "component_state" not in projected["compressor"]
    assert projected["compressor"]["active_design_ref"] == {"version": 2}
    tasks = compact_tasks(
        [{"task_id": str(i), "status": "completed"} for i in range(100)]
        + [{"task_id": "active", "status": "waiting"}]
    )
    assert len(tasks) == 10
    assert tasks[-2]["task_id"] == "active"
    assert tasks[-1]["older_terminal_task_count"] == 92


@pytest.mark.parametrize("explicit,expected", [(False, (7, 30, 40)), (True, (2, 50, 60))])
def test_native_design_defaults_reach_request_settings(tmp_path, monkeypatch, explicit, expected):
    from engine_agent.engineering.compressor.design import tool

    payload = {"IsEff2": 0.75, "MassOut": 0.88, "PressRatio": 4.67}
    user_input = "design"
    if explicit:
        payload.update(top_k=2, batch_size=50, timesteps=60)
        user_input = "design with top_k=2, batch_size=50, timesteps=60"
        payload["user_parameter_sources"] = {
            "top_k": "top_k=2", "batch_size": "batch_size=50", "timesteps": "timesteps=60",
        }
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "design"}), turn_report()],
            "compressor": [call("delegate_compressor_design", {"goal": "design"}), report()],
            "compressor.design": [call("blade_design_tool", payload), report()],
        },
    )
    observed = []

    def generate(**kwargs):
        observed.append(tuple(kwargs[field] for field in ("top_k", "batch_size", "timesteps")))
        return {"status": "success"}

    monkeypatch.setattr(tool, "blade_design", generate)
    registry.register(tool.build_tool_spec(SimpleNamespace()))
    try:
        with bind_tool_execution(
            registry,
            ExecutionContext(
                "s_test",
                "e_test",
                "t_test",
                metadata={
                    "settings": SimpleNamespace(
                        design_top_k=7, design_batch_size=30, design_timesteps=40
                    ),
                },
            ),
        ):
            workflow.run_turn(state(user_input))
        assert observed == [expected]
    finally:
        workflow.close()


@pytest.mark.parametrize("explicit_old_source", [False, True])
def test_new_design_and_explicit_handoff_win_over_initial_parameters(tmp_path, explicit_old_source):
    class Params(BaseModel):
        params_22d: list[float]

    new_ref = {"design_task_id": "task_new", "scheme_index": 1, "design_version": 2}
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "optimize then geometry"}),
                turn_report(),
            ],
            "compressor": [
                call("delegate_compressor_optimization", {"goal": "optimize"}),
                call(
                    "delegate_compressor_geometry",
                    {"goal": "geometry", "input_refs": {"compressor": new_ref}},
                ),
                report(),
            ],
            "compressor.optimization": [
                call("blade_optimization_tool", {"params_22d": [1.0] * 22}),
                report(),
            ],
            "compressor.geometry": [
                call("compressor_geometry_tool", {"params_22d": [2.0] * 22}),
                report(),
            ],
        },
    )
    observed = []
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            "blade_optimization_tool",
            "compressor",
            "optimization",
            Params,
            lambda p, c: TaskResult(TaskStatus.SUCCESS, data={"active_design_ref": new_ref}),
            "optimize",
        )
    )
    registry.register(
        ToolSpec(
            "compressor_geometry_tool",
            "compressor",
            "geometry",
            Params,
            lambda p, c: observed.append((p.params_22d, c.metadata["input_refs"]))
            or TaskResult(TaskStatus.SUCCESS),
            "geometry",
        )
    )
    request = state("params_22d=" + json.dumps([1.0] * 22))
    if explicit_old_source:
        request["input_refs"] = {
            "compressor": {"design_task_id": "task_old", "scheme_index": 1, "design_version": 1}
        }
    try:
        with bind_tool_execution(registry, ExecutionContext("s_test", "e_test", "t_test")):
            workflow.run_turn(request)
        assert observed == [([2.0] * 22, {"compressor": new_ref})]
    finally:
        workflow.close()


def test_checkpoint_serializer_roundtrips_report_types(tmp_path):
    workflow = NativeAgentWorkflow(settings=None, checkpoint_path=tmp_path / "serde.sqlite3")
    try:
        for value in [
            TurnResult(status="partial", summary="partial"),
            HandoffResult(status="failed", summary="failed"),
        ]:
            serde = workflow.checkpointer.serde
            assert serde.loads_typed(serde.dumps_typed(value)) == value
    finally:
        workflow.close()
