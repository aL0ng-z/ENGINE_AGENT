"""第二轮审查：原生候选决策、方案继承及请求级终态。"""

import csv
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langgraph.config import get_config
from pydantic import Field

from engine_agent.orchestration.adapters.langgraph.native_context import compact_fact
from engine_agent.orchestration.adapters.langgraph.native_graph import (
    NativeAgentWorkflow,
    TurnResult,
)
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus, ToolSpec
from engine_agent.tooling.registry import ToolRegistry
from test_native_graph import (
    Params,
    ScriptedModel,
    call,
    report,
    run,
    setup_graph,
    state,
    turn_report,
)


class DecisionModel(ScriptedModel):
    request_ids: list[str] = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.request_ids.append(get_config()["configurable"]["engineering_request_id"])
        if callable(self.responses[self.cursor]):
            self.responses[self.cursor] = self.responses[self.cursor](messages)
        return super()._generate(messages, **kwargs)


def test_frontend_returns_complete_result_and_each_turn_has_fresh_scope(tmp_path):
    model = DecisionModel(
        responses=[turn_report(status="partial", issues=["pending"]), turn_report()]
    )
    workflow = NativeAgentWorkflow(
        settings=None, checkpoint_path=tmp_path / "front.sqlite3", model_factory=lambda *_: model
    )
    try:
        results = [
            workflow.converse(
                {},
                history=[{"role": "user", "content": "hello"}],
                submit_task=lambda *_: {},
                list_tasks=lambda: [],
                reply_to_task=lambda *_: {},
            )
            for _ in range(2)
        ]
        assert all(isinstance(result, TurnResult) for result in results)
        assert results[0].status == "partial" and results[0].issues == ["pending"]
        assert results[1].status == "completed"
        assert len(set(model.request_ids)) == 2
    finally:
        workflow.close()


def test_fallback_does_not_count_an_earlier_requests_success(tmp_path):
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "chief": [],
            "compressor": [call("delegate_compressor_geometry", {"goal": "geometry"}), report()],
            "compressor.geometry": [call("compressor_geometry_tool"), report()],
        },
    )
    models["chief"] = DecisionModel(
        responses=[
            call("delegate_compressor", {"goal": "first task"}),
            turn_report(),
            *[AIMessage(content="plain") for _ in range(3)],
        ]
    )
    try:
        assert run(workflow, registry, "first task")["workflow_status"] == "completed"
        result = run(workflow, registry, "unrelated second task")
        assert result["workflow_status"] == "failed"
        assert result["tool_results"] == []
        assert len(set(models["chief"].request_ids)) == 2
    finally:
        workflow.close()


def test_fallback_keeps_this_requests_success_as_partial(tmp_path):
    workflow, registry, models = setup_graph(
        tmp_path,
        {
            "chief": [],
            "compressor": [call("delegate_compressor_geometry", {"goal": "geometry"}), report()],
            "compressor.geometry": [call("compressor_geometry_tool"), report()],
        },
    )
    models["chief"] = DecisionModel(
        responses=[
            call("delegate_compressor", {"goal": "geometry"}),
            *[AIMessage(content="plain") for _ in range(3)],
        ]
    )
    try:
        result = run(workflow, registry)
        assert result["workflow_status"] == "partial"
        assert result["tool_results"][0]["status"] == "success"
        assert result["tool_results"][0]["request_id"] == models["chief"].request_ids[0]
    finally:
        workflow.close()


def _overall_candidates():
    return [
        {
            "candidate_id": 100 + index,
            "rank": index,
            "design_status": "success",
            "design_converged": index != 10,
            "feasible": index != 10,
            "performance": {"SFC": 0.2 - index * 0.005, "Actual_Thrust": 400.123456789},
            "target": {"Thrust": 400.123456789},
            "params_22d": [index] * 22,
            "design_params": {"large": [0] * 1000},
            "input_refs": {"overall_run_id": "r_overall", "candidate_id": 100 + index},
            "target_bridge": {
                "compressor": {"IsEff2": 0.75, "MassOut": 0.7 + index / 100, "PressRatio": 4.67},
                "component_simulation_boundaries": {
                    "turbine": {"outlet_static_pressure_pa": 73091.70324840682 + index}
                },
                "component_interfaces": {
                    "turbine": {"outlet": {"total_pressure_pa": 81182.191 + index}}
                },
            },
        }
        for index in range(1, 11)
    ]


