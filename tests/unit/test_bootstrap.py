from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from types import SimpleNamespace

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


def test_bootstrap_registers_all_implemented_components(tmp_path):
    container = _container(tmp_path)

    assert isinstance(container, ApplicationContainer)
    assert container.registry is container.tool_registry
    assert tuple(container.components) == (
        "compressor",
        "performance",
        "turbine",
        "combustion",
    )
    assert tuple(container.component_runtimes) == (
        "compressor",
        "performance",
        "turbine",
        "combustion",
    )
    assert tuple(spec.name for spec in container.registry.query(component="compressor")) == (
        TOOL_NAMES
    )
    assert container.component_runtime("compressor").settings is container.settings
    assert (
        container.component_runtime("turbine").viewer_launcher
        is container.component_runtime("compressor").viewer_launcher
    )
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
        "bind_tool_inputs",
        "write_versioned_scheme_csv",
        "resolve_design_version_csv",
        "resolve_published_cfd_source_identity",
        "resolve_cfd_performance",
        "read_design_version_params",
        "describe_design_version",
        "visualize_schemes_versioned",
        "visualize_schemes_from_csv",
        "render_b2b_contour",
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


def test_integrated_components_are_implemented_and_registered(tmp_path):
    from engine_agent.engineering.combustion.component import IMPLEMENTED as combustion
    from engine_agent.engineering.performance.component import IMPLEMENTED as performance
    from engine_agent.engineering.turbine.component import IMPLEMENTED as turbine

    container = _container(tmp_path)

    assert turbine is combustion is performance is True
    assert {"turbine", "combustion", "performance"} <= set(container.components)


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


def test_combustion_preview_disables_gmsh_signal_handler_in_worker_thread(
    tmp_path,
    monkeypatch,
):
    from engine_agent.engineering.combustion.geometry_preview import render_step_preview

    initialize_calls = []
    fake_gmsh = SimpleNamespace(
        initialize=lambda **kwargs: initialize_calls.append(kwargs),
        finalize=lambda: None,
        option=SimpleNamespace(setNumber=lambda *_args: None),
        model=SimpleNamespace(
            add=lambda *_args: None,
            occ=SimpleNamespace(importShapes=lambda *_args: [], synchronize=lambda: None),
        ),
    )
    monkeypatch.setitem(sys.modules, "gmsh", fake_gmsh)
    source = tmp_path / "combustor.STEP"
    source.write_bytes(b"STEP")

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            render_step_preview,
            source,
            tmp_path / "preview.png",
            tmp_path / "preview.json",
        )
        with pytest.raises(ValueError, match="no importable entities"):
            future.result()

    assert initialize_calls == [{"interruptible": False}]


def test_combustion_preview_remeshes_complete_surface_instead_of_dropping_faces(
    tmp_path,
    monkeypatch,
):
    import json

    from engine_agent.engineering.combustion.geometry_preview import render_step_preview

    mesh_generation = {"count": 0, "clear": 0}
    coordinates = [
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        1.0,
        1.0,
        0.0,
        0.0,
        1.0,
        0.0,
    ]

    def generate(_dimension):
        mesh_generation["count"] += 1

    def clear():
        mesh_generation["clear"] += 1

    def get_elements(_dimension):
        if mesh_generation["count"] == 1:
            connectivity = [1, 2, 3, 1, 3, 4, 1, 2, 4, 2, 3, 4]
        else:
            connectivity = [1, 2, 3, 1, 3, 4]
        return [2], [[]], [connectivity]

    fake_gmsh = SimpleNamespace(
        initialize=lambda **_kwargs: None,
        finalize=lambda: None,
        option=SimpleNamespace(setNumber=lambda *_args: None),
        model=SimpleNamespace(
            add=lambda *_args: None,
            getBoundingBox=lambda *_args: (0.0, 0.0, 0.0, 1.0, 1.0, 0.0),
            occ=SimpleNamespace(importShapes=lambda *_args: [(3, 1)], synchronize=lambda: None),
            mesh=SimpleNamespace(
                generate=generate,
                clear=clear,
                getNodes=lambda: ([1, 2, 3, 4], coordinates, []),
                getElements=get_elements,
                getElementProperties=lambda _element_type: (
                    "Triangle 3",
                    2,
                    1,
                    3,
                    [],
                    3,
                ),
            ),
        ),
    )
    monkeypatch.setitem(sys.modules, "gmsh", fake_gmsh)
    source = tmp_path / "combustor.STEP"
    source.write_bytes(b"STEP")
    scene_path = tmp_path / "preview.json"

    result = render_step_preview(
        source,
        tmp_path / "preview.png",
        scene_path,
        max_faces=2,
    )
    scene = json.loads(scene_path.read_text(encoding="utf-8"))

    assert mesh_generation == {"count": 2, "clear": 1}
    assert result["triangle_count"] == 2
    assert result["preview_triangle_count"] == 2
    assert scene["mesh"]["indices"] == [[0, 1, 2], [0, 2, 3]]


