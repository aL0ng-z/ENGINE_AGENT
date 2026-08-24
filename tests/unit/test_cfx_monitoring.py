from __future__ import annotations

from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from engine_agent.engineering.compressor.cfd import monitoring as monitoring_module
from engine_agent.engineering.compressor.cfd.monitoring import (
    CfxPipelineMonitor,
    MonitorGroupKey,
    publish_convergence_artifact_reference,
)
from engine_agent.engineering.compressor.characteristic.monitoring import (
    CharacteristicMonitorBridge,
)
from engine_agent.platform import Settings
from engine_agent.web import cfd_monitor_launcher


def _iteration(number: int, equation: str = "U-Mom") -> str:
    return (
        f"OUTER LOOP ITERATION = {number} CPU SECONDS = {number}.0\n"
        "| Equation | Rate | RMS Res | Max Res |\n"
        f"| {equation} | 0.0 | 1.0E-5 | 2.0E-5 |\n"
        "+--------------------------------------+\n"
    )


@pytest.mark.unit
def test_registry_aggregates_design_and_parallel_characteristic_cases(tmp_path: Path):
    key = MonitorGroupKey("session", "task_design", 2, 3)
    monitor = CfxPipelineMonitor(key, log_tail_chars=10000)
    design_out = tmp_path / "design.out"
    stall_out = tmp_path / "stall.out"
    choke_out = tmp_path / "choke.out"
    for path in (design_out, stall_out, choke_out):
        path.write_text("", encoding="utf-8")

    design = monitor.register_case(
        stage="cfd",
        run_identity="design-run",
        label="设计点",
        out_file=design_out,
        artifact_dir=tmp_path / "artifacts" / "design",
    )
    stall = monitor.register_case(
        stage="characteristic",
        run_identity="stall-1",
        label="失速端",
        out_file=stall_out,
        speed_fraction=0.9,
        rpm=19872,
        back_pressure=7000,
        artifact_dir=tmp_path / "artifacts" / "stall",
    )
    choke = monitor.register_case(
        stage="characteristic",
        run_identity="choke-1",
        label="堵塞端",
        out_file=choke_out,
        speed_fraction=0.9,
        rpm=19872,
        back_pressure=5000,
        artifact_dir=tmp_path / "artifacts" / "choke",
    )
    monitor.start_case(design)
    monitor.start_case(stall)
    monitor.start_case(choke)
    for path in (design_out, choke_out):
        path.write_text(
            _iteration(1) + "OUTER LOOP ITERATION = 2\n",
            encoding="utf-8",
        )
    stall_out.write_text(
        _iteration(1)
        + "| Equation | Rate | RMS Res | Max Res |\n"
        + "| Wall_scale | 0.0 | 2.0E-5 | 3.0E-5 |\n"
        + "+--------------------------------------+\n"
        + "OUTER LOOP ITERATION = 2\n",
        encoding="utf-8",
    )

    snapshot = monitor.snapshot(stall)

    assert snapshot["monitor_id"] == key.monitor_id
    assert snapshot["summary"]["running"] == 3
    assert snapshot["active_case_id"] == choke
    assert snapshot["selected_case_id"] == stall
    assert {item["equation"] for item in snapshot["selected_case"]["records"]} == {
        "U-Mom",
        "Wall_scale",
    }
    assert snapshot["selected_case"]["current_iteration"] == 1
    assert snapshot["selected_case"]["pending_iteration"] == 2
    assert all("out_file" not in item for item in snapshot["cases"])
    assert str(tmp_path) not in str(snapshot)


@pytest.mark.unit
def test_snapshot_reports_wall_clock_elapsed_for_running_and_finished_case(
    monkeypatch,
):
    now = [100.0]
    monkeypatch.setattr(monitoring_module.time, "time", lambda: now[0])
    monitor = CfxPipelineMonitor(MonitorGroupKey("session", "task", 1, 1))
    case_id = monitor.register_case(
        stage="cfd",
        run_identity="design",
        label="设计点",
        out_file=None,
    )

    now[0] = 110.0
    monitor.start_case(case_id)
    now[0] = 3771.9
    running = monitor.snapshot(case_id)

    assert running["selected_case"]["elapsed_seconds"] == pytest.approx(3661.9)
    assert running["cases"][0]["elapsed_seconds"] == pytest.approx(3661.9)

    now[0] = 4000.0
    monitor.finalize_case(case_id, status="success")
    now[0] = 5000.0
    finished = monitor.snapshot(case_id)

    assert finished["selected_case"]["elapsed_seconds"] == pytest.approx(3890.0)
    assert finished["cases"][0]["elapsed_seconds"] == pytest.approx(3890.0)


