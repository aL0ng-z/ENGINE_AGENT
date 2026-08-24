"""Recovery-boundary and revision-tracker behavior for streamed workflow runs."""

from __future__ import annotations

from copy import deepcopy

import pytest

from engine_agent.agents.session.revision import RevisionConflictError, RevisionTracker
from engine_agent.agents.session.runner import run_multi_agent_workflow


class _FakeGraph:
    """A graph whose stream yields scripted node outputs, then optionally raises."""

    def __init__(self, nodes, *, fail_on_step=None):
        self.nodes = nodes
        self.fail_on_step = fail_on_step
        self.stream_kwargs = None

    def stream(self, *args, **kwargs):
        self.stream_kwargs = kwargs
        for index, node in enumerate(self.nodes, start=1):
            if self.fail_on_step == index:
                raise RuntimeError(f"node {index} failed")
            yield node

    def invoke(self, state):
        return state


class _MemoryStub:
    def __init__(self, seed=0):
        self.seed = seed
        self.value = seed

    def snapshot(self):
        return {"seed": self.value}


def test_runner_captures_latest_successful_node_state_and_memory():
    graph = _FakeGraph([{"n": 1}, {"n": 2}, {"n": 3}])
    memory = _MemoryStub()
    seen = []

    def persist():
        seen.append(memory.snapshot())

    result = run_multi_agent_workflow(
        graph,
        {"start": True},
        memory=memory,
        persist_memory=persist,
        recursion_limit=64,
    )

    assert result.failed is False
    assert result.node_count == 3
    assert result.state == {"n": 3}
    assert result.recovery_state == {"n": 3}
    # Memory snapshot is captured after every node output.
    assert len(seen) == 3


def test_runner_rolls_back_to_last_successful_node_on_failure():
    graph = _FakeGraph([{"n": 1}, {"n": 2}], fail_on_step=2)
    memory = _MemoryStub()
    seen = []

    def persist():
        seen.append(memory.snapshot())

    result = run_multi_agent_workflow(
        graph,
        {"start": True},
        memory=memory,
        persist_memory=persist,
        recursion_limit=64,
    )

    assert result.failed is True
    assert result.state is None
    # 恢复边界是最近成功节点（节点 1）。
    assert result.recovery_state == {"n": 1}
    assert result.node_count == 1
    assert result.error is not None


def test_runner_passes_recursion_limit_to_stream_config():
    graph = _FakeGraph([{"n": 1}])
    run_multi_agent_workflow(
        graph,
        {"start": True},
        memory=_MemoryStub(),
        persist_memory=lambda: None,
        recursion_limit=128,
    )
    assert graph.stream_kwargs["config"] == {"recursion_limit": 128}
    assert graph.stream_kwargs["stream_mode"] == "values"


def test_runner_supports_invoke_only_compat_graph():
    class InvokeOnly:
        def invoke(self, state):
            return {"value": 42}

    result = run_multi_agent_workflow(
        InvokeOnly(),
        {"start": True},
        memory=_MemoryStub(),
        persist_memory=lambda: None,
        recursion_limit=64,
    )
    assert result.failed is False
    assert result.state == {"value": 42}


def test_revision_tracker_rejects_stale_advances():
    tracker = RevisionTracker()
    # initial write is allowed from None.
    tracker.advance(None)
    assert tracker.current == 1
    expected = tracker.expected()
    assert expected == 1
    tracker.advance(expected)
    assert tracker.current == 2
    # stale writer with an old expected revision is rejected.
    with pytest.raises(RevisionConflictError):
        tracker.advance(1)
    assert tracker.current == 2


def test_revision_tracker_is_thread_safe_monotonic():
    import threading

    tracker = RevisionTracker()
    results = []

    def writer():
        try:
            expected = tracker.expected()
            results.append(tracker.advance(expected))
        except RevisionConflictError:
            results.append("conflict")

    threads = [threading.Thread(target=writer) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    advances = [value for value in results if isinstance(value, int)]
    # 20 writers each advance exactly once from the shared state.
    assert tracker.current == 20
    assert sorted(advances) == list(range(1, 21))
