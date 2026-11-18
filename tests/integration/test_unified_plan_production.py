"""正式 HTTP/request scope 接入原生图；受控模型只替代网络，工具保留真实合同。"""

from collections import defaultdict
from dataclasses import replace
from itertools import count
import json
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from engine_agent.compatibility.legacy_tool_invoker import LegacyToolInvoker
from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.orchestration.agent_catalog import TOOL_OWNERS
from engine_agent.web.factory import create_app

_call_ids = count()


def _call(name, args=None):
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": name,
                "args": args or {},
                "id": f"call_{next(_call_ids)}",
                "type": "tool_call",
            }
        ],
    )


def _report():
    return _call("HandoffResult", {"status": "completed", "summary": "已完成委派", "missing": []})


class ScriptedModel(BaseChatModel):
    responses: list[Any]
    cursor: int = 0
    seen: list[Any] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "native-production-contract"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages)
        response = self.responses[self.cursor]
        self.cursor += 1
        if callable(response):
            response = response(messages)
        return ChatResult(generations=[ChatGeneration(message=response)])


def _facts(messages):
    facts = []
    for message in messages:
        if not isinstance(message, (HumanMessage, ToolMessage)) or not isinstance(
            message.content, str
        ):
            continue
        try:
            value = json.loads(message.content)
        except ValueError:
            continue
        if isinstance(value, dict):
            facts.extend(value.get("authoritative_tool_facts", []))
            facts.extend(value.get("facts", []))
            if "tool_fact" in value:
                facts.append(value["tool_fact"])
    return facts


def _latest(messages, tool):
    return next(fact["data"] for fact in reversed(_facts(messages)) if fact["tool"] == tool)


def _arguments(tool, messages):
    if tool == "overall_design_tool":
        return {"candidate_count": 2, "user_parameter_sources": {"candidate_count": "生成2个总体方案"}}
    if tool == "blade_design_tool":
        return {"MassOut": 0.88, "IsEff2": 0.75, "PressRatio": 4.68, "top_k": 1}
    if tool in {"blade_performance_evaluation_tool", "compressor_geometry_tool"}:
        # 模型只接收方案引用，参数由程序从受管来源补齐。
        assert _latest(messages, "blade_design_tool")["active_design_ref"]
        return {}
    if tool in {"blade_visualization_tool", "turbine_visualization_tool"}:
        geometry = (
            "compressor_geometry_tool"
            if tool == "blade_visualization_tool"
            else "turbine_geometry_tool"
        )
        return {"geometry_reference": _latest(messages, geometry)["geometry_reference"]}
    if tool == "cfd_simulation_tool":
        design = _latest(messages, "blade_design_tool")
        return {
            "csv_path": design["design_csv_path"],
            "task_id": design["task_id"],
            "version": 1,
            "max_iterations": 10,
        }
    if tool == "combustion_design_tool":
        return {"candidate_count": 1}
    if tool in {
        "combustion_geometry_tool",
        "combustion_visualization_tool",
        "combustion_simulation_tool",
    }:
        return {"geometry_id": _latest(messages, "combustion_design_tool")["geometry_id"]}
    if tool == "turbine_design_tool":
        return {"candidate_count": 1}
    if tool in {
        "turbine_geometry_tool",
        "turbine_performance_evaluation_tool",
        "turbine_simulation_tool",
    }:
        assert _latest(messages, "turbine_design_tool")["active_design_ref"]
        return {}
    if tool == "overall_pipeline_summary_tool":
        facts = _facts(messages)
        errors = [
            (fact["tool"], fact.get("message"))
            for fact in facts
            if not fact.get("data", {}).get("run_id")
        ]
        assert not errors, errors
        return {
            "pipeline_status": "partial",
            "overall_run_id": _latest(messages, "overall_design_tool")["run_id"],
            "target": {},
            "target_bridge": {},
            "solver_policy": {"full_access_mode": True},
            "component_runs": {
                component: [f["data"]["run_id"] for f in facts if f["component"] == component]
                for component in ("performance", "compressor", "combustion", "turbine")
            },
            "component_statuses": {"compressor": "partial"},
            # 汇总模型保留收到的原始事实；此处不模拟旧规则的指标回退与验收逻辑。
            "component_performance": {
                "compressor": {"tool_facts": [f for f in facts if f["component"] == "compressor"]}
            },
        }
    raise AssertionError(f"unscripted tool: {tool}")


