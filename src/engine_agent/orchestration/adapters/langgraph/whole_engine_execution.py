"""把整机的条件输入编排接到同一 ExecutePlan；程序仅产生阶段声明。"""

from copy import deepcopy

from engine_agent.application.workflows.context import StageContextSnapshot
from engine_agent.application.workflows.execute_whole_engine_plan import ExecuteWholeEnginePlan
from engine_agent.compatibility.legacy_execution_policy import LegacyExecutionPolicy
from engine_agent.core.immutable import thaw
from engine_agent.core.results import TaskResult, TaskStatus
from engine_agent.core.workflow.model import (
    Action,
    ComponentId,
    ExecutionPlan,
    FailurePolicy,
    StageOutcome,
    StageSpec,
    StageStatus,
)
from engine_agent.orchestration.planning.whole_engine import WHOLE_ENGINE_STAGE_ACTIONS
from engine_agent.orchestration.adapters.langgraph.plan_execution import _request_context
from engine_agent.tooling.adapters.component_executor import RegistryComponentExecutor
from engine_agent.tooling.langchain import task_result_to_legacy_payload


def _action(stage):
    value = WHOLE_ENGINE_STAGE_ACTIONS[stage]
    return Action.SIMULATE if value == "weak_coupling" else Action(value)


class WholeEngineProgram:
    """延迟解析下游输入；副作用只允许经 ComponentExecutor 发生。"""

    def __init__(self, state, invoke, call_program, skip_program):
        self.state = state
        self.invoke = invoke
        self._call_program = call_program
        self._skip_program = skip_program
        self.pipeline = None
        self.current = None
        self.result = None

    def call(self, state, component_state, pipeline, **kwargs):
        self.pipeline = pipeline
        return (yield from self._call_program(self, state, component_state, pipeline, **kwargs))

    def skip(self, state, component_state, pipeline, **kwargs):
        self.pipeline = pipeline
        return (yield from self._skip_program(self, state, component_state, pipeline, **kwargs))

    def request(self, stage, component, tool, payload=None, reason=None):
        return StageSpec(
            stage,
            ComponentId(component),
            _action(stage),
            "",
            parameters=payload or {},
            metadata={"tool_name": tool, "skip_reason": reason},
        )

    @staticmethod
    def legacy(outcome):
        if outcome.status is StageStatus.SKIPPED:
            return {"skipped": True, "error": outcome.message}
        status = (
            TaskStatus.ERROR
            if outcome.status is StageStatus.FAILED
            else TaskStatus(outcome.status.value)
        )
        return task_result_to_legacy_payload(
            TaskResult(status, outcome.message, thaw(outcome.data), thaw(outcome.artifacts))
        )

    def advance(self, outcome=None):
        try:
            self.current = self._generator.send(outcome)
        except StopIteration as finished:
            self.current = None
            self.result = finished.value

    def resolve(self, stage, context):
        if self.current is None or self.current.stage_id != stage.stage_id:
            return {}
        return thaw(self.current.parameters)

    def execute(self, stage, context, resolved_payload):
        if self.current is None or self.current.stage_id != stage.stage_id:
            return StageOutcome(stage.stage_id, stage.component, stage.action, StageStatus.SKIPPED)
        requested = self.current
        if requested.metadata.get("skip_reason") is not None:
            outcome = StageOutcome(
                stage.stage_id,
                stage.component,
                stage.action,
                StageStatus.SKIPPED,
                message=str(requested.metadata["skip_reason"]),
            )
        else:
            executable = StageSpec(
                stage.stage_id,
                stage.component,
                stage.action,
                stage.request_text,
                metadata=requested.metadata,
            )
            outcome = self._executor.execute(executable, context, resolved_payload)
        self.advance(outcome)
        return outcome

    def apply(self, component, component_state, outcome, workspaces):
        return deepcopy(self.state.get("component_workspaces") or {}), {}

    def run(self, generator, component_state):
        self._generator = generator
        try:
            self.advance()
            if self.current is None:
                return self.result
            tools, registry, scope = _request_context(
                "performance", component_state, self.state, self.invoke
            )
            self._executor = RegistryComponentExecutor(tools)
            stages = tuple(
                StageSpec(
                    name,
                    ComponentId(
                        "performance" if name.startswith("overall.") else name.split(".")[0]
                    ),
                    _action(name),
                    "",
                    input_resolver_id="program",
                )
                for name in self.pipeline["stage_order"]
            )
            plan = ExecutionPlan(stages=stages, failure_policy=FailurePolicy.CONTINUE_INDEPENDENT)
            use_case = ExecuteWholeEnginePlan(
                executor=self,
                policy=LegacyExecutionPolicy(),
                resolvers={"program": self},
                projector=self,
            )
            use_case.execute(plan, StageContextSnapshot(scope))
            if self.current is not None:
                raise RuntimeError(
                    f"whole-engine plan did not consume stage {self.current.stage_id}"
                )
            return self.result
        finally:
            self._generator.close()
