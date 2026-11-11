from __future__ import annotations

import platform
import threading
from pathlib import Path

import pytest

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.cfd import step_solve
from engine_agent.engineering.compressor.cfd.control import SimulationController
from engine_agent.platform import CommandResult, Settings
from engine_agent.web import cfd_monitor_support as monitor_module


class _RecordingSink:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emit(self, event) -> None:
        self.events.append(dict(event))


def _container(tmp_path, *, monitor_launcher):
    settings = Settings.from_env(
        {
            "ENGINE_AGENT_DATA_DIR": "runtime",
            "ENGINE_AGENT_CFD_MONITOR_PUBLIC_BASE_URL": ("https://monitor.example.test/view"),
        },
        project_root=tmp_path,
        warn_legacy=False,
    )
    return create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=monitor_launcher,
    )


def test_monitor_directory_scope_defaults_to_initial_root(tmp_path):
    base = tmp_path / "solve"
    child = base / "case"
    outside = tmp_path / "outside"
    child.mkdir(parents=True)
    outside.mkdir()

    roots = monitor_module.normalise_monitor_roots(str(base))

    assert roots == (str(base.resolve()),)
    assert monitor_module.resolve_monitor_directory(str(child), roots) == str(child.resolve())
    with pytest.raises(ValueError, match="outside"):
        monitor_module.resolve_monitor_directory(str(outside), roots)


@pytest.mark.parametrize("case_name", ["..", ".", "../secret", r"..\secret", ""])
def test_monitor_rejects_unsafe_case_names(case_name):
    with pytest.raises(ValueError):
        monitor_module.validate_case_name(case_name)


def test_run_cfd_solve_reports_actual_monitor_port_and_cleans_handles(monkeypatch, tmp_path):
    task_timestamp = "20260711_120000"
    scheme_index = 3
    def_path = tmp_path / "input.def"
    def_path.write_text("definition", encoding="utf-8")
    monitor_stopped = threading.Event()

    def fake_monitor_launcher(
        base_dir,
        port,
        *,
        session_id,
        scheme_index,
        ready_callback,
        stop_event,
        open_browser,
    ):
        assert Path(base_dir).name == "solve"
        assert port == 5001
        assert session_id == "monitor-success"
        assert scheme_index == 3
        assert open_browser is False
        ready_callback(
            {
                "host": "127.0.0.1",
                "port": 54321,
                "url": "http://127.0.0.1:54321",
            }
        )
        assert stop_event.wait(timeout=2.0)
        monitor_stopped.set()

    class FakeRunningCommand:
        running = False
        timed_out = False

        def result(self):
            return CommandResult(
                argv=("cfx5solve",),
                returncode=0,
                stdout="",
                stderr="",
                duration_seconds=0.0,
            )

    def fake_start_solve_case(
        self,
        executable,
        definition_file,
        *,
        output_directory,
        fullname,
        **_kwargs,
    ):
        del self, executable
        private_definition = Path(definition_file)
        assert private_definition == Path(output_directory) / def_path.name
        assert private_definition != def_path
        assert private_definition.read_bytes() == def_path.read_bytes()
        (Path(output_directory) / f"{fullname}.res").write_text("result", encoding="utf-8")
        return FakeRunningCommand()

    configured_performance = {}
    original_configure_performance = step_solve.CfxPipelineMonitor.configure_performance

    def recording_configure_performance(self, case_id, **kwargs):
        configured_performance.update(kwargs)
        return original_configure_performance(self, case_id, **kwargs)

    container = _container(tmp_path, monitor_launcher=fake_monitor_launcher)
    runtime = container.component_runtime("compressor")
    solve_dir = Path(runtime.paths.cfd.get_solve_dir(task_timestamp))
    sink = _RecordingSink()
    context = container.execution_context(
        session_id="monitor-success",
        task_id="task_20260720_120000",
        progress_sink=sink,
    )
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(step_solve.CfxRunner, "start_solve_case", fake_start_solve_case)
    monkeypatch.setattr(
        step_solve.CfxPipelineMonitor,
        "configure_performance",
        recording_configure_performance,
    )

    result = step_solve.run_cfd_solve(
        str(def_path),
        scheme_index=scheme_index,
        task_timestamp=task_timestamp,
        enable_web_monitor=True,
        web_port=5001,
        runtime=runtime,
        context=context,
    )

    assert solve_dir.is_dir()
    assert result["status"] == "success"
    assert Path(result["def_path"]) == solve_dir / def_path.name
    assert def_path.read_text(encoding="utf-8") == "definition"
    assert result["web_monitor_url"] == "https://monitor.example.test:54321/view"
    solve_start = next(
        event for event in sink.events if event.get("stage") == "simulation_solve_start"
    )
    assert solve_start["web_monitor_port"] == 54321
    assert solve_start["web_monitor_url"] == result["web_monitor_url"]
    solve_end = next(event for event in sink.events if event.get("stage") == "simulation_solve_end")
    assert solve_end["scheme_index"] == scheme_index
    assert solve_end["solve_status"] == "success"
    assert configured_performance["live_source"] == (solve_dir / f"{def_path.stem}.dir" / "mon")
    assert monitor_stopped.is_set()
    assert runtime.simulation_controller.directory("monitor-success", scheme_index) is None
    assert runtime.simulation_controller.request_stop("monitor-success", scheme_index) == 0


def test_run_cfd_solve_cleans_stop_event_on_early_error(monkeypatch, tmp_path):
    task_timestamp = "20260711_120001"
    scheme_index = 4
    container = _container(
        tmp_path,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    sink = _RecordingSink()
    context = container.execution_context(
        session_id="monitor-error",
        task_id="task_20260720_120001",
        progress_sink=sink,
    )
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    result = step_solve.run_cfd_solve(
        str(tmp_path / "missing.def"),
        scheme_index=scheme_index,
        task_timestamp=task_timestamp,
        enable_web_monitor=False,
        runtime=runtime,
        context=context,
    )

    assert result["status"] == "error"
    assert str(tmp_path / "missing.def") in result["message"]
    solve_end = next(event for event in sink.events if event.get("stage") == "simulation_solve_end")
    assert solve_end["scheme_index"] == scheme_index
    assert solve_end["solve_status"] == "error"
    assert result["message"] in solve_end["message"]
    assert runtime.simulation_controller.directory("monitor-error", scheme_index) is None
    assert runtime.simulation_controller.request_stop("monitor-error", scheme_index) == 0


@pytest.mark.parametrize("scheme_index", [0, -1, 10000, True, "1"])
def test_request_solve_stop_rejects_invalid_scheme(scheme_index):
    with pytest.raises(ValueError):
        SimulationController().request_stop("session", scheme_index)
