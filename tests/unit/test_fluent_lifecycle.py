"""Fluent 静默/不退出/probe/停止均通过正式 runner 有界结束。"""

import io
import subprocess
from threading import Event

import pytest

from engine_agent.engineering.combustion.common import CaseSpec, PreparedCase
from engine_agent.engineering.combustion import fluent_runner


class SilentOutput:
    def __init__(self):
        self.reading = Event()
        self.closed = Event()

    def __iter__(self):
        self.reading.set()
        assert self.closed.wait(3), "stream reader was not released"
        return iter(())


class FakeProcess:
    def __init__(self, stdout, returncode=None):
        self.stdout = stdout
        self.returncode = returncode
        self.pid = None
        self.terminations = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("fake-fluent", timeout)
        return self.returncode

    def terminate(self):
        self.terminations += 1
        self.returncode = -15
        if isinstance(self.stdout, SilentOutput):
            self.stdout.closed.set()

    kill = terminate


def terminate(process):
    process.terminate()
    process.wait(timeout=1)


@pytest.mark.parametrize("silent", [True, False])
def test_output_and_process_wait_share_a_deadline(silent):
    process = FakeProcess(SilentOutput() if silent else [b"still running\n"])
    with pytest.raises(TimeoutError):
        fluent_runner.stream_process_output(
            process, io.StringIO(), io.StringIO(), timeout_seconds=0.05, terminator=terminate
        )
    assert process.poll() is not None
    assert process.terminations == 1


def prepared_case(tmp_path):
    output = tmp_path / "run" / "case"
    spec = CaseSpec(
        case_id="case",
        geometry_id="scheme_01",
        mfr_a=0.17,
        mfr_f=0.0032,
        p0=183559.0,
        t_f=700.0,
        t_a=424.0,
        fuel_lhv=43_080_000.0,
        iterations=10,
        out="case",
    )
    return PreparedCase(spec, "journal", output, output / "run.jou", ["fluent.exe", "-t2"])


def test_probe_has_its_own_deadline_and_keeps_diagnostics(tmp_path, monkeypatch):
    processes = []

    def launch(*args, **kwargs):
        process = FakeProcess([], 0) if not processes else FakeProcess(SilentOutput())
        processes.append(process)
        return process

    monkeypatch.setattr(fluent_runner, "check_artifacts", lambda *a, **k: (True, {}))
    monkeypatch.setattr(fluent_runner, "render_performance_probe_journal", lambda *a: "probe")
    result = fluent_runner.run_case(
        prepared_case(tmp_path),
        root=tmp_path,
        popen_factory=launch,
        terminator=terminate,
        console=io.StringIO(),
        probe_timeout_seconds=0.05,
    )
    assert result.succeeded is False
    assert result.status["timed_out"] is True
    assert len(processes) == 2
    assert processes[1].terminations == 1
    assert (tmp_path / "run/case/status.json").is_file()


@pytest.mark.parametrize("after_main", [False, True])
def test_cancel_before_launch_and_between_main_and_probe(tmp_path, monkeypatch, after_main):
    from engine_agent.engineering.combustion.adapters.outbound.process import FluentStopped

    processes = []

    def cancel():
        if not after_main or processes:
            raise FluentStopped("stopped")

    def launch(*args, **kwargs):
        process = FakeProcess([], 0)
        processes.append(process)
        return process

    result = fluent_runner.run_case(
        prepared_case(tmp_path),
        root=tmp_path,
        popen_factory=launch,
        check_cancelled=cancel,
        terminator=terminate,
    )
    assert result.succeeded is False
    assert result.status["execution_status"] == "stopped"
    assert len(processes) == int(after_main)


