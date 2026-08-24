from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import threading
import time

import numpy as np
import pandas as pd
import pytest

from engine_agent.engineering.compressor.cfd import performance_monitor
from engine_agent.engineering.compressor.cfd import performance_sampling
from engine_agent.engineering.compressor.cfd.performance_monitor import (
    PerformanceSnapshotInvalid,
    export_monitor_snapshot,
    generate_performance_png,
    load_monitor_snapshot,
    resolve_cfx_mondata_path,
    select_monitor_variables,
    snapshot_to_payload,
    source_option,
)
from engine_agent.engineering.compressor.cfd.performance_sampling import (
    PerformanceSamplingService,
)
from engine_agent.engineering.compressor.cfd.monitoring import (
    CfxPipelineMonitor,
    MonitorGroupKey,
)
from engine_agent.platform import bounded_process
from engine_agent.platform.process import CommandSpec


def _frame(rows: int = 3) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Iteration": np.arange(1, rows + 1, dtype=float),
            "USER POINT,Mass Flow [kg s^-1]": np.linspace(14.0, 15.0, rows),
            "EFFICIENCY,Stage [-]": np.linspace(0.82, 0.86, rows),
        }
    )


def test_resolve_mondata_uses_explicit_then_solver_directory(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit.exe"
    explicit.write_bytes(b"")
    solver_dir = tmp_path / "solver"
    solver_dir.mkdir()
    solve = solver_dir / "cfx5solve.exe"
    solve.write_bytes(b"")
    sibling = solver_dir / "cfx5mondata.exe"
    sibling.write_bytes(b"")

    assert resolve_cfx_mondata_path(explicit) == explicit.resolve()
    assert (
        resolve_cfx_mondata_path(
            solve_executable=solve,
            environ={"PATH": ""},
        )
        == sibling.resolve()
    )


def test_source_options_and_native_variable_selection_are_strict() -> None:
    assert source_option("case.dir") == "-dir"
    assert source_option("case.res") == "-res"
    assert source_option("case.mon") == "-mon"
    assert source_option(Path("case.dir") / "mon") == "-mon"
    available = [
        "USER POINT,Mass Flow",
        "Efficiency,Stage",
        "Pressure",
        "user point,Pressure Ratio",
    ]

    assert select_monitor_variables(available) == [
        "USER POINT,Mass Flow",
        "Efficiency,Stage",
        "user point,Pressure Ratio",
    ]
    assert select_monitor_variables(available, ["efficiency,stage"]) == ["Efficiency,Stage"]
    with pytest.raises(performance_monitor.PerformanceSourceNotReady):
        select_monitor_variables(["Pressure"])


def test_mondata_command_uses_argument_array_c_locale_and_timeout(
    tmp_path: Path,
) -> None:
    captured: dict = {}

    class FakeRunner:
        def run(self, spec):
            captured["spec"] = spec
            arguments = list(spec.argv)
            output = Path(arguments[arguments.index("-out") + 1])
            captured["output_preexisted"] = output.exists()
            output.write_text(
                "USER POINT,Mass Flow\nEFFICIENCY,Stage\n",
                encoding="utf-8",
            )
            return SimpleNamespace(
                returncode=0,
                stdout="",
                stderr="",
                timed_out=False,
                launch_error=None,
            )

    executable = tmp_path / "Program Files" / "cfx5mondata.exe"
    source = tmp_path / "case with spaces.dir"
    variables = performance_monitor.discover_available_variables(
        executable,
        source,
        timeout_seconds=12.5,
        environ={"PATH": "solver-bin", "LANG": "zh_CN"},
        command_runner=FakeRunner(),
    )

    spec = captured["spec"]
    assert list(spec.argv) == [
        str(executable),
        "-dir",
        str(source),
        "-showvars",
        "-out",
        str(Path(spec.argv[-1])),
    ]
    assert spec.timeout == pytest.approx(12.5)
    assert spec.env["LANG"] == "C"
    assert spec.env["LC_ALL"] == "C"
    assert spec.capture_output is False
    assert captured["output_preexisted"] is False
    assert Path(spec.argv[-1]).name == "variables.txt"
    assert variables == ["USER POINT,Mass Flow", "EFFICIENCY,Stage"]


def test_mondata_runner_uses_devnull_and_regular_diagnostic_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict = {}

    class CompletedProcess:
        pid = 12345

        def poll(self):
            return 0

        def wait(self, timeout=None):
            captured["wait_timeout"] = timeout
            return 0

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return CompletedProcess()

    monkeypatch.setattr(bounded_process.subprocess, "Popen", fake_popen)
    runner = performance_monitor.MondataCommandRunner(base_env={"PATH": "solver-bin"})
    result = runner.run(
        CommandSpec(
            ["cfx5mondata.exe", "-mon", "case.mon", "-showvars"],
            timeout=1.0,
            capture_output=False,
        )
    )

    kwargs = captured["kwargs"]
    assert result.succeeded
    assert captured["argv"] == (
        "cfx5mondata.exe",
        "-mon",
        "case.mon",
        "-showvars",
    )
    assert kwargs["shell"] is False
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is not subprocess.PIPE
    assert kwargs["stderr"] is not subprocess.PIPE
    assert hasattr(kwargs["stdout"], "write")
    assert hasattr(kwargs["stderr"], "write")
    if os.name == "nt":
        assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW


def test_mondata_runner_serializes_independent_instances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_lock = threading.Lock()
    active = 0
    maximum_active = 0

    class SlowProcess:
        pid = 12345

        def poll(self):
            return None

        def wait(self, timeout=None):
            nonlocal active, maximum_active
            with state_lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.1)
            with state_lock:
                active -= 1
            return 0

    monkeypatch.setattr(
        bounded_process.subprocess,
        "Popen",
        lambda *_args, **_kwargs: SlowProcess(),
    )
    runners = [
        performance_monitor.MondataCommandRunner(),
        performance_monitor.MondataCommandRunner(),
    ]
    results: list = []

    def execute(runner):
        results.append(
            runner.run(
                CommandSpec(
                    ["cfx5mondata.exe", "-showvars"],
                    timeout=1.0,
                    capture_output=False,
                )
            )
        )

    threads = [threading.Thread(target=execute, args=(runner,)) for runner in runners]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2.0)

    assert all(not thread.is_alive() for thread in threads)
    assert len(results) == 2
    assert all(result.succeeded for result in results)
    assert maximum_active == 1


