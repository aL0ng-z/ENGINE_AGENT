"""主界面工程设置：持久化、原子失败与真实工具入口的参数传递。"""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from threading import Event

from dotenv import dotenv_values
import pytest
from pydantic import BaseModel

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.context import current_compressor_runtime
from engine_agent.platform.settings import Settings
from engine_agent.web.factory import create_app
from engine_agent.web.services import WebServices
from engine_agent.web.services import runtime_settings


@pytest.fixture
def settings_client(tmp_path):
    settings = Settings.from_env(
        {"OPENAI_API_KEY": "private-test-key"}, project_root=tmp_path, warn_legacy=False
    )
    container = create_application_container(
        settings,
        viewer_launcher=lambda **kwargs: None,
        monitor_launcher=lambda *args, **kwargs: None,
    )
    services = WebServices.from_container(container)
    client = create_app({"TESTING": True}, services=services, initialize=False).test_client()
    yield client, services, tmp_path / ".env"
    services.background_tasks.close()
    container.close()


def test_read_and_save_without_llm_preserves_secrets_comments_and_session(settings_client):
    client, services, path = settings_client
    original = (
        "# 工程配置\r\nOPENAI_API_KEY='file-secret' # keep\r\n"
        "ENGINE_AGENT_CFX_SOLVE_PARTITIONS=20  # MPI cores\r\n"
        'ENGINE_AGENT_CFX_TURBULENCE_MODEL="k epsilon" # model\r\n'
        "UNRELATED_SETTING=unchanged"
    )
    path.write_bytes(original.encode("utf-8"))
    workflow = object()
    services.runtime_config.workflow = workflow
    services.state.sessions["kept"] = {"state": {"message": "kept"}}
    response = client.get("/api/config/runtime")
    assert response.status_code == 200
    assert response.json["values"]["cfx_solve_partitions"] == 20
    assert response.json["read_only"]["context_window_tokens"] == 200000
    assert "secret" not in response.text and "private-test-key" not in response.text
    assert set(response.json) == {"values", "read_only"}

    changes = {"cfx_solve_partitions": 16, "cfx_max_iterations": 100, "cfx_turbulence_model": "SST"}
    saved = client.patch("/api/config/runtime", json={"values": changes})
    assert saved.status_code == 200 and saved.json["success"] is True
    assert services.runtime_config.workflow is workflow
    assert services.runtime_config.initialized is False
    assert services.state.sessions["kept"]["state"]["message"] == "kept"
    content = path.read_bytes().decode("utf-8")
    assert "OPENAI_API_KEY='file-secret' # keep\r\n" in content
    assert "ENGINE_AGENT_CFX_SOLVE_PARTITIONS='16'  # MPI cores\r\n" in content
    assert "ENGINE_AGENT_CFX_TURBULENCE_MODEL='SST' # model\r\n" in content
    assert "UNRELATED_SETTING=unchanged\r\n" in content
    restarted = Settings.from_env(dotenv_values(path), project_root=path.parent)
    assert restarted.cfx_solve_partitions == 16 and restarted.cfx_max_iterations == 100
    assert restarted.cfx_turbulence_model == "SST"
    assert client.get("/api/config/runtime").json["values"] == saved.json["values"]


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"cfx_solve_partitions": 0},
        {"cfx_solve_partitions": 257},
        {"cfx_solve_partitions": True},
        {"cfx_solve_partitions": "16"},
        {"cfx_max_iterations": 2.5},
        {"cfx_min_iterations": 31},
        {"cfx_inlet_total_pressure_atm": float("nan")},
        {"cfx_turbulence_model": "SST\nEND"},
        {"cfx_turbulence_model": ""},
        {"design_batch_size": 9},
        {"context_window_tokens": 5000},
        {"OPENAI_API_KEY": "new-key"},
    ],
)
def test_rejected_patch_changes_neither_file_nor_snapshot(settings_client, values):
    client, services, path = settings_client
    path.write_text("# untouched\n", encoding="utf-8")
    before = services.runtime_config.settings
    result = client.patch("/api/config/runtime", json={"values": values})
    assert result.status_code == 400
    assert services.runtime_config.settings is before
    assert path.read_text(encoding="utf-8") == "# untouched\n"


def test_failed_atomic_replace_keeps_original_and_does_not_expose_path(
    settings_client, monkeypatch
):
    client, services, path = settings_client
    path.write_text("# original\n", encoding="utf-8")
    before = services.runtime_config.settings

    def fail(*args):
        raise PermissionError("private path and secret")

    monkeypatch.setattr(runtime_settings.os, "replace", fail)
    result = client.patch("/api/config/runtime", json={"values": {"cfx_solve_partitions": 12}})
    assert result.status_code == 500
    assert "private" not in result.text and "secret" not in result.text
    assert services.runtime_config.settings is before
    assert path.read_text(encoding="utf-8") == "# original\n"
    assert not list(path.parent.glob(".env.*.tmp"))


