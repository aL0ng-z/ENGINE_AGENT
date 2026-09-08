"""ExecuteComponentPlan 合同：总体独立设计调用链（fake executor，PLAN.md 5A）。

验证应用用例不接触 MultiAgentState/Web：显式 scope、阶段投影、事件、
run ID 传递与 workspace 写回。与旧链路的一致性由
``tests/contract/test_agent_routing.py``（节点级 characterization）覆盖；
此处补充新边界的合同。
"""

from __future__ import annotations

from typing import Any, Mapping

import pytest

from engine_agent.application.workflows.execute_component_plan import ExecuteComponentPlan
from engine_agent.application.workspaces.model import (
    merge_component_workspace,
    workspace_snapshot,
)
from engine_agent.application.workspaces.projector import WorkspaceProjector
from engine_agent.compatibility.legacy_execution_policy import LegacyExecutionPolicy
from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.core.workflow.model import (
    Action,
    ComponentId,
    ExecutionPlan,
    StageOutcome,
    StageSpec,
    StageStatus,
)
from engine_agent.orchestration.adapters.langgraph.state_mapper import LegacyStateMapper
from engine_agent.orchestration.observers.progress import ProgressObserver


class _Scope:
    def __init__(self, workspaces: Mapping[str, Any] | None = None):
        self.session_id = "session-5a"
        self.turn_id = "turn-5a"
        self.execution_id = "task_20260906_overall_5a"
        self.language = "zh"
        self.planning_mode = "deep"
        self.full_access_mode = False
        self.workspace_snapshot = dict(workspaces or {})


class _Context:
    def __init__(self, workspaces: Mapping[str, Any] | None = None):
        self.scope = _Scope(workspaces)
        self.completed: dict[str, StageOutcome] = {}

    @property
    def component_workspace(self) -> Mapping[str, Any]:
        return {}


class _FakeOverallExecutor:
    """总体设计 fake：返回与 overall_design_tool 相同形状的 payload。"""

    def __init__(self, result: TaskResult):
        self.result = result
        self.calls: list[tuple[str, Mapping[str, Any]]] = []

    def execute(self, stage: StageSpec, context: Any, payload: Mapping[str, Any]) -> StageOutcome:
        self.calls.append((stage.stage_id, dict(payload)))
        return StageOutcome(
            stage_id=stage.stage_id,
            component=stage.component,
            action=stage.action,
            status=__import__(
                "engine_agent.core.workflow.status_policy", fromlist=["task_status_to_stage_status"]
            ).task_status_to_stage_status(self.result.status),
            message=self.result.message,
            data=dict(self.result.data),
            artifacts=dict(self.result.artifacts),
        )


def _overall_design_plan(candidate_count: int = 5) -> ExecutionPlan:
    return ExecutionPlan(
        stages=(
            StageSpec(
                stage_id="overall.design",
                component=ComponentId.PERFORMANCE,
                action=Action.DESIGN,
                request_text="生成5个总体方案",
                parameters={
                    "altitude_m": 10000.0,
                    "mach": 0.8,
                    "fuel_type": "RP3",
                    "target_thrust_n": 413.10980797848873,
                    "compressor_inlet_actual_mass_flow_kg_s": 0.88,
                    "candidate_count": candidate_count,
                    "top_k": min(candidate_count, 20),
                },
            ),
        )
    )


def test_overall_design_outcome_projects_into_workspace_and_events():
    task_result = TaskResult(
        TaskStatus.SUCCESS,
        message="总体多方案设计完成",
        data={
            "run_id": "r_1111111111111111",
            "selected_scheme_index": 1,
            "design_params": {"Compressor_pr": 4.6},
            "performance": {"Actual_Thrust": 413.0},
        },
    )
    executor = _FakeOverallExecutor(task_result)
    events: list[dict[str, Any]] = []
    observer = ProgressObserver(
        thinking_sink=events.append,
        task_result_sink=events.append,
    )
    use_case = ExecuteComponentPlan(
        executor=executor,
        policy=LegacyExecutionPolicy(),
        observers=(observer,),
    )
    context = _Context()
    outcome = use_case.execute(_overall_design_plan(), context).outcome

    assert outcome.status is StageStatus.SUCCESS
    assert len(executor.calls) == 1
    stage_id, payload = executor.calls[0]
    assert stage_id == "overall.design"
    assert payload["candidate_count"] == 5
    # 事件顺序：thinking（开始）→ task_result（结束）。
    assert [event["stage"] for event in events] == ["thinking", "task_result"]
    assert events[1]["phase"] == "completed"
    assert events[1]["component_id"] == "performance"
    assert events[1]["run_id"] == "r_1111111111111111"


