from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from engine_agent.engineering.compressor.contracts import (
    BLADE_22D_BASELINE,
    BLADE_22D_PARAM_BOUNDS,
)
from engine_agent.engineering.compressor.geometry import step as geometry_step
from engine_agent.engineering.compressor.paths import (
    CompressorPaths,
    DesignVersionConflictError,
    VersionedPaths,
    design_storage_id,
)
from engine_agent.platform.settings import Settings

TASK_ID = "task_20260721_120000_design"


def _bind_design_root(monkeypatch, tmp_path: Path) -> Path:
    designs = tmp_path / "runtime" / "designs"
    monkeypatch.setattr(VersionedPaths, "DESIGNS_DIR", str(designs))
    monkeypatch.setattr(geometry_step, "VersionedPaths", VersionedPaths)
    return designs


def test_design_storage_id_and_version_path_are_stable(monkeypatch, tmp_path):
    designs = _bind_design_root(monkeypatch, tmp_path)
    expected_id = "d_" + hashlib.sha256(TASK_ID.encode("utf-8")).hexdigest()[:16]

    version_dir = Path(VersionedPaths.get_design_version_dir(TASK_ID, 1, 2))
    description = VersionedPaths.describe_design_version(TASK_ID, 1, 2)

    assert design_storage_id(TASK_ID) == expected_id
    assert version_dir == designs / expected_id / "scheme_0001" / "v0002"
    assert description == {
        "design_storage_id": expected_id,
        "design_task_id": TASK_ID,
        "scheme_index": 1,
        "design_version": 2,
        "relative_path": f"designs/{expected_id}/scheme_0001/v0002",
    }


def test_bound_compressor_paths_use_runtime_design_root(tmp_path):
    data_dir = tmp_path / "runtime"
    settings = Settings.from_env(
        {"ENGINE_AGENT_DATA_DIR": str(data_dir)},
        project_root=tmp_path,
        warn_legacy=False,
    )

    paths = CompressorPaths.from_settings(settings)

    assert paths.designs_dir == (data_dir / "designs").resolve()
    assert Path(paths.versioned.DESIGNS_DIR) == paths.designs_dir
    assert Path(paths.versioned.get_versioned_csv_path(TASK_ID, 3, 4)).parent == (
        paths.designs_dir / design_storage_id(TASK_ID) / "scheme_0003" / "v0004"
    )


def test_parameter_csv_is_idempotent_and_rejects_overwrite(monkeypatch, tmp_path):
    designs = _bind_design_root(monkeypatch, tmp_path)
    first = list(BLADE_22D_BASELINE)

    csv_path = Path(geometry_step.save_versioned_scheme_csv(TASK_ID, 1, 1, first))
    original = csv_path.read_bytes()
    retried = geometry_step.save_versioned_scheme_csv(TASK_ID, 1, 1, list(first))

    assert retried == str(csv_path)
    assert csv_path.read_bytes() == original
    assert csv_path.parent == designs / design_storage_id(TASK_ID) / "scheme_0001" / "v0001"
    identity = json.loads((csv_path.parents[2] / "design.json").read_text(encoding="utf-8"))
    assert identity["design_storage_id"] == design_storage_id(TASK_ID)
    assert identity["design_task_id"] == TASK_ID

    changed = list(first)
    changed[-1] = (
        BLADE_22D_PARAM_BOUNDS[-1][1]
        if changed[-1] != BLADE_22D_PARAM_BOUNDS[-1][1]
        else BLADE_22D_PARAM_BOUNDS[-1][0]
    )
    with pytest.raises(DesignVersionConflictError, match="immutable design artifact"):
        geometry_step.save_versioned_scheme_csv(TASK_ID, 1, 1, changed)
    assert csv_path.read_bytes() == original


def test_geometry_publish_and_manifest_are_immutable(monkeypatch, tmp_path):
    _bind_design_root(monkeypatch, tmp_path)
    geometry_step.save_versioned_scheme_csv(TASK_ID, 2, 3, BLADE_22D_BASELINE)
    source = tmp_path / "source.geomTurbo"
    source.write_text("geometry-v1", encoding="utf-8")
    destination = VersionedPaths.get_versioned_geomturbo_path(TASK_ID, 2, 3)

    geometry_step.publish_immutable_design_file(str(source), destination)
    geometry_step.publish_immutable_design_file(str(source), destination)
    manifest_path = geometry_step._publish_design_version_manifest(TASK_ID, 2, 3)
    geometry_step._publish_design_version_manifest(TASK_ID, 2, 3)
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))

    assert manifest["status"] == "succeeded"
    assert manifest["design_storage_id"] == design_storage_id(TASK_ID)
    assert {item["name"] for item in manifest["artifacts"]} == {
        "scheme2_v3.csv",
        "scheme2_v3.geomTurbo",
    }

    source.write_text("geometry-v2", encoding="utf-8")
    with pytest.raises(DesignVersionConflictError, match="immutable design artifact"):
        geometry_step.publish_immutable_design_file(str(source), destination)
    assert Path(destination).read_text(encoding="utf-8") == "geometry-v1"


def test_legacy_design_lookup_is_explicit(monkeypatch, tmp_path):
    designs = _bind_design_root(monkeypatch, tmp_path)
    legacy_geometry = tmp_path / "legacy-geometry"
    monkeypatch.setattr(VersionedPaths, "GEOMETRY_DIR", str(legacy_geometry))
    monkeypatch.setattr(VersionedPaths, "ALLOW_LEGACY", False)
    legacy_csv = legacy_geometry / "csv_files" / TASK_ID / "scheme1_v1.csv"
    legacy_csv.parent.mkdir(parents=True)
    legacy_csv.write_text("legacy", encoding="utf-8")

    assert VersionedPaths.find_existing_versioned_csv_path(TASK_ID, 1, 1) is None
    assert VersionedPaths.find_existing_versioned_csv_path_legacy(TASK_ID, 1, 1) == str(legacy_csv)
    assert not designs.exists()