def test_turbine_structure_resolves_named_published_simulation_bundle(tmp_path):
    from engine_agent.engineering.turbine.component import _run_root
    from engine_agent.platform.paths import RuntimePaths

    paths = RuntimePaths(project_root=tmp_path, data_dir=tmp_path / "runtime")
    run_id = "r_0123456789abcdef"
    published = paths.run_dir(run_id, "result", "turbine_simulation")
    published.mkdir(parents=True)
    runtime = SimpleNamespace(runtime_paths=paths)

    assert _run_root(runtime, run_id) == published


def test_compressor_b2b_operation_falls_back_to_latest_saved_cfd_run(
    tmp_path,
    monkeypatch,
):
    from engine_agent.engineering import turbomachinery_postprocess as postprocess

    container = _container(tmp_path, "compressor-b2b-fallback")
    session_id = "compressor-b2b-fallback"
    turn_id = "turn-compressor-b2b-fallback"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    source = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-compressor-cfd-source",
        design_task_id="task_20260902_130000_compressor_source",
        scheme_index=1,
        design_version=2,
        kind="cfd",
        metadata={"component_id": "compressor", "analysis_type": "cfd"},
    )
    result_file = source.result_path(container.runtime_paths, "centrifugal_scheme1_v2.res")
    result_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.write_bytes(b"cfx-result")
    container.run_manager.register_existing(
        result_file,
        session_id=session_id,
        turn_id=turn_id,
        execution_id="exec-compressor-cfd-source",
        run_context=source,
        role="result",
        kind="cfd_file",
        retention="successful_result",
        status="ready",
    )
    container.run_manager.transition(source.run_id, "succeeded", stage="terminal")

    def fake_render(*, output_dir, result_file, request, **_kwargs):
        output_root = Path(output_dir)
        output_root.mkdir(parents=True, exist_ok=True)
        image = output_root / "compressor_static_temperature_95span.png"
        manifest = output_root / "b2b_manifest.json"
        image.write_bytes(b"png")
        manifest.write_text("{}", encoding="utf-8")
        return SimpleNamespace(
            source_result_name=Path(result_file).name,
            elapsed_seconds=0.1,
            images=(
                SimpleNamespace(
                    path=image,
                    span=request.spans[0],
                    label_zh="静温",
                ),
            ),
            manifest_path=manifest,
        )

    monkeypatch.setattr(postprocess, "render_b2b_contours", fake_render)
    monkeypatch.setattr(
        postprocess,
        "public_image_payloads",
        lambda images: [
            {
                "variable_key": "static_temperature",
                "label_zh": image.label_zh,
                "span": image.span,
            }
            for image in images
        ],
    )
    context = container.execution_context(
        session_id=session_id,
        turn_id=turn_id,
        task_id="exec-compressor-b2b-query",
    )

    result = container.invoke_component_operation(
        "compressor",
        "render_b2b_contour",
        context=context,
        task_id=None,
        scheme_index=1,
        version=1,
        variable_keys=["static_temperature"],
        spans=[0.95],
        source_text="我想看压气机95%叶高温度云图",
        source_run_id=source.run_id,
    )

    assert result["source_run_id"] == source.run_id
    assert result["solver_started"] is False
    assert result["scheme_index"] == 1
    assert result["version"] == 2
    assert result["images"][0]["image_path"].startswith("/api/artifacts/")