@pytest.mark.unit
def test_registry_case_identity_separates_retries_and_finalizes_artifacts(tmp_path: Path):
    monitor = CfxPipelineMonitor(MonitorGroupKey("session", "task", 1, 1))
    output = tmp_path / "same.out"
    output.write_text("", encoding="utf-8")
    first = monitor.register_case(
        stage="characteristic",
        run_identity="stall-attempt-1",
        label="retry one",
        out_file=output,
        speed_fraction=1.0,
        rpm=22080,
        back_pressure=7000,
        artifact_dir=tmp_path / "first",
    )
    second = monitor.register_case(
        stage="characteristic",
        run_identity="stall-attempt-2",
        label="retry two",
        out_file=output,
        speed_fraction=1.0,
        rpm=22080,
        back_pressure=7000,
        artifact_dir=tmp_path / "second",
    )
    assert first != second

    monitor.start_case(first)
    output.write_text(_iteration(1, "H-Energy"), encoding="utf-8")
    assessment, artifacts = monitor.finalize_case(first, status="success")

    assert assessment["status"] == "converged"
    assert set(artifacts) == {"csv", "json", "png"}
    assert monitor.convergence_cases()[0]["case_id"] == first


@pytest.mark.unit
def test_convergence_artifact_is_bound_to_managed_run_and_monitor_case(tmp_path: Path):
    source = tmp_path / "runs" / "r_1111111111111111" / "logs" / "convergence.json"
    source.parent.mkdir(parents=True)
    source.write_text("{}", encoding="utf-8")

    class Repository:
        def __init__(self):
            self.artifacts = []

        def list_artifacts(self, *, run_id):
            assert run_id == "r_1111111111111111"
            return list(self.artifacts)

    class Manager:
        def __init__(self):
            self.runtime_paths = SimpleNamespace(data_dir=tmp_path)
            self.repository = Repository()
            self.registration = None

        def register_existing(self, path, **kwargs):
            self.registration = dict(kwargs)
            record = {
                "artifact_id": "a_1111111111111111",
                "kind": kwargs["kind"],
                "relative_path": Path(path).resolve().relative_to(tmp_path).as_posix(),
            }
            self.repository.artifacts.append(record)
            return record

    manager = Manager()
    execution = SimpleNamespace(
        execution_id="exec-1",
        turn_id="turn-1",
        run_context=SimpleNamespace(run_id="r_1111111111111111"),
    )
    context = SimpleNamespace(
        session_id="session",
        execution=execution,
        metadata={"run_manager": manager},
    )

    reference = publish_convergence_artifact_reference(
        context,
        source,
        monitor_id="cfx-11111111111111111111",
        case_id="point-11111111111111111111",
        artifact_kind="json",
    )
    duplicate = publish_convergence_artifact_reference(
        context,
        source,
        monitor_id="cfx-11111111111111111111",
        case_id="point-11111111111111111111",
        artifact_kind="json",
    )

    assert reference == duplicate == "/api/artifacts/a_1111111111111111"
    assert len(manager.repository.artifacts) == 1
    assert manager.registration["kind"] == "convergence"
    assert manager.registration["role"] == "log"
    assert manager.registration["metadata"] == {
        "monitor_id": "cfx-11111111111111111111",
        "monitor_case_id": "point-11111111111111111111",
        "convergence_artifact": "json",
    }


@pytest.mark.unit
def test_hub_reuses_group_and_reap_is_atomic_with_reacquire(monkeypatch, tmp_path):
    stopped = threading.Event()

    def fake_launch(_base_dir, **kwargs):
        kwargs["ready_callback"](
            {
                "host": "127.0.0.1",
                "port": 54321,
                "url": "http://127.0.0.1:54321",
            }
        )
        kwargs["stop_event"].wait(timeout=3)
        stopped.set()
        return {"port": 54321}

    monkeypatch.setattr(
        cfd_monitor_launcher,
        "launch_packaged_cfd_monitor",
        fake_launch,
    )
    settings = Settings.from_env(
        {"ENGINE_AGENT_CFD_MONITOR_IDLE_TTL_SECONDS": "1"},
        project_root=tmp_path,
        warn_legacy=False,
    )
    hub = cfd_monitor_launcher.PackagedCfdMonitorHub(
        settings,
        stop_request=lambda **_kwargs: 0,
    )
    key = MonitorGroupKey("session", "task", 1, 1)

    first = hub.acquire(key, base_dir=str(tmp_path), port=5001)
    monitor = first.monitor
    first.release()
    second = hub.acquire(key, base_dir=str(tmp_path), port=5002)

    assert second.monitor is monitor
    with hub._lock:
        stale_generation = hub._dashboards[key].generation - 1
    hub._reap_if_idle(key, stale_generation)
    assert hub.find(key) is monitor

    second.release()
    with hub._lock:
        current_generation = hub._dashboards[key].generation
    with monitor._lock:
        monitor._last_activity -= 2.0
    hub._reap_if_idle(key, current_generation)
    assert hub.find(key) is None
    assert stopped.wait(timeout=2)