@pytest.mark.parametrize("field", ["candidates", "ranked_candidates", "designs"])
def test_all_candidate_indexes_and_exact_references_survive_projection(field):
    candidates = _overall_candidates()
    candidates[0]["input_refs"]["schemes"] = [{"scheme_index": i} for i in range(12)]
    candidates[0]["targets"] = [{"value": i / 13} for i in range(12)]
    candidates[0]["component_interfaces"] = {"large": "x" * 100000}
    candidates[0]["target_bridge"]["extra_derived_data"] = ["x" * 10000] * 12
    fact = {"component": "performance", "tool": "overall_design_tool", "data": {field: candidates}}
    original = deepcopy(fact)
    projected = compact_fact(fact)["data"][field]
    assert len(projected) == 10
    for source, summary in zip(candidates, projected, strict=True):
        for key in (
            "candidate_id",
            "rank",
            "design_status",
            "design_converged",
            "feasible",
            "performance",
            "target",
            "input_refs",
        ):
            assert summary[key] == source[key]
        assert "params_22d" not in summary and "design_params" not in summary
        assert "component_interfaces" not in summary
        assert summary["target_bridge"] == {
            key: source["target_bridge"][key]
            for key in ("compressor", "component_simulation_boundaries")
        }
    assert projected[0]["targets"] == candidates[0]["targets"]
    assert fact == original


def test_native_model_selects_nondefault_candidate_and_program_inherits_its_targets(tmp_path):
    from engine_agent.engineering.compressor.design.tool import BladeDesignInput

    candidates = _overall_candidates()
    data = {"run_id": "r_overall", "candidates": candidates, "best_design": candidates[0]}
    observed = []

    def choose(messages):
        facts = [
            fact
            for message in messages
            if message.type == "tool"
            for fact in json.loads(message.content).get("facts", [])
        ]
        visible = next(
            fact["data"]["candidates"] for fact in facts if fact["tool"] == "overall_design_tool"
        )
        assert len(visible) == 10
        selected = min(
            (candidate for candidate in visible if candidate["feasible"]),
            key=lambda candidate: candidate["performance"]["SFC"],
        )
        assert selected["target_bridge"]["component_simulation_boundaries"]["turbine"] == {
            "outlet_static_pressure_pa": 73100.70324840682
        }
        return call(
            "delegate_compressor",
            {"goal": "use the lowest SFC candidate", "input_refs": selected["input_refs"]},
        )

    scripts = {
        "chief": [
            call("delegate_chief_design", {"goal": "generate ten candidates"}),
            choose,
            turn_report(),
        ],
        "chief.design": [call("overall_design_tool"), report()],
        "compressor": [
            call("delegate_compressor_design", {"goal": "inherit selected targets"}),
            report(),
        ],
        "compressor.design": [call("blade_design_tool"), report()],
    }
    models = {name: DecisionModel(responses=script) for name, script in scripts.items()}
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            "overall_design_tool",
            "performance",
            "design",
            Params,
            lambda p, c: TaskResult(TaskStatus.SUCCESS, data=data),
            "generate",
        )
    )
    registry.register(
        ToolSpec(
            "blade_design_tool",
            "compressor",
            "design",
            BladeDesignInput,
            lambda p, c: observed.append((p.MassOut, c.metadata["input_refs"]["candidate_id"]))
            or TaskResult(TaskStatus.SUCCESS),
            "design",
        )
    )
    workflow = NativeAgentWorkflow(
        settings=SimpleNamespace(context_window_tokens=16000),
        checkpoint_path=tmp_path / "choose.sqlite3",
        model_factory=lambda name, mode: models.get(name, ScriptedModel(responses=[report()])),
    )
    try:
        with bind_tool_execution(registry, ExecutionContext("s_test", "e_test", "t_test")):
            result = workflow.run_turn(
                state("generate ten candidates and use the feasible one with lowest SFC"),
                history=[
                    {"role": "user", "content": "OLD_HISTORY_SENTINEL " * 5000},
                    {"role": "assistant", "content": "previous answer"},
                ],
            )
        assert observed == [(pytest.approx(0.79), 109)]
        assert result["tool_results"][0]["data"]["candidates"] == candidates
        assert all(
            "OLD_HISTORY_SENTINEL" not in message.content for message in models["chief"].seen[0]
        )
        assert len({scope for model in models.values() for scope in model.request_ids}) == 1
    finally:
        workflow.close()