def test_mondata_lock_wait_counts_against_command_timeout() -> None:
    runner = performance_monitor.MondataCommandRunner()
    acquired = performance_monitor._MONDATA_COMMAND_LOCK.acquire(timeout=1.0)
    assert acquired
    try:
        started_at = time.monotonic()
        with pytest.raises(
            performance_monitor.PerformanceSourceNotReady,
            match="正由其他工况使用",
        ):
            performance_monitor._run_mondata(
                "cfx5mondata.exe",
                ["-showvars"],
                timeout_seconds=0.05,
                command_runner=runner,
            )
        assert time.monotonic() - started_at < 0.5
    finally:
        performance_monitor._MONDATA_COMMAND_LOCK.release()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process-tree contract")
def test_mondata_runner_timeout_kills_launcher_and_child_tree(tmp_path: Path) -> None:
    pid_file = tmp_path / "processes.txt"
    parent_script = (
        "import os, pathlib, subprocess, sys, time; "
        "child = subprocess.Popen("
        "[sys.executable, '-c', 'import time; time.sleep(300)']); "
        "pathlib.Path(sys.argv[1]).write_text("
        "f'{os.getpid()}\\n{child.pid}\\n', encoding='utf-8'); "
        "time.sleep(300)"
    )
    runner = performance_monitor.MondataCommandRunner()
    pids: list[int] = []

    try:
        started_at = time.monotonic()
        result = runner.run(
            CommandSpec(
                [sys.executable, "-c", parent_script, str(pid_file)],
                timeout=0.5,
                capture_output=False,
            )
        )
        duration = time.monotonic() - started_at

        assert result.timed_out
        assert result.terminated
        assert duration < 5.0
        assert pid_file.is_file()
        pids = [int(value) for value in pid_file.read_text(encoding="utf-8").splitlines()]
        assert len(pids) == 2

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            handles = [ctypes.windll.kernel32.OpenProcess(0x1000, False, pid) for pid in pids]
            for handle in handles:
                if handle:
                    ctypes.windll.kernel32.CloseHandle(handle)
            if not any(handles):
                break
            time.sleep(0.05)
        assert not any(handles), f"mondata process tree survived timeout: {pids}"
    finally:
        for pid in pids:
            subprocess.run(
                ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                check=False,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def test_export_validates_and_atomically_publishes_csv(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    observed: list[str] = []

    def fake_run(_executable, arguments, **_kwargs):
        observed.extend(arguments)
        output = Path(arguments[arguments.index("-out") + 1])
        output.write_text(
            "Iteration,USER POINT,Mass Flow [kg s^-1]\n" "1,14.0,15.0\n",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    # Use a quoted monitor name containing a comma through CSV quoting.
    def valid_run(_executable, arguments, **_kwargs):
        observed.extend(arguments)
        output = Path(arguments[arguments.index("-out") + 1])
        assert not output.exists()
        assert output.name.startswith(".history.")
        assert output.name.endswith(".tmp.csv")
        output.write_text(
            'Iteration,"USER POINT,Mass Flow [kg s^-1]"\n1,14.0\n2,14.5\n',
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(performance_monitor, "_run_mondata", valid_run)
    target = tmp_path / "history.csv"
    frame = export_monitor_snapshot(
        tmp_path / "cfx5mondata.exe",
        tmp_path / "case.dir",
        ["USER POINT,Mass Flow"],
        target,
    )

    assert target.is_file()
    assert frame.iloc[-1, 1] == pytest.approx(14.5)
    assert observed[:2] == ["-dir", str(tmp_path / "case.dir")]
    assert "-nocoeffloops" in observed
    assert observed[observed.index("-varlist") + 1] == "USER POINT,Mass Flow"


def test_invalid_temporary_csv_preserves_last_valid_history(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "history.csv"
    target.write_text("Iteration,Value\n1,2\n", encoding="utf-8")

    def invalid_run(_executable, arguments, **_kwargs):
        output = Path(arguments[arguments.index("-out") + 1])
        output.write_text("Iteration,Value\n1\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(performance_monitor, "_run_mondata", invalid_run)
    with pytest.raises(PerformanceSnapshotInvalid):
        export_monitor_snapshot(
            tmp_path / "cfx5mondata.exe",
            tmp_path / "case.dir",
            ["USER POINT,Mass Flow"],
            target,
        )

    assert target.read_text(encoding="utf-8") == "Iteration,Value\n1,2\n"


def test_payload_downsampling_keeps_first_last_and_full_latest() -> None:
    frame = _frame(2001)
    payload = snapshot_to_payload(
        frame,
        status="ready",
        max_points=1500,
    )

    assert payload["row_count"] == 2001
    assert payload["sampled_count"] == 1500
    assert payload["x"]["values"][0] == 1.0
    assert payload["x"]["values"][-1] == 2001.0
    assert payload["series"][0]["latest"] == pytest.approx(15.0)
    assert payload["latest"]["USER POINT,Mass Flow [kg s^-1]"] == pytest.approx(15.0)
    assert payload["series"][0]["unit"] == "kg s^-1"


def test_history_png_uses_headless_renderer(tmp_path: Path) -> None:
    target = generate_performance_png(_frame(), tmp_path / "history.png")

    assert target.read_bytes().startswith(b"\x89PNG")


def test_history_png_combines_mass_in_and_mass_out(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frame = pd.DataFrame(
        {
            "Iteration": [1.0, 2.0],
            "USER POINT,Mass_in [kg s^-1]": [14.0, 14.5],
            "USER POINT,Mass_out [kg s^-1]": [-13.9, -14.4],
            "USER POINT,PRE [-]": [1.2, 1.3],
        }
    )
    observed: dict[str, list[dict[str, object]]] = {}

    def capture_figure(figure, path, **_kwargs) -> None:
        observed["panels"] = [
            {
                "title": axes.get_title(),
                "labels": [line.get_label() for line in axes.lines],
                "ylabel": axes.get_ylabel(),
                "legend": axes.get_legend() is not None,
            }
            for axes in figure.axes
        ]
        Path(path).write_bytes(b"\x89PNG\r\n")

    monkeypatch.setattr(performance_monitor.Figure, "savefig", capture_figure)

    generate_performance_png(frame, tmp_path / "history.png")

    assert len(observed["panels"]) == 2
    mass_flow_panel = next(
        panel for panel in observed["panels"] if panel["title"] == "Mass_in / Mass_out"
    )
    assert mass_flow_panel == {
        "title": "Mass_in / Mass_out",
        "labels": ["Mass_in", "Mass_out"],
        "ylabel": "kg s^-1",
        "legend": True,
    }


def _wait_for_status(
    service: PerformanceSamplingService,
    case_id: str,
    expected: set[str],
    timeout: float = 2.0,
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = service.snapshot(case_id)
        if payload["status"] in expected:
            return payload
        time.sleep(0.01)
    return service.snapshot(case_id)


def test_sampling_service_realtime_final_and_close(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    live = tmp_path / "case.dir"
    live.mkdir()
    result = tmp_path / "case.res"
    result.write_bytes(b"result")
    calls: list[Path] = []

    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        lambda *_args, **_kwargs: ["USER POINT,Mass Flow", "EFFICIENCY,Stage"],
    )

    def fake_export(_exe, source, _variables, output, **_kwargs):
        calls.append(Path(source))
        frame = _frame()
        frame.to_csv(output, index=False)
        return frame

    def fake_png(_frame_value, output):
        Path(output).write_bytes(b"\x89PNG\r\n")
        return Path(output)

    monkeypatch.setattr(performance_sampling, "export_monitor_snapshot", fake_export)
    monkeypatch.setattr(performance_sampling, "generate_performance_png", fake_png)

    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
        interval_seconds=0.05,
        command_timeout_seconds=0.1,
    )
    service.register_case(
        "case-a",
        live_source=live,
        csv_path=tmp_path / "history.csv",
        png_path=tmp_path / "history.png",
    )
    service.start_case("case-a")
    ready = _wait_for_status(service, "case-a", {"ready"})
    assert ready["row_count"] == 3
    assert calls == [live]

    complete = service.finish_case(
        "case-a",
        final_sources=[result],
        timeout=1.0,
    )
    assert complete["status"] == "complete"
    assert calls[-1] == result
    assert set(service.artifact_paths("case-a")) == {"csv", "png"}
    service.close()
    assert service._thread is None or not service._thread.is_alive()


def test_multiple_cases_sample_only_the_active_case_on_one_worker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    first = tmp_path / "first.dir"
    second = tmp_path / "second.dir"
    first.mkdir()
    second.mkdir()
    calls: list[tuple[Path, str]] = []

    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        lambda *_args, **_kwargs: ["USER POINT,Mass Flow"],
    )

    def fake_export(_exe, source, _variables, output, **_kwargs):
        calls.append((Path(source), threading.current_thread().name))
        frame = _frame()
        frame.to_csv(output, index=False)
        return frame

    monkeypatch.setattr(performance_sampling, "export_monitor_snapshot", fake_export)
    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
        interval_seconds=60,
        command_timeout_seconds=0.1,
    )
    for case_id, source in (("first", first), ("second", second)):
        service.register_case(
            case_id,
            live_source=source,
            csv_path=tmp_path / f"{case_id}.csv",
            png_path=tmp_path / f"{case_id}.png",
        )

    service.start_case("first")
    assert _wait_for_status(service, "first", {"ready"})["status"] == "ready"
    service.start_case("second")
    assert _wait_for_status(service, "second", {"ready"})["status"] == "ready"

    assert [source for source, _thread in calls] == [first, second]
    assert {thread for _source, thread in calls} == {"CFXPerformanceSampling"}
    service.close()


def test_final_sampling_falls_back_from_result_to_live_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    live = tmp_path / "case.dir"
    live.mkdir()
    result = tmp_path / "case.res"
    result.write_bytes(b"result")
    calls: list[Path] = []

    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        lambda *_args, **_kwargs: ["USER POINT,Mass Flow"],
    )

    def fake_export(_exe, source, _variables, output, **_kwargs):
        selected = Path(source)
        calls.append(selected)
        if selected == result:
            raise performance_sampling.PerformanceSourceNotReady("synthetic result failure")
        frame = _frame()
        frame.to_csv(output, index=False)
        return frame

    monkeypatch.setattr(performance_sampling, "export_monitor_snapshot", fake_export)
    monkeypatch.setattr(
        performance_sampling,
        "generate_performance_png",
        lambda _frame_value, output: Path(output).write_bytes(b"\x89PNG") or Path(output),
    )
    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
        interval_seconds=60,
        command_timeout_seconds=0.1,
    )
    service.register_case(
        "fallback",
        live_source=live,
        csv_path=tmp_path / "history.csv",
        png_path=tmp_path / "history.png",
    )

    payload = service.finish_case(
        "fallback",
        final_sources=[result],
        timeout=1.0,
    )

    assert payload["status"] == "complete"
    assert calls == [result, live]
    service.close()


def test_failed_final_update_preserves_last_valid_payload_as_stale(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    live = tmp_path / "case.dir"
    live.mkdir()
    result = tmp_path / "case.res"
    result.write_bytes(b"result")
    fail_updates = False

    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        lambda *_args, **_kwargs: ["USER POINT,Mass Flow"],
    )

    def fake_export(_exe, _source, _variables, output, **_kwargs):
        if fail_updates:
            raise performance_sampling.PerformanceSourceNotReady("synthetic transient failure")
        frame = _frame()
        frame.to_csv(output, index=False)
        return frame

    monkeypatch.setattr(performance_sampling, "export_monitor_snapshot", fake_export)
    monkeypatch.setattr(
        performance_sampling,
        "generate_performance_png",
        lambda _frame_value, output: Path(output).write_bytes(b"\x89PNG") or Path(output),
    )
    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
        interval_seconds=60,
        command_timeout_seconds=0.1,
    )
    service.register_case(
        "stale",
        live_source=live,
        csv_path=tmp_path / "history.csv",
        png_path=tmp_path / "history.png",
    )
    service.start_case("stale")
    ready = _wait_for_status(service, "stale", {"ready"})
    fail_updates = True

    stale = service.finish_case(
        "stale",
        final_sources=[result],
        timeout=1.0,
    )

    assert stale["status"] == "stale"
    assert stale["row_count"] == ready["row_count"]
    assert stale["series"] == ready["series"]
    assert "synthetic transient failure" in stale["error"]
    service.close()


def test_realtime_variable_discovery_retries_until_available(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    live = tmp_path / "case.dir"
    live.mkdir()
    result = tmp_path / "case.res"
    result.write_bytes(b"result")
    variables_available = False
    discovery_calls = 0

    def fake_discover(*_args, **_kwargs):
        nonlocal discovery_calls
        discovery_calls += 1
        return ["USER POINT,Mass Flow"] if variables_available else ["Pressure"]

    def fake_export(_exe, _source, _variables, output, **_kwargs):
        frame = _frame()
        frame.to_csv(output, index=False)
        return frame

    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        fake_discover,
    )
    monkeypatch.setattr(performance_sampling, "export_monitor_snapshot", fake_export)
    monkeypatch.setattr(
        performance_sampling,
        "generate_performance_png",
        lambda _frame_value, output: Path(output).write_bytes(b"\x89PNG") or Path(output),
    )
    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
        interval_seconds=0.05,
        command_timeout_seconds=0.1,
    )
    service.register_case(
        "recover",
        live_source=live,
        csv_path=tmp_path / "history.csv",
        png_path=tmp_path / "history.png",
    )
    service.start_case("recover")
    deadline = time.monotonic() + 2
    waiting = service.snapshot("recover")
    while time.monotonic() < deadline:
        waiting = service.snapshot("recover")
        if discovery_calls >= 2 and waiting["status"] == "waiting":
            break
        time.sleep(0.01)
    assert discovery_calls >= 2
    assert waiting["status"] == "waiting"
    assert "尚未提供" in waiting["error"]

    variables_available = True
    ready = _wait_for_status(service, "recover", {"ready"})
    assert ready["status"] == "ready"
    assert ready["row_count"] == 3
    assert discovery_calls >= 3

    complete = service.finish_case(
        "recover",
        final_sources=[result],
        timeout=1.0,
    )

    assert complete["status"] == "complete"
    assert complete["row_count"] == 3
    service.close()


def test_realtime_sampling_recovers_after_mondata_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    live = tmp_path / "case.dir"
    live.mkdir()
    discovery_calls = 0

    def fake_discover(*_args, **_kwargs):
        nonlocal discovery_calls
        discovery_calls += 1
        if discovery_calls == 1:
            raise performance_sampling.PerformanceSourceNotReady(
                "cfx5mondata 暂时超时，已终止进程树"
            )
        return ["USER POINT,Mass Flow"]

    def fake_export(_exe, _source, _variables, output, **_kwargs):
        frame = _frame()
        frame.to_csv(output, index=False)
        return frame

    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        fake_discover,
    )
    monkeypatch.setattr(performance_sampling, "export_monitor_snapshot", fake_export)
    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
        interval_seconds=0.2,
        command_timeout_seconds=0.1,
    )
    service.register_case(
        "timeout-recovery",
        live_source=live,
        csv_path=tmp_path / "history.csv",
        png_path=tmp_path / "history.png",
    )
    service.start_case("timeout-recovery")

    deadline = time.monotonic() + 1.0
    waiting = service.snapshot("timeout-recovery")
    while time.monotonic() < deadline:
        waiting = service.snapshot("timeout-recovery")
        if waiting["status"] == "waiting" and waiting["error"]:
            break
        time.sleep(0.01)
    assert waiting["status"] == "waiting"
    assert "已终止进程树" in waiting["error"]

    ready = _wait_for_status(
        service,
        "timeout-recovery",
        {"ready"},
        timeout=2.0,
    )
    assert ready["status"] == "ready"
    assert ready["row_count"] == 3
    assert discovery_calls == 2
    service.close()