@pytest.mark.unit
def test_hub_snapshot_activity_extends_idle_lifetime(monkeypatch, tmp_path):
    stopped = threading.Event()
    clock = [100.0]
    monkeypatch.setattr(monitoring_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cfd_monitor_launcher.time, "monotonic", lambda: clock[0])

    def fake_launch(_base_dir, **kwargs):
        kwargs["ready_callback"](
            {
                "host": "127.0.0.1",
                "port": 54323,
                "url": "http://127.0.0.1:54323",
            }
        )
        kwargs["stop_event"].wait(timeout=3)
        stopped.set()

    monkeypatch.setattr(
        cfd_monitor_launcher,
        "launch_packaged_cfd_monitor",
        fake_launch,
    )
    settings = Settings.from_env(
        {"ENGINE_AGENT_CFD_MONITOR_IDLE_TTL_SECONDS": "1"},
        project_root=tmp_path,
        warn_legacy=False,
    )
    hub = cfd_monitor_launcher.PackagedCfdMonitorHub(
        settings,
        stop_request=lambda **_kwargs: 0,
    )
    key = MonitorGroupKey("session", "task", 1, 1)
    lease = hub.acquire(key, base_dir=str(tmp_path))
    monitor = lease.monitor
    lease.release()
    with hub._lock:
        generation = hub._dashboards[key].generation
        hub._dashboards[key].idle_timer.cancel()

    clock[0] = 100.8
    monitor.snapshot()
    clock[0] = 101.1
    hub._reap_if_idle(key, generation)
    assert hub.find(key) is monitor

    with hub._lock:
        hub._dashboards[key].idle_timer.cancel()
    clock[0] = 101.9
    hub._reap_if_idle(key, generation)
    assert hub.find(key) is None
    assert stopped.wait(timeout=2)


@pytest.mark.unit
def test_hub_removes_failed_startup_so_next_acquire_can_retry(monkeypatch, tmp_path):
    calls = 0

    def flaky_launch(_base_dir, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("bind failed")
        kwargs["ready_callback"](
            {
                "host": "127.0.0.1",
                "port": 54322,
                "url": "http://127.0.0.1:54322",
            }
        )
        kwargs["stop_event"].wait(timeout=2)

    monkeypatch.setattr(
        cfd_monitor_launcher,
        "launch_packaged_cfd_monitor",
        flaky_launch,
    )
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    hub = cfd_monitor_launcher.PackagedCfdMonitorHub(
        settings,
        stop_request=lambda **_kwargs: 0,
    )
    key = MonitorGroupKey("session", "task", 1, 1)

    with pytest.raises(RuntimeError, match="failed to start"):
        hub.acquire(key, base_dir=str(tmp_path))
    assert hub.find(key) is None

    lease = hub.acquire(key, base_dir=str(tmp_path))
    assert lease.port == 54322
    assert calls == 2
    lease.release()
    hub.close_all()


@pytest.mark.unit
def test_characteristic_bridge_registers_parallel_attempts_and_applies_gate(
    tmp_path: Path,
):
    monitor = CfxPipelineMonitor(MonitorGroupKey("session", "task", 1, 1))

    class Execution:
        task_id = "characteristic-run"

        def __init__(self):
            self.published = []

        def publish_artifact(self, source, **_kwargs):
            self.published.append(Path(source))
            return f"/api/artifacts/a_{len(self.published):016x}"

    execution = Execution()
    bridge = CharacteristicMonitorBridge(
        monitor,
        execution_context=execution,
        artifact_root=tmp_path / "diagnostics",
        convergence_gate=True,
    )
    stall_out = tmp_path / "stall.out"
    choke_out = tmp_path / "choke.out"
    stall_out.write_text("", encoding="utf-8")
    choke_out.write_text("", encoding="utf-8")

    stall = bridge.begin_case(
        pressure=6000,
        speed_fraction=0.9,
        rpm=19872,
        phase="stall",
        out_file=stall_out,
    )
    choke = bridge.begin_case(
        pressure=6000,
        speed_fraction=0.9,
        rpm=19872,
        phase="choke",
        out_file=choke_out,
    )
    assert stall != choke
    assert monitor.snapshot()["summary"]["running"] == 2

    stall_out.write_text(
        "OUTER LOOP ITERATION = 1 CPU SECONDS = 1.0\n"
        "| Equation | Rate | RMS Res | Max Res |\n"
        "| U-Mom | 0 | 1e-2 | 1e-1 |\n"
        "+--------------------------------------+\n",
        encoding="utf-8",
    )
    gated = bridge.solver_finished(stall)
    bridge.finish_case(stall, status="error", message="未通过门控")

    assert gated["convergence_gate_blocked"] is True
    assert gated["convergence_assessment"]["status"] == "not_converged"
    assert set(gated["convergence_artifacts"]) == {"csv", "json", "png"}
    assert all(
        value.startswith("/api/artifacts/") for value in gated["convergence_artifacts"].values()
    )
    public_cases = bridge.public_cases()
    assert public_cases[0]["convergence_artifacts"] == gated["convergence_artifacts"]
    assert str(tmp_path) not in str(public_cases)