def test_canonical_bridge_is_identical_at_top_level_and_for_nondefault_candidate():
    from engine_agent.orchestration.presentation.overall_inputs import bind_overall_inputs

    candidates = _overall_candidates()
    selected = candidates[8]
    bridge = selected["target_bridge"]
    fact = {
        "component": "performance", "tool": "overall_design_tool",
        "data": {
            "run_id": "r_overall", "candidates": candidates,
            "best_design": selected, "target_bridge": bridge,
        },
    }
    projected = compact_fact(fact)["data"]
    visible = projected["candidates"][8]["target_bridge"]
    assert visible == projected["target_bridge"] == projected["best_design"]["target_bridge"]
    assert "component_interfaces" not in visible
    payload, refs = bind_overall_inputs(
        "turbine", "turbine_simulation_tool", {}, selected["input_refs"], [fact]
    )
    assert payload["outlet_static_pressure_pa"] == 73100.70324840682
    assert refs["overall_simulation_boundaries"] == visible["component_simulation_boundaries"]["turbine"]


def test_non_design_point_support_reaches_chief_simulation_with_exact_inputs(tmp_path):
    from engine_agent.engineering.performance.adapters.inbound.tool_specs import OverallWeakCouplingInput
    from engine_agent.orchestration.agent_catalog import build_agent_catalog

    observed = []
    refs = {"overall_run_id": "r_0123456789abcdef", "candidate_id": 41}

    def follow_support(messages):
        handoff = json.loads(messages[-1].content)
        assert handoff["status"] == "needs_support" and handoff["missing"] == ["非设计点计算"]
        return call("delegate_chief_simulation", {"goal": "9000 m、Ma 0.7、58000 rpm非设计点", "input_refs": refs})

    models = {
        "chief": DecisionModel(responses=[
            call("delegate_chief_design", {"goal": "总体设计与非设计点"}),
            follow_support, turn_report(),
        ]),
        "chief.design": ScriptedModel(responses=[call("overall_design_tool"), call("HandoffResult", {
            "status": "needs_support", "summary": "总体方案已有，非设计点需仿真专家",
            "missing": ["非设计点计算"],
        })]),
        "chief.simulation": ScriptedModel(responses=[call("overall_weak_coupling_tool", {
            **refs, "altitude_m": 9000.0, "mach": 0.7, "shaft_speed_rpm": 58000.0,
        }), report()]),
    }
    registry = ToolRegistry()
    registry.register(ToolSpec(
        "overall_design_tool", "performance", "design", Params,
        lambda p, c: TaskResult(TaskStatus.SUCCESS, data={
            "run_id": refs["overall_run_id"], "candidates": [{
                "candidate_id": 41, "target_bridge": {"compressor": {"MassOut": 0.88}}
            }],
        }), "design",
    ))
    registry.register(ToolSpec(
        "overall_weak_coupling_tool", "performance", "simulation", OverallWeakCouplingInput,
        lambda p, c: observed.append(p.model_dump()) or TaskResult(TaskStatus.SUCCESS), "offdesign",
    ))
    workflow = NativeAgentWorkflow(
        settings=None, checkpoint_path=tmp_path / "offdesign.sqlite3",
        model_factory=lambda name, mode: models.get(name, ScriptedModel(responses=[report()])),
    )
    try:
        assert "非设计点" in build_agent_catalog(registry)["chief.simulation"].description
        result = run(workflow, registry, "已有总体方案，加算9000m、0.7、58000rpm非设计点")
        assert result["workflow_status"] == "completed"
        assert len(observed) == 1
        assert observed[0] == {**refs, "altitude_m": 9000.0, "mach": 0.7, "shaft_speed_rpm": 58000.0, "control_steps": 5}
    finally:
        workflow.close()


