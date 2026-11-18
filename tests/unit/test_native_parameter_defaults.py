"""用户未指定参数时，原生Agent不得用上下文猜测值覆盖运行配置。"""

import json

import pytest

from engine_agent.engineering.combustion.adapters.inbound.tool_specs import (
    CombustionDesignInput,
    CombustionSimulationInput,
)
from engine_agent.engineering.compressor.design import tool as compressor_design
from engine_agent.engineering.performance.adapters.inbound.tool_specs import OverallDesignInput
from engine_agent.engineering.turbine.adapters.inbound.tool_specs import (
    TurbineDesignInput,
    TurbineSimulationInput,
)
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus, ToolSpec
from engine_agent.tooling.registry import ToolRegistry
from test_native_graph import ScriptedModel, call, report, state, turn_report


def _workflow(tmp_path, calls, *, settings=None):
    registry = ToolRegistry()
    scripts = {"chief": []}
    for spec, arguments in calls:
        registry.register(spec)
        role = "chief" if spec.component == "performance" else spec.component
        handoff = {"goal": "完成本专业任务", "allow_solver": True}
        if role != "chief":
            scripts["chief"].append(call(f"delegate_{role}", handoff))
            scripts.setdefault(role, []).extend(
                [call(f"delegate_{role}_{spec.capability}", handoff), report()]
            )
        else:
            scripts["chief"].append(call(f"delegate_chief_{spec.capability}", handoff))
        scripts.setdefault(f"{role}.{spec.capability}", []).extend(
            [call(spec.name, arguments), report()]
        )
    scripts["chief"].append(turn_report())
    models = {name: ScriptedModel(responses=responses) for name, responses in scripts.items()}
    workflow = NativeAgentWorkflow(
        settings=settings,
        checkpoint_path=tmp_path / "defaults.sqlite3",
        model_factory=lambda name, mode: models.get(name, ScriptedModel(responses=[report()])),
    )
    return workflow, registry, models


def _probe(component, name, model, observed, capability="design"):
    def handler(payload, context):
        observed[component] = payload.model_dump(exclude_unset=True)
        return TaskResult(TaskStatus.SUCCESS)

    return ToolSpec(name, component, capability, model, handler, "隔离参数入口")


def _run(workflow, registry, initial, settings=None):
    context = ExecutionContext("s_test", "e_test", "t_test", metadata={"settings": settings})
    with bind_tool_execution(registry, context):
        return workflow.run_turn(initial)


def _overall_context(initial):
    targets = {
        "compressor": {"IsEff2": 0.75, "MassOut": 0.83, "PressRatio": 4.66},
        "turbine": {"mass_flow_kg_s": 0.83, "expansion_ratio": 2.08, "isentropic_efficiency": 0.85},
        "combustion": {"efficiency_target": 0.98, "air_mass_flow_kg_s": 0.83},
    }
    initial["input_refs"] = {"overall_run_id": "r_overall", "candidate_id": 41}
    bridge = {
        **targets,
        "component_simulation_boundaries": {
            "turbine": {"inlet_total_temperature_k": 1128.85},
            "combustion": {"air_temperature_k": 424.0},
        },
        "component_simulation_controls": {
            "turbine": {"cores": 20, "maximum_iterations": 30},
            "combustion": {"cores": 24, "iterations": 10},
        },
    }
    initial["component_workspaces"] = {
        "performance": {
            "tool_results": {
                "overall_design_tool": {
                    "component": "performance",
                    "tool": "overall_design_tool",
                    "data": {
                        "run_id": "r_overall",
                        "candidate_count": 5,
                        "candidates": [{"candidate_id": 41, "target_bridge": bridge}],
                    },
                }
            }
        }
    }
    return targets


