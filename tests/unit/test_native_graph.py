"""四角色真实 Agent 循环的受控模型合同；不加载工程资产。"""

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import BaseModel, ConfigDict, Field
import pytest

from engine_agent.orchestration.agent_catalog import build_agent_catalog
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
from engine_agent.tooling.contracts import ExecutionContext, ToolSpec, TaskResult, TaskStatus
from engine_agent.tooling.registry import ToolRegistry


class ScriptedModel(BaseChatModel):
    responses: list[Any]
    cursor: int = 0
    seen: list[Any] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "scripted-native-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages)
        response = self.responses[self.cursor]
        self.cursor += 1
        if isinstance(response, Exception):
            raise response
        return ChatResult(generations=[ChatGeneration(message=response)])


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int = 1


def call(name, args=None):
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args or {}, "id": f"c_{name}", "type": "tool_call"}],
    )


def report(status="completed"):
    return call("HandoffResult", {"status": status, "summary": "完成", "missing": []})


def turn_report(summary="完成", status="completed", issues=None):
    return call("TurnResult", {"status": status, "summary": summary, "issues": issues or []})


def setup_graph(tmp_path, scripts, handler=None, tool_name="compressor_geometry_tool"):
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            tool_name,
            "compressor",
            "geometry",
            Params,
            handler or (lambda p, c: TaskResult(TaskStatus.SUCCESS, data={"value": p.value})),
            "测试工具",
        )
    )
    models = {
        name: ScriptedModel(
            responses=[
                (
                    turn_report(response.content)
                    if name == "chief"
                    and isinstance(response, AIMessage)
                    and not response.tool_calls
                    else response
                )
                for response in responses
            ]
        )
        for name, responses in scripts.items()
    }
    fallback = ScriptedModel(responses=[report()])
    workflow = NativeAgentWorkflow(
        settings=None,
        checkpoint_path=tmp_path / "graph.sqlite3",
        model_factory=lambda identity, mode: models.get(identity, fallback),
    )
    return workflow, registry, models


def state(text="生成几何"):
    return {
        "session_id": "s_test",
        "turn_id": "t_test",
        "execution_id": "e_test",
        "user_input": text,
        "planning_mode": "fast",
    }


def run(workflow, registry, text="生成几何"):
    with bind_tool_execution(registry, ExecutionContext("s_test", "e_test", "t_test")):
        return workflow.run_turn(state(text))


def test_hierarchy_returns_tool_facts_and_isolates_tools(tmp_path):
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "几何"}), AIMessage(content="已生成")],
            "compressor": [call("delegate_compressor_geometry", {"goal": "几何"}), report()],
            "compressor.geometry": [call("compressor_geometry_tool", {"value": 7}), report()],
        },
    )
    result = run(workflow, registry)
    assert result["final_result"] == "已生成"
    assert result["tool_results"][0]["data"] == {"value": 7}
    catalog = build_agent_catalog(registry)
    assert catalog["compressor.geometry"].tools == (("compressor", "compressor_geometry_tool"),)
    assert catalog["turbine.geometry"].tools == ()
    assert "turbine.geometry" not in catalog["compressor"].delegates
    assert catalog["chief"].tools == ()
    workflow.close()


def test_cross_component_handoff_keeps_authoritative_values(tmp_path):
    import json

    exact = {"pressure_pa": 183559.123456789, "run_id": "r_0123456789abcdef", "version": 3}
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "读取结果"}),
                call(
                    "delegate_turbine", {"goal": "复用边界", "input_refs": {"pressure_pa": 183559}}
                ),
                AIMessage(content="完成"),
            ],
            "compressor": [call("delegate_compressor_geometry", {"goal": "结果"}), report()],
            "compressor.geometry": [call("compressor_geometry_tool"), report()],
            "turbine": [report()],
        },
        lambda p, c: TaskResult(TaskStatus.SUCCESS, data=exact),
    )
    run(workflow, registry)
    handoff = json.loads(models["turbine"].seen[0][-1].content)
    assert handoff["authoritative_tool_facts"][0]["data"] == exact
    workflow.close()