def test_turbine_reference_characteristic_creates_live_simulation_card_event(tmp_path, monkeypatch):
    from engine_agent.engineering.turbine.application import simulate

    def no_solver(**kwargs):
        pytest.fail("reference characteristic must not execute the solver")

    monkeypatch.setattr(simulate, "run_turbine_pipeline", no_solver)

    class Sink:
        def __init__(self):
            self.events = []

        def emit(self, event):
            self.events.append(dict(event))

    container = _container(tmp_path, "turbine-characteristic-events")
    session_id = "turbine-characteristic-events"
    turn_id = "turn-turbine-characteristic-events"
    container.session_registry.save(session_id)
    container.session_repository.begin_turn(session_id, turn_id, status="running")
    sink = Sink()
    context = container.execution_context(
        session_id=session_id,
        turn_id=turn_id,
        task_id="exec-turbine-characteristic-events",
        progress_sink=sink,
    )

    result = container.invoke_registered_tool(
        "turbine",
        "turbine_characteristic_line_tool",
        {"reference_map_only": True},
        context=context,
    )

    stages = [event.get("stage") for event in sink.events]
    assert result.status.value == "success"
    assert result.data["source_kind"] == "reference_map"
    assert result.data["solver_executed"] is False
    assert result.data["eligible_for_acceptance"] is False
    assert "simulation_start" in stages
    assert "characteristic_progress" in stages
    assert "simulation_complete" in stages
    assert stages.index("simulation_start") < stages.index("characteristic_progress")
    completed = next(event for event in sink.events if event.get("stage") == "simulation_complete")
    assert completed["component_id"] == "turbine"
    assert completed["analysis_type"] == "characteristic"
    assert completed["image_path"].startswith("/api/artifacts/")


def test_fluent_transcript_is_relocated_out_of_checkout_root(tmp_path):
    from engine_agent.engineering.combustion.fluent_runner import (
        _relocate_fluent_sidecars,
    )

    output = tmp_path / "runtime" / "combustion"
    output.mkdir(parents=True)
    transcript = tmp_path / "fluent-20260830-020828-12345.trn"
    cleanup = tmp_path / "cleanup-fluent-host-12345.bat"
    transcript.write_text("transcript", encoding="utf-8")
    cleanup.write_text("cleanup", encoding="utf-8")

    relocated = _relocate_fluent_sidecars(
        tmp_path,
        output,
        SimpleNamespace(pid=12345),
    )

    assert relocated == (output / transcript.name, output / cleanup.name)
    assert not transcript.exists()
    assert not cleanup.exists()
    assert (output / transcript.name).read_text(encoding="utf-8") == "transcript"


def test_combustion_candidate_sampling_is_unique_bounded_and_reproducible():
    from engine_agent.engineering.combustion.common import ValidationError
    from engine_agent.engineering.combustion.design import choose_geometry_ids

    first = choose_geometry_ids(5, seed=20260830)
    second = choose_geometry_ids(5, seed=20260830)

    assert first == second
    assert len(first) == 5
    assert len(set(first)) == 5
    assert all(item.startswith("scheme_") for item in first)
    with pytest.raises(ValidationError, match="1–10"):
        choose_geometry_ids(11, seed=1)