@pytest.mark.parametrize("arguments_source", ["omitted", "model_filled", "expanded_goal"])
def test_three_components_ignore_unrequested_five_from_overall_context(tmp_path, arguments_source):
    raw = "很好，根据总体设计结果，完成压气机、涡轮、燃烧室的设计吧"
    initial = state(f"用户原始请求：{raw}\n工程任务：总体共5个候选方案，继续部件设计")
    initial["parameter_input"] = raw
    targets = _overall_context(initial)
    observed, calls = {}, []
    for component, name, model, key in (
        ("compressor", "blade_design_tool", compressor_design.BladeDesignInput, "top_k"),
        ("turbine", "turbine_design_tool", TurbineDesignInput, "candidate_count"),
        ("combustion", "combustion_design_tool", CombustionDesignInput, "candidate_count"),
    ):
        arguments = {} if arguments_source == "omitted" else {key: 5}
        if arguments_source == "expanded_goal":
            arguments["user_parameter_sources"] = {key: "总体共5个候选方案"}
        calls.append((_probe(component, name, model, observed), arguments))
    workflow, registry, models = _workflow(tmp_path, calls)
    try:
        result = _run(workflow, registry, initial)
        assert result["workflow_status"] == "completed"
        assert observed == {
            **targets,
            "compressor": {**targets["compressor"], "design_task_id": None},
        }
        for component in targets:
            context = json.loads(models[f"{component}.design"].seen[0][-1].content)
            assert context["user_parameter_instructions"] == [raw]
    finally:
        workflow.close()


def test_explicit_component_counts_remain_independent(tmp_path):
    raw = "根据总体方案5，压气机保留3个，涡轮生成四个，燃烧室选2个；其他参数用配置"
    initial = state(raw)
    targets = _overall_context(initial)
    observed, calls = {}, []
    for component, name, model, key, count, quote in (
        (
            "compressor",
            "blade_design_tool",
            compressor_design.BladeDesignInput,
            "top_k",
            3,
            "压气机保留3个",
        ),
        (
            "turbine",
            "turbine_design_tool",
            TurbineDesignInput,
            "candidate_count",
            4,
            "涡轮生成四个",
        ),
        (
            "combustion",
            "combustion_design_tool",
            CombustionDesignInput,
            "candidate_count",
            2,
            "燃烧室选2个",
        ),
    ):
        calls.append(
            (
                _probe(component, name, model, observed),
                {
                    key: 400 if component == "turbine" else count,
                    "user_parameter_sources": {key: quote},
                },
            )
        )
        targets[component] = {**targets[component], key: count}
    workflow, registry, _ = _workflow(tmp_path, calls)
    try:
        _run(workflow, registry, initial)
        assert observed == {
            **targets,
            "compressor": {**targets["compressor"], "design_task_id": None},
        }
    finally:
        workflow.close()


def test_scheme_reference_cannot_supply_another_components_count(tmp_path):
    observed = {}
    probe = _probe("combustion", "combustion_design_tool", CombustionDesignInput, observed)
    workflow, registry, _ = _workflow(tmp_path, [(probe, {
        "candidate_count": 5, "user_parameter_sources": {"candidate_count": "总体方案5"}
    })])
    try:
        result = _run(workflow, registry, state("用总体方案5，涡轮生成四个，燃烧室按配置"))
        assert result["workflow_status"] == "completed"
        assert "candidate_count" not in observed["combustion"]
    finally:
        workflow.close()


def test_conflicting_counts_wait_then_apply_clarification_before_execution(tmp_path):
    observed = {}
    probe = _probe("turbine", "turbine_design_tool", TurbineDesignInput, observed)
    workflow, registry, _ = _workflow(tmp_path, [(probe, {"candidate_count": 3})])
    try:
        pending = _run(workflow, registry, state("涡轮生成3个或4个方案"))
        assert pending["pending_interaction"]["field"] == "candidate_count"
        assert observed == {}
        result = _run(workflow, registry, state("四"))
        assert result["workflow_status"] == "completed"
        assert observed["turbine"]["candidate_count"] == 4
    finally:
        workflow.close()


def test_qualified_generation_ranking_and_solver_scopes():
    from engine_agent.orchestration.adapters.langgraph.native_parameters import apply_user_parameters

    def resolve(component, tool, text):
        return apply_user_parameters(component, tool, {}, {}, {"user_input": text},
                                     lambda question: pytest.fail(str(question)), "call")

    assert resolve("performance", "overall_design_tool", "总体生成20个候选，保留前5个方案，采样一百步") == {
        "candidate_count": 20, "top_k": 5, "sampling_steps": 100,
    }
    assert resolve("turbine", "turbine_design_tool", "使用涡轮第 5 个方案") == {}
    assert resolve("compressor", "cfd_simulation_tool", "先做压气机优化迭代100轮，再做压气机CFD") == {}


