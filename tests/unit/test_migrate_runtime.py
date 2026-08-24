from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts import migrate_runtime


def _write(path: Path, content: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_plan_subcommand_writes_manifest_without_copying_data(tmp_path, capsys):
    source = _write(tmp_path / "sessions" / "session-one.json", b"session")

    result = migrate_runtime.main(["plan", "--project-root", str(tmp_path)])

    assert result == 0
    assert source.read_bytes() == b"session"
    assert not (tmp_path / "var" / "runtime" / "sessions" / source.name).exists()
    manifests = list((tmp_path / "var" / "migration" / "manifests").glob("*.json"))
    assert len(manifests) == 1
    output = capsys.readouterr().out
    assert "planned:" in output
    assert "files=1" in output


def test_apply_copies_only_whitelisted_generated_data(tmp_path):
    session = _write(tmp_path / "sessions" / "one.json", b"session")
    _write(tmp_path / "sessions" / "ignored.bak", b"backup")
    output = _write(tmp_path / "outputs" / "images" / "blade.png", b"png")
    csv_file = _write(
        tmp_path / "geometry_generate" / "csv_files" / "task" / "scheme.csv",
        b"csv",
    )
    dependency = _write(
        tmp_path / "geometry_generate" / "dependent_files" / "template.txt",
        b"template",
    )
    executable = _write(
        tmp_path / "geometry_generate" / "structure_strength_depend_files" / "solver.exe",
        b"exe",
    )
    scene = _write(
        tmp_path / "Web_flow _visualization_V3" / "static" / "scene_123.html",
        b"html",
    )
    _write(
        tmp_path / "Web_flow _visualization_V3" / "static" / "index.html",
        b"asset",
    )

    plan = migrate_runtime.build_migration_plan(tmp_path)
    summary = migrate_runtime.apply_migration(plan)

    assert summary.copied == 4
    assert (tmp_path / "var" / "sessions" / session.name).read_bytes() == b"session"
    assert (tmp_path / "var" / "outputs" / "images" / output.name).read_bytes() == b"png"
    assert (
        tmp_path / "var" / "geometry_generate" / "csv_files" / "task" / csv_file.name
    ).read_bytes() == b"csv"
    assert (tmp_path / "var" / "scenes" / scene.name).read_bytes() == b"html"
    assert not (tmp_path / "var" / "sessions" / "ignored.bak").exists()
    assert dependency.read_bytes() == b"template"
    assert executable.read_bytes() == b"exe"
    assert not (tmp_path / "var" / "geometry_generate" / "dependent_files").exists()


def test_area_limits_apply_and_sources_are_never_removed(tmp_path):
    session = _write(tmp_path / "sessions" / "one.json", b"session")
    output = _write(tmp_path / "outputs" / "report.json", b"output")

    plan = migrate_runtime.build_migration_plan(tmp_path, areas=["sessions"])
    summary = migrate_runtime.apply_migration(plan)

    assert summary.copied == 1
    assert session.exists() and output.exists()
    assert (tmp_path / "var" / "sessions" / "one.json").exists()
    assert not (tmp_path / "var" / "outputs" / "report.json").exists()


def test_completed_copy_is_identified_by_hash_and_skipped_on_rerun(tmp_path):
    source = _write(tmp_path / "outputs" / "nested" / "result.bin", b"stable")
    first_plan = migrate_runtime.build_migration_plan(tmp_path, areas=["outputs"])
    first = migrate_runtime.apply_migration(first_plan)
    destination = tmp_path / "var" / "outputs" / "nested" / "result.bin"
    first_mtime = destination.stat().st_mtime_ns

    second_plan = migrate_runtime.build_migration_plan(tmp_path, areas=["outputs"])
    second = migrate_runtime.apply_migration(second_plan)

    assert first.copied == 1
    assert len(second_plan.current) == 1
    assert second.copied == 0 and second.skipped == 1
    assert destination.stat().st_mtime_ns == first_mtime
    assert destination.read_bytes() == source.read_bytes()


def test_interrupted_apply_can_resume_from_content_signatures(tmp_path, monkeypatch):
    _write(tmp_path / "outputs" / "first.bin", b"first")
    _write(tmp_path / "outputs" / "second.bin", b"second")
    plan = migrate_runtime.build_migration_plan(tmp_path, areas=["outputs"])
    original_copy = migrate_runtime._atomic_copy
    calls = 0

    def interrupt_after_first(item, data_dir):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return original_copy(item, data_dir)

    monkeypatch.setattr(migrate_runtime, "_atomic_copy", interrupt_after_first)
    with pytest.raises(KeyboardInterrupt):
        migrate_runtime.apply_migration(plan)

    monkeypatch.setattr(migrate_runtime, "_atomic_copy", original_copy)
    resumed_plan = migrate_runtime.build_migration_plan(tmp_path, areas=["outputs"])
    resumed = migrate_runtime.apply_migration(resumed_plan)

    assert len(resumed_plan.current) == 1
    assert len(resumed_plan.pending) == 1
    assert resumed.copied == 1 and resumed.skipped == 1
    assert (tmp_path / "var" / "outputs" / "first.bin").read_bytes() == b"first"
    assert (tmp_path / "var" / "outputs" / "second.bin").read_bytes() == b"second"


def test_conflict_aborts_before_copying_any_pending_file(tmp_path):
    _write(tmp_path / "outputs" / "a-pending.txt", b"pending")
    _write(tmp_path / "outputs" / "z-conflict.txt", b"source")
    _write(tmp_path / "var" / "outputs" / "z-conflict.txt", b"different")

    plan = migrate_runtime.build_migration_plan(tmp_path, areas=["outputs"])

    assert len(plan.conflicts) == 1
    with pytest.raises(migrate_runtime.MigrationConflictError):
        migrate_runtime.apply_migration(plan)
    assert not (tmp_path / "var" / "outputs" / "a-pending.txt").exists()


def test_source_change_after_plan_is_refused(tmp_path):
    source = _write(tmp_path / "sessions" / "one.json", b"before")
    plan = migrate_runtime.build_migration_plan(tmp_path, areas=["sessions"])
    source.write_bytes(b"after-and-different-size")

    with pytest.raises(migrate_runtime.MigrationError, match="source changed"):
        migrate_runtime.apply_migration(plan)
    assert not (tmp_path / "var" / "sessions" / "one.json").exists()


def test_overlapping_source_and_destination_is_refused(tmp_path):
    _write(tmp_path / "outputs" / "result.txt", b"data")

    with pytest.raises(migrate_runtime.UnsafePathError, match="overlap"):
        migrate_runtime.build_migration_plan(
            tmp_path,
            data_dir=tmp_path,
            areas=["outputs"],
        )


def test_symlink_in_selected_source_is_refused_when_supported(tmp_path):
    source = _write(tmp_path / "outside.txt", b"outside")
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    link = outputs / "linked.txt"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    with pytest.raises(migrate_runtime.UnsafePathError, match="symlink"):
        migrate_runtime.build_migration_plan(tmp_path, areas=["outputs"])


def test_explicit_data_directory_is_honored_and_rejects_symlink_component(tmp_path):
    _write(tmp_path / "sessions" / "one.json", b"session")
    configured = tmp_path / "custom-data"
    plan = migrate_runtime.build_migration_plan(tmp_path, data_dir=configured, areas=["sessions"])
    assert plan.data_dir == configured

    real_directory = tmp_path / "real-data"
    real_directory.mkdir()
    linked_directory = tmp_path / "linked-data"
    try:
        linked_directory.symlink_to(real_directory, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symbolic links are unavailable")
    with pytest.raises(migrate_runtime.UnsafePathError, match="symlink"):
        migrate_runtime.build_migration_plan(
            tmp_path, data_dir=linked_directory, areas=["sessions"]
        )
