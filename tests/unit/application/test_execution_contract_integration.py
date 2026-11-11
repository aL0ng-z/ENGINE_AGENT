"""真实 executor/registry 的计划、滚动状态与请求 checkpoint 合同。"""

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from engine_agent.application.workflows.execute_plan import ExecutePlan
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
from engine_agent.engineering.performance.application.stage_executor import PerformanceStageExecutor
from engine_agent.tooling.adapters.request_execution import RequestToolExecution
from engine_agent.tooling.contracts import ExecutionContext, ToolSpec
from engine_agent.tooling.registry import ToolRegistry


def context():
    return SimpleNamespace(
        scope=SimpleNamespace(
            session_id="contract-session",
            turn_id="contract-turn",
            execution_id="contract-execution",
            language="zh",
            planning_mode="deep",
            full_access_mode=False,
            workspace_snapshot={},
        ),
        completed={},
        component_workspace={},
    )


class Input(BaseModel):
    seed: int
    candidate_count: int


def test_real_executor_receives_resolved_payload_and_keeps_checkpoint_identity():
    calls, checkpoints = [], []

    def handler(payload, ctx):
        calls.append(payload.model_dump())
        return TaskResult(
            TaskStatus.SUCCESS,
            data={"run_id": "r_1234567890abcdef", "performance": {"thrust": payload.seed}},
        )

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="overall_design_tool",
            component="performance",
            capability="design",
            input_model=Input,
            handler=handler,
        )
    )
    state = {
        "session_id": "contract-session",
        "turn_id": "contract-turn",
        "execution_id": "contract-execution",
    }
    request = RequestToolExecution(
        registry,
        ExecutionContext(
            session_id=state["session_id"],
            turn_id=state["turn_id"],
            execution_id=state["execution_id"],
            metadata={
                "checkpoint_callback": lambda stage, snapshot, summary: checkpoints.append(stage)
            },
        ),
    )

    class Resolver:
        def resolve(self, stage, ctx):
            return {"seed": 73, "candidate_count": 2}

    plan = ExecutionPlan(
        stages=(
            StageSpec(
                "custom.design",
                ComponentId.PERFORMANCE,
                Action.DESIGN,
                "design",
                input_resolver_id="resolved",
            ),
        )
    )
    runner = ExecutePlan(
        executor=PerformanceStageExecutor(request.bind(state)),
        policy=LegacyExecutionPolicy(),
        resolvers={"resolved": Resolver()},
    )
    result = runner.execute(plan, context())
    assert calls == [{"seed": 73, "candidate_count": 2}]
    assert result.outcome.stages[0].stage_id == "custom.design"
    assert result.workspaces["performance"]["component_state"]["performance"]["thrust"] == 73
    assert checkpoints == ["planned", "before_tool", "after_tool"]
    assert state["_turn_run_ids"] == ["r_1234567890abcdef"]


def test_next_stage_and_observer_see_current_outcomes_and_workspace():
    observed = []

    class Executor:
        def execute(self, stage, ctx, payload):
            if stage.stage_id == "evaluate":
                assert ctx.completed["design"].data["params"] == (1, 2)
                assert tuple(ctx.component_workspace["component_state"]["params"]) == (1, 2)
            return StageOutcome(
                stage.stage_id,
                stage.component,
                stage.action,
                StageStatus.SUCCESS,
                data={"params": [1, 2]},
            )

    class Observer:
        def stage_started(self, stage, ctx):
            pass

        def stage_finished(self, stage, outcome, ctx):
            observed.append(tuple(ctx.completed))

    plan = ExecutionPlan(
        stages=(
            StageSpec("design", ComponentId.PERFORMANCE, Action.DESIGN, ""),
            StageSpec(
                "evaluate", ComponentId.PERFORMANCE, Action.EVALUATE, "", dependencies=("design",)
            ),
        )
    )
    original = context()
    result = ExecutePlan(
        executor=Executor(), policy=LegacyExecutionPolicy(), observers=(Observer(),)
    ).execute(plan, original)
    assert observed == [("design",), ("design", "evaluate")]
    assert original.scope.workspace_snapshot == {}
    assert original.completed == {}
    assert result.workspaces["performance"]["component_state"]["params"] == (1, 2)


