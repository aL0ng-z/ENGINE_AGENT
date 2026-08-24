from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from engine_agent.agents.tool_execution import new_execution_id, new_execution_task_id
from engine_agent.platform import RuntimePaths
from engine_agent.tooling import ExecutionContext, RunContext


def _runtime(tmp_path):
    return RuntimePaths(tmp_path, tmp_path / "var" / "runtime")


def test_execution_context_uses_explicit_execution_and_turn_identities():
    metadata = {"purpose": "unit"}
    context = ExecutionContext(
        session_id="session-1",
        execution_id="execution-1",
        turn_id="turn-1",
        metadata=metadata,
    )
    metadata["purpose"] = "mutated"

    assert context.session_id == "session-1"
    assert context.execution_id == "execution-1"
    assert context.turn_id == "turn-1"
    assert context.task_id == "execution-1"
    assert context.metadata == {"purpose": "unit"}
    with pytest.raises(TypeError):
        context.metadata["purpose"] = "forbidden"
    with pytest.raises(FrozenInstanceError):
        context.execution_id = "execution-2"
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        context.task_id = "execution-2"


def test_execution_context_keeps_task_id_as_read_only_constructor_alias():
    legacy = ExecutionContext(session_id="session-1", task_id="task_20260721_120000")
    explicit = ExecutionContext(
        session_id="session-1",
        execution_id="execution-1",
        turn_id="turn-1",
        task_id="execution-1",
    )

    assert legacy.execution_id == "task_20260721_120000"
    assert legacy.turn_id == legacy.execution_id
    assert explicit.task_id == explicit.execution_id
    with pytest.raises(ValueError, match="must equal"):
        ExecutionContext(
            session_id="session-1",
            execution_id="execution-1",
            turn_id="turn-1",
            task_id="different",
        )
    with pytest.raises(ValueError, match="execution_id"):
        ExecutionContext(session_id="session-1")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("session_id", "../session"),
        ("execution_id", "bad/execution"),
        ("turn_id", ""),
    ],
)
def test_execution_context_rejects_unsafe_identities(field, value):
    arguments = {
        "session_id": "session-1",
        "execution_id": "execution-1",
        "turn_id": "turn-1",
    }
    arguments[field] = value

    with pytest.raises(ValueError):
        ExecutionContext(**arguments)


def test_execution_context_default_dependencies_are_per_instance():
    first = ExecutionContext(
        session_id="session-1",
        execution_id="execution-1",
        turn_id="turn-1",
    )
    second = ExecutionContext(
        session_id="session-2",
        execution_id="execution-2",
        turn_id="turn-2",
    )

    assert first.progress_sink is not second.progress_sink
    assert first.cancellation_token is not second.cancellation_token
    assert first.artifact_store is not second.artifact_store


def test_run_context_is_immutable_and_derives_contained_paths_without_creation(tmp_path):
    runtime = _runtime(tmp_path)
    context = RunContext(
        run_id="r_0123456789abcdef",
        design_task_id="task_20260721_120000",
        scheme_index=2,
        design_version=3,
        attempt=2,
        parent_run_id="r_fedcba9876543210",
    )

    expected_root = runtime.runs_dir / context.run_id
    assert context.paths(runtime) == {
        "input": expected_root / "input",
        "work": expected_root / "work",
        "result": expected_root / "result",
        "logs": expected_root / "logs",
    }
    assert context.work_path(runtime, "solver", "case.def") == (
        expected_root / "work" / "solver" / "case.def"
    )
    assert not runtime.data_dir.exists()
    with pytest.raises(TypeError):
        context.paths(runtime)["work"] = Path("elsewhere")
    with pytest.raises(FrozenInstanceError):
        context.attempt = 3
    with pytest.raises(ValueError, match="escapes"):
        context.result_path(runtime, "..", "..", "escape")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "r_bad"),
        ("design_task_id", "../task"),
        ("scheme_index", 0),
        ("scheme_index", True),
        ("design_version", 10000),
        ("attempt", 0),
        ("parent_run_id", "r_bad"),
        ("parent_run_id", "r_0123456789abcdef"),
    ],
)
def test_run_context_strictly_validates_identity_and_indices(field, value):
    arguments = {
        "run_id": "r_0123456789abcdef",
        "design_task_id": "task_20260721_120000",
        "scheme_index": 1,
        "design_version": 1,
        "attempt": 1,
        "parent_run_id": None,
    }
    arguments[field] = value

    with pytest.raises(ValueError):
        RunContext(**arguments)


def test_new_execution_name_and_compatibility_alias_share_the_stable_format():
    execution_id = new_execution_id("unit")
    legacy_id = new_execution_task_id("unit")

    assert execution_id.startswith("task_")
    assert "_unit_" in execution_id
    assert legacy_id.startswith("task_")
    assert execution_id != legacy_id