def test_stop_remains_visible_between_processes_and_unregisters_once(
    isolated_container, monkeypatch
):
    from engine_agent.engineering.combustion.adapters.outbound import process as adapter

    runtime = isolated_container.component_runtime("combustion")
    scope = adapter.FluentProcessScope(runtime, "r_1111111111111111", lambda: None)
    removed = []
    original = type(runtime).unregister_process

    def unregister(self, run_id):
        removed.append(run_id)
        original(self, run_id)

    monkeypatch.setattr(type(runtime), "unregister_process", unregister)
    assert adapter.stop_fluent(runtime, scope.run_id)
    with pytest.raises(adapter.FluentStopped):
        scope.launch(["fluent.exe"])
    scope.close()
    assert removed == [scope.run_id]
    assert runtime._processes == runtime._stop_events == {}


def test_fluent_timeout_settings_are_independent_of_short_commands(tmp_path):
    from engine_agent.platform.settings import Settings

    settings = Settings.from_env({}, project_root=tmp_path)
    assert settings.fluent_solve_timeout_seconds == 14400
    assert settings.fluent_probe_timeout_seconds == 300
    changed = Settings.from_env(
        {
            "ENGINE_AGENT_FLUENT_SOLVE_TIMEOUT_SECONDS": "7200",
            "ENGINE_AGENT_FLUENT_PROBE_TIMEOUT_SECONDS": "90",
        },
        project_root=tmp_path,
    )
    assert changed.command_timeout_seconds == 300
    assert changed.canonical_environment()["ENGINE_AGENT_FLUENT_PROBE_TIMEOUT_SECONDS"] == "90.0"


def test_formal_combustion_entry_stops_before_preparation_and_releases_registration(
    isolated_container, monkeypatch
):
    from engine_agent.engineering.combustion.adapters.outbound.process import (
        FluentProcessScope,
        FluentStopped,
    )

    def cancelled(self):
        raise FluentStopped("stop before launch")

    monkeypatch.setattr(FluentProcessScope, "check_cancelled", cancelled)
    container = isolated_container
    container.session_registry.save("fluent-stop")
    container.session_repository.begin_turn("fluent-stop", "fluent-turn", status="running")
    task = container.invoke_registered_tool(
        "combustion",
        "combustion_simulation_tool",
        {"geometry_id": "scheme_01"},
        context=container.execution_context(
            session_id="fluent-stop", turn_id="fluent-turn", execution_id="fluent-exec"
        ),
    )
    assert task.status.value == "stopped"
    assert container.session_repository.get_run(task.data["run_id"])["status"] == "cancelled"
    runtime = container.component_runtime("combustion")
    assert runtime._processes == runtime._stop_events == {}


def test_log_write_failure_terminates_process():
    class BrokenLog(io.StringIO):
        def write(self, text):
            raise OSError("log full")

    process = FakeProcess([b"one line\n"])
    with pytest.raises(OSError, match="log full"):
        fluent_runner.stream_process_output(
            process, BrokenLog(), io.StringIO(), timeout_seconds=1, terminator=terminate
        )
    assert process.terminations == 1


@pytest.mark.parametrize("performance_status", ["valid", "invalid", "partial", "not_reported"])
def test_completed_fluent_process_requires_valid_performance(
    tmp_path, monkeypatch, performance_status
):
    monkeypatch.setattr(
        fluent_runner,
        "check_artifacts",
        lambda *a, **k: (True, {fluent_runner.PERFORMANCE_HISTORY_NAME: {"ok": True}}),
    )
    monkeypatch.setattr(fluent_runner, "render_performance_probe_journal", lambda *a: "probe")
    result = fluent_runner.run_case(
        prepared_case(tmp_path),
        root=tmp_path,
        popen_factory=lambda *a, **k: FakeProcess([], 0),
        console=io.StringIO(),
        postprocess_func=lambda path: {
            "performance_status": performance_status,
            "invalid_reasons": [] if performance_status == "valid" else ["invalid_performance"],
        },
    )
    assert result.succeeded is (performance_status == "valid")
    assert result.status["performance_status"] == performance_status
    if not result.succeeded:
        assert "invalid_performance" in result.status["failure_reason"]
