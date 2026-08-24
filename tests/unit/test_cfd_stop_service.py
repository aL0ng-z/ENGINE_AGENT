from __future__ import annotations

import inspect
import threading
from types import SimpleNamespace

import pytest

from engine_agent.engineering.compressor.cfd import control, service


@pytest.mark.parametrize(
    ("matched", "status"),
    [
        (0, "idle"),
        (1, "accepted"),
    ],
)
def test_stop_tool_returns_actual_matched_handle_count(monkeypatch, matched, status):
    controller = SimpleNamespace(request_stop=lambda **_kwargs: matched)
    runtime = SimpleNamespace(simulation_controller=controller)
    monkeypatch.setattr(service, "current_compressor_runtime", lambda: runtime)
    monkeypatch.setattr(
        service,
        "current_engineering_context",
        lambda **_kwargs: SimpleNamespace(session_id="session-stop"),
    )

    result = service.cfd_solve_stop_tool(scheme_index=3)

    assert result["status"] == status
    assert result["matched_stop_handles"] == matched
    assert result["stop_confirm_timeout_seconds"] == 60.0


def test_stop_request_timestamp_is_visible_through_characteristic_wrapper(monkeypatch):
    controller = control.SimulationController()
    event = controller.event("session-stop", 2)
    wrapper = SimpleNamespace(_controller_event=event)
    monkeypatch.setattr(control.time, "monotonic", lambda: 123.5)

    assert controller.request_stop("session-stop", 2) == 1
    assert control.stop_request_started_at(wrapper) == 123.5


def test_controller_targets_exact_run_with_parallel_cfd_and_characteristic():
    controller = control.SimulationController()
    cfd = controller.register(
        session_id="session-stop",
        run_id="r_cfd",
        scheme_index=2,
        analysis_type="cfd",
    )
    characteristic = controller.register(
        session_id="session-stop",
        run_id="r_characteristic",
        scheme_index=2,
        analysis_type="characteristic",
    )

    summary = controller.request_stop_details(
        session_id="session-stop",
        scheme_index=2,
        run_id="r_cfd",
    )

    assert summary.matched_run_ids == ("r_cfd",)
    assert cfd.stop_event.is_set()
    assert not characteristic.stop_event.is_set()


def test_repeated_stop_request_is_idempotent_and_keeps_first_deadline(monkeypatch):
    controller = control.SimulationController()
    handle = controller.register(
        session_id="session-stop",
        run_id="r_target",
        scheme_index=2,
        analysis_type="cfd",
    )
    timestamps = iter((10.0, 99.0))
    monkeypatch.setattr(control.time, "monotonic", lambda: next(timestamps))

    first = controller.request_stop_details(run_id="r_target")
    repeated = controller.request_stop_details(run_id="r_target")

    assert first.matched_run_ids == ("r_target",)
    assert repeated.matched_run_ids == ("r_target",)
    assert handle.requested_at == 10.0
    assert control.stop_request_started_at(handle.stop_event) == 10.0


def test_registering_solver_directory_never_clears_early_request():
    controller = control.SimulationController()
    handle = controller.register(
        session_id="session-stop",
        run_id="r_early",
        scheme_index=2,
        analysis_type="cfd",
    )
    controller.request_stop_details(run_id="r_early")

    controller.set_directory("r_early", "solver.dir")

    assert handle.stop_event.is_set()
    assert controller.directory(run_id="r_early") == "solver.dir"


def test_stop_request_event_is_persisted_before_later_solver_transition():
    controller = control.SimulationController()
    events = []
    signal_written = threading.Event()
    transition_threads = []

    def event_sink(event_type, _detail):
        if event_type == "stop_requested":
            worker = threading.Thread(
                target=lambda: controller.transition(
                    "r_ordered",
                    "graceful_stopping",
                    event_type="stop_signal_sent",
                )
            )
            transition_threads.append(worker)
            worker.start()
            signal_written.wait(timeout=0.05)
        events.append(event_type)
        if event_type == "stop_signal_sent":
            signal_written.set()

    controller.register(
        session_id="session-stop",
        run_id="r_ordered",
        scheme_index=2,
        analysis_type="cfd",
        event_sink=event_sink,
    )

    controller.request_stop_details(run_id="r_ordered")
    for worker in transition_threads:
        worker.join(timeout=1.0)

    assert events == ["stop_requested", "stop_signal_sent"]


def test_characteristic_controller_uses_automatic_forced_terminal_state():
    controller = control.SimulationController()
    handle = controller.register(
        session_id="characteristic-parallel",
        run_id="r_0123456789abcdef",
        scheme_index=2,
        analysis_type="characteristic",
    )
    controller.request_stop_details(
        session_id=handle.session_id,
        run_id=handle.run_id,
    )

    controller.transition(
        handle.run_id,
        "graceful_stopping",
        event_type="stop_signal_sent",
    )
    assert handle.stop_state == "graceful_stopping"

    controller.transition(
        handle.run_id,
        "forced_stopped",
        event_type="stop_confirmed",
        aggregate_final=True,
    )
    assert handle.stop_state == "forced_stopped"


def test_stop_tool_returns_run_state_and_matched_ids(monkeypatch):
    controller = control.SimulationController()
    controller.register(
        session_id="session-stop",
        run_id="r_exact",
        scheme_index=3,
        analysis_type="cfd",
    )
    runtime = SimpleNamespace(simulation_controller=controller)
    monkeypatch.setattr(service, "current_compressor_runtime", lambda: runtime)
    monkeypatch.setattr(
        service,
        "current_engineering_context",
        lambda **_kwargs: SimpleNamespace(session_id="session-stop"),
    )

    result = service.cfd_solve_stop_tool(
        scheme_index=3,
        run_id="r_exact",
    )

    assert result["status"] == "accepted"
    assert result["matched_run_ids"] == ["r_exact"]
    assert result["stop_state"] == "stop_requested"
    assert result["stop_confirm_timeout_seconds"] == 60.0


def test_stop_tool_and_controller_contracts_do_not_expose_force():
    assert "force" not in inspect.signature(service.cfd_solve_stop_tool).parameters
    assert "force" not in inspect.signature(
        control.SimulationController.request_stop_details
    ).parameters
    assert "force_available" not in control.StopRequestSummary.__dataclass_fields__