@pytest.mark.parametrize(
    "reference,arguments,expected",
    [
        ({"scheme_index": 2}, {}, 2),
        ({"candidate_id": 7}, {}, 2),
        ({"scheme_index": 2, "candidate_id": 7}, {}, 2),
        ({"candidate_id": 7}, {"scheme_index": 1}, None),
    ],
)
def test_native_turbine_geometry_selects_exact_published_candidate(
    isolated_container, tmp_path, monkeypatch, reference, arguments, expected
):
    from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space

    container = isolated_container
    container.session_registry.save("s_test")
    container.session_repository.begin_turn("s_test", "t_test", status="running")
    space = load_parameter_space()
    parameters = [
        [low + fraction * (high - low) for low, high in zip(space.lower, space.upper)]
        for fraction in (0.4, 0.6)
    ]
    source = container.run_manager.start(
        session_id="s_test",
        turn_id="t_test",
        execution_id="e_source",
        design_task_id="source",
        scheme_index=1,
        design_version=1,
        kind="turbine_design",
    )
    bundle = source.work_path(container.runtime_paths, "bundle")
    bundle.mkdir()
    with (bundle / "ranked_top_k.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["rank", "candidate_id", *space.names])
        writer.writeheader()
        for rank, candidate, values in zip((1, 2), (3, 7), parameters, strict=True):
            writer.writerow(
                {"rank": rank, "candidate_id": candidate, **dict(zip(space.names, values))}
            )
    (bundle / "target.json").write_text(
        json.dumps({"mass_flow": 0.86, "expansion_ratio": 2.07, "efficiency": 0.87}),
        encoding="utf-8",
    )
    container.run_manager.publish_from_work(
        source,
        bundle,
        session_id="s_test",
        turn_id="t_test",
        execution_id="e_source",
        kind="turbine_design",
        include_all_files=True,
    )
    observed = []
    spec = container.tool_registry.get("turbine", "turbine_geometry_tool")
    monkeypatch.setitem(
        container.tool_registry._tools,
        spec.key,
        replace(spec, handler=lambda p, c: observed.append(p) or TaskResult(TaskStatus.SUCCESS)),
    )
    scripts = {
        "chief": [call("delegate_turbine", {"goal": "geometry"}), turn_report()],
        "turbine": [call("delegate_turbine_geometry", {"goal": "geometry"}), report()],
        "turbine.geometry": [call("turbine_geometry_tool", arguments), report()],
    }
    models = {name: ScriptedModel(responses=script) for name, script in scripts.items()}
    workflow = NativeAgentWorkflow(
        settings=container.settings,
        checkpoint_path=tmp_path / "selection.sqlite3",
        model_factory=lambda name, mode: models.get(name, ScriptedModel(responses=[report()])),
    )
    request = state("generate geometry for the selected turbine candidate")
    request["input_refs"] = {"turbine": {"run_id": source.run_id, **reference}}
    try:
        with container.agent_execution_scope(
            session_id="s_test", execution_id="e_test", turn_id="t_test"
        ):
            result = workflow.run_turn(request)
        if expected is None:
            assert observed == []
            assert result["tool_results"][0]["status"] == "error"
            assert "没有唯一匹配" in result["tool_results"][0]["message"]
        else:
            assert observed[0].scheme_index == expected
            assert observed[0].params_66d == pytest.approx(parameters[expected - 1])
        # 正式工具直接接收完整参数时仍维持默认方案 1。
        context = container.execution_context(
            session_id="s_test", execution_id="e_direct", turn_id="t_test"
        )
        container.invoke_registered_tool(
            "turbine", "turbine_geometry_tool", {"params_66d": parameters[0]}, context=context
        )
        assert observed[-1].scheme_index == 1
    finally:
        workflow.close()
