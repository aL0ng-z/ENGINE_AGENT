"""框架无关的工作流核心模型（PLAN.md 第五节）。

阶段、计划与结果的不可变数据模型。构造时验证 stage ID 唯一、依赖存在且
无前向依赖；``StageOutcome.status`` 无损表达正式工具状态，不从 ``data``
猜测。只依赖标准库，不使用 Pydantic。嵌套 mapping 隔离为只读投影，
序列化在 adapter 边界显式还原为旧 DTO。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from engine_agent.core.immutable import freeze
from typing import Any, Mapping


class ComponentId(StrEnum):
    PERFORMANCE = "performance"
    COMPRESSOR = "compressor"
    COMBUSTION = "combustion"
    TURBINE = "turbine"


class Action(StrEnum):
    DESIGN = "design"
    EVALUATE = "evaluate"
    OPTIMIZE = "optimize"
    VISUALIZE = "visualize"
    SIMULATE = "simulate"
    CHARACTERISTIC = "characteristic"
    STRUCTURAL = "structural"
    POSTPROCESS = "postprocess"
    REPORT = "report"
    STATUS = "status"
    STOP = "stop"
    CHAT = "chat"


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    STOPPED = "stopped"
    SKIPPED = "skipped"
    WAITING_FOR_USER = "waiting_for_user"


class FailurePolicy(StrEnum):
    STOP_PLAN = "stop_plan"
    CONTINUE_INDEPENDENT = "continue_independent"


def _read_only_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return freeze(dict(value or {}))


@dataclass(frozen=True, slots=True)
class DependencyPolicy:
    """经所选执行策略判定后，可供下游使用的上游结果状态。"""

    accepted_statuses: frozenset[StageStatus] = frozenset(
        {StageStatus.SUCCESS, StageStatus.PARTIAL}
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "accepted_statuses", frozenset(self.accepted_statuses))


@dataclass(frozen=True, slots=True)
class StageSpec:
    """计划中一个阶段的可序列化描述；不得保存 callable、runtime 或 state。"""

    stage_id: str
    component: ComponentId
    action: Action
    request_text: str
    dependencies: tuple[str, ...] = ()
    dependency_policy: DependencyPolicy = field(default_factory=DependencyPolicy)
    input_resolver_id: str = "default"
    parameters: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    failure_policy: FailurePolicy | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.stage_id, str) or not self.stage_id:
            raise ValueError("StageSpec.stage_id must be a non-empty string")
        if not isinstance(self.component, ComponentId):
            object.__setattr__(self, "component", ComponentId(self.component))
        if not isinstance(self.action, Action):
            object.__setattr__(self, "action", Action(self.action))
        if not isinstance(self.request_text, str):
            raise TypeError("StageSpec.request_text must be a string")
        object.__setattr__(self, "dependencies", tuple(self.dependencies))
        if not isinstance(self.dependency_policy, DependencyPolicy):
            raise TypeError("StageSpec.dependency_policy must be a DependencyPolicy")
        if not isinstance(self.input_resolver_id, str) or not self.input_resolver_id:
            raise ValueError("StageSpec.input_resolver_id must be a non-empty string")
        object.__setattr__(self, "parameters", _read_only_mapping(self.parameters))
        object.__setattr__(self, "metadata", _read_only_mapping(self.metadata))
        if self.failure_policy is not None and not isinstance(self.failure_policy, FailurePolicy):
            raise TypeError("StageSpec.failure_policy must be a FailurePolicy or None")


@dataclass(frozen=True, slots=True)
class StageOutcome:
    """一个阶段执行后的无损结果快照。"""

    stage_id: str
    component: ComponentId
    action: Action
    status: StageStatus
    message: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)
    artifacts: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.stage_id, str) or not self.stage_id:
            raise ValueError("StageOutcome.stage_id must be a non-empty string")
        if not isinstance(self.component, ComponentId):
            object.__setattr__(self, "component", ComponentId(self.component))
        if not isinstance(self.action, Action):
            object.__setattr__(self, "action", Action(self.action))
        if not isinstance(self.status, StageStatus):
            object.__setattr__(self, "status", StageStatus(self.status))
        if not isinstance(self.message, str):
            raise TypeError("StageOutcome.message must be a string")
        object.__setattr__(self, "data", _read_only_mapping(self.data))
        object.__setattr__(self, "artifacts", _read_only_mapping(self.artifacts))


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    """带计划级失败策略的有序阶段序列。"""

    stages: tuple[StageSpec, ...] = ()
    failure_policy: FailurePolicy = FailurePolicy.STOP_PLAN
    policy_id: str = "legacy"

    def __post_init__(self) -> None:
        object.__setattr__(self, "stages", tuple(self.stages))
        if not isinstance(self.failure_policy, FailurePolicy):
            object.__setattr__(self, "failure_policy", FailurePolicy(self.failure_policy))
        if not isinstance(self.policy_id, str) or not self.policy_id:
            raise ValueError("ExecutionPlan.policy_id must be a non-empty string")
        seen: dict[str, int] = {}
        for index, stage in enumerate(self.stages):
            if not isinstance(stage, StageSpec):
                raise TypeError(f"plan stage {index} must be a StageSpec")
            if stage.stage_id in seen:
                raise ValueError(
                    f"StageSpec.stage_id must be unique: {stage.stage_id!r} "
                    f"appears at index {seen[stage.stage_id]} and {index}"
                )
            seen[stage.stage_id] = index
        for index, stage in enumerate(self.stages):
            if stage.stage_id in stage.dependencies:
                raise ValueError(f"stage {stage.stage_id!r} must not depend on itself")
            for dependency in stage.dependencies:
                if dependency not in seen:
                    raise ValueError(
                        f"stage {stage.stage_id!r} references unknown dependency " f"{dependency!r}"
                    )
                if seen[dependency] >= index:
                    raise ValueError(
                        f"stage {stage.stage_id!r} depends on later stage {dependency!r}"
                    )

    @property
    def stage_ids(self) -> tuple[str, ...]:
        return tuple(stage.stage_id for stage in self.stages)

    def stage_by_id(self, stage_id: str) -> StageSpec:
        for stage in self.stages:
            if stage.stage_id == stage_id:
                return stage
        raise KeyError(stage_id)


@dataclass(frozen=True, slots=True)
class WorkflowOutcome:
    """一次计划执行后的汇总结果。"""

    plan: ExecutionPlan
    stages: tuple[StageOutcome, ...] = ()
    status: StageStatus = StageStatus.PENDING

    def __post_init__(self) -> None:
        if not isinstance(self.plan, ExecutionPlan):
            raise TypeError("WorkflowOutcome.plan must be an ExecutionPlan")
        object.__setattr__(self, "stages", tuple(self.stages))
        seen = set()
        for outcome in self.stages:
            if not isinstance(outcome, StageOutcome):
                raise TypeError("WorkflowOutcome.stages must contain StageOutcome entries")
            if outcome.stage_id in seen or outcome.stage_id not in self.plan.stage_ids:
                raise ValueError(f"duplicate or unknown outcome stage: {outcome.stage_id}")
            seen.add(outcome.stage_id)
            expected = self.plan.stage_by_id(outcome.stage_id)
            if (outcome.component, outcome.action) != (expected.component, expected.action):
                raise ValueError(
                    f"outcome identity mismatch for stage {outcome.stage_id!r}: "
                    f"({outcome.component}, {outcome.action}) != "
                    f"({expected.component}, {expected.action})"
                )
        if not isinstance(self.status, StageStatus):
            object.__setattr__(self, "status", StageStatus(self.status))

    def outcome_by_id(self, stage_id: str) -> StageOutcome | None:
        for outcome in self.stages:
            if outcome.stage_id == stage_id:
                return outcome
        return None


__all__ = [
    "Action",
    "ComponentId",
    "DependencyPolicy",
    "ExecutionPlan",
    "FailurePolicy",
    "StageOutcome",
    "StageSpec",
    "StageStatus",
    "WorkflowOutcome",
]