def test_followup_parameters_are_retained_in_child_input(tmp_path):
    import json

    values = [float(i) + 0.123456789 for i in range(22)]
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "chief": [
                call("ask_user", {"question": "请提供完整参数"}),
                call("delegate_compressor", {"goal": "读取完整参数"}),
                AIMessage(content="完成"),
            ],
            "compressor": [report()],
        },
    )
    assert run(workflow, registry)["waiting_for_user"]
    run(workflow, registry, "params_22d=" + json.dumps(values))
    handoff = json.loads(models["compressor"].seen[0][-1].content)
    assert handoff["original_params_22d"] == values
    workflow.close()


def test_interrupt_reopen_does_not_repeat_completed_tool(tmp_path):
    calls = []

    def handler(p, c):
        calls.append(p.value)
        return TaskResult(TaskStatus.SUCCESS, data={"value": p.value})

    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "几何"}),
                call("ask_user", {"question": "继续吗？"}),
            ],
            "compressor": [call("delegate_compressor_geometry", {"goal": "几何"}), report()],
            "compressor.geometry": [call("compressor_geometry_tool", {"value": 9}), report()],
        },
        handler,
    )
    result = run(workflow, registry)
    assert result["waiting_for_user"]
    workflow.close()
    workflow, registry, _ = setup_graph(
        tmp_path, {"chief": [AIMessage(content="继续完成")]}, handler
    )
    result = run(workflow, registry, "继续")
    assert not result["waiting_for_user"]
    assert calls == [9]
    assert result["tool_results"][0]["data"]["value"] == 9
    workflow.close()


def test_solver_confirmation_resumes_before_side_effect(tmp_path):
    calls = []
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "求解", "allow_solver": True}),
                AIMessage(content="已完成"),
            ],
            "compressor": [
                call("delegate_compressor_simulation", {"goal": "求解", "allow_solver": True}),
                report(),
            ],
            "compressor.simulation": [call("cfd_simulation_tool"), report()],
        },
        lambda p, c: (calls.append(p.value) or TaskResult(TaskStatus.SUCCESS)),
        "cfd_simulation_tool",
    )
    result = run(workflow, registry)
    assert result["waiting_for_user"]
    assert calls == []
    result = run(workflow, registry, "确认")
    assert calls == [1]
    assert not result["waiting_for_user"]
    workflow.close()


def test_tool_failure_returns_fact_and_model_failure_propagates(tmp_path):
    def broken(p, c):
        raise ValueError("缺少几何")

    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "几何"}), AIMessage(content="缺少几何")],
            "compressor": [
                call("delegate_compressor_geometry", {"goal": "几何"}),
                report("failed"),
            ],
            "compressor.geometry": [call("compressor_geometry_tool"), report("failed")],
        },
        broken,
    )
    result = run(workflow, registry)
    assert result["tool_results"][0]["status"] == "error"
    workflow.close()
    workflow, registry, _ = setup_graph(tmp_path, {"chief": [RuntimeError("provider unavailable")]})
    with pytest.raises(RuntimeError, match="provider unavailable"):
        run(workflow, registry)
    workflow.close()


def test_cancel_waiting_graph_drops_old_confirmation(tmp_path):
    workflow, registry, _ = setup_graph(
        tmp_path, {"chief": [call("ask_user", {"question": "继续？"}), AIMessage(content="新请求")]}
    )
    assert run(workflow, registry)["waiting_for_user"]
    assert workflow.cancel("s_test")
    assert run(workflow, registry, "新任务")["final_result"] == "新请求"
    workflow.close()


