from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from scripts import migrate_runtime


def _write(path: Path, data: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _manifest_path(project_root: Path) -> tuple[dict, Path]:
    manifest = migrate_runtime.build_pipeline_manifest(project_root)
    path = migrate_runtime.write_pipeline_manifest(manifest, project_root=project_root)
    return manifest, path


def test_manifest_is_deterministic_and_covers_every_required_source_class(tmp_path):
    _write(tmp_path / "sessions" / "active.json", b"{}")
    _write(tmp_path / "sessions" / "active.json.bak", b"backup")
    _write(tmp_path / "outputs" / "report.bin")
    _write(tmp_path / "static" / "images" / "image.png")
    _write(tmp_path / "Web_flow _visualization_V3" / "static" / "scene_1.html")
    _write(tmp_path / "var" / "sessions" / "var-active.json", b"{}")
    _write(tmp_path / "var" / "sessions" / "var-active.json.bak3", b"backup")
    _write(tmp_path / "var" / "outputs" / "images" / "new.png")
    _write(tmp_path / "var" / "scenes" / "scene_current.html")
    _write(tmp_path / "var" / "cases" / "case.def")
    for child in migrate_runtime.GEOMETRY_GENERATED_SUBDIRS:
        _write(tmp_path / "geometry_generate" / child / "legacy.bin")
        _write(tmp_path / "var" / "geometry_generate" / child / "var01.bin")
    _write(tmp_path / "all_file_path" / "model.pth")
    _write(tmp_path / "geometry_generate" / "dependent_files" / "geometry.exe")
    _write(tmp_path / "geometry_generate" / "dependent_files" / "BGin.dat")
    _write(tmp_path / "geometry_generate" / "CFD_dependent_files" / "seed.def")
    _write(tmp_path / "geometry_generate" / "CFD_dependent_files" / "1.5_pre.txt")
    _write(tmp_path / "geometry_generate" / "structure_strength_depend_files" / "solver.exe")
    _write(tmp_path / "geometry_generate" / "structure_strength_depend_files" / "strBC.dat")

    first = migrate_runtime.build_pipeline_manifest(tmp_path)
    second = migrate_runtime.build_pipeline_manifest(tmp_path)

    assert first == second
    assert first["manifest_hash"] == migrate_runtime.compute_manifest_hash(first)
    assert first["totals"]["files"] == 28
    assert first["totals"]["bytes"] == sum(entry["size"] for entry in first["entries"])
    by_source = {entry["source"]: entry for entry in first["entries"]}
    assert by_source["sessions/active.json"]["destination"] == "var/runtime/sessions/active.json"
    assert by_source["sessions/active.json"]["backup_destination"].startswith(
        "var/migration/backups/session_originals/"
    )
    assert by_source["sessions/active.json.bak"]["destination"].startswith(
        "var/migration/backups/session_backups/"
    )
    assert by_source["static/images/image.png"]["destination"] == (
        "var/runtime/outputs/images/image.png"
    )
    assert by_source["all_file_path/model.pth"]["destination"] == (
        "var/assets/compressor/models/model.pth"
    )
    assert "geometry_generate/dependent_files/BGin.dat" not in by_source
    assert "geometry_generate/CFD_dependent_files/1.5_pre.txt" not in by_source
    assert "geometry_generate/structure_strength_depend_files/strBC.dat" not in by_source


def test_copy_and_verify_archive_raw_sessions_and_only_rewrite_known_fields(tmp_path):
    legacy_csv = tmp_path / "geometry_generate" / "csv_files" / "task" / "scheme.csv"
    session = {
        "conversation_history": [{"role": "user", "content": f"do not rewrite {legacy_csv}"}],
        "current_state": {
            "design_params": {
                "csv_path": str(legacy_csv),
                "scheme_csv_paths": {"1": str(legacy_csv)},
                "image_path": "/static/images/blade.png",
                "description": str(legacy_csv),
            }
        },
    }
    raw = json.dumps(session, ensure_ascii=False).encode("utf-8")
    _write(tmp_path / "sessions" / "session.json", raw)
    backup_raw = b"historical backup bytes"
    _write(tmp_path / "sessions" / "session.json.bak2", backup_raw)
    _write(legacy_csv, b"csv")
    manifest, path = _manifest_path(tmp_path)

    copied = migrate_runtime.copy_pipeline(path, project_root=tmp_path)

    assert copied.copied == manifest["totals"]["files"]
    runtime_session = tmp_path / "var" / "runtime" / "sessions" / "session.json"
    assert runtime_session.read_bytes() == raw
    archived_bak = (
        tmp_path
        / "var"
        / "migration"
        / "backups"
        / "session_backups"
        / "legacy"
        / "session.json.bak2"
    )
    assert archived_bak.read_bytes() == backup_raw
    assert not (tmp_path / "var" / "runtime" / "sessions" / "session.json.bak2").exists()

    summary = migrate_runtime.verify_pipeline(path, project_root=tmp_path, now=100.0)

    assert summary.rewritten_sessions == 1
    migrated = json.loads(runtime_session.read_text(encoding="utf-8"))
    expected_csv = (
        tmp_path
        / "var"
        / "runtime"
        / "components"
        / "compressor"
        / "geometry_generate"
        / "csv_files"
        / "task"
        / "scheme.csv"
    )
    params = migrated["current_state"]["design_params"]
    assert Path(params["csv_path"]) == expected_csv
    assert Path(params["scheme_csv_paths"]["1"]) == expected_csv
    assert params["image_path"] == "/static/images/blade.png"
    assert params["description"] == str(legacy_csv)
    assert (
        migrated["conversation_history"][0]["content"]
        == session["conversation_history"][0]["content"]
    )
    original = (
        tmp_path / "var" / "migration" / "backups" / "session_originals" / "legacy" / "session.json"
    )
    assert original.read_bytes() == raw
    rerun = migrate_runtime.copy_pipeline(path, project_root=tmp_path)
    assert rerun.copied == 0 and rerun.skipped == manifest["totals"]["files"]


def test_verify_rewrites_known_paths_from_a_different_historical_checkout(tmp_path):
    old_csv = r"E:\\old-machine\\Blade_agent\\geometry_generate\\csv_files\\task\\scheme.csv"
    old_plot = "/srv/old/Blade_agent/outputs/optimization/result.png"
    session = {
        "current_state": {
            "design_params": {
                "csv_path": old_csv,
                "plot_path": old_plot,
                "description": old_csv,
            }
        },
        "conversation_history": [{"role": "user", "content": old_plot}],
    }
    _write(
        tmp_path / "sessions" / "historical.json",
        json.dumps(session).encode("utf-8"),
    )
    _manifest, path = _manifest_path(tmp_path)
    migrate_runtime.copy_pipeline(path, project_root=tmp_path)

    summary = migrate_runtime.verify_pipeline(path, project_root=tmp_path, now=100.0)

    assert summary.rewritten_sessions == 1
    migrated = json.loads(
        (tmp_path / "var" / "runtime" / "sessions" / "historical.json").read_text(encoding="utf-8")
    )
    params = migrated["current_state"]["design_params"]
    assert Path(params["csv_path"]) == (
        tmp_path
        / "var"
        / "runtime"
        / "components"
        / "compressor"
        / "geometry_generate"
        / "csv_files"
        / "task"
        / "scheme.csv"
    )
    assert (
        params["plot_path"]
        == (tmp_path / "var" / "runtime" / "outputs" / "optimization" / "result.png").as_posix()
    )
    assert params["description"] == old_csv
    assert migrated["conversation_history"][0]["content"] == old_plot


def test_copy_preflight_rejects_insufficient_space_before_creating_targets(tmp_path):
    source = _write(tmp_path / "outputs" / "large.bin", b"0123456789")
    _manifest, path = _manifest_path(tmp_path)

    with pytest.raises(migrate_runtime.InsufficientSpaceError):
        migrate_runtime.copy_pipeline(
            path,
            project_root=tmp_path,
            disk_usage=lambda _path: SimpleNamespace(free=1),
        )

    assert source.exists()
    assert not (tmp_path / "var" / "runtime" / "outputs" / "large.bin").exists()


def test_copy_conflict_aborts_all_pending_files(tmp_path):
    _write(tmp_path / "outputs" / "a-pending.bin", b"pending")
    _write(tmp_path / "outputs" / "z-conflict.bin", b"source")
    _manifest, path = _manifest_path(tmp_path)
    _write(tmp_path / "var" / "runtime" / "outputs" / "z-conflict.bin", b"different")

    with pytest.raises(migrate_runtime.MigrationConflictError):
        migrate_runtime.copy_pipeline(path, project_root=tmp_path)

    assert not (tmp_path / "var" / "runtime" / "outputs" / "a-pending.bin").exists()


def test_plan_rejects_case_insensitive_destination_collision(tmp_path):
    _write(tmp_path / "outputs" / "Result.BIN")
    _write(tmp_path / "var" / "outputs" / "result.bin")

    with pytest.raises(migrate_runtime.MigrationConflictError, match="case-insensitive"):
        migrate_runtime.build_pipeline_manifest(tmp_path)


def test_source_change_after_manifest_is_rejected(tmp_path):
    source = _write(tmp_path / "outputs" / "result.bin", b"before")
    _manifest, path = _manifest_path(tmp_path)
    source.write_bytes(b"after")

    with pytest.raises(migrate_runtime.VerificationError, match="source changed"):
        migrate_runtime.copy_pipeline(path, project_root=tmp_path)


def test_source_set_change_after_manifest_is_rejected(tmp_path):
    _write(tmp_path / "outputs" / "planned.bin", b"planned")
    _manifest, path = _manifest_path(tmp_path)
    _write(tmp_path / "outputs" / "added-after-plan.bin", b"late")

    with pytest.raises(migrate_runtime.VerificationError, match="source set changed"):
        migrate_runtime.copy_pipeline(path, project_root=tmp_path)


def test_cutover_quarantine_rollback_and_mature_purge(tmp_path):
    source = _write(tmp_path / "outputs" / "result.bin", b"result")
    manifest, path = _manifest_path(tmp_path)
    migrate_runtime.copy_pipeline(path, project_root=tmp_path)
    migrate_runtime.verify_pipeline(path, project_root=tmp_path, now=10.0)
    captured = {}

    def runner(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        return subprocess.CompletedProcess(command, 0, stdout=b"green", stderr=b"")

    migrate_runtime.run_cutover(
        path,
        ["validator", "--all"],
        project_root=tmp_path,
        runner=runner,
        now=20.0,
    )
    assert captured["env"]["ENGINE_AGENT_DISABLE_LEGACY_FALLBACK"] == "1"
    assert captured["env"]["ENGINE_AGENT_ALLOW_LEGACY_PATHS"] == "0"
    first = migrate_runtime.quarantine_pipeline(
        path,
        project_root=tmp_path,
        timestamp="19700101T000100Z",
        now=60.0,
    )
    assert not source.exists()
    assert (first.root / "outputs" / "result.bin").read_bytes() == b"result"

    with pytest.raises(migrate_runtime.PurgeError, match="retention"):
        migrate_runtime.purge_pipeline(
            path,
            manifest_hash=manifest["manifest_hash"],
            project_root=tmp_path,
            now=60.0 + 6 * 24 * 60 * 60,
        )

    rolled_back = migrate_runtime.rollback_pipeline(path, project_root=tmp_path, now=70.0)
    assert rolled_back.moved == 1
    assert source.read_bytes() == b"result"

    second = migrate_runtime.quarantine_pipeline(
        path,
        project_root=tmp_path,
        timestamp="19700101T000200Z",
        now=120.0,
    )
    purged = migrate_runtime.purge_pipeline(
        path,
        manifest_hash=manifest["manifest_hash"],
        project_root=tmp_path,
        now=120.0 + 7 * 24 * 60 * 60,
    )
    assert purged.deleted == 1
    assert not second.root.exists()
    assert not source.exists()
    assert (tmp_path / "var" / "runtime" / "outputs" / "result.bin").read_bytes() == b"result"


def test_purge_requires_exact_manifest_hash_and_quarantine_set(tmp_path):
    _write(tmp_path / "outputs" / "result.bin", b"result")
    manifest, path = _manifest_path(tmp_path)
    migrate_runtime.copy_pipeline(path, project_root=tmp_path)
    migrate_runtime.verify_pipeline(path, project_root=tmp_path, now=1.0)
    migrate_runtime.run_cutover(
        path,
        ["validator"],
        project_root=tmp_path,
        runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0, b"", b""),
        now=2.0,
    )
    quarantine = migrate_runtime.quarantine_pipeline(
        path,
        project_root=tmp_path,
        timestamp="19700101T000003Z",
        now=3.0,
    )
    _write(quarantine.root / "unexpected.bin", b"extra")

    with pytest.raises(migrate_runtime.PurgeError, match="manifest hash"):
        migrate_runtime.purge_pipeline(
            path,
            manifest_hash="0" * 64,
            project_root=tmp_path,
            now=3.0 + 8 * 24 * 60 * 60,
        )
    with pytest.raises(migrate_runtime.PurgeError, match="set mismatch"):
        migrate_runtime.purge_pipeline(
            path,
            manifest_hash=manifest["manifest_hash"],
            project_root=tmp_path,
            now=3.0 + 8 * 24 * 60 * 60,
        )
