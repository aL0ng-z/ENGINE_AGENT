from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from engine_agent import cli
from engine_agent.platform.settings import Settings


class _FakeMaintenance:
    def __init__(self, tmp_path) -> None:
        self.calls = []
        self.runtime_paths = SimpleNamespace(data_dir=tmp_path, owner=None)

    def inspect(self):
        self.calls.append(("inspect", None))
        return {"operation": "inspect", "value": 1}

    def reconcile(self):
        self.calls.append(("reconcile", None))
        return {"operation": "reconcile", "changed": 0}

    def prune(self, *, apply=False):
        self.calls.append(("prune", apply))
        return {"operation": "prune", "dry_run": not apply}

    def recover_visualizations(self, *, session_id, run_ids, apply=False):
        self.calls.append(("recover-visualizations", session_id, tuple(run_ids), apply))
        return {
            "operation": "recover-visualizations",
            "session_id": session_id,
            "dry_run": not apply,
            "items": [],
        }


@pytest.mark.parametrize(
    ("arguments", "expected_call", "dry_run"),
    [
        (["inspect"], ("inspect", None), None),
        (["reconcile"], ("reconcile", None), None),
        (["prune"], ("prune", False), True),
        (["prune", "--apply"], ("prune", True), False),
    ],
)
def test_storage_cli_dispatches_and_emits_json(
    monkeypatch, capsys, arguments, expected_call, dry_run, tmp_path
):
    maintenance = _FakeMaintenance(tmp_path)
    monkeypatch.setattr(cli, "_storage_maintenance", lambda: maintenance)
    monkeypatch.setattr(cli, "_harden_console", lambda: None)

    assert cli.storage_main(arguments) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert maintenance.calls == [expected_call]
    if dry_run is not None:
        assert payload["dry_run"] is dry_run


