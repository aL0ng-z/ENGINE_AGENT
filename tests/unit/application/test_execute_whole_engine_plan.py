"""ExecuteWholeEnginePlan 合同：计划装配与旧 pipeline 字段一致（Phase 6B）。

计划编译经 composition 的 ``build_whole_engine_plan`` 注入。
"""

from __future__ import annotations

from typing import Any

from engine_agent.application.workflows.execute_whole_engine_plan import (
    ExecuteWholeEnginePlan,
)
from engine_agent.composition.services import build_whole_engine_plan, build_whole_engine_use_case
from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.core.workflow.model import ExecutionPlan, StageSpec, StageOutcome, StageStatus, ComponentId, Action

_TARGET = {
    "altitude_m": 10000.0,
    "mach": 0.8,
    "fuel_type": "RP3",
    "target_thrust_n": 425.982,
    "compressor_inlet_actual_mass_flow_kg_s": 0.88,
}


def test_build_plan_matches_legacy_pipeline_fields():
    request_text = "整机全流程带结构强度与特性线、弱耦合，用30核10轮"
    plan = build_whole_engine_plan(compressor_default_iterations=30)(request_text=request_text, target=_TARGET)

    pipeline = plan["pipeline"]
    options = plan["options"]
    assert pipeline["pipeline_version"] == "whole-engine-pipeline-v1"
    assert pipeline["target"] == dict(_TARGET)
    assert options["requested_cores"] == 30
    assert options["requested_iterations"] == 10
    assert options["structural_enabled"] is True
    assert options["weak_coupling_enabled"] is True
    assert "compressor.structural" in pipeline["stage_order"]
    assert "turbine.characteristic" in pipeline["stage_order"]
    assert "overall.weak_coupling" in pipeline["stage_order"]
    solver_policy = pipeline["solver_policy"]
    assert solver_policy["compressor"] == {"cores": 30, "maximum_iterations": 10}
    assert solver_policy["turbine"] == {"cores": 30, "maximum_iterations": 10}
    assert solver_policy["combustion"] == {"cores": 30, "iterations": 10}
    assert solver_policy["conditional_optimization"]["compressor_algorithm"] == "ga"
    assert solver_policy["conditional_optimization"]["turbine_algorithm"] == "pso"
    assert pipeline["stage_task_ids"]["overall.design"] == "design"


def test_minimal_plan_excludes_conditional_stages():
    plan = build_whole_engine_plan()(
        request_text="从总体出发串联压气机、燃烧室和涡轮全流程",
        target=_TARGET,
    )
    stage_order = plan["pipeline"]["stage_order"]
    assert "compressor.structural" not in stage_order
    assert "turbine.characteristic" not in stage_order
    assert "overall.weak_coupling" not in stage_order
    assert "compressor.optimization" not in stage_order
    assert stage_order[0] == "overall.design"
    assert stage_order[-1] == "overall.summary"


def test_execute_preserves_raw_status_and_restores_without_replay():
    calls = []
    class Executor:
        def execute(self, stage, context, resolved_payload):
            calls.append(stage.stage_id)
            return StageOutcome(stage.stage_id, stage.component, stage.action, StageStatus.PARTIAL, data={"accepted": False})
    plan = ExecutionPlan((StageSpec("overall.design", ComponentId.PERFORMANCE, Action.DESIGN, ""),))
    context = StageContextSnapshot(ExecutionScopeSnapshot("session", "turn", "execution"))
    use_case = build_whole_engine_use_case(executor=Executor())
    result = use_case.execute(plan, context)
    restored = use_case.execute(plan, StageContextSnapshot(ExecutionScopeSnapshot("session", "turn", "execution", workspace_snapshot=result.workspaces)), completed=result.outcome)
    assert calls == ["overall.design"]
    assert restored.outcome.stages[0].status is StageStatus.PARTIAL
    assert restored.workspaces["performance"]["component_state"]["accepted"] is False


def test_use_case_does_not_import_agents_or_web_or_orchestration():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "engine_agent"
        / "application"
        / "workflows"
        / "execute_whole_engine_plan.py"
    ).read_text(encoding="utf-8")
    assert "engine_agent.agents" not in source
    assert "engine_agent.web" not in source
    assert "engine_agent.orchestration" not in source