def test_explicit_unknown_resolver_is_rejected_before_dispatch():
    class Executor:
        def execute(self, *args):
            pytest.fail("unknown resolver reached a tool")

    stage = StageSpec(
        "bad", ComponentId.PERFORMANCE, Action.DESIGN, "", input_resolver_id="missing"
    )
    with pytest.raises(ValueError, match="resolver"):
        ExecutePlan(executor=Executor(), policy=LegacyExecutionPolicy()).execute(
            ExecutionPlan(stages=(stage,)), context()
        )


def test_restored_waiting_stays_paused_and_unknown_completed_is_rejected():
    class Executor:
        def execute(self, *args):
            pytest.fail("restored side effect replayed")

    stage = StageSpec("waiting", ComponentId.PERFORMANCE, Action.DESIGN, "")
    next_stage = StageSpec("next", ComponentId.PERFORMANCE, Action.DESIGN, "")
    plan = ExecutionPlan(stages=(stage, next_stage))
    waiting = StageOutcome("waiting", stage.component, stage.action, StageStatus.WAITING_FOR_USER)
    runner = ExecutePlan(executor=Executor(), policy=LegacyExecutionPolicy())
    result = runner.execute(plan, context(), completed={"waiting": waiting})
    assert result.outcome.status is StageStatus.WAITING_FOR_USER
    with pytest.raises(ValueError, match="stage|identity"):
        runner.execute(plan, context(), completed={"other": waiting})


def test_nested_models_are_isolated_and_do_not_accept_runtime_handles():
    original = {"design": {"parameters": [1, 2]}}
    outcome = StageOutcome(
        "nested", ComponentId.TURBINE, Action.DESIGN, StageStatus.SUCCESS, data=original
    )
    original["design"]["parameters"][0] = 9
    assert tuple(outcome.data["design"]["parameters"]) == (1, 2)
    with pytest.raises(TypeError):
        outcome.data["design"]["parameters"][0] = 7
    with pytest.raises(TypeError):
        StageSpec(
            "runtime", ComponentId.TURBINE, Action.DESIGN, "", parameters={"runtime": object()}
        )


def test_restored_workflow_from_different_parameters_is_not_reused():
    from engine_agent.core.workflow.model import WorkflowOutcome

    stage = StageSpec("same-id", ComponentId.PERFORMANCE, Action.DESIGN, "", parameters={"seed": 1})
    old = ExecutionPlan(stages=(stage,))
    new = ExecutionPlan(
        stages=(StageSpec("same-id", stage.component, stage.action, "", parameters={"seed": 2}),)
    )
    restored = WorkflowOutcome(
        old,
        (StageOutcome(stage.stage_id, stage.component, stage.action, StageStatus.SUCCESS),),
        StageStatus.SUCCESS,
    )
    with pytest.raises(ValueError, match="plan"):
        ExecutePlan(executor=None, policy=LegacyExecutionPolicy()).execute(
            new, context(), completed=restored
        )


def test_nested_containers_thaw_to_public_json_and_duplicate_outcomes_are_rejected():
    from engine_agent.core.immutable import thaw
    from engine_agent.core.workflow.model import WorkflowOutcome

    values = {
        "nested": {"list": [1, 2]},
        "tuple": (3,),
        "set": {4, 5},
        "status": StageStatus.PENDING,
    }
    stage = StageSpec("isolated", ComponentId.PERFORMANCE, Action.DESIGN, "", parameters=values)
    assert thaw(stage.parameters) == {
        "nested": {"list": [1, 2]},
        "tuple": [3],
        "set": [4, 5],
        "status": "pending",
    }
    with pytest.raises(TypeError):
        stage.parameters["nested"]["list"][0] = 99
    assert values["nested"]["list"] == [1, 2]
    outcome = StageOutcome("isolated", stage.component, stage.action, StageStatus.SUCCESS)
    with pytest.raises(ValueError, match="duplicate"):
        WorkflowOutcome(ExecutionPlan(stages=(stage,)), (outcome, outcome))


