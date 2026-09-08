"""跨部件用例复用统一执行机制；逐阶段工作区可供下一部件读取。"""

from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
from engine_agent.composition.services import build_cross_component_stage_planner, build_cross_component_use_case
from engine_agent.orchestration.adapters.langgraph import entries
from engine_agent.core.workflow.model import Action, ComponentId, ExecutionPlan, StageOutcome, StageSpec, StageStatus


def _plan():
    planner = build_cross_component_stage_planner(
        compressor_plan=entries._compressor_cross_component_plan,
        combustion_plan=entries._combustion_task_plan,
        turbine_plan=entries._turbine_task_plan,
    )
    steps = planner("燃烧室生成2个方案并可视化，然后涡轮生成2个方案并评估，不运行CFD")
    return ExecutionPlan(tuple(StageSpec(item["task_id"], ComponentId(item["component_id"]), Action(item["action"]), item["request_text"]) for item in steps))


class _Executor:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def execute(self, stage, context, resolved_payload):
        if self.calls:
            previous = self.calls[-1]
            assert context.scope.workspace_snapshot[previous.component.value]["component_state"]["last_stage"] == previous.stage_id
            assert context.completed[previous.stage_id].status is StageStatus.SUCCESS
        self.calls.append(stage)
        return StageOutcome(stage.stage_id, stage.component, stage.action, StageStatus.FAILED if self.fail else StageStatus.SUCCESS, data={"last_stage": stage.stage_id})


def _context():
    return StageContextSnapshot(ExecutionScopeSnapshot("session", "turn", "execution"))


def test_cross_component_plan_executes_stages_in_plan_order():
    executor = _Executor()
    result = build_cross_component_use_case(executor=executor).execute(_plan(), _context())
    assert [(stage.component.value, stage.action.value) for stage in executor.calls] == [("combustion", "design"), ("combustion", "visualize"), ("turbine", "design"), ("turbine", "evaluate")]
    assert result.outcome.status is StageStatus.SUCCESS
    assert result.outcome.plan.stage_ids == ("design", "visualize", "design_2", "evaluate")
    assert set(result.workspaces) == {"combustion", "turbine"}


def test_failure_stops_remaining_stages():
    executor = _Executor(fail=True)
    result = build_cross_component_use_case(executor=executor).execute(_plan(), _context())
    assert result.outcome.status is StageStatus.FAILED
    assert [stage.stage_id for stage in executor.calls] == ["design"]


def test_empty_plan_has_no_side_effects():
    executor = _Executor()
    result = build_cross_component_use_case(executor=executor).execute(ExecutionPlan(), _context())
    assert result.outcome.status is StageStatus.PENDING
    assert not executor.calls


def test_use_case_does_not_import_component_expert_directly():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[3] / "src/engine_agent/application/workflows/execute_cross_component_plan.py").read_text(encoding="utf-8")
    assert "engine_agent.agents" not in source
    assert "engine_agent.orchestration" not in source
