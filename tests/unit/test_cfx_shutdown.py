from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine_agent.engineering.compressor.cfd import shutdown


class _Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Command:
    def __init__(self, clock: _Clock, *, exits_at: float | None = None) -> None:
        self.clock = clock
        self.exits_at = exits_at
        self.tree_terminated = False
        self.tree_calls = 0

    @property
    def running(self) -> bool:
        return not self.tree_terminated and (
            self.exits_at is None or self.clock.now < self.exits_at
        )

    def result(self):
        return SimpleNamespace(returncode=1, terminated=self.tree_terminated)

    def terminate_tree(self):
        self.tree_calls += 1
        self.tree_terminated = True
        return self.result()


class _NativeCommand:
    def __init__(
        self,
        clock: _Clock,
        *,
        completes_at: float | None,
        succeeded: bool = True,
    ) -> None:
        self.clock = clock
        self.completes_at = completes_at
        self.succeeded = succeeded
        self.tree_terminated = False
        self.tree_calls = 0

    @property
    def running(self) -> bool:
        return not self.tree_terminated and (
            self.completes_at is None or self.clock.now < self.completes_at
        )

    def result(self):
        if self.running:
            raise RuntimeError("native command is still running")
        return SimpleNamespace(
            succeeded=self.succeeded,
            returncode=0 if self.succeeded else 2,
            timed_out=False,
            launch_error=None,
            terminated=self.tree_terminated,
        )

    def terminate_tree(self):
        self.tree_calls += 1
        self.tree_terminated = True
        return self.result()


def test_preexisting_solver_directory_must_change_before_native_stop(tmp_path):
    solver_directory = tmp_path / "case.dir"
    solver_directory.mkdir()
    control_file = solver_directory / "control.dat"
    control_file.write_text("stale", encoding="utf-8")
    before = shutdown.capture_solver_directory_fingerprint(solver_directory)

    assert before is not None
    assert (
        shutdown.solver_directory_is_ready_for_run(
            solver_directory,
            before=before,
        )
        is False
    )

    control_file.write_text("current-run", encoding="utf-8")

    assert (
        shutdown.solver_directory_is_ready_for_run(
            solver_directory,
            before=before,
        )
        is True
    )


def test_new_solver_directory_is_ready_after_appearing(tmp_path):
    solver_directory = tmp_path / "case.dir"
    before = shutdown.capture_solver_directory_fingerprint(solver_directory)

    assert before is None
    assert (
        shutdown.solver_directory_is_ready_for_run(
            solver_directory,
            before=before,
        )
        is False
    )

    solver_directory.mkdir()

    assert (
        shutdown.solver_directory_is_ready_for_run(
            solver_directory,
            before=before,
        )
        is True
    )


def test_native_stop_success_and_solver_exit_within_single_window_is_graceful(
    monkeypatch,
):
    clock = _Clock()
    command = _Command(clock, exits_at=3.0)
    native_command = _NativeCommand(clock, completes_at=0.0)
    starts = []
    monkeypatch.setattr(shutdown, "time", clock)

    def native_stop():
        starts.append(clock.now)
        return native_command

    result = shutdown.stop_cfx_process(
        command,
        native_stop,
        requested_at=0.0,
        confirm_timeout_seconds=60.0,
    )

    assert starts == [0.0]
    assert clock.now == pytest.approx(3.0)
    assert result.mode == "graceful"
    assert result.native_stop_succeeded
    assert command.tree_calls == 0


@pytest.mark.parametrize("native_succeeded", [True, False])
def test_solver_still_running_at_deadline_is_automatically_forced(
    monkeypatch,
    native_succeeded,
):
    clock = _Clock()
    command = _Command(clock)
    native_command = _NativeCommand(
        clock,
        completes_at=0.0,
        succeeded=native_succeeded,
    )
    monkeypatch.setattr(shutdown, "time", clock)

    result = shutdown.stop_cfx_process(
        command,
        lambda: native_command,
        requested_at=0.0,
        confirm_timeout_seconds=60.0,
    )

    assert clock.now == pytest.approx(60.0)
    assert result.mode == "forced"
    assert command.tree_calls == 1


def test_failed_cfx5stop_is_normal_when_launcher_naturally_exits(monkeypatch):
    clock = _Clock()
    command = _Command(clock, exits_at=1.0)
    native_command = _NativeCommand(clock, completes_at=0.0, succeeded=False)
    monkeypatch.setattr(shutdown, "time", clock)

    result = shutdown.stop_cfx_process(
        command,
        lambda: native_command,
        requested_at=0.0,
    )

    assert result.mode == "normal"
    assert not result.native_stop_succeeded
    assert command.tree_calls == 0


