from __future__ import annotations

import pytest

from engine_agent.bootstrap import ApplicationContainer, create_application_container
from engine_agent.engineering.compressor.component import TOOL_NAMES
from engine_agent.platform.settings import Settings


def _container(tmp_path, label: str = "app") -> ApplicationContainer:
    settings = Settings.from_env(
        {
            "ENGINE_AGENT_DATA_DIR": f"runtime-{label}",
            "ENGINE_AGENT_ASSET_DIR": f"assets-{label}",
        },
        project_root=tmp_path / label,
        warn_legacy=False,
    )
    return create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )


def test_bootstrap_registers_only_compressor_component(tmp_path):
    container = _container(tmp_path)

    assert isinstance(container, ApplicationContainer)
    assert container.registry is container.tool_registry
    assert tuple(container.components) == ("compressor",)
    assert tuple(container.component_runtimes) == ("compressor",)
    assert tuple(spec.name for spec in container.registry.query(component="compressor")) == (
        TOOL_NAMES
    )
    assert container.component_runtime("compressor").settings is container.settings
    assert container.runtime_paths.data_dir == container.settings.data_dir
    assert container.session_registry.store is container.session_repository
    assert container.session_repository.database_path == container.runtime_paths.state_db
    assert container.runtime_paths.state_db.is_file()

    context = container.execution_context(
        session_id="session_1",
        task_id="task_20260711_120000",
    )
    assert context.artifact_store is container.artifact_store
    assert context.execution_id == "task_20260711_120000"
    assert context.turn_id == "task_20260711_120000"
    assert context.metadata["settings"] is container.settings
    assert tuple(context.metadata["component_operations"]["compressor"]) == (
        "write_versioned_scheme_csv",
        "resolve_design_version_csv",
        "resolve_published_cfd_source_identity",
        "resolve_cfd_performance",
        "read_design_version_params",
        "describe_design_version",
        "visualize_schemes_versioned",
        "visualize_schemes_from_csv",
    )


def test_bootstrap_factory_returns_isolated_registries_and_runtimes(tmp_path):
    first = _container(tmp_path, "first")
    second = _container(tmp_path, "second")

    assert first is not second
    assert first.tool_registry is not second.tool_registry
    assert first.component_runtime("compressor") is not second.component_runtime("compressor")
    assert (
        first.component_runtime("compressor").simulation_controller
        is not second.component_runtime("compressor").simulation_controller
    )
    assert tuple(first.tool_registry.tools) == tuple(second.tool_registry.tools)


def test_execution_context_metadata_can_override_default_settings(tmp_path):
    container = _container(tmp_path)
    replacement = object()

    context = container.execution_context(
        session_id="session_1",
        task_id="task_20260720_120000",
        metadata={"settings": replacement, "request_label": "test"},
    )

    assert context.metadata["settings"] is replacement
    assert context.metadata["request_label"] == "test"


def test_agent_execution_scope_binds_container_session_registry(tmp_path):
    from engine_agent.agents.session import get_default_registry

    container = _container(tmp_path)

    with pytest.raises(RuntimeError, match="session registry is not bound"):
        get_default_registry()
    with container.agent_execution_scope(
        session_id="session_1",
        task_id="task_20260720_130000",
    ):
        assert get_default_registry() is container.session_registry
    with pytest.raises(RuntimeError, match="session registry is not bound"):
        get_default_registry()


def test_agent_execution_scope_injects_session_token_reporter(tmp_path):
    container = _container(tmp_path)

    with container.agent_execution_scope(
        session_id="optimization-session",
        task_id="task_20260720_130000",
    ) as execution:
        reporter = execution.context.metadata["optimization_token_reporter"]
        reporter(7, 5, "optimization_expert", "llm_optimization")

    usage = container.session_registry.get("optimization-session").get_token_summary()
    assert usage["total"] == {"input": 7, "output": 5, "total": 12}
    assert usage["by_agent"]["optimization_expert"]["calls"] == 1
    assert usage["by_task"]["llm_optimization"]["calls"] == 1


def test_future_components_are_importable_but_not_registered(tmp_path):
    from engine_agent.engineering.combustion.component import IMPLEMENTED as combustion
    from engine_agent.engineering.performance.component import IMPLEMENTED as performance
    from engine_agent.engineering.turbine.component import IMPLEMENTED as turbine

    container = _container(tmp_path)

    assert turbine is combustion is performance is False
    assert set(container.components).isdisjoint({"turbine", "combustion", "performance"})


def test_bootstrap_can_skip_web_runtime_recovery(tmp_path, monkeypatch):
    from engine_agent.agents.session import SqliteSessionRepository
    from engine_agent.platform.maintenance import StorageMaintenance

    interrupted = []
    reconciled = []
    monkeypatch.setattr(
        SqliteSessionRepository,
        "mark_running_interrupted",
        lambda self: interrupted.append(self.database_path),
    )
    monkeypatch.setattr(
        StorageMaintenance,
        "reconcile",
        lambda self: reconciled.append(self.runtime_paths.data_dir),
    )

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
        recover_runtime=False,
    )

    assert interrupted == []
    assert reconciled == []