@pytest.fixture
def native_app(isolated_container):
    workflows = []

    def install(stages, *, ask_after=False):
        scripts = defaultdict(list)
        for component, tool in stages:
            role = "chief" if component == "performance" else component
            identity = f"{role}.{TOOL_OWNERS[component, tool]}"
            handoff = {"goal": f"执行 {tool}", "allow_solver": True}
            if role == "chief":
                scripts["chief"].append(_call("delegate_" + identity.replace(".", "_"), handoff))
            else:
                scripts["chief"].append(_call("delegate_" + role, handoff))
                scripts[role].extend(
                    [_call("delegate_" + identity.replace(".", "_"), handoff), _report()]
                )
            scripts[identity].extend(
                [lambda messages, tool=tool: _call(tool, _arguments(tool, messages)), _report()]
            )
        if ask_after:
            scripts["chief"].append(_call("ask_user", {"question": "是否继续查看结果？"}))
        scripts["chief"].append(
            _call("TurnResult", {"status": "completed", "summary": "请求已完成", "issues": []})
        )
        models = {name: ScriptedModel(responses=responses) for name, responses in scripts.items()}
        fallback = ScriptedModel(responses=[])
        workflow = NativeAgentWorkflow(
            settings=isolated_container.settings,
            checkpoint_path=isolated_container.runtime_paths.data_dir / "native-production.sqlite3",
            model_factory=lambda identity, mode: models.get(identity, fallback),
        )
        workflows.append(workflow)
        app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
        app.extensions["engine_agent.web_services"].runtime_config.workflow = workflow
        return app.test_client(), workflow, models

    yield install
    for workflow in workflows:
        workflow.close()


