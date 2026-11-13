"""复核中的并发、单会话查询、发布中断和运行所有权回归。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
import subprocess
import sys
import time

import pytest

from engine_agent import cli
from engine_agent.agents.session import ConversationMemory
from engine_agent.agents.session.registry import SessionRegistry
from engine_agent.composition.startup import StartupCoordinator
from engine_agent.platform.artifacts import RuntimeArtifactStore
from engine_agent.platform.maintenance import StorageMaintenance
from engine_agent.platform.process import CommandRunner, CommandSpec, RunningCommand
from engine_agent.platform.runtime_owner import RuntimeOwner


def test_cold_load_does_not_block_other_sessions():
    entered, release = Event(), Event()

    def load(session_id):
        if session_id == "slow":
            entered.set()
            assert release.wait(5)
        return None

    registry = SessionRegistry(SimpleNamespace(load=load))
    warm = registry.get("warm")
    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(registry.get, "slow")
        assert entered.wait(5)
        try:
            assert pool.submit(registry.get, "warm").result(timeout=1) is warm
        finally:
            release.set()
        slow.result()


def test_summary_reads_only_requested_session(isolated_container, monkeypatch):
    repo = isolated_container.session_repository
    for sid in ("wanted", "unrelated"):
        repo.save(sid, ConversationMemory().snapshot())
    original = repo._session_summary
    seen = []

    def decode(row):
        seen.append(row["session_id"])
        assert row["session_id"] == "wanted"
        return original(row)

    monkeypatch.setattr(repo, "_session_summary", decode)
    assert repo.get_session_summary("wanted")["session_id"] == "wanted"
    assert seen == ["wanted"]
    assert repo.get_session_summary("absent") is None


def test_write_maintenance_refuses_another_runtime_owner(isolated_container, monkeypatch, capsys):
    paths = isolated_container.runtime_paths
    called = []
    maintenance = SimpleNamespace(runtime_paths=paths, reconcile=lambda: called.append(True))
    monkeypatch.setattr(cli, "_storage_maintenance", lambda: maintenance)
    monkeypatch.setattr(cli, "_harden_console", lambda: None)
    owner = RuntimeOwner.acquire(paths.data_dir)
    try:
        assert cli.storage_main(["reconcile"]) == 1
        assert not called
    finally:
        owner.close()
    assert "runtime owner" in capsys.readouterr().err


def test_publication_copy_failure_marks_allocated_run_failed(isolated_container, monkeypatch, tmp_path):
    c = isolated_container
    c.session_registry.save("publish")
    source = tmp_path / "image.png"
    source.write_bytes(b"image")

    def fail(*args):
        raise OSError("copy failed")

    monkeypatch.setattr(RuntimeArtifactStore, "_copy_file", staticmethod(fail))
    with pytest.raises(OSError, match="copy failed"):
        c.artifact_store.publish(source, session_id="publish", execution_id="copy1", category="images")
    runs = c.session_repository.list_runs(session_id="publish")
    assert len(runs) == 1
    assert runs[0]["status"] == "failed"


def test_reconcile_unmarked_partial_publication_keeps_data_and_clears_lock(isolated_container):
    c = isolated_container
    c.session_registry.save("publish")
    run = c.run_manager.start(session_id="publish", turn_id=None, execution_id="broken",
                              design_task_id="design1", scheme_index=1, design_version=1, kind="images")
    result = run.result_path(c.runtime_paths) / "partial.png"
    result.write_bytes(b"partial")
    c.run_manager.publication_lock_path(run.run_id).write_text("stale", encoding="utf-8")
    report = StorageMaintenance(c.runtime_paths, c.session_repository, run_manager=c.run_manager).reconcile()
    assert report["failed_publications"] == [run.run_id]
    assert report["changed"] == 1
    assert c.session_repository.get_run(run.run_id)["status"] == "failed"
    assert result.read_bytes() == b"partial"
    assert not c.run_manager.publication_lock_path(run.run_id).exists()


def test_startup_owns_pending_task_recovery(isolated_container, monkeypatch):
    from engine_agent.web.services import WebServices

    c = isolated_container
    c.session_registry.save("tasks")
    services = WebServices.from_container(c)
    services.runtime_config.workflow = SimpleNamespace()
    services.runtime_config.initialized = True
    monkeypatch.setattr(services.background_tasks, "_enqueue", lambda *args: None)
    ids = {}
    for status in ("queued", "running", "stopping", "waiting"):
        task = services.background_tasks.submit(
            {"session_id": "tasks", "user_input": status}, status
        )
        assert task["task_id"].startswith("task_")
        c.session_repository.update_run(task["task_id"], status=status)
        ids[status] = task["task_id"]
    owner = RuntimeOwner.acquire(c.runtime_paths.data_dir)
    try:
        StartupCoordinator(c.runtime_paths, c.session_repository, run_manager=c.run_manager, owner=owner).recover()
    finally:
        owner.close()
        services.background_tasks.close()
    for status, task_id in ids.items():
        expected = "waiting" if status == "waiting" else "interrupted"
        assert c.session_repository.get_run(task_id)["status"] == expected


def test_output_collection_after_parent_exit_is_bounded():
    observed = []
    class ExitedWithOpenPipe:
        returncode = 0
        def poll(self):
            return 0
        def communicate(self, **kwargs):
            observed.append(kwargs["timeout"])
            raise subprocess.TimeoutExpired("parent", kwargs["timeout"])
    command = RunningCommand(spec=CommandSpec(["parent"]), process=ExitedWithOpenPipe(),
                             started_at=time.perf_counter(), missing_outputs=lambda _: ())
    with pytest.raises(RuntimeError, match="tree cleanup unconfirmed"):
        command.result()
    assert observed == [5.0]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process-tree contract")
def test_timeout_kills_child_inheriting_output_pipe(tmp_path):
    pidfile = tmp_path / "child.pid"
    script = (
        "import pathlib,subprocess,sys,time; "
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']); "
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(30)"
    )
    child_pid = None
    try:
        result = CommandRunner().run(CommandSpec(
            [sys.executable, "-c", script, str(pidfile)], timeout=1.0
        ))
        assert pidfile.exists()
        child_pid = int(pidfile.read_text())
        assert result.timed_out and result.terminated
        assert result.duration_seconds < 10
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, child_pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
        assert not handle
    finally:
        if pidfile.exists():
            subprocess.run(["taskkill.exe", "/PID", pidfile.read_text(), "/T", "/F"],
                           capture_output=True, timeout=5)
