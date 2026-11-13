from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from engine_agent import cli
from engine_agent.platform.settings import Settings


class _FakeMaintenance:
    def __init__(self, tmp_path) -> None:
        self.calls = []
        self.runtime_paths = SimpleNamespace(data_dir=tmp_path)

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
    monkeypatch.setattr(settings_module, 'load_settings', lambda: settings)

    def fail_if_booted():
        raise AssertionError('storage CLI must not run application startup recovery')

    monkeypatch.setattr(cli, '_application_container', fail_if_booted)

    maintenance = cli._storage_maintenance()

    assert maintenance.runtime_paths.data_dir == settings.data_dir
    assert maintenance.repository.database_path == maintenance.runtime_paths.state_db
    assert maintenance.viewer_launcher is None
