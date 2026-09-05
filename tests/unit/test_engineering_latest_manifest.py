from pathlib import Path
import json

from engine_agent.agents.session.repository import SqliteSessionRepository
from engine_agent.engineering.compressor.component import build_compressor_runtime
from engine_agent.engineering.compressor.geometry.status import find_latest_result_version
from engine_agent.engineering.compressor.cfd.service import cfd_status_check_tool
from engine_agent.engineering.compressor.paths import VersionedPaths
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.platform.run_manager import RunManager
from engine_agent.tooling import ExecutionContext


def _stack(tmp_path):
    settings = Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": "runtime"},
        project_root=tmp_path,
        warn_legacy=False,
    )
    runtime_paths = RuntimePaths.from_settings(settings)
    repository = SqliteSessionRepository(
        runtime_paths.state_db,
        runtime_root=runtime_paths.data_dir,
    )
    run_manager = RunManager(runtime_paths, repository)
    engineering = build_compressor_runtime(settings, runtime_paths)
    return runtime_paths, repository, run_manager, engineering


def _save_result(
    repository,
    *,
    run_id,
    artifact_id,
    session_id,
    task_id,
    scheme_index,
    version,
    kind,
    status="succeeded",
    attempt=1,
    finished_at=None,
    metadata=None,
):
    result_path = f"runs/{run_id}/result"
    repository.save_run(
        run_id=run_id,
        session_id=session_id,
        design_task_id=task_id,
        scheme_index=scheme_index,
        design_version=version,
        attempt=attempt,
        kind=kind,
        status=status,
        result_path=result_path,
        finished_at=finished_at,
        metadata=metadata,
    )
    if status != "succeeded":
        return
    suffix = "/blade.geomTurbo" if kind == "geomturbo" else ""
    artifact_path = Path(repository.runtime_root) / f"{result_path}{suffix}"
    if suffix:
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text(f"geometry:{run_id}", encoding="utf-8")
        size_bytes, sha256 = RunManager._file_digest(artifact_path)
    else:
        artifact_path.mkdir(parents=True, exist_ok=True)
        (artifact_path / "result.dat").write_text(f"result:{run_id}", encoding="utf-8")
        size_bytes, sha256 = RunManager._directory_digest(artifact_path)
    repository.save_artifact(
        artifact_id=artifact_id,
        session_id=session_id,
        run_id=run_id,
        design_task_id=task_id,
        scheme_index=scheme_index,
        design_version=version,
        role="result",
        kind=kind,
        name="blade.geomTurbo" if suffix else "result",
        relative_path=f"{result_path}{suffix}",
        size_bytes=size_bytes,
        sha256=sha256,
        is_directory=not suffix,
        status="published",
        retention_class="successful_result",
    )


def test_latest_result_uses_session_scoped_db_manifest_without_scanning(monkeypatch, tmp_path):
    runtime_paths, repository, run_manager, engineering = _stack(tmp_path)
    task_id = "task_20260721_120000"
    _save_result(
        repository,
        run_id="r_1111111111111111",
        artifact_id="a_1111111111111111",
        session_id="session-1",
        task_id=task_id,
        scheme_index=2,
        version=1,
        kind="cfd",
        finished_at="2026-07-21T01:00:00+00:00",
    )
    _save_result(
        repository,
        run_id="r_2222222222222222",
        artifact_id="a_2222222222222222",
        session_id="session-1",
        task_id=task_id,
        scheme_index=2,
        version=2,
        kind="cfd",
        finished_at="2026-07-21T02:00:00+00:00",
    )
    _save_result(
        repository,
        run_id="r_3333333333333333",
        artifact_id="a_3333333333333333",
        session_id="session-1",
        task_id=task_id,
        scheme_index=2,
        version=3,
        kind="cfd",
        status="failed",
    )
    _save_result(
        repository,
        run_id="r_9999999999999999",
        artifact_id="a_9999999999999999",
        session_id="session-other",
        task_id=task_id,
        scheme_index=2,
        version=9,
        kind="cfd",
    )

    def forbid_scan(*_args, **_kwargs):
        raise AssertionError("production latest lookup must not scan directories")

    monkeypatch.setattr(VersionedPaths, "find_latest_cfd_result_legacy", forbid_scan)
    execution = ExecutionContext(
        session_id="session-1",
        execution_id="exec-1",
        turn_id="turn-1",
        metadata={"run_manager": run_manager, "session_repository": repository},
    )
    with engineering.bind(execution):
        result = engineering.paths.versioned.find_latest_cfd_result(task_id, 2)
        version = find_latest_result_version(task_id, 2, "cfd")

    expected = runtime_paths.run_dir("r_2222222222222222", "result")
    assert result == (str(expected), 2)
    assert version == 2