def test_running_and_queued_tasks_reject_save(settings_client):
    client, services, path = settings_client
    entered, release = Event(), Event()

    def running():
        with services.state.execution_lock:
            entered.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(running)
        assert entered.wait(5)
        try:
            assert (
                client.patch(
                    "/api/config/runtime", json={"values": {"design_top_k": 3}}
                ).status_code
                == 409
            )
        finally:
            release.set()
        task.result()
    services.background_tasks._futures["queued"] = Future()
    assert (
        client.patch("/api/config/runtime", json={"values": {"design_top_k": 3}}).status_code == 409
    )
    services.background_tasks._futures["queued"].cancel()
    assert not path.exists()
    assert (
        client.patch("/api/config/runtime", json={"values": {"design_top_k": 3}}).status_code == 200
    )


def test_saved_settings_reach_both_cfd_inputs_and_explicit_values_win(settings_client, monkeypatch):
    from engine_agent.engineering.compressor.cfd import service, stage
    from engine_agent.engineering.turbine.application import simulate
    from engine_agent.engineering.turbine.adapters.inbound.tool_specs import TurbineSimulationInput
    from engine_agent.engineering.turbine.runtime import _pipeline_settings

    client, services, path = settings_client
    result = client.patch(
        "/api/config/runtime",
        json={
            "values": {
                "cfx_solve_partitions": 12,
                "cfx_min_iterations": 15,
                "cfx_max_iterations": 80,
                "cfx_outlet_pressure_atm": 1.9,
            }
        },
    )
    assert result.status_code == 200
    settings = services.runtime_config.settings
    context = services.container.execution_context(
        session_id="settings", execution_id="settings-run", metadata={"settings": settings}
    )
    captured = []
    monkeypatch.setattr(
        stage,
        "run_full_simulation",
        lambda **kwargs: captured.append(kwargs) or {"status": "success"},
    )
    with services.container.component_runtime("compressor").bind(context):
        service.cfd_simulation_tool("unused.csv")
        service.cfd_simulation_tool(
            "unused.csv", partition=4, max_iterations=10, outlet_pressure=2.0
        )
    assert (
        captured[0]["partition"],
        captured[0]["max_iterations"],
        captured[0]["outlet_pressure"],
    ) == (12, 80, 1.9)
    assert (
        captured[1]["partition"],
        captured[1]["max_iterations"],
        captured[1]["outlet_pressure"],
    ) == (4, 10, 2.0)

    runtime = services.container.component_runtime("turbine")
    observed = []

    class ReachedRunBoundary(Exception):
        pass

    def begin(context, **kwargs):
        observed.append(kwargs["metadata"])
        raise ReachedRunBoundary

    monkeypatch.setattr(simulate, "begin_component_run", begin)
    for payload in (
        TurbineSimulationInput(),
        TurbineSimulationInput(cores=4, maximum_iterations=10),
    ):
        with pytest.raises(ReachedRunBoundary):
            simulate._simulation_handler(payload, context, runtime, run_characteristic=False)
    assert (observed[0]["cores"], observed[0]["maximum_iterations"]) == (12, 80)
    assert (observed[1]["cores"], observed[1]["maximum_iterations"]) == (4, 10)
    pipeline = _pipeline_settings(replace(runtime, settings=settings), path.parent / "runs")
    assert (
        pipeline.solver_partitions,
        pipeline.minimum_iterations,
        pipeline.maximum_iterations,
    ) == (12, 15, 80)
    assert (
        _pipeline_settings(
            replace(runtime, settings=settings), path.parent / "runs", maximum_iterations=10
        ).minimum_iterations
        == 10
    )


def test_overall_boundaries_merge_with_saved_snapshot(settings_client, monkeypatch):
    from engine_agent.engineering.compressor import run_lifecycle
    from engine_agent.tooling.contracts import ToolSpec, TaskResult, TaskStatus

    client, services, _ = settings_client
    client.patch(
        "/api/config/runtime",
        json={"values": {"cfx_solve_partitions": 8, "cfx_max_iterations": 100}},
    )
    context = services.container.execution_context(
        session_id="settings",
        execution_id="inherited-settings",
        metadata={
            "settings": services.runtime_config.settings,
            "input_refs": {
                "overall_simulation_boundaries": {
                    "compressor": {"inlet_total_pressure_pa": 101325.0}
                }
            },
        },
    )

    class ProbeInput(BaseModel):
        pass

    def managed(runtime, spec, payload, context, **kwargs):
        with runtime.bind(context):
            return spec.handler(payload, context)

    def handler(payload, context):
        selected = current_compressor_runtime().settings
        return TaskResult(
            TaskStatus.SUCCESS,
            data={
                "cores": selected.cfx_solve_partitions,
                "iterations": selected.cfx_max_iterations,
                "inlet": selected.cfx_inlet_total_pressure_atm,
            },
        )

    monkeypatch.setattr(run_lifecycle, "invoke_managed_tool", managed)
    spec = ToolSpec("cfd_simulation_tool", "compressor", "simulation", ProbeInput, handler)
    result = run_lifecycle._runtime_bound_spec(
        spec, services.container.component_runtime("compressor")
    ).invoke({}, context)
    assert result.data == {"cores": 8, "iterations": 100, "inlet": 1.0}
