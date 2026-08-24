"""Stable task, version, and result contracts shared across layers."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Mapping

from engine_agent.tooling.contracts import TaskResult, TaskStatus

TASK_ID_PATTERN = re.compile(r"^task_\d{8}_\d{6}(?:_[A-Za-z0-9_-]+)?$")
TASK_KINDS = frozenset({"design", "evaluate", "visualize", "optimize", "simulate", "chat"})


def validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not TASK_ID_PATTERN.fullmatch(task_id):
        raise ValueError(f"invalid task_id: {task_id!r}")
    return task_id


def validate_positive_index(value: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 9999:
        raise ValueError(f"{name} must be an integer between 1 and 9999: {value!r}")
    return value


@dataclass(frozen=True, slots=True)
class VersionRef:
    task_id: str
    scheme_index: int
    version: int

    def __post_init__(self) -> None:
        validate_task_id(self.task_id)
        validate_positive_index(self.scheme_index, name="scheme_index")
        validate_positive_index(self.version, name="version")

    @property
    def scheme_key(self) -> str:
        """Key used by the existing ``scheme_versions`` session mapping."""

        return f"{self.task_id}::{self.scheme_index}"

    @property
    def result_prefix(self) -> str:
        """Prefix used by existing versioned simulation-result keys."""

        return f"{self.scheme_key}::v{self.version}"

    def result_key(self, analysis_type: str) -> str:
        if not isinstance(analysis_type, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_-]{0,63}", analysis_type
        ):
            raise ValueError(f"invalid analysis_type: {analysis_type!r}")
        return f"{self.result_prefix}::{analysis_type}"


@dataclass(frozen=True, slots=True)
class TaskRequest:
    task_id: str
    kind: str
    parameters: Mapping[str, Any] = field(default_factory=dict)
    target: VersionRef | None = None

    def __post_init__(self) -> None:
        validate_task_id(self.task_id)
        if self.kind not in TASK_KINDS:
            raise ValueError(f"unsupported task kind: {self.kind!r}")
        if self.target is not None and self.target.task_id != self.task_id:
            raise ValueError("TaskRequest.target must refer to the same task_id")
        object.__setattr__(self, "parameters", dict(self.parameters))


__all__ = [
    "TASK_ID_PATTERN",
    "TASK_KINDS",
    "TaskRequest",
    "TaskResult",
    "TaskStatus",
    "VersionRef",
    "validate_positive_index",
    "validate_task_id",
]