def test_final_sampling_reports_error_when_variables_never_appear(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    live = tmp_path / "case.dir"
    live.mkdir()
    result = tmp_path / "case.res"
    result.write_bytes(b"result")
    discovery_sources: list[Path] = []

    def fake_discover(_executable, source, **_kwargs):
        discovery_sources.append(Path(source))
        return ["Pressure"]

    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        fake_discover,
    )
    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
        interval_seconds=0.05,
        command_timeout_seconds=0.1,
    )
    service.register_case(
        "missing",
        live_source=live,
        csv_path=tmp_path / "history.csv",
        png_path=tmp_path / "history.png",
    )

    failed = service.finish_case(
        "missing",
        final_sources=[result],
        timeout=1.0,
    )

    assert failed["status"] == "error"
    assert failed["row_count"] == 0
    assert "尚未提供" in failed["error"]
    assert discovery_sources == [result, live]
    service.close()


def test_disabled_sampling_does_not_start_worker(tmp_path: Path) -> None:
    stale_csv = tmp_path / "history.csv"
    stale_png = tmp_path / "history.png"
    stale_csv.write_text("Iteration,Value\n1,2\n", encoding="utf-8")
    stale_png.write_bytes(b"old")
    service = PerformanceSamplingService(environ={"PATH": ""})
    service.register_case(
        "dry-run",
        live_source=tmp_path / "case.dir",
        csv_path=stale_csv,
        png_path=stale_png,
        enabled=False,
    )
    service.start_case("dry-run")

    assert service.snapshot("dry-run")["status"] == "disabled"
    assert service.artifact_paths("dry-run") == {}
    assert service._thread is None
    service.close()