def test_workspace_projector_returns_new_snapshots_not_mutating_inputs():
    projector = WorkspaceProjector()
    outcome = StageOutcome(
        stage_id="overall.design",
        component=ComponentId.PERFORMANCE,
        action=Action.DESIGN,
        status=StageStatus.SUCCESS,
        data={"design_params": {"Compressor_pr": 4.6}, "target": {"mach": 0.8}},
    )
    original_workspaces: dict[str, Any] = {}
    original_state: dict[str, Any] = {}
    workspaces, update = projector.apply(
        "performance",
        original_state,
        outcome,
        original_workspaces,
    )
    # copy-on-write：输入不被修改。
    assert original_workspaces == {}
    assert original_state == {}
    workspace = workspace_snapshot(workspaces, "performance")
    assert workspace["component_state"]["design_params"] == {"Compressor_pr": 4.6}
    assert workspace["performance_targets"] == {"mach": 0.8}
    assert update["component_id"] == "performance"
    assert update["design_params"] == {"Compressor_pr": 4.6}


def test_legacy_state_mapper_round_trip_for_overall_design():
    state = {
        "session_id": "session-5a",
        "turn_id": "turn-5a",
        "execution_id": "task_20260906_overall_5a",
        "language": "zh",
        "planning_mode": "deep",
        "full_access_mode": True,
        "component_id": "performance",
        "component_workspaces": {"performance": {"component_state": {"selected_scheme_index": 2}}},
    }
    scope = LegacyStateMapper.to_execution_scope(state, component_id="performance")
    assert scope["session_id"] == "session-5a"
    assert scope["full_access_mode"] is True
    assert scope["workspace_snapshot"]["performance"]["component_state"] == {
        "selected_scheme_index": 2
    }
    component_state = LegacyStateMapper.component_state_for(state, "performance")
    assert component_state == {"selected_scheme_index": 2}

    outcome = StageOutcome(
        stage_id="overall.design",
        component=ComponentId.PERFORMANCE,
        action=Action.DESIGN,
        status=StageStatus.SUCCESS,
        data={"run_id": "r_2222222222222222", "selected_scheme_index": 1},
    )
    new_state = LegacyStateMapper.apply_stage_outcome(
        dict(state),
        "performance",
        {"selected_scheme_index": 1, "design_params": {"Compressor_pr": 4.5}},
        outcome,
    )
    assert new_state["component_id"] == "performance"
    assert (
        new_state["component_workspaces"]["performance"]["component_state"]["selected_scheme_index"]
        == 1
    )
    assert new_state["run_id"] == "r_2222222222222222"
    assert new_state["selected_scheme_indices"] == [1]
    # 原 state 不被修改。
    assert state["component_workspaces"]["performance"]["component_state"] == {
        "selected_scheme_index": 2
    }


def test_design_failure_stops_plan_with_failed_summary():
    task_result = TaskResult(
        TaskStatus.ERROR,
        message="总体设计失败",
        data={"error": "总体设计失败"},
    )
    executor = _FakeOverallExecutor(task_result)
    use_case = ExecuteComponentPlan(executor=executor, policy=LegacyExecutionPolicy())
    outcome = use_case.execute(_overall_design_plan(), _Context()).outcome
    assert outcome.status is StageStatus.FAILED
    assert outcome.outcome_by_id("overall.design").message == "总体设计失败"


def test_merge_component_workspace_is_copy_on_write():
    original = {"compressor": {"component_state": {"design_task_id": "task_x"}}}
    merged = merge_component_workspace(original, "performance", {"target": {"mach": 0.8}})
    assert "performance" in merged
    assert merged["compressor"] == original["compressor"]
    assert original.get("performance") is None


def test_execute_component_plan_does_not_read_multiagent_state():
    """应用用例不接受完整 MultiAgentState（PLAN.md 5A 边界）。"""

    import inspect

    from engine_agent.application.workflows import execute_component_plan as module

    source = inspect.getsource(module)
    assert "MultiAgentState" not in source
    assert "from engine_agent.agents" not in source
    assert "engine_agent.web" not in source


@pytest.mark.parametrize(
    "status, expected_phase",
    [
        (TaskStatus.SUCCESS, "completed"),
        (TaskStatus.PARTIAL, "partial"),
        (TaskStatus.ERROR, "failed"),
        (TaskStatus.STOPPED, "stopped"),
        (TaskStatus.WAITING_FOR_USER, "waiting_for_user"),
        (TaskStatus.PENDING, "pending"),
        (TaskStatus.RUNNING, "running"),
    ],
)
def test_progress_observer_phase_matches_legacy_task_result_phases(status, expected_phase):
    events: list[dict[str, Any]] = []
    observer = ProgressObserver(task_result_sink=events.append)
    stage = StageSpec(
        stage_id="overall.design",
        component=ComponentId.PERFORMANCE,
        action=Action.DESIGN,
        request_text="r",
    )
    from engine_agent.core.workflow.status_policy import task_status_to_stage_status

    outcome = StageOutcome(
        stage_id="overall.design",
        component=ComponentId.PERFORMANCE,
        action=Action.DESIGN,
        status=task_status_to_stage_status(status),
    )
    observer.stage_finished(stage, outcome, None)
    assert events[0]["phase"] == expected_phase
