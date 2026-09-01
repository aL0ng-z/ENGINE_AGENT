from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.context import (
    current_compressor_runtime,
    current_engineering_context,
)
from engine_agent.engineering.compressor.geometry import tool as geometry_tool_module
from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
from engine_agent.platform.settings import Settings


class _RecordingSink:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self._lock = Lock()

    def emit(self, event) -> None:
        with self._lock:
            self.events.append(dict(event))


def _settings(project_root, label: str) -> Settings:
    return Settings.from_env(
        {
            "ENGINE_AGENT_DATA_DIR": f"var/runtime-{label}",
            "ENGINE_AGENT_ASSET_DIR": f"var/assets-{label}",
            "OPENAI_API_KEY": f"key-{label}",
            "OPENAI_BASE_URL": f"https://{label}.invalid/v1",
            "OPENAI_MODEL_NAME": f"model-{label}",
        },
        project_root=project_root,
        warn_legacy=False,
    )


def _container(tmp_path, label: str):
    return create_application_container(
        _settings(tmp_path / label, label),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )


def test_container_runtime_dependencies_are_independent(tmp_path):
    first = _container(tmp_path, "first")
    second = _container(tmp_path, "second")
    first_runtime = first.component_runtime("compressor")
    second_runtime = second.component_runtime("compressor")

    assert first_runtime.config.openai_api_key == "key-first"
    assert second_runtime.config.openai_api_key == "key-second"
    assert first_runtime.paths.data_dir != second_runtime.paths.data_dir
    assert first_runtime.model_loader is not second_runtime.model_loader
    assert first_runtime.evaluation_cache is not second_runtime.evaluation_cache
    assert first_runtime.simulation_controller is not second_runtime.simulation_controller


def test_different_containers_execute_concurrently_without_callback_crosstalk(
    monkeypatch,
    tmp_path,
):
    first = _container(tmp_path, "first-worker")
    second = _container(tmp_path, "second-worker")
    containers = (first, second)
    barrier = Barrier(2, timeout=3)
    sinks = (_RecordingSink(), _RecordingSink())

    def fake_preprocess(_design_csv_path, _output_folder=""):
        runtime = current_compressor_runtime()
        context = current_engineering_context()
        barrier.wait()
        context.report(stage="isolation_probe", root=str(runtime.paths.data_dir))
        return {
            "status": "success",
            "api_key": runtime.config.openai_api_key,
        }

    monkeypatch.setattr(geometry_tool_module, "preprocess_geometry", fake_preprocess)

    def invoke(index: int):
        container = containers[index]
        return container.registry.invoke(
            "compressor",
            "geometry_preprocessing_tool",
            {"design_csv_path": "contract-only.csv", "output_folder": ""},
            container.execution_context(
                session_id=f"session-{index}",
                task_id=f"task_20260720_02000{index}",
                progress_sink=sinks[index],
            ),
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_result, second_result = executor.map(invoke, (0, 1))

    assert first_result.data["api_key"] == "key-first-worker"
    assert second_result.data["api_key"] == "key-second-worker"
    results = (first_result, second_result)
    run_ids = []
    for index, (sink, container) in enumerate(zip(sinks, containers, strict=True)):
        assert [event["stage"] for event in sink.events] == [
            "engineering_run_started",
            "isolation_probe",
            "engineering_run_completed",
        ]
        started, probe, completed = sink.events
        assert started["status"] == "running"
        assert completed["status"] == "succeeded"
        assert probe["root"] == str(container.runtime_paths.data_dir)
        assert probe["analysis_type"] == "geomturbo"
        assert probe["scheme_index"] == 1
        assert probe["version"] == 1
        assert probe["target_task"] == "geometry_preprocessing_tool"
        event_run_ids = {event["run_id"] for event in sink.events}
        assert event_run_ids == {results[index].data["run_id"]}
        run_id = event_run_ids.pop()
        assert run_id.startswith("r_")
        assert all(event["event_id"].startswith("progress_") for event in sink.events)
        run_ids.append(run_id)
    assert run_ids[0] != run_ids[1]


def test_component_operations_bind_each_execution_runtime(tmp_path):
    first = _container(tmp_path, "first-operation")
    second = _container(tmp_path, "second-operation")
    parameters = list(BLADE_22D_BASELINE)

    def persist(container, index: int) -> str:
        context = container.execution_context(
            session_id=f"operation-{index}",
            task_id=f"task_20260720_03000{index}",
        )
        operation = context.metadata["component_operations"]["compressor"][
            "write_versioned_scheme_csv"
        ]
        return operation(context.task_id, 1, 1, parameters)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_path, second_path = executor.map(
            lambda item: persist(*item),
            ((first, 0), (second, 1)),
        )

    assert first_path != second_path
    assert str(first.runtime_paths.data_dir) in str(first_path)
    assert str(second.runtime_paths.data_dir) in str(second_path)