def test_reregistering_case_resets_all_previous_run_state(tmp_path: Path) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    service = PerformanceSamplingService(
        mondata_executable=executable,
        environ={"PATH": ""},
    )
    service.register_case(
        "rerun",
        live_source=tmp_path / "old.dir",
        csv_path=tmp_path / "old.csv",
        png_path=tmp_path / "old.png",
    )
    previous = service._tasks["rerun"]
    previous.status = "complete"
    previous.error = "old error"
    previous.variables = ["USER POINT,Old"]
    previous.frame = _frame()
    previous.payload = {"status": "complete", "series": [{"name": "old"}]}
    previous.artifact_references = {"csv": "/api/artifacts/old"}
    previous.realtime_stopped = True
    previous.final_requested = True
    previous.final_done = True
    previous.final_event.clear()

    service.register_case(
        "rerun",
        live_source=tmp_path / "new.dir",
        csv_path=tmp_path / "new.csv",
        png_path=tmp_path / "new.png",
        not_before_ns=123,
    )

    current = service._tasks["rerun"]
    assert current is not previous
    assert previous.final_event.is_set()
    assert service._order.count("rerun") == 1
    assert current.status == "waiting"
    assert current.error is None
    assert current.variables is None
    assert current.frame is None
    assert current.payload["status"] == "waiting"
    assert current.artifact_references == {}
    assert current.realtime_stopped is False
    assert current.final_requested is False
    assert current.final_done is False
    assert current.live_source == tmp_path / "new.dir"
    assert current.not_before_ns == 123
    service.close()