def test_multiple_tools_execute_sequentially_without_repeating_after_interrupt(tmp_path):
    calls = []
    first = call("delegate_compressor", {"goal": "几何"}).tool_calls[0]
    second = call("ask_user", {"question": "继续吗？"}).tool_calls[0]
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                AIMessage(content="", tool_calls=[first, second]),
                call("delegate_compressor", {"goal": "几何"}),
                call("ask_user", {"question": "继续吗？"}),
                AIMessage(content="完成"),
            ],
            "compressor": [call("delegate_compressor_geometry", {"goal": "几何"}), report()],
            "compressor.geometry": [call("compressor_geometry_tool", {"value": 9}), report()],
        },
        lambda p, c: (calls.append(p.value) or TaskResult(TaskStatus.SUCCESS)),
    )
    assert run(workflow, registry)["waiting_for_user"]
    assert calls == [9]
    assert not run(workflow, registry, "继续")["waiting_for_user"]
    assert calls == [9]
    workflow.close()


def test_multiple_solver_calls_confirm_without_duplicate_execution(tmp_path):
    calls = []
    first = {**call("cfd_simulation_tool", {"value": 1}).tool_calls[0], "id": "solver_1"}
    second = {**call("cfd_simulation_tool", {"value": 2}).tool_calls[0], "id": "solver_2"}
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "求解", "allow_solver": True}),
                AIMessage(content="完成"),
            ],
            "compressor": [
                call("delegate_compressor_simulation", {"goal": "求解", "allow_solver": True}),
                report(),
            ],
            "compressor.simulation": [
                AIMessage(content="", tool_calls=[first, second]),
                AIMessage(content="", tool_calls=[first]),
                AIMessage(content="", tool_calls=[second]),
                report(),
            ],
        },
        lambda p, c: (calls.append(p.value) or TaskResult(TaskStatus.SUCCESS)),
        "cfd_simulation_tool",
    )
    assert run(workflow, registry)["waiting_for_user"]
    assert calls == []
    result = run(workflow, registry, "确认")
    assert calls == [1]
    assert result["waiting_for_user"]
    result = run(workflow, registry, "确认")
    assert calls == [1, 2]
    assert not result["waiting_for_user"]
    workflow.close()


def test_missing_structured_handoff_is_completed_without_repeating_tool(tmp_path):
    calls = []
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "几何"}), AIMessage(content="完成")],
            "compressor": [
                call("delegate_compressor_geometry", {"goal": "几何"}),
                AIMessage(content="已完成"),
                report(),
            ],
            "compressor.geometry": [
                call("compressor_geometry_tool", {"value": 7}),
                AIMessage(content="已生成"),
                report(),
            ],
        },
        lambda p, c: (calls.append(p.value) or TaskResult(TaskStatus.SUCCESS)),
    )
    assert run(workflow, registry)["final_result"] == "完成"
    assert calls == [7]
    workflow.close()


def test_repeated_questions_reopen_keeps_exact_parameters(tmp_path):
    import json

    values = [float(i) + 0.123456789 for i in range(22)]
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("ask_user", {"question": "参数？"}),
                call("ask_user", {"question": "图标题？"}),
            ],
        },
    )
    assert run(workflow, registry)["waiting_for_user"]
    assert run(workflow, registry, "params_22d=" + json.dumps(values))["waiting_for_user"]
    workflow.close()
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "绘制"}), turn_report()],
            "compressor": [report()],
        },
    )
    result = run(workflow, registry, "我的叶轮")
    assert not result["waiting_for_user"]
    handoff = json.loads(models["compressor"].seen[0][-1].content)
    assert handoff["original_params_22d"] == values
    workflow.close()