def _install_fake_tools(container, monkeypatch, *, omit_compressor_performance=False):
    from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
    from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space

    space = load_parameter_space()
    turbine_params = [(low + high) / 2 for low, high in zip(space.lower, space.upper)]
    calls = []
    design_sources = {}
    from engine_agent.tooling.adapters.request_execution import RequestToolExecution

    original_prepare = RequestToolExecution.prepare_tool_input

    def prepare(execution, component, tool, payload, *, input_refs=None):
        reference = (input_refs or {}).get(component, {})
        source = design_sources.get(reference.get("run_id"))
        if source is None:
            return original_prepare(execution, component, tool, payload, input_refs=input_refs)
        # 替身模拟按引用读取工程数据；保留正式 Schema 校验及真实请求调用边界。
        field = "params_22d" if component == "compressor" else "params_66d"
        values = dict(payload)
        if field in execution.registry.get(component, tool).input_model.model_fields:
            values.setdefault(field, [source] if tool == "blade_performance_evaluation_tool" else source)
        return original_prepare(execution, component, tool, values, input_refs={})

    monkeypatch.setattr(RequestToolExecution, "prepare_tool_input", prepare)

    def handler(spec, payload, context):
        checkpoint = container.session_repository.get_checkpoint(context.session_id)
        # 原生工具节点由独立 SqliteSaver 恢复，应用检查点保留 accepted，
        # 不再为同一工具维护第二套 before_tool/after_tool 协议。
        assert checkpoint["stage"] == "accepted"
        assert context.metadata.get("checkpoint_callback") is None
        assert context.metadata["run_manager"] is container.run_manager
        assert context.metadata["session_repository"] is container.session_repository
        calls.append((spec.component, spec.name, payload.model_dump()))
        run = container.run_manager.start(
            session_id=context.session_id,
            turn_id=context.turn_id,
            execution_id=context.execution_id,
            design_task_id=f"{context.execution_id}-{len(calls)}",
            scheme_index=1,
            design_version=1,
            kind=f"{spec.component}_{spec.capability}",
        )
        container.run_manager.transition(run.run_id, "succeeded")
        data = {"run_id": run.run_id}
        if spec.name == "overall_design_tool":
            data["candidates"] = [
                {
                    "rank": 1,
                    "design_params": {"Compressor_pr": 4.6},
                    "performance": {"Actual_Thrust": 400},
                }
            ]
        elif spec.name == "blade_design_tool":
            data.update(
                task_id=context.execution_id,
                scheme_count=1,
                design_csv_path=str(
                    context.metadata["run_manager"].runtime_paths.data_dir / "design.csv"
                ),
                designs=[{"rank": 1, "params_22d": list(BLADE_22D_BASELINE)}],
            )
        elif spec.name == "blade_performance_evaluation_tool":
            data.update(
                predicted_performance={"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.75},
                source_kind="surrogate",
                solver_executed=False,
                eligible_for_acceptance=False,
            )
        elif spec.name == "combustion_design_tool":
            data.update(geometry_id="scheme_01", candidate_count=1)
        elif spec.name == "turbine_design_tool":
            data.update(params_66d=turbine_params, candidate_count=1)
        elif spec.name == "turbine_performance_evaluation_tool":
            data["performance"] = {
                "mass_flow": 0.863,
                "expansion_ratio": 2.073,
                "efficiency": 0.874,
            }
        elif spec.name in {"compressor_geometry_tool", "turbine_geometry_tool"}:
            data["geometry_reference"] = "/api/artifacts/a_0000000000000100"
        elif spec.name == "overall_pipeline_summary_tool":
            data["summary"] = payload.model_dump()
        if "simulation" in spec.name:
            data.update(
                results_usable=True,
                accepted=False,
                source_kind="cfd",
                solver_executed=True,
                eligible_for_acceptance=True,
                performance={"mass_flow": 0.7, "efficiency": 0.6},
            )
        if spec.name == "cfd_simulation_tool":
            data["performance"] = {"MassOut": 0.7, "PressRatio": 4.0, "IsEff2": 0.6}
            data["demo_performance"] = {"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.75}
            if omit_compressor_performance:
                data.pop("performance")
        if "visualization" in spec.name:
            data.update(
                visualization_path="/api/artifacts/a_0000000000000101",
                visualization_json_path="/api/artifacts/a_0000000000000102",
            )
        if spec.name in {"blade_design_tool", "turbine_design_tool"}:
            data["active_design_ref"] = {"run_id": run.run_id, "source_run_id": run.run_id}
            design_sources[run.run_id] = (
                list(BLADE_22D_BASELINE) if spec.component == "compressor" else turbine_params
            )
        return TaskResult(TaskStatus.SUCCESS, data=data)

    for spec in container.registry.query():
        monkeypatch.setitem(
            container.registry._tools,
            spec.key,
            replace(
                spec, handler=lambda payload, context, spec=spec: handler(spec, payload, context)
            ),
        )
    monkeypatch.setattr(
        LegacyToolInvoker, "invoke", lambda *a, **k: pytest.fail("unbound production invocation")
    )
    return calls


def _post(client, session, message, component="performance"):
    saved = client.post(
        "/api/sessions/save", json={"session_id": session, "full_access_mode": True}
    )
    assert saved.status_code == 200
    return client.post(
        "/api/chat",
        json={
            "session_id": session,
            "message": message,
            "component_id": component,
            "planning_mode": "fast",
        },
    )


def _state(container, session, calls):
    checkpoint = container.session_repository.get_checkpoint(session)
    assert checkpoint["stage"] == "terminal"
    state = checkpoint["state"]
    assert state["native_checkpointing"]
    assert len(state["_turn_run_ids"]) == len(calls)
    assert [fact["tool"] for fact in state["tool_results"]] == [name for _, name, _ in calls]
    runs = container.session_repository.list_runs(session_id=session)
    assert {run["run_id"] for run in runs} == set(state["_turn_run_ids"])
    assert len({run["turn_id"] for run in runs}) == 1
    assert all(run["status"] == "succeeded" for run in runs)
    return state


def test_overall_design_uses_native_request_scope_and_checkpoint(
    isolated_container, monkeypatch, native_app
):
    calls = _install_fake_tools(isolated_container, monkeypatch)
    client, workflow, _ = native_app([("performance", "overall_design_tool")])
    response = _post(client, "production-plan", "生成2个总体方案")
    assert response.status_code == 200, isolated_container.session_repository.get_checkpoint(
        "production-plan"
    )["state"].get("tool_results")
    assert len(calls) == 1
    assert calls[0][2]["candidate_count"] == 2
    state = _state(isolated_container, "production-plan", calls)
    assert (
        state["component_workspaces"]["performance"]["component_state"]["candidates"][0]["rank"]
        == 1
    )
    assert (
        workflow.checkpointer.get_tuple({"configurable": {"thread_id": "production-plan"}})
        is not None
    )


@pytest.mark.parametrize(
    "component,message,stages",
    [
        (
            "combustion",
            "生成燃烧室方案并可视化",
            [
                ("combustion", "combustion_design_tool"),
                ("combustion", "combustion_visualization_tool"),
            ],
        ),
        (
            "turbine",
            "生成涡轮方案并评估、生成几何和可视化",
            [
                ("turbine", "turbine_design_tool"),
                ("turbine", "turbine_performance_evaluation_tool"),
                ("turbine", "turbine_geometry_tool"),
                ("turbine", "turbine_visualization_tool"),
            ],
        ),
        (
            "performance",
            "燃烧室选型和展示，然后涡轮设计和评估，不运行CFD",
            [
                ("combustion", "combustion_design_tool"),
                ("combustion", "combustion_visualization_tool"),
                ("turbine", "turbine_design_tool"),
                ("turbine", "turbine_performance_evaluation_tool"),
            ],
        ),
    ],
)
def test_component_and_cross_component_native_graph(
    component, message, stages, isolated_container, monkeypatch, native_app
):
    calls = _install_fake_tools(isolated_container, monkeypatch)
    client, _, _ = native_app(stages)
    response = _post(client, "component-production", message, component)
    assert response.status_code == 200, response.json
    assert [(component, name) for component, name, _ in calls] == stages
    state = _state(isolated_container, "component-production", calls)
    assert set(state["component_workspaces"]) >= {component for component, _ in stages}


@pytest.mark.parametrize(
    "omit_compressor_performance", [False, True], ids=["rejected-cfd", "missing-cfd-performance"]
)
def test_whole_engine_native_graph_preserves_authoritative_facts(
    isolated_container, monkeypatch, native_app, omit_compressor_performance
):
    calls = _install_fake_tools(
        isolated_container, monkeypatch, omit_compressor_performance=omit_compressor_performance
    )
    stages = [
        ("performance", "overall_design_tool"),
        ("compressor", "blade_design_tool"),
        ("compressor", "blade_performance_evaluation_tool"),
        ("compressor", "compressor_geometry_tool"),
        ("compressor", "blade_visualization_tool"),
        ("compressor", "cfd_simulation_tool"),
        ("combustion", "combustion_design_tool"),
        ("combustion", "combustion_visualization_tool"),
        ("combustion", "combustion_simulation_tool"),
        ("turbine", "turbine_design_tool"),
        ("turbine", "turbine_performance_evaluation_tool"),
        ("turbine", "turbine_geometry_tool"),
        ("turbine", "turbine_visualization_tool"),
        ("turbine", "turbine_simulation_tool"),
        ("performance", "overall_pipeline_summary_tool"),
    ]
    client, _, models = native_app(stages)
    response = _post(
        client, "whole-production", "总体设计后依次设计、评估、展示并仿真三个部件，最后汇总结果"
    )
    assert response.status_code == 200, response.json
    assert [(component, name) for component, name, _ in calls] == stages
    state = _state(isolated_container, "whole-production", calls)
    assert set(state["component_workspaces"]) == {
        "performance",
        "compressor",
        "combustion",
        "turbine",
    }
    delivered = _facts(models["chief.visualization"].seen[0])
    cfd = next(fact["data"] for fact in delivered if fact["tool"] == "cfd_simulation_tool")
    surrogate = next(
        fact["data"] for fact in delivered if fact["tool"] == "blade_performance_evaluation_tool"
    )
    assert cfd["source_kind"] == "cfd" and cfd["accepted"] is False
    assert cfd["demo_performance"]["MassOut"] == 0.88
    assert ("performance" in cfd) is not omit_compressor_performance
    if not omit_compressor_performance:
        assert cfd["performance"]["MassOut"] == 0.7
    assert surrogate["source_kind"] == "surrogate"
    assert surrogate["eligible_for_acceptance"] is False
    assert surrogate["predicted_performance"]["MassOut"] == 0.88
    summary_facts = calls[-1][2]["component_performance"]["compressor"]["tool_facts"]
    assert next(f["data"] for f in summary_facts if f["tool"] == "cfd_simulation_tool") == cfd


def test_compressor_native_graph_keeps_identity_and_does_not_replay_on_resume(
    isolated_container, monkeypatch, native_app
):
    calls = _install_fake_tools(isolated_container, monkeypatch)
    client, _, _ = native_app([("compressor", "blade_design_tool")], ask_after=True)
    first = _post(
        client,
        "compressor-production",
        "设计压气机1个方案，流量0.88、压比4.68、效率0.75",
        "compressor",
    )
    assert first.status_code == 200, first.json
    assert first.json["requires_user_input"]
    resumed = _post(client, "compressor-production", "继续查看结果", "compressor")
    assert resumed.status_code == 200, resumed.json
    assert len(calls) == 1
    checkpoint = isolated_container.session_repository.get_checkpoint("compressor-production")
    assert checkpoint["stage"] == "terminal"
    state = checkpoint["state"]
    assert state["_turn_run_ids"] == []  # 恢复轮次没有重复启动工程任务。
    assert (
        len(isolated_container.session_repository.list_runs(session_id="compressor-production"))
        == 1
    )
    fact = state["tool_results"][0]
    assert fact["component"] == "compressor"
    assert fact["status"] == "success"
    assert fact["data"]["scheme_count"] == 1
    assert fact["fact_id"].startswith("compressor.design:")