def test_historical_csv_rebuilds_complete_path_free_payload(tmp_path: Path) -> None:
    csv_path = tmp_path / "history.csv"
    _frame().to_csv(csv_path, index=False)
    service = PerformanceSamplingService(environ={"PATH": ""})

    service.register_history(
        "history",
        csv_path=csv_path,
        artifact_references={
            "csv": "/api/artifacts/a_1111111111111111",
            "png": "/api/artifacts/a_2222222222222222",
        },
    )
    payload = service.snapshot("history")

    assert payload["status"] == "complete"
    assert payload["row_count"] == 3
    assert payload["artifacts"]["csv"].startswith("/api/artifacts/")
    assert str(tmp_path) not in str(payload)
    assert load_monitor_snapshot(csv_path).shape == (3, 3)
    service.close()


def test_pipeline_snapshot_exposes_performance_without_local_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    executable = tmp_path / "cfx5mondata.exe"
    executable.write_bytes(b"")
    source = tmp_path / "case.dir"
    source.mkdir()
    out_file = tmp_path / "case.out"
    out_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        performance_sampling,
        "discover_available_variables",
        lambda *_args, **_kwargs: ["USER POINT,Mass Flow"],
    )

    def fake_export(_exe, _source, _variables, output, **_kwargs):
        frame = _frame()
        frame.to_csv(output, index=False)
        return frame

    monkeypatch.setattr(performance_sampling, "export_monitor_snapshot", fake_export)
    monitor = CfxPipelineMonitor(
        MonitorGroupKey("session", "task", 1, 1),
        cfx_mondata_executable=executable,
        performance_environ={"PATH": ""},
        performance_interval_seconds=0.05,
        performance_command_timeout_seconds=0.1,
    )
    case_id = monitor.register_case(
        stage="cfd",
        run_identity="run",
        label="case",
        out_file=out_file,
    )
    monitor.configure_performance(
        case_id,
        live_source=source,
        csv_path=tmp_path / "performance.csv",
        png_path=tmp_path / "performance.png",
    )
    monitor.start_case(case_id)
    deadline = time.monotonic() + 2
    snapshot = monitor.snapshot(case_id)
    while (
        snapshot["selected_case"]["performance"]["status"] != "ready"
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
        snapshot = monitor.snapshot(case_id)

    performance = snapshot["selected_case"]["performance"]
    assert performance["status"] == "ready"
    assert performance["series"][0]["name"] == "USER POINT,Mass Flow"
    assert str(tmp_path) not in str(snapshot)
    monitor.close()
