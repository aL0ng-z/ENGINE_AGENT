"""框架无关的任务结果合同。

纯 ``TaskStatus``/``TaskResult`` 自 ``tooling/contracts.py`` 原样下移（PLAN.md
Phase 2）：构造参数、字段、data/artifacts 的复制方式及 ``to_dict()`` 行为不变。
``tooling/contracts.py`` re-export 同一类型，旧导入路径继续指向此处，不产生
第二套实现。本模块只依赖标准库。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class TaskStatus(str, Enum):
    """Object-neutral lifecycle states returned by every registered tool."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    ERROR = "error"
    STOPPED = "stopped"
    WAITING_FOR_USER = "waiting_for_user"


@dataclass(frozen=True, slots=True)
class TaskResult:
    """Structured result shared by tooling, agents, and engineering components."""

    status: TaskStatus
    message: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)
    artifacts: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.status, TaskStatus):
            object.__setattr__(self, "status", TaskStatus(self.status))
        if not isinstance(self.message, str):
            raise TypeError("TaskResult.message must be a string")
        object.__setattr__(self, "data", dict(self.data))
        object.__setattr__(self, "artifacts", dict(self.artifacts))

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "message": self.message,
            "data": dict(self.data),
            "artifacts": dict(self.artifacts),
        }


__all__ = ["TaskResult", "TaskStatus"]