@pytest.mark.parametrize("outside_project", [False, True], ids=["inside-project", "external-data"])
def test_combustion_performance_probe_uses_surface_sensible_enthalpy(tmp_path, outside_project):
    from engine_agent.engineering.combustion.common import CaseSpec, PreparedCase
    from engine_agent.engineering.combustion.fluent_runner import (
        render_performance_probe_journal,
    )

    project_root = tmp_path / "project root"
    data_root = tmp_path / "external data" if outside_project else project_root
    output_dir = data_root / "runs" / "case_01"
    prepared = PreparedCase(
        spec=CaseSpec(
            case_id="case_01",
            geometry_id="scheme_01",
            mfr_a=0.17,
            mfr_f=0.0032,
            p0=183559.0,
            t_f=700.0,
            t_a=424.0,
            fuel_lhv=43_080_000.0,
            iterations=10,
            out="case_01",
        ),
        journal_text="main",
        output_dir=output_dir,
        journal_path=output_dir / "generated.jou",
        command=["fluent.exe", "3ddp", "-g", "-wait", "-t24", "-i", "generated.jou"],
    )

    journal = render_performance_probe_journal(prepared, project_root)

    assert '/file/set-tui-version "21.2"' in journal
    case_path = (output_dir / "case_01.cas.h5").resolve().as_posix()
    history_path = (output_dir / "performance_history.out").resolve().as_posix()
    assert f'/file/read-case-data "{case_path}"' in journal
    assert f'file-name "{history_path}" q q' in journal
    assert journal.count("surface-flowrate") == 3
    assert journal.count("field sensible-enthalpy") == 3
    assert "performance_history.out" in journal
    assert "/solve/iterate 0" in journal
    assert "SensibleHeatTransferRate" not in journal


def test_combustion_performance_history_exports_efficiency(tmp_path):
    from engine_agent.engineering.combustion.postprocess import (
        PERFORMANCE_METRIC_KEYS,
        parse_performance_history,
        parse_performance_report,
        render_performance_report,
    )

    history = tmp_path / "performance_history.out"
    columns = " ".join(f'"{name}"' for name in PERFORMANCE_METRIC_KEYS)
    history.write_text(
        f'"Iteration" {columns}\n' "42 0.17 0.0032 -0.1732 18500 3000 424 1066 -1000 -500 133000\n",
        encoding="utf-8",
    )

    parsed = parse_performance_history(
        history,
        operating_pressure_pa=183559.0,
        expected_final_iteration=42,
        fuel_lhv_j_kg=43_080_000.0,
    )

    assert parsed["errors"] == []
    assert parsed["final_iteration"] == 42
    assert parsed["values"]["total_pressure_air_in_pa"] == pytest.approx(202059.0)
    assert parsed["values"]["total_pressure_out_pa"] == pytest.approx(186559.0)
    expected_efficiency = (133000.0 - 1000.0 - 500.0) / (0.0032 * 43_080_000.0)
    assert parsed["records"][0]["combustion_efficiency_pct"] == pytest.approx(
        expected_efficiency * 100.0
    )

    report = tmp_path / "performance_report.out"
    report.write_text(render_performance_report(parsed["values"]), encoding="utf-8")
    round_trip = parse_performance_report(report)
    assert round_trip["errors"] == []
    assert round_trip["values"] == pytest.approx(parsed["values"])


