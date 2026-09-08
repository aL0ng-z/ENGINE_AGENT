"""从正式 HTTP/request scope 验证迁移路径真实进入统一用例。"""

from dataclasses import replace

import pytest

from engine_agent.agents.component_expert import component_expert_node
from engine_agent.compatibility.legacy_tool_invoker import LegacyToolInvoker
from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.web.factory import create_app
from engine_agent.orchestration.adapters.langgraph.graph import create_multi_agent_app


def test_overall_design_uses_real_plan_executor_and_request_checkpoint(
    isolated_container, monkeypatch
):
    container = isolated_container
    calls = []

    def forbidden(*args, **kwargs):
        pytest.fail("production request entered the unbound compatibility invoker")

    monkeypatch.setattr(LegacyToolInvoker, "invoke", forbidden)

    def handler(payload, context):
        calls.append(payload.model_dump())
        run = container.run_manager.start(
            session_id=context.session_id,
            turn_id=context.turn_id,
            execution_id=context.execution_id,
            kind="overall_design",
            design_task_id=context.execution_id,
            scheme_index=1,
            design_version=1,
        )
        container.run_manager.transition(run.run_id, "succeeded")
        return TaskResult(
            TaskStatus.SUCCESS,
            data={
                "run_id": run.run_id,
                "candidates": [
                    {
                        "rank": 1,
                        "design_params": {"Compressor_pr": 4.6},
                        "performance": {"Actual_Thrust": 400},
                    }
                ],
            },
        )

    original = container.registry.get("performance", "overall_design_tool")
    monkeypatch.setitem(container.registry._tools, original.key, replace(original, handler=handler))

    app = create_app({"TESTING": True}, container=container, initialize=False)
    app.extensions["engine_agent.web_services"].runtime_config.workflow = create_multi_agent_app()
    response = app.test_client().post(
        "/api/chat",
        json={
            "session_id": "production-plan",
            "turn_id": "production-turn",
            "message": "生成2个总体方案",
            "component_id": "performance",
            "planning_mode": "fast",
        },
    )
    assert response.status_code == 200, response.get_json()
    assert len(calls) == 1
    assert calls[0]["candidate_count"] == 2
    assert calls[0]["seed"] == 20260830
    checkpoint = container.session_repository.get_checkpoint("production-plan")
    assert checkpoint["stage"] == "terminal"
    state = checkpoint["state"]
    assert state["component_state"]["generation_sequence"] == 1
    assert state["component_state"]["active_design"]["rank"] == 1
    assert len(state["_turn_run_ids"]) == 1


