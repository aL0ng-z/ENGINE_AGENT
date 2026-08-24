from pathlib import Path
import os
import subprocess
import sys

from engine_agent.engineering.compressor.paths import CFDPaths, VersionedPaths

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _configure_roots(monkeypatch, tmp_path):
    runtime_geometry = tmp_path / "var" / "geometry_generate"
    runtime_designs = tmp_path / "var" / "designs"
    legacy_geometry = tmp_path / "geometry_generate"
    monkeypatch.setattr(VersionedPaths, "GEOMETRY_DIR", str(runtime_geometry))
    monkeypatch.setattr(VersionedPaths, "DESIGNS_DIR", str(runtime_designs))
    monkeypatch.setattr(VersionedPaths, "LEGACY_GEOMETRY_DIR", str(legacy_geometry))
    monkeypatch.setattr(VersionedPaths, "ALLOW_LEGACY", True)
    return runtime_geometry, legacy_geometry


def test_orchestration_reuses_low_level_path_and_control_objects(tmp_path):
    from engine_agent.engineering.compressor.component import build_compressor_runtime
    from engine_agent.platform import RuntimePaths, Settings

    first_settings = Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": "runtime-first"},
        project_root=tmp_path,
        warn_legacy=False,
    )
    second_settings = Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": "runtime-second"},
        project_root=tmp_path,
        warn_legacy=False,
    )
    first = build_compressor_runtime(
        first_settings,
        RuntimePaths.from_settings(first_settings),
    )
    second = build_compressor_runtime(
        second_settings,
        RuntimePaths.from_settings(second_settings),
    )

    assert issubclass(first.paths.cfd, CFDPaths)
    assert issubclass(first.paths.versioned, VersionedPaths)
    assert first.paths.cfd is not second.paths.cfd
    assert first.paths.versioned is not second.paths.versioned
    assert first.simulation_controller is not second.simulation_controller


def test_versioned_writes_use_runtime_root_and_do_not_touch_legacy(monkeypatch, tmp_path):
    runtime_geometry, legacy_geometry = _configure_roots(monkeypatch, tmp_path)
    task_id = "task_20260711_120000"
    legacy_csv = legacy_geometry / "csv_files" / task_id / "scheme2_v3.csv"
    legacy_csv.parent.mkdir(parents=True)
    legacy_csv.write_text("legacy", encoding="utf-8")

    assert VersionedPaths.find_existing_versioned_csv_path(task_id, 2, 3) is None
    assert (
        Path(VersionedPaths.find_existing_versioned_csv_path_legacy(task_id, 2, 3)).resolve()
        == legacy_csv.resolve()
    )

    runtime_csv = Path(VersionedPaths.get_versioned_csv_path(task_id, 2, 3))
    assert (
        runtime_csv.resolve()
        == (
            tmp_path
            / "var"
            / "designs"
            / VersionedPaths.get_design_storage_id(task_id)
            / "scheme_0002"
            / "v0003"
            / "scheme2_v3.csv"
        ).resolve()
    )
    assert runtime_csv.parent.is_dir()
    assert legacy_csv.read_text(encoding="utf-8") == "legacy"


def test_read_lookup_prefers_runtime_before_legacy(monkeypatch, tmp_path):
    runtime_geometry, legacy_geometry = _configure_roots(monkeypatch, tmp_path)
    task_id = "task_20260711_120000"
    relative = Path("csv_files") / task_id / "scheme1_v1.csv"
    runtime_csv = Path(VersionedPaths.get_versioned_csv_path(task_id, 1, 1))
    legacy_csv = legacy_geometry / relative
    runtime_csv.parent.mkdir(parents=True, exist_ok=True)
    legacy_csv.parent.mkdir(parents=True)
    runtime_csv.write_text("runtime", encoding="utf-8")
    legacy_csv.write_text("legacy", encoding="utf-8")

    found = VersionedPaths.find_existing_versioned_csv_path(task_id, 1, 1)

    assert Path(found).resolve() == runtime_csv.resolve()


def test_missing_read_lookup_has_no_directory_side_effect(monkeypatch, tmp_path):
    runtime_geometry, legacy_geometry = _configure_roots(monkeypatch, tmp_path)

    found = VersionedPaths.find_existing_versioned_structural_dir("task_20260711_120000", 1, 1)

    assert found is None
    assert not runtime_geometry.exists()
    assert not legacy_geometry.exists()


def test_opted_in_unversioned_cfd_read_candidates_are_read_only(monkeypatch, tmp_path):
    runtime_geometry = tmp_path / "var" / "geometry_generate"
    legacy_geometry = tmp_path / "geometry_generate"
    monkeypatch.setattr(CFDPaths, "CFD_RESULTS_DIR", str(runtime_geometry / "cfd_results"))
    monkeypatch.setattr(CFDPaths, "LEGACY_GEOMETRY_DIR", str(legacy_geometry))
    monkeypatch.setattr(CFDPaths, "ALLOW_LEGACY", True)
    legacy_task = legacy_geometry / "cfd_results" / "task_20260711_120000"
    legacy_task.mkdir(parents=True)

    assert Path(CFDPaths.find_existing_task_dir("20260711_120000")).resolve() == (
        legacy_task.resolve()
    )
    assert not runtime_geometry.exists()


def test_environment_data_directory_controls_default_engineering_writes(tmp_path):
    data_dir = tmp_path / "configured-data"
    environment = os.environ.copy()
    environment["ENGINE_AGENT_DATA_DIR"] = str(data_dir)
    environment["PYTHONPATH"] = str(PROJECT_ROOT / "src")
    script = (
        "from engine_agent.engineering.compressor.paths import CompressorPaths; "
        "from engine_agent.platform import Settings; "
        "print(CompressorPaths.from_settings(Settings.from_env()).geometry_dir)"
    )

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert (
        Path(completed.stdout.strip()).resolve()
        == (data_dir / "components" / "compressor" / "geometry_generate").resolve()
    )
    assert not data_dir.exists()