def test_latest_retry_and_geomturbo_path_come_from_exact_manifest_rows(tmp_path):
    runtime_paths, repository, run_manager, engineering = _stack(tmp_path)
    task_id = "task_20260721_130000"
    _save_result(
        repository,
        run_id="r_aaaaaaaaaaaaaaaa",
        artifact_id="a_aaaaaaaaaaaaaaaa",
        session_id="session-1",
        task_id=task_id,
        scheme_index=1,
        version=4,
        kind="geomturbo",
        attempt=1,
        finished_at="2026-07-21T01:00:00+00:00",
    )
    _save_result(
        repository,
        run_id="r_bbbbbbbbbbbbbbbb",
        artifact_id="a_bbbbbbbbbbbbbbbb",
        session_id="session-1",
        task_id=task_id,
        scheme_index=1,
        version=4,
        kind="geomturbo",
        attempt=2,
        finished_at="2026-07-21T02:00:00+00:00",
    )
    execution = ExecutionContext(
        session_id="session-1",
        execution_id="exec-2",
        turn_id="turn-2",
        metadata={"run_manager": run_manager},
    )

    with engineering.bind(execution):
        result = engineering.paths.versioned.find_latest_geomturbo(task_id, 1)

    expected = runtime_paths.run_dir(
        "r_bbbbbbbbbbbbbbbb",
        "result",
        "blade.geomTurbo",
    )
    assert result == (str(expected), 4)


def test_production_latest_has_no_implicit_filesystem_fallback(monkeypatch, tmp_path):
    task_id = "task_20260721_140000"
    monkeypatch.setattr(VersionedPaths, "GEOMETRY_DIR", str(tmp_path / "geometry"))
    legacy = (
        tmp_path / "geometry" / "geomturbo_files" / task_id / "scheme1_v8" / "scheme1_v8.geomTurbo"
    )
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("unregistered", encoding="utf-8")

    assert VersionedPaths.find_latest_geomturbo(task_id, 1) is None
    assert VersionedPaths.find_latest_geomturbo_legacy(task_id, 1) == (str(legacy), 8)


def test_latest_manifest_skips_tampered_record_and_ignores_orphan_tree(tmp_path):
    runtime_paths, repository, run_manager, engineering = _stack(tmp_path)
    task_id = "task_20260721_150000"
    _save_result(
        repository,
        run_id="r_4444444444444444",
        artifact_id="a_4444444444444444",
        session_id="session-1",
        task_id=task_id,
        scheme_index=1,
        version=1,
        kind="cfd",
    )
    _save_result(
        repository,
        run_id="r_5555555555555555",
        artifact_id="a_5555555555555555",
        session_id="session-1",
        task_id=task_id,
        scheme_index=1,
        version=2,
        kind="cfd",
    )
    tampered = runtime_paths.run_dir("r_5555555555555555", "result", "result.dat")
    tampered.write_text("tampered", encoding="utf-8")
    orphan = runtime_paths.run_dir("r_ffffffffffffffff", "result")
    orphan.mkdir(parents=True)
    (orphan / "result.dat").write_text("newer but unregistered", encoding="utf-8")

    execution = ExecutionContext(
        session_id="session-1",
        execution_id="exec-3",
        turn_id="turn-3",
        metadata={"run_manager": run_manager},
    )
    with engineering.bind(execution):
        result = engineering.paths.versioned.find_latest_cfd_result(task_id, 1)

    assert result == (str(runtime_paths.run_dir("r_4444444444444444", "result")), 1)


def test_production_status_projects_verified_artifact_urls_without_server_paths(tmp_path):
    runtime_paths, repository, run_manager, engineering = _stack(tmp_path)
    task_id = "task_20260721_160000"
    _save_result(
        repository,
        run_id="r_6666666666666666",
        artifact_id="a_6666666666666666",
        session_id="session-1",
        task_id=task_id,
        scheme_index=3,
        version=2,
        kind="cfd",
    )
    execution = ExecutionContext(
        session_id="session-1",
        execution_id="exec-4",
        turn_id="turn-4",
        metadata={"run_manager": run_manager, "session_repository": repository},
    )
    with engineering.bind(execution):
        result = cfd_status_check_tool(3)

    status = result["cfd_status"]
    assert status["source"] == "sqlite_manifest"
    assert status["available"] is True
    assert status["run_id"] == "r_6666666666666666"
    assert status["artifacts"][0]["url"] == "/api/artifacts/a_6666666666666666"
    assert str(runtime_paths.data_dir) not in json.dumps(result)


def test_production_status_uses_exact_design_version_and_preserves_partial_state(tmp_path):
    _, repository, run_manager, engineering = _stack(tmp_path)
    target_task_id = "task_20260721_170000"
    _save_result(
        repository,
        run_id="r_7777777777777777",
        artifact_id="a_7777777777777777",
        session_id="session-1",
        task_id=target_task_id,
        scheme_index=2,
        version=2,
        kind="cfd",
        finished_at="2026-07-21T01:00:00+00:00",
        metadata={"domain_status": "partial"},
    )
    _save_result(
        repository,
        run_id="r_8888888888888888",
        artifact_id="a_8888888888888888",
        session_id="session-1",
        task_id="task_20260721_180000",
        scheme_index=2,
        version=9,
        kind="cfd",
        finished_at="2026-07-21T02:00:00+00:00",
    )
    execution = ExecutionContext(
        session_id="session-1",
        execution_id="exec-5",
        turn_id="turn-5",
        metadata={"run_manager": run_manager, "session_repository": repository},
    )

    with engineering.bind(execution):
        result = cfd_status_check_tool(
            2,
            task_id=target_task_id,
            version=2,
        )

    status = result["cfd_status"]
    assert status["run_id"] == "r_7777777777777777"
    assert status["design_task_id"] == target_task_id
    assert status["design_version"] == 2
    assert status["run_status"] == "partial"
    assert status["publication_status"] == "succeeded"
    assert status["domain_status"] == "partial"