def test_combustion_run_case_requires_successful_zero_iteration_probe(tmp_path):
    from engine_agent.engineering.combustion.common import CaseSpec, PreparedCase
    from engine_agent.engineering.combustion.fluent_runner import run_case

    output_dir = tmp_path / "runs" / "case_01"
    spec = CaseSpec(
        case_id="case_01",
        geometry_id="scheme_01",
        mfr_a=0.17,
        mfr_f=0.0032,
        p0=183559.0,
        t_f=700.0,
        t_a=424.0,
        fuel_lhv=43_080_000.0,
        iterations=10,
        out="case_01",
    )
    prepared = PreparedCase(
        spec=spec,
        journal_text="/solve/iterate 10\n",
        output_dir=output_dir,
        journal_path=output_dir / "generated.jou",
        command=["fluent.exe", "3ddp", "-g", "-wait", "-t24", "-i", "generated.jou"],
    )
    commands: list[list[str]] = []

    class FakeProcess:
        def __init__(self, pid: int):
            self.pid = pid
            self.stdout: list[bytes] = []

        @staticmethod
        def wait(timeout=None):
            del timeout
            return 0

        @staticmethod
        def poll():
            return 0

    def launch(command, **_kwargs):
        commands.append(list(command))
        if len(commands) == 1:
            for suffix in (".pdf", ".plt", ".cas.h5", ".dat.h5"):
                (output_dir / f"case_01{suffix}").write_bytes(b"result")
            (output_dir / "performance_report.out").write_text("legacy report", encoding="utf-8")
        else:
            (output_dir / "performance_history.out").write_text("probe result\n", encoding="utf-8")
        return FakeProcess(1000 + len(commands))

    result = run_case(
        prepared,
        root=tmp_path,
        popen_factory=launch,
        postprocess_func=lambda _path: {
            "performance": {"performance_status": "valid", "invalid_reasons": []}
        },
    )

    assert result.succeeded is True
    assert len(commands) == 2
    assert "performance_probe.jou" in commands[1][-1]
    assert "-t2" in commands[1]
    assert result.status["performance_probe_status"] == "succeeded"


def test_container_recovery_runs_once_per_build(tmp_path, monkeypatch):
    from engine_agent.agents.session import SqliteSessionRepository
    from engine_agent.platform.maintenance import StorageMaintenance

    interrupted = []
    reconciled = []
    monkeypatch.setattr(
        SqliteSessionRepository,
        "mark_running_interrupted",
        lambda self: interrupted.append(1),
    )
    monkeypatch.setattr(
        StorageMaintenance,
        "reconcile",
        lambda self: reconciled.append(1),
    )

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(
        settings,
        recover_runtime=True,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    container.close()

    assert interrupted == [1]
    assert reconciled == [1]


def test_web_factory_import_does_not_build_a_container():
    from engine_agent.web import factory

    # Phase 10：import web.factory 只定义 create_app，不在模块级创建容器或全局 app。
    assert callable(factory.create_app)
    assert not hasattr(factory, "app")


@pytest.mark.parametrize("host", ["127.0.0.1", "192.168.1.10"])
def test_web_main_builds_exactly_one_container(monkeypatch, host):
    from engine_agent import cli
    from engine_agent.composition import container as container_module
    from engine_agent.web import factory as factory_module

    built = []
    fake_settings = SimpleNamespace(
        web_host="127.0.0.1",
        web_port=5000,
        web_debug=False,
    )

    class FakeApp:
        def __init__(self) -> None:
            self.run_kwargs = None
            self.config = {"TRUSTED_HOSTS": ["localhost", "127.0.0.1"]}

        def run(self, **kwargs) -> None:
            self.run_kwargs = kwargs

    fake_app = FakeApp()
    fake_app.extensions = {
        "engine_agent.web_services": SimpleNamespace(close=lambda: built.append("closed"))
    }

    def fake_create_container(*, recover_runtime=True, **kwargs):
        built.append(recover_runtime)
        return SimpleNamespace(settings=fake_settings, close=lambda: built.append("closed"))

    monkeypatch.setattr(
        container_module,
        "create_application_container",
        fake_create_container,
    )
    monkeypatch.setattr(factory_module, "create_app", lambda **kwargs: fake_app)

    assert cli.web_main(["--host", host, "--port", "5001"]) == 0

    assert built == [True, "closed"]
    assert fake_app.run_kwargs is not None
    assert fake_app.run_kwargs["host"] == host
    assert host in fake_app.config["TRUSTED_HOSTS"]
    assert fake_app.run_kwargs["port"] == 5001
    assert fake_app.run_kwargs["debug"] is False
    assert fake_app.run_kwargs["use_reloader"] is False
    assert fake_app.run_kwargs["threaded"] is True
