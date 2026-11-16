from __future__ import annotations

from threading import Lock

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.cfd import step_batch as cfd_batch
from engine_agent.engineering.compressor.context import (
    current_compressor_runtime,
    current_engineering_context,
)
from engine_agent.engineering.compressor.structural import step as structural_step
from engine_agent.platform.settings import Settings


def _bound_runtime(tmp_path):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    execution = container.execution_context(
        session_id="batch-context-session",
        task_id="task_20260720_190000_batch",
    )
    return runtime, execution


def test_cfd_batch_workers_inherit_bound_runtime_and_execution(monkeypatch, tmp_path):
    runtime, execution = _bound_runtime(tmp_path)
    observations = []
    lock = Lock()

    def fake_worker(arguments):
        with lock:
            observations.append(
                (
                    arguments[0],
                    current_compressor_runtime(),
                    current_engineering_context().execution,
                )
            )

    monkeypatch.setattr(cfd_batch, "run_single_case", fake_worker)
    with runtime.bind(execution) as bound:
        cfd_batch.run_in_batches(
            1,
            3,
            2,
            tmp_path,
            "fake-cfx-solver",
        )

    assert {item[0] for item in observations} == {1, 2}
    assert bound.runtime.settings is execution.metadata["settings"]
    assert all(item[1] is bound.runtime for item in observations)
    assert all(item[2] is execution for item in observations)
    assert current_engineering_context(required=False) is None


def test_structural_batch_workers_inherit_bound_runtime_and_execution(
    monkeypatch,
    tmp_path,
):
    runtime, execution = _bound_runtime(tmp_path)
    observations = []
    lock = Lock()

    monkeypatch.setattr(
        structural_step.StructuralPaths,
        "find_geomturbo_file",
        lambda scheme_index, _timestamp: str(tmp_path / f"scheme-{scheme_index}.geomTurbo"),
    )

    def fake_worker(arguments):
        with lock:
            observations.append(
                (
                    arguments[1],
                    current_compressor_runtime(),
                    current_engineering_context().execution,
                )
            )
        return {"status": "success"}

    monkeypatch.setattr(structural_step, "run_single_structural_case", fake_worker)
    with runtime.bind(execution) as bound:
        result = structural_step.run_structural_batch(
            [1, 2],
            "20260720_190000",
            max_processes=2,
        )

    assert result == {1: {"status": "success"}, 2: {"status": "success"}}
    assert {item[0] for item in observations} == {1, 2}
    assert bound.runtime.settings is execution.metadata["settings"]
    assert all(item[1] is bound.runtime for item in observations)
    assert all(item[2] is execution for item in observations)
    assert current_engineering_context(required=False) is None
