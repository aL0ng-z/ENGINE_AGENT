"""应用执行快照与完整执行返回值。"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from engine_agent.application.ports.component_executor import ExecutionScope
from engine_agent.core.immutable import freeze
from engine_agent.core.workflow.model import StageOutcome, WorkflowOutcome, ExecutionPlan


@dataclass(frozen=True, slots=True)
class ExecutionScopeSnapshot:
    session_id: str
    turn_id: str
    execution_id: str
    language: str = "zh"
    planning_mode: str = "deep"
    full_access_mode: bool = False
    workspace_snapshot: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "workspace_snapshot", freeze(self.workspace_snapshot))

    @classmethod
    def from_scope(cls, scope: ExecutionScope, workspaces: Mapping[str, Any]):
        return cls(
            scope.session_id,
            scope.turn_id,
            scope.execution_id,
            scope.language,
            scope.planning_mode,
            scope.full_access_mode,
            workspaces,
        )


@dataclass(frozen=True, slots=True)
class StageContextSnapshot:
    scope: ExecutionScope
    completed: Mapping[str, StageOutcome] = field(default_factory=dict)
    component_workspace: Mapping[str, Any] = field(default_factory=dict)
    plan: ExecutionPlan | None = None

    def __post_init__(self):
        object.__setattr__(self, "completed", MappingProxyType(dict(self.completed)))
        object.__setattr__(self, "component_workspace", freeze(self.component_workspace))


@dataclass(frozen=True, slots=True)
class PlanExecutionResult:
    outcome: WorkflowOutcome
    workspaces: Mapping[str, Any]

    def __post_init__(self):
        object.__setattr__(self, "workspaces", freeze(self.workspaces))


__all__ = ["ExecutionScopeSnapshot", "StageContextSnapshot", "PlanExecutionResult"]
