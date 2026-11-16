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
    for prefix, count, steps in (
        ("overall_design", "candidate_count", "sampling_steps"),
        ("design", "top_k", "timesteps"),
        ("turbine_design", "candidate_count", "sampling_steps"),
    ):
        assert [response.json["values"][f"{prefix}_{name}"] for name in (count, "batch_size", steps)] == [1, 50, 100]
    assert not {"overall_design_seed", "turbine_design_seed", "overall_design_top_k", "cfx_turbulence_model"} & response.json["values"].keys()

    changes = {"cfx_solve_partitions": 16, "cfx_max_iterations": 100}
    saved = client.patch("/api/config/runtime", json={"values": changes})
    assert saved.status_code == 200 and saved.json["success"] is True
    assert services.runtime_config.workflow is workflow
    assert services.runtime_config.initialized is False
    assert services.state.sessions["kept"]["state"]["message"] == "kept"
    content = path.read_bytes().decode("utf-8")
    assert "OPENAI_API_KEY='file-secret' # keep\r\n" in content
    assert "ENGINE_AGENT_CFX_SOLVE_PARTITIONS='16'  # MPI cores\r\n" in content
    assert 'ENGINE_AGENT_CFX_TURBULENCE_MODEL="k epsilon" # model\r\n' in content
    assert "UNRELATED_SETTING=unchanged\r\n" in content
    restarted = Settings.from_env(dotenv_values(path), project_root=path.parent)
    assert restarted.cfx_solve_partitions == 16 and restarted.cfx_max_iterations == 100
    assert restarted.cfx_turbulence_model == "k epsilon"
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
        {"cfx_inlet_total_pressure_atm": 1.2},
        {"fluent_solve_timeout_seconds": float("nan")},
        {"fluent_solve_cores": 0},
        {"overall_design_sampling_steps": 10001},
        {"turbine_design_seed": -1},
        {"turbine_design_seed": 42},
        {"overall_design_seed": 123},
        {"overall_design_top_k": 5},
        {"cfx_turbulence_model": "SST"},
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
    ) == (12, 80, settings.cfx_outlet_pressure_atm)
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


def test_new_defaults_persist_and_reach_tool_boundaries(settings_client, monkeypatch):
    from engine_agent.engineering.performance.application import overall_design
    from engine_agent.engineering.performance.adapters.inbound.tool_specs import OverallDesignInput
    from engine_agent.engineering.turbine.application import design
    from engine_agent.engineering.turbine.adapters.inbound.tool_specs import TurbineDesignInput
    from engine_agent.engineering.combustion.application import simulate
    from engine_agent.engineering.combustion.adapters.inbound.tool_specs import CombustionSimulationInput

    client, services, path = settings_client
    changes = {
        "overall_design_candidate_count": 7,
        "overall_design_batch_size": 36, "overall_design_sampling_steps": 48,
        "turbine_design_candidate_count": 4,
        "turbine_design_batch_size": 32, "turbine_design_sampling_steps": 64,
        "fluent_solve_cores": 8,
        "fluent_iterations": 60, "fluent_solve_timeout_seconds": 1800.5,
    }
    result = client.patch("/api/config/runtime", json={"values": changes})
    assert result.status_code == 200
    restarted = Settings.from_env(dotenv_values(path), project_root=path.parent)
    for name, value in changes.items():
        assert getattr(restarted, name) == value
    context = services.container.execution_context(
        session_id="settings", execution_id="new-defaults",
        metadata={"settings": services.runtime_config.settings},
    )
    class ReachedRunBoundary(Exception):
        pass

    # 在创建工程运行前截取已解析的输入，不加载模型、不启动求解器。
    import inspect
    captured = []
    def begin(*args, **kwargs):
        captured.append(inspect.currentframe().f_back.f_locals["payload"])
        raise ReachedRunBoundary

    cases = [
        (overall_design, "performance", OverallDesignInput, "_design_handler",
         {"candidate_count": 7, "batch_size": 36, "sampling_steps": 48, "top_k": 1}),
        (design, "turbine", TurbineDesignInput, "_design_handler",
         {"candidate_count": 4, "batch_size": 32, "sampling_steps": 64}),
        (simulate, "combustion", CombustionSimulationInput, "_simulation_handler",
         {"cores": 8, "iterations": 60}),
    ]
    for module, component, model, handler, expected in cases:
        monkeypatch.setattr(module, "begin_component_run", begin)
        required = {"geometry_id": "scheme_01"} if component == "combustion" else {}
        overrides_list = [{}, {key: 2 for key in expected}]
        if component != "combustion":
            seeds = iter((123, 456))
            monkeypatch.setattr(module.secrets, "randbits", lambda bits: next(seeds))
            overrides_list = [{}, {}, {**overrides_list[1], "seed": 0}]
        for index, overrides in enumerate(overrides_list):
            with pytest.raises(ReachedRunBoundary):
                getattr(module, handler)(model(**required, **overrides), context,
                                         services.container.component_runtime(component))
            for key, value in (overrides or expected).items():
                assert getattr(captured[-1], key) == value
            if component != "combustion" and not overrides:
                assert captured[-1].seed == (123, 456)[index]


def test_overall_stage_uses_configured_defaults_and_preserves_overrides(tmp_path):
    from engine_agent.engineering.performance.application.stage_executor import PerformanceStageInputResolver
    from engine_agent.application.workflows.context import ExecutionScopeSnapshot, StageContextSnapshot
    from engine_agent.core.workflow.model import Action, ComponentId, StageSpec

    settings = replace(Settings.from_env({}, project_root=tmp_path),
                       overall_design_candidate_count=8, overall_design_top_k=3,
                       overall_design_batch_size=40, overall_design_sampling_steps=50)
    resolver = PerformanceStageInputResolver(settings)
    context = StageContextSnapshot(ExecutionScopeSnapshot("s", "t", "e"))
    stage = StageSpec("performance.design", ComponentId.PERFORMANCE, Action.DESIGN, "test",
                      parameters={"generation_sequence": 2, "batch_size": 99})
    payload = resolver.resolve(stage, context)
    assert {key: payload[key] for key in (
        "candidate_count", "top_k", "batch_size", "sampling_steps"
    )} == {"candidate_count": 8, "top_k": 3, "batch_size": 99, "sampling_steps": 50}
    assert "seed" not in payload