@pytest.mark.parametrize(
    "failure_stage,handler_fails", [("before_tool", False), ("after_tool", True)]
)
def test_bound_executor_preserves_checkpoint_error_priority(failure_stage, handler_fails):
    calls = []

    def checkpoint(stage, state, summary):
        if stage == failure_stage:
            raise OSError("checkpoint failed")

    def handler(payload, ctx):
        calls.append(1)
        raise ValueError("original tool failure")

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="overall_design_tool",
            component="performance",
            capability="design",
            input_model=Input,
            handler=handler,
        )
    )
    request = RequestToolExecution(
        registry,
        ExecutionContext(
            session_id="contract-session",
            turn_id="contract-turn",
            execution_id="contract-execution",
            metadata={"checkpoint_callback": checkpoint},
        ),
    )
    stage = StageSpec(
        "design",
        ComponentId.PERFORMANCE,
        Action.DESIGN,
        "",
        parameters={"seed": 1, "candidate_count": 1},
    )
    executor = PerformanceStageExecutor(request.bind({}))
    with pytest.raises(ValueError if handler_fails else OSError) as failure:
        ExecutePlan(executor=executor, policy=LegacyExecutionPolicy()).execute(
            ExecutionPlan(stages=(stage,)), context()
        )
    assert calls == ([1] if handler_fails else [])
    if handler_fails:
        assert str(failure.value) == "original tool failure"
        assert "after_tool checkpoint failed" in failure.value.__notes__[0]


def test_real_chat_scope_commits_rolling_workspace_in_next_checkpoint(
    isolated_container, monkeypatch
):
    from dataclasses import replace
    from engine_agent.agents.tool_execution import current_tool_execution
    from engine_agent.application.workflows.context import (
        ExecutionScopeSnapshot,
        StageContextSnapshot,
    )
    from engine_agent.orchestration.adapters.langgraph.state_mapper import LegacyStateMapper
    from engine_agent.web.factory import create_app

    container = isolated_container
    calls = []

    def handler(payload, ctx):
        calls.append(payload.seed)
        checkpoint = container.session_repository.get_checkpoint(ctx.session_id)
        if len(calls) == 2:
            assert (
                checkpoint["state"]["component_workspaces"]["performance"]["component_state"][
                    "performance"
                ]["thrust"]
                == 1
            )
        return TaskResult(TaskStatus.SUCCESS, data={"performance": {"thrust": payload.seed}})

    original = container.registry.get("performance", "overall_design_tool")
    monkeypatch.setitem(container.registry._tools, original.key, replace(original, handler=handler))

    class Workflow:
        def run_turn(self, state, **_kwargs):
            request = current_tool_execution().request_execution
            scope = ExecutionScopeSnapshot(
                state["session_id"], state["turn_id"], request.context.execution_id
            )
            stage_context = StageContextSnapshot(scope)
            stages = tuple(
                StageSpec(
                    f"design.{index}",
                    ComponentId.PERFORMANCE,
                    Action.DESIGN,
                    "",
                    parameters={"seed": index, "candidate_count": 1},
                )
                for index in (1, 2)
            )
            result = ExecutePlan(
                executor=PerformanceStageExecutor(request.bind(state)),
                policy=LegacyExecutionPolicy(),
                observers=(LegacyStateMapper(state),),
            ).execute(ExecutionPlan(stages=stages), stage_context)
            assert result.outcome.status is StageStatus.SUCCESS
            return {**state, "final_result": "done", "waiting_for_user": False}

    app = create_app({"TESTING": True}, container=container, initialize=False)
    app.extensions["engine_agent.web_services"].runtime_config.workflow = Workflow()
    response = app.test_client().post(
        "/api/chat",
        json={
            "message": "design",
            "component_id": "performance",
            "session_id": "rolling",
            "turn_id": "rolling-turn",
        },
    )
    assert response.status_code == 200
    assert calls == [1, 2]
    saved = container.session_repository.get_checkpoint("rolling")
    assert saved["stage"] == "terminal"
    assert (
        saved["state"]["component_workspaces"]["performance"]["component_state"]["performance"][
            "thrust"
        ]
        == 2
    )