def test_clarified_core_count_is_reused_from_preflight_to_simulation(tmp_path):
    seen = {}
    calls = []
    for tool in ("combustion_preflight_tool", "combustion_simulation_tool"):
        seen[tool] = {}
        spec = _probe("combustion", tool, CombustionSimulationInput, seen[tool], "simulation")
        calls.append((spec, {"geometry_id": "scheme_01"}))
    workflow, registry, _ = _workflow(tmp_path, calls)
    try:
        pending = _run(workflow, registry, {**state("燃烧室预检后仿真，用8核或12核"), "full_access_mode": True})
        assert pending["pending_interaction"]["field"] == "cores"
        result = _run(workflow, registry, {**state("12"), "full_access_mode": True})
        assert result["workflow_status"] == "completed"
        assert [output["combustion"]["cores"] for output in seen.values()] == [12, 12]
    finally:
        workflow.close()


@pytest.mark.parametrize(
    "component,name,model",
    [
        ("performance", "overall_design_tool", OverallDesignInput),
        ("turbine", "turbine_design_tool", TurbineDesignInput),
    ],
)
@pytest.mark.parametrize("explicit", [False, True])
def test_generation_controls_only_pass_user_requested_fields(
    tmp_path, component, name, model, explicit
):
    raw = "批量32，采样64步，随机种子0" if explicit else "完成设计，参数用配置"
    arguments = {"candidate_count": 5, "batch_size": 32, "sampling_steps": 64, "seed": 0}
    if explicit:
        arguments["user_parameter_sources"] = {
            "batch_size": "批量32",
            "sampling_steps": "采样64步",
            "seed": "随机种子0",
        }
    observed = {}
    workflow, registry, _ = _workflow(
        tmp_path, [(_probe(component, name, model, observed), arguments)]
    )
    try:
        result = _run(workflow, registry, state(raw))
        assert result["workflow_status"] == "completed"
        controls = {
            key: value
            for key, value in observed[component].items()
            if key in {"candidate_count", "top_k", "batch_size", "sampling_steps", "seed"}
        }
        assert controls == ({"batch_size": 32, "sampling_steps": 64, "seed": 0} if explicit else {})
    finally:
        workflow.close()


@pytest.mark.parametrize("explicit", [False, True])
def test_solver_controls_use_config_instead_of_candidate_defaults(tmp_path, explicit):
    raw = "根据总体方案仿真涡轮和燃烧室" + ("，均用8核、60次迭代" if explicit else "")
    initial = state(raw)
    _overall_context(initial)
    initial["full_access_mode"] = True
    observed, calls = {}, []
    for component, name, model, iterations in (
        ("turbine", "turbine_simulation_tool", TurbineSimulationInput, "maximum_iterations"),
        ("combustion", "combustion_preflight_tool", CombustionSimulationInput, "iterations"),
    ):
        arguments = {"cores": 8, iterations: 60} if explicit else {}
        if explicit:
            arguments["user_parameter_sources"] = {
                "cores": "均用8核、60次迭代",
                iterations: "均用8核、60次迭代",
            }
        if component == "combustion":
            arguments["geometry_id"] = "scheme_01"
        calls.append((_probe(component, name, model, observed, "simulation"), arguments))
    workflow, registry, _ = _workflow(tmp_path, calls)
    try:
        result = _run(workflow, registry, initial)
        assert result["workflow_status"] == "completed"
        assert observed["turbine"]["inlet_total_temperature_k"] == 1128.85
        assert observed["combustion"]["air_temperature_k"] == 424.0
        for component, iterations in (
            ("turbine", "maximum_iterations"),
            ("combustion", "iterations"),
        ):
            assert observed[component].get("cores") == (8 if explicit else None)
            assert observed[component].get(iterations) == (60 if explicit else None)
    finally:
        workflow.close()


def test_followup_user_count_and_original_batch_survive_checkpoint_resume(tmp_path):
    observed = {}
    spec = _probe("turbine", "turbine_design_tool", TurbineDesignInput, observed)
    workflow, registry, models = _workflow(
        tmp_path,
        [
            (
                spec,
                {
                    "candidate_count": 3,
                    "batch_size": 80,
                    "user_parameter_sources": {
                        "candidate_count": "生成3个方案",
                        "batch_size": "批量80",
                    },
                },
            )
        ],
    )
    models["chief"].responses.insert(0, call("ask_user", {"question": "请明确候选数量"}))
    try:
        assert _run(workflow, registry, state("设计涡轮，批量80"))["waiting_for_user"]
        result = _run(workflow, registry, state("生成3个方案"))
        assert result["workflow_status"] == "completed"
        assert observed["turbine"] == {"candidate_count": 3, "batch_size": 80}
    finally:
        workflow.close()
