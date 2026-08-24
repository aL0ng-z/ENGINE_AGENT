"""Stream-based LangGraph execution with per-node state/Memory snapshots.

The production workflow consumes ``stream(stream_mode="values")`` so every
complete node output is observed.  After each node the latest ``MultiAgentState``
deep copy and ``ConversationMemory`` snapshot are captured as the single recovery
boundary.  When a node raises, the turn rolls back to the most recent successful
node: terminal checkpoint, process cache, and failed-turn snapshot all use that
same recovery state, and the failed node's incomplete Memory writes are rolled
back.  Persisted runs/artifacts are not deleted and are never automatically
re-run.

The closed checkpoint-stage enum and the no-migration constraint mean the
per-node snapshots are carried by the process cache and the memory document;
the terminal ``terminal`` checkpoint is written once from the recovery state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from .model import ConversationMemory
from .revision import RevisionTracker


class WorkflowExecutionError(RuntimeError):
    """Raised when the workflow terminates with an unrecoverable node error."""


@dataclass(frozen=True, slots=True)
class WorkflowRunResult:
    """Outcome of one workflow run and its recovery boundary."""

    state: Mapping[str, Any] | None
    recovery_state: Mapping[str, Any] | None
    recovery_memory: Mapping[str, Any] | None
    failed: bool
    node_count: int
    error: BaseException | None = None


def run_multi_agent_workflow(
    graph: Any,
    initial_state: Mapping[str, Any],
    *,
    memory: ConversationMemory,
    persist_memory: Callable[[], None],
    recursion_limit: int = 64,
    revision_tracker: RevisionTracker | None = None,
    on_node: Callable[[Mapping[str, Any]], None] | None = None,
) -> WorkflowRunResult:
    """Run one workflow, capturing the latest successful node boundary.

    ``persist_memory`` is invoked after every complete node output (including the
    final one) so a crash mid-turn keeps the most recent successful Memory.  On a
    node error the method returns with ``failed=True`` and the recovery boundary
    set to the last completed node; the caller restores Memory from that snapshot
    and writes the terminal checkpoint from ``recovery_state``.
    """

    tracker = revision_tracker or RevisionTracker()
    latest_state: Mapping[str, Any] | None = None
    latest_memory: Mapping[str, Any] | None = None
    node_count = 0
    try:
        if callable(getattr(graph, "stream", None)):
            stream_chunks = graph.stream(
                initial_state,
                stream_mode="values",
                config={"recursion_limit": recursion_limit},
            )
            for chunk in stream_chunks:
                if not isinstance(chunk, Mapping):
                    continue
                node_count += 1
                latest_state = deepcopy(dict(chunk))
                latest_memory = memory.snapshot()
                if on_node is not None:
                    on_node(latest_state)
                persist_memory()
        else:
            # 测试注入的 invoke-only 工作流保留兼容适配；生产 CompiledStateGraph
            # 必须走上方 stream 快照路径。
            final_state = graph.invoke(dict(initial_state))
            if isinstance(final_state, Mapping):
                node_count = 1
                latest_state = deepcopy(dict(final_state))
                latest_memory = memory.snapshot()
                if on_node is not None:
                    on_node(latest_state)
                persist_memory()
        return WorkflowRunResult(
            state=latest_state,
            recovery_state=latest_state,
            recovery_memory=latest_memory,
            failed=False,
            node_count=node_count,
        )
    except Exception as exc:
        # 节点异常：恢复边界为最近成功节点；调用方负责回滚 Memory 与写 terminal。
        return WorkflowRunResult(
            state=None,
            recovery_state=latest_state,
            recovery_memory=latest_memory,
            failed=True,
            node_count=node_count,
            error=exc,
        )


__all__ = [
    "RevisionTracker",
    "WorkflowExecutionError",
    "WorkflowRunResult",
    "run_multi_agent_workflow",
]