def _install_fake_tools(container, monkeypatch, *, omit_compressor_performance=False):
    from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space

    space = load_parameter_space()
    turbine_params = [(low + high) / 2 for low, high in zip(space.lower, space.upper)]
    calls = []
    best = {
        "candidate_id": 1,
        "target": {
            "FlightInFlow_alt": 10000.0,
            "FlightInFlow_ma": 0.8,
            "Burner_fhv": 43080.0,
            "Thrust": 425.982,
            "Compressor_mfr_in": 0.88,
        },
        "compressor_inlet_actual_mass_flow_kg_s": 0.88,
        "design_params": {
            "Intake_mfr_cor_in": 2.068,
            "Compressor_pr": 4.68,
            "Compressor_eff": 0.75,
            "Burner_tt_ex": 1115.0,
            "Burner_eff": 0.99,
            "Burner_tprc": 0.936,
            "Turbine_eff": 0.87,
        },
        "performance": {"Actual_Thrust": 413.1, "ExpanRatio_Turb": 2.1346},
    }

    def handler(spec, payload, context):
        saved = container.session_repository.get_checkpoint(context.session_id)
        assert saved["stage"] == "before_tool"
        calls.append((spec.component, spec.name, payload.model_dump()))
        data = {"run_id": "r_" + format(len(calls), "016x")}
        if spec.name == "overall_design_tool":
            data.update(best_design=best, candidates=[best])
        elif spec.name == "blade_design_tool":
            from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE

            data.update(
                task_id=context.execution_id,
                scheme_count=1,
                designs=[
                    {
                        "rank": 1,
                        "params_22d": list(BLADE_22D_BASELINE),
                        "predicted_performance": {
                            "MassOut": 0.88,
                            "PressRatio": 4.68,
                            "IsEff2": 0.75,
                        },
                    }
                ],
            )
        elif spec.name == "blade_performance_evaluation_tool":
            data.update(
                predictions=[
                    {
                        "rank": 1,
                        "performance": {"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.75},
                    }
                ],
                predicted_performance={"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.75},
            )
        elif spec.name == "combustion_design_tool":
            data.update(
                geometry_id="scheme_01",
                candidate_count=1,
                candidates=[{"scheme_index": 1, "geometry_id": "scheme_01"}],
            )
        elif spec.name == "turbine_design_tool":
            data.update(
                params_66d=turbine_params,
                candidate_count=1,
                candidates=[{"scheme_index": 1, "params_66d": turbine_params}],
            )
        elif spec.name == "turbine_performance_evaluation_tool":
            data.update(
                performance={"mass_flow": 0.863, "expansion_ratio": 2.073, "efficiency": 0.874}
            )
        elif spec.name == "overall_pipeline_summary_tool":
            data["summary"] = payload.model_dump()
        elif "simulation" in spec.name:
            data.update(
                results_usable=True,
                accepted=False,
                source_kind="cfd",
                solver_executed=True,
                eligible_for_acceptance=True,
                performance={"mass_flow": 0.7, "efficiency": 0.6},
                results={
                    "post": {"performance": {"MassOut": 0.7, "PressRatio": 4.0, "IsEff2": 0.6}}
                },
            )
        if spec.name == "blade_performance_evaluation_tool":
            data.update(
                source_kind="surrogate", solver_executed=False, eligible_for_acceptance=False
            )
        if spec.name == "cfd_simulation_tool":
            data["performance"] = {"MassOut": 0.7, "PressRatio": 4.0, "IsEff2": 0.6}
            data["demo_performance"] = {"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.75}
            if omit_compressor_performance:
                data.pop("performance")
                data["results"] = {}
        if "visualization" in spec.name:
            data.update(
                visualization_path="/api/artifacts/a_0000000000000101",
                visualization_json_path="/api/artifacts/a_0000000000000102",
                image_path="/api/artifacts/a_0000000000000101",
                json_path="/api/artifacts/a_0000000000000102",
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


@pytest.mark.parametrize(
    "component,message,expected",
    [
        (
            "combustion",
            "生成燃烧室1个方案并可视化",
            ["combustion_design_tool", "combustion_visualization_tool"],
        ),
        (
            "turbine",
            "生成涡轮1个方案并评估和可视化",
            [
                "turbine_design_tool",
                "turbine_performance_evaluation_tool",
                "turbine_visualization_tool",
            ],
        ),
        (
            "performance",
            "燃烧室生成1个方案并可视化，然后涡轮生成1个方案并评估，不运行CFD",
            [
                "combustion_design_tool",
                "combustion_visualization_tool",
                "turbine_design_tool",
                "turbine_performance_evaluation_tool",
            ],
        ),
    ],
)
def test_component_and_cross_component_real_graph(
    component, message, expected, isolated_container, monkeypatch
):
    container = isolated_container
    calls = _install_fake_tools(container, monkeypatch)
    app = create_app({"TESTING": True}, container=container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = create_multi_agent_app()
    response = app.test_client().post(
        "/api/chat",
        json={
            "session_id": "component-production",
            "turn_id": "component-turn",
            "message": message,
            "component_id": component,
            "planning_mode": "fast",
        },
    )
    assert response.status_code == 200, response.get_json().get("final_result", response.get_json())
    assert [name for _, name, _ in calls] == expected, response.get_json()
    checkpoint = container.session_repository.get_checkpoint("component-production")
    assert checkpoint["stage"] == "terminal"
    assert set(checkpoint["state"]["component_workspaces"]) >= {item[0] for item in calls}


@pytest.mark.parametrize(
    "omit_compressor_performance",
    [False, True],
    ids=["cfd-acceptance-failed", "surrogate-fallback"],
)
def test_whole_engine_real_graph_uses_request_scope_for_every_stage(
    isolated_container, monkeypatch, tmp_path, omit_compressor_performance
):
    container = isolated_container
    calls = _install_fake_tools(
        container, monkeypatch, omit_compressor_performance=omit_compressor_performance
    )
    operations = {name: dict(values) for name, values in container.component_operations.items()}
    operations["compressor"]["resolve_design_version_csv"] = (
        lambda context, *args: tmp_path / "design.csv"
    )
    container = replace(container, component_operations=operations)
    app = create_app({"TESTING": True}, container=container, initialize=False)
    app.extensions["engine_agent.web_services"].runtime_config.workflow = create_multi_agent_app()
    request = "从总体开始整机全流程：高度10000m、马赫数0.8、RP3、推力425.982N、流量0.88kg/s。生成1个方案，依次完成压气机、燃烧室、涡轮设计、几何和10轮CFD仿真，整机三维可视化并汇总。不做特性线和结构强度。"
    response = app.test_client().post(
        "/api/chat",
        json={
            "session_id": "whole-production",
            "turn_id": "whole-turn",
            "message": request,
            "component_id": "performance",
            "planning_mode": "fast",
            "full_access_mode": True,
        },
    )
    assert response.status_code == 200, response.get_json().get("final_result", response.get_json())
    assert [name for _, name, _ in calls] == [
        "overall_design_tool",
        "blade_design_tool",
        "blade_performance_evaluation_tool",
        "blade_visualization_tool",
        "cfd_simulation_tool",
        "combustion_design_tool",
        "combustion_visualization_tool",
        "combustion_simulation_tool",
        "turbine_design_tool",
        "turbine_performance_evaluation_tool",
        "turbine_visualization_tool",
        "turbine_simulation_tool",
        "overall_visualization_tool",
        "overall_pipeline_summary_tool",
    ], response.get_json()
    state = container.session_repository.get_checkpoint("whole-production")["state"]
    assert set(state["component_workspaces"]) == {
        "performance",
        "compressor",
        "combustion",
        "turbine",
    }
    assert len(state["_turn_run_ids"]) == len(calls)
    summary = calls[-1][2]["component_performance"]["compressor"]
    if omit_compressor_performance:
        assert summary["source_kind"] == "surrogate"
        assert summary["eligible_for_acceptance"] is False
        assert summary["MassOut"] == 0.88
        assert "demo_performance" not in summary
    else:
        assert summary["source_kind"] == "cfd"
        assert summary["MassOut"] == 0.7
        assert summary["accepted"] is False
        assert summary["demo_performance"]["MassOut"] == 0.88


def test_compressor_real_graph_retains_expert_identity_and_stage_outcomes(
    isolated_container, monkeypatch
):
    from langchain_core.messages import AIMessage
    from engine_agent.orchestration.adapters.langgraph.compressor import coordinator, design
    from engine_agent.orchestration.adapters.langgraph.compressor.execution import (
        execute_expert_stage,
    )

    container = isolated_container
    calls = _install_fake_tools(container, monkeypatch)
    monkeypatch.setattr(coordinator, "create_llm", lambda *a, **k: None)
    monkeypatch.setattr(design, "create_llm", lambda *a, **k: None)
    monkeypatch.setattr(
        design,
        "track_llm_call",
        lambda *a, **k: AIMessage(
            content='{"MassOut":0.88,"IsEff2":0.75,"PressRatio":4.68,"top_k":1}'
        ),
    )
    app = create_app({"TESTING": True}, container=container, initialize=False)
    app.extensions["engine_agent.web_services"].runtime_config.workflow = create_multi_agent_app()
    response = app.test_client().post(
        "/api/chat",
        json={
            "session_id": "compressor-production",
            "turn_id": "compressor-turn",
            "message": "设计压气机1个方案，流量0.88、压比4.68、效率0.75",
            "component_id": "compressor",
            "planning_mode": "fast",
        },
    )
    assert response.status_code == 200, response.get_json().get("response")
    assert [name for _, name, _ in calls] == ["blade_design_tool"]
    state = container.session_repository.get_checkpoint("compressor-production")["state"]
    receipt = state["_compressor_stage_outcomes"]["design"]
    assert receipt == {
        "component": "compressor",
        "action": "design",
        "status": "success",
        "data": {"tool_statuses": ["success"]},
    }
    assert state["design_params"]["scheme_count"] == 1
    execute_expert_stage(state, lambda state: pytest.fail("completed expert replayed"), "design")
    bad = {
        **state,
        "task_queue": ["simulate"],
        "current_task_index": 0,
        "task_subtypes": {"simulate": "structural"},
        "_compressor_stage_outcomes": {"simulate": {**receipt, "action": "simulate"}},
    }
    with pytest.raises(ValueError, match="identity mismatch"):
        execute_expert_stage(
            bad, lambda state: pytest.fail("mismatched expert executed"), "simulate"
        )