def test_storage_cli_returns_stable_json_failure(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_harden_console", lambda: None)
    monkeypatch.setattr(
        cli,
        "_storage_maintenance",
        lambda: (_ for _ in ()).throw(RuntimeError("storage unavailable")),
    )

    assert cli.storage_main(["inspect"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "ok": False,
        "operation": "inspect",
        "error": {"type": "RuntimeError", "message": "storage unavailable"},
    }


def test_storage_cli_dispatches_visualization_recovery(monkeypatch, capsys, tmp_path):
    maintenance = _FakeMaintenance(tmp_path)
    monkeypatch.setattr(cli, "_storage_maintenance", lambda: maintenance)
    monkeypatch.setattr(cli, "_harden_console", lambda: None)
    arguments = [
        "recover-visualizations",
        "--session-id",
        "session_contract",
        "--run-id",
        "r_1111111111111111",
        "--run-id",
        "r_2222222222222222",
        "--apply",
    ]

    assert cli.storage_main(arguments) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["dry_run"] is False
    assert maintenance.calls == [
        (
            "recover-visualizations",
            "session_contract",
            ("r_1111111111111111", "r_2222222222222222"),
            True,
        )
    ]


def test_storage_maintenance_does_not_boot_full_application(monkeypatch, tmp_path):
    from engine_agent.platform import settings as settings_module

    settings = Settings.from_env({}, project_root=tmp_path)
    monkeypatch.setattr(settings_module, 'load_project_settings', lambda: settings)

    def fail_if_booted():
        raise AssertionError('storage CLI must not run application startup recovery')

    monkeypatch.setattr(cli, '_application_container', fail_if_booted)

    maintenance = cli._storage_maintenance()

    assert maintenance.runtime_paths.data_dir == settings.data_dir / "engineering"
    assert maintenance.repository.database_path == maintenance.runtime_paths.state_db
    assert maintenance.viewer_launcher is None


def test_standalone_entries_share_project_env_and_lock(tmp_path, monkeypatch, capsys):
    from engine_agent.platform.runtime_owner import RuntimeOwner
    from engine_agent.platform import settings as settings_module
    from engine_agent.viewer import app as viewer_module

    (tmp_path / ".env").write_text(
        "ENGINE_AGENT_DATA_DIR=project-runtime\nENGINE_AGENT_VIZ_PORT=9011\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings_module, "discover_project_root", lambda: tmp_path)
    monkeypatch.delenv("ENGINE_AGENT_DATA_DIR", raising=False)
    monkeypatch.setenv("ENGINE_AGENT_VIZ_PORT", "9012")
    monkeypatch.setattr(cli, "_harden_console", lambda: None)
    calls = []
    monkeypatch.setattr(viewer_module, "run_cfd_web_viewer", lambda **kwargs: calls.append(kwargs))
    settings = settings_module.load_project_settings()
    engineering_root = settings.data_dir / "engineering"
    owner = RuntimeOwner.acquire(engineering_root)
    try:
        assert cli.viewer_main([]) == 0
        viewer, = calls
        assert viewer["port"] == settings.viewer_port == 9012
        assert viewer["viewer_runtime"].runtime_paths.data_dir == engineering_root
        assert cli._storage_maintenance().runtime_paths.data_dir == tmp_path / "project-runtime" / "engineering"
        assert cli.storage_main(["reconcile"]) == 1
        assert "runtime owner" in json.loads(capsys.readouterr().err)["error"]["message"]
    finally:
        owner.close()

def test_offline_prune_owns_both_stores_and_resumes_chat_cleanup(tmp_path, monkeypatch, capsys):
    from langgraph.checkpoint.sqlite import SqliteSaver
    from engine_agent.agents.session.repository import SqliteAgentRepository
    from engine_agent.platform.paths import RuntimePaths
    from engine_agent.platform.runtime_owner import RuntimeOwner
    from engine_agent.platform.session_trash import SessionTrashManager

    settings = Settings.from_env({}, project_root=tmp_path)
    monkeypatch.setattr(cli, "_settings", lambda: settings)
    monkeypatch.setattr(cli, "_harden_console", lambda: None)
    maintenance = cli._storage_maintenance()
    paths = RuntimePaths.for_agent(settings)
    chat = SqliteAgentRepository(paths.state_db)
    engineering = maintenance.repository
    key = "old_session"
    chat.begin_turn(key, "turn_1", status="waiting")
    with chat.unit_of_work() as uow:
        uow.save_task(task_id="task_1", session_id=key, turn_id="turn_1", status="waiting")
        uow.trash_session(key)
        uow.connection.execute("UPDATE sessions SET trashed_at='2000-01-01' WHERE session_id=?", (key,))
    engineering.create_context(key)
    SessionTrashManager(maintenance.runtime_paths, engineering).trash(key)
    with engineering.unit_of_work() as uow:
        uow.connection.execute("UPDATE contexts SET trashed_at='2000-01-01' WHERE context_id=?", (key,))
    with SqliteSaver.from_conn_string(str(paths.graph_state_db)) as saver:
        saver.setup()
        for thread_id in (key, "task_1"):
            saver.conn.execute(
                "INSERT INTO writes(thread_id,checkpoint_ns,checkpoint_id,task_id,idx,channel,type,value) "
                "VALUES(?, '', 'checkpoint', 'task', 0, 'channel', 'bytes', x'01')", (thread_id,)
            )
        saver.conn.commit()

    assert cli.storage_main(["prune"]) == 0
    assert json.loads(capsys.readouterr().out)["agent_purge_sessions"] == [key]
    owner = RuntimeOwner.acquire(paths.data_dir)
    try:
        assert cli.storage_main(["prune", "--apply"]) == 1
        assert "runtime owner" in json.loads(capsys.readouterr().err)["error"]["message"]
        assert engineering.get_context(key)["status"] == "trashed"
    finally:
        owner.close()

    original = SessionTrashManager.purge
    def interrupt_chat(manager, sid):
        if manager.runtime_paths.owner == "agent":
            raise RuntimeError("controlled interruption")
        return original(manager, sid)

    with monkeypatch.context() as patch:
        patch.setattr(SessionTrashManager, "purge", interrupt_chat)
        assert cli.storage_main(["prune", "--apply"]) == 1
        assert "controlled interruption" in capsys.readouterr().err
    assert engineering.get_context(key) is None
    assert chat.get_session_status(key) == "trashed"

    assert cli.storage_main(["prune", "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["agent_purged_sessions"] == [key]
    assert chat.get_session_status(key) is None
    with SqliteSaver.from_conn_string(str(paths.graph_state_db)) as saver:
        assert saver.conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0] == 0