def test_provider_failure_next_turn_uses_new_input_and_keeps_completed_facts(tmp_path):
    import json
    from engine_agent.orchestration.adapters.langgraph.native_graph import NativeWorkflowError

    calls = []
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "旧几何任务"})],
            "compressor": [call("delegate_compressor_geometry", {"goal": "旧几何任务"})],
            "compressor.geometry": [
                call("compressor_geometry_tool", {"value": 17}),
                RuntimeError("provider unavailable"),
            ],
        },
        lambda p, c: (
            calls.append(p.value) or TaskResult(TaskStatus.SUCCESS, data={"value": p.value})
        ),
    )
    with pytest.raises(NativeWorkflowError) as failure:
        run(workflow, registry, "OLD generate geometry")
    assert failure.value.recovery_state["tool_results"][0]["data"]["value"] == 17
    workflow.close()
    workflow, registry, models = setup_graph(tmp_path, {"chief": [turn_report("只解释物理")]})
    result = run(workflow, registry, "NEW explain physics only")
    messages = models["chief"].seen[0]
    assert messages[-1].content == "NEW explain physics only"
    assert any("17" in str(message.content) for message in messages)
    assert calls == [17]
    assert result["workflow_status"] == "completed"
    workflow.close()


@pytest.mark.parametrize("final_status", ["completed", "partial", "failed"])
def test_final_status_uses_current_request_and_preserves_retry_results(tmp_path, final_status):
    attempts = []

    def handler(payload, _context):
        attempts.append(payload.value)
        return TaskResult(
            TaskStatus.ERROR if payload.value == 1 else TaskStatus.SUCCESS,
            message="bad" if payload.value == 1 else "ok",
        )

    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [
                call("delegate_compressor", {"goal": "几何"}),
                turn_report(
                    "结果", final_status, ["未完成项"] if final_status != "completed" else []
                ),
            ],
            "compressor": [call("delegate_compressor_geometry", {"goal": "几何"}), report()],
            "compressor.geometry": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            **call("compressor_geometry_tool", {"value": 1}).tool_calls[0],
                            "id": "attempt1",
                        }
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            **call("compressor_geometry_tool", {"value": 2}).tool_calls[0],
                            "id": "attempt2",
                        }
                    ],
                ),
                report(),
            ],
        },
        handler,
    )
    result = run(workflow, registry)
    assert result["workflow_status"] == final_status
    assert bool(result["error_message"]) == (final_status == "failed")
    assert attempts == [1, 2]
    workflow.close()
    workflow, registry, _ = setup_graph(tmp_path, {"chief": [turn_report("你好")]})
    followup = run(workflow, registry, "你好")
    assert followup["workflow_status"] == "completed"
    assert followup["tool_results"] == []
    workflow.close()


def test_all_tools_failed_cannot_report_completed(tmp_path):
    workflow, registry, _ = setup_graph(
        tmp_path,
        {
            "chief": [call("delegate_compressor", {"goal": "几何"}), turn_report("工具失败")],
            "compressor": [
                call("delegate_compressor_geometry", {"goal": "几何"}),
                report("failed"),
            ],
            "compressor.geometry": [call("compressor_geometry_tool"), report("failed")],
        },
        lambda p, c: TaskResult(TaskStatus.ERROR, message="missing geometry"),
    )
    result = run(workflow, registry)
    assert result["workflow_status"] == "failed"
    assert result["error_message"] == "missing geometry"
    workflow.close()


def test_chief_receives_current_workspace_without_forcing_routing(tmp_path):
    prompts = []
    for component in ("turbine", "combustion"):
        workflow, registry, models = setup_graph(
            tmp_path / component,
            {
                "chief": [turn_report("需要按当前工作区设计")],
            },
        )
        request = state("按默认设置设计")
        request["workspace_component_id"] = component
        with bind_tool_execution(registry, ExecutionContext("s_test", "e_test", "t_test")):
            workflow.run_turn(request)
        prompts.append(models["chief"].seen[0][0].content)
        assert f'"workspace_component_id": "{component}"' in prompts[-1]
        assert "明确指定部件或跨部件任务时以用户请求为准" in prompts[-1]
        workflow.close()
    assert prompts[0] != prompts[1]
