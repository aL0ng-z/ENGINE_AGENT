"""Workflow runner port and its recovery outcome."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class WorkflowRunOutcome:
    """Result of one workflow run plus its last-successful-node recovery boundary."""

    state: Any
    recovery_state: Any
    recovery_memory: Any
    failed: bool
    node_count: int
    error: BaseException | None = None


class WorkflowRunner(Protocol):
    def run(
        self,
        workflow: Any,
        initial_state: Any,
        *,
        memory: Any,
        persist_memory: Any,
        recursion_limit: int,
        revision_tracker: Any,
    ) -> WorkflowRunOutcome: ...