def test_explicit_force_reports_unconfirmed_tree_termination_as_error(monkeypatch):
    clock = _Clock()
    command = _Command(clock)
    monkeypatch.setattr(shutdown, "time", clock)

    def fail_tree():
        command.tree_calls += 1
        raise RuntimeError("access denied")

    command.terminate_tree = fail_tree
    result = shutdown.force_cfx_process(command)

    assert result.mode == "error"
    assert not result.stopped
    assert "access denied" in result.error


def test_automatic_force_failure_returns_error(monkeypatch):
    clock = _Clock()
    command = _Command(clock)
    monkeypatch.setattr(shutdown, "time", clock)

    def fail_tree():
        command.tree_calls += 1
        raise RuntimeError("access denied")

    command.terminate_tree = fail_tree
    result = shutdown.stop_cfx_process(
        command,
        lambda: None,
        requested_at=0.0,
        confirm_timeout_seconds=1.0,
    )

    assert result.mode == "error"
    assert command.tree_calls == 1
    assert "access denied" in (result.error or "")


def test_natural_exit_racing_with_explicit_force_remains_normal(monkeypatch):
    clock = _Clock()
    command = _Command(clock)
    monkeypatch.setattr(shutdown, "time", clock)

    def natural_exit_before_taskkill():
        command.exits_at = clock.now
        return SimpleNamespace(returncode=0, terminated=False)

    command.terminate_tree = natural_exit_before_taskkill
    result = shutdown.force_cfx_process(command)

    assert result.mode == "normal"
    assert result.command_result.terminated is False


def test_directory_not_ready_is_retried_and_native_stop_sent_once(monkeypatch):
    clock = _Clock()
    command = _Command(clock, exits_at=3.0)
    native_command = _NativeCommand(clock, completes_at=2.0)
    attempts = []
    monkeypatch.setattr(shutdown, "time", clock)

    def native_stop():
        attempts.append(clock.now)
        if clock.now < 2.0:
            return None
        return native_command

    result = shutdown.stop_cfx_process(command, native_stop, requested_at=0.0)

    assert result.mode == "graceful"
    assert sum(attempt >= 2.0 for attempt in attempts) == 1
    assert result.native_stop_attempted
    assert result.native_stop_succeeded


def test_directory_wait_consumes_the_same_confirmation_window(monkeypatch):
    clock = _Clock()
    command = _Command(clock)
    monkeypatch.setattr(shutdown, "time", clock)

    result = shutdown.stop_cfx_process(
        command,
        lambda: None,
        requested_at=0.0,
        confirm_timeout_seconds=60.0,
    )

    assert clock.now == pytest.approx(60.0)
    assert result.mode == "forced"
    assert command.tree_calls == 1


def test_hung_native_stop_is_cleaned_when_solver_is_forced(monkeypatch):
    clock = _Clock()
    command = _Command(clock)
    native_command = _NativeCommand(clock, completes_at=None)
    monkeypatch.setattr(shutdown, "time", clock)

    result = shutdown.stop_cfx_process(
        command,
        lambda: native_command,
        requested_at=0.0,
        confirm_timeout_seconds=1.0,
    )

    assert result.mode == "forced"
    assert command.tree_calls == 1
    assert native_command.tree_calls == 1


def test_native_stop_launch_failure_is_reported_but_still_forces_at_deadline(
    monkeypatch,
):
    clock = _Clock()
    command = _Command(clock)
    states = []
    monkeypatch.setattr(shutdown, "time", clock)

    def fail_to_start():
        raise OSError("executable missing")

    result = shutdown.stop_cfx_process(
        command,
        fail_to_start,
        requested_at=0.0,
        confirm_timeout_seconds=1.0,
        on_state=lambda state, error: states.append((state, error)),
    )

    assert result.mode == "forced"
    assert result.native_stop_attempted
    assert "executable missing" in (result.error or "")
    assert any(
        state == "graceful_stopping" and "executable missing" in (error or "")
        for state, error in states
    )


def test_solver_exit_at_deadline_is_checked_before_force(monkeypatch):
    clock = _Clock()
    command = _Command(clock, exits_at=1.0)
    monkeypatch.setattr(shutdown, "time", clock)

    result = shutdown.stop_cfx_process(
        command,
        lambda: None,
        requested_at=0.0,
        confirm_timeout_seconds=1.0,
    )

    assert result.mode == "normal"
    assert command.tree_calls == 0
