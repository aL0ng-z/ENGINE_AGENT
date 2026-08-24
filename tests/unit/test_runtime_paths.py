from pathlib import Path

import pytest

from engine_agent.engineering.compressor.paths import CompressorPaths
from engine_agent.platform.paths import (
    RuntimePaths,
    generate_design_id,
    generate_run_id,
    validate_design_id,
    validate_run_id,
)
from engine_agent.platform.settings import Settings


def _runtime(tmp_path, *, allow_legacy=False):
    return RuntimePaths(
        project_root=tmp_path,
        data_dir=tmp_path / "var" / "runtime",
        allow_legacy=allow_legacy,
    )


def test_write_paths_are_always_under_new_data_root(tmp_path):
    paths = _runtime(tmp_path)

    session_path = paths.write_path("sessions", "session-1.json")
    output_path = paths.write_path("outputs", "reports", "result.json")

    assert session_path == (tmp_path / "var" / "runtime" / "sessions" / "session-1.json").resolve()
    assert (
        output_path
        == (tmp_path / "var" / "runtime" / "outputs" / "reports" / "result.json").resolve()
    )
    assert paths.images_dir == (tmp_path / "var" / "runtime" / "outputs" / "images").resolve()
    assert not (tmp_path / "var").exists()


def test_canonical_runtime_layout_is_derived_without_implicit_creation(tmp_path):
    paths = _runtime(tmp_path)
    runtime = (tmp_path / "var" / "runtime").resolve()

    assert paths.state_dir == runtime / "state"
    assert paths.state_db == runtime / "state" / "engine_agent.sqlite3"
    assert paths.designs_dir == runtime / "designs"
    assert paths.runs_dir == runtime / "runs"
    assert paths.cache_dir == runtime / "cache"
    assert paths.scenes_dir == runtime / "cache" / "scenes"
    assert paths.diagnostics_dir == runtime / "diagnostics"
    assert paths.trash_dir == runtime / "trash"
    assert not runtime.exists()


def test_ensure_layout_creates_only_canonical_directories(tmp_path):
    paths = _runtime(tmp_path)

    paths.ensure_layout()
    paths.ensure_layout()

    assert paths.state_db.exists() is False
    assert {
        path.relative_to(paths.data_dir).as_posix()
        for path in paths.data_dir.rglob("*")
        if path.is_dir()
    } == {
        "cache",
        "cache/scenes",
        "designs",
        "diagnostics",
        "runs",
        "state",
        "trash",
    }
    assert not paths.sessions_dir.exists()
    assert not paths.outputs_dir.exists()


def test_short_design_and_run_ids_are_strict_and_collision_resistant():
    design_ids = {generate_design_id() for _ in range(32)}
    run_ids = {generate_run_id() for _ in range(32)}

    assert len(design_ids) == 32
    assert len(run_ids) == 32
    assert all(validate_design_id(value) == value for value in design_ids)
    assert all(validate_run_id(value) == value for value in run_ids)

    for invalid in (
        "d_0123456789abcde",
        "d_0123456789ABCDEf",
        "r_0123456789abcdef",
        "../d_0123456789abcdef",
        "",
        None,
    ):
        with pytest.raises(ValueError):
            validate_design_id(invalid)
    for invalid in (
        "r_0123456789abcde",
        "r_0123456789ABCDEf",
        "d_0123456789abcdef",
        "../r_0123456789abcdef",
        "",
        None,
    ):
        with pytest.raises(ValueError):
            validate_run_id(invalid)


def test_design_and_run_paths_validate_ids_and_never_create_directories(tmp_path):
    paths = _runtime(tmp_path)
    design_id = "d_0123456789abcdef"
    run_id = "r_fedcba9876543210"

    assert paths.design_dir(design_id, "scheme_0001", "v0001") == (
        paths.designs_dir / design_id / "scheme_0001" / "v0001"
    )
    assert paths.run_dir(run_id, "work", "solver.def") == (
        paths.runs_dir / run_id / "work" / "solver.def"
    )
    assert not paths.data_dir.exists()
    with pytest.raises(ValueError):
        paths.design_dir("../escape")
    with pytest.raises(ValueError, match="escapes"):
        paths.design_dir(design_id, "..", "escape")
    with pytest.raises(ValueError):
        paths.run_dir("r_0000000000000000", "..", "..", "escape")


def test_new_runtime_areas_do_not_attempt_legacy_fallback(tmp_path):
    paths = _runtime(tmp_path, allow_legacy=True)

    assert paths.read_candidates("runs", "r_0123456789abcdef") == (
        paths.runs_dir / "r_0123456789abcdef",
    )


def test_read_lookup_uses_only_new_path_by_default(tmp_path):
    paths = _runtime(tmp_path)
    legacy = tmp_path / "sessions" / "session-1.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy", encoding="utf-8")

    assert paths.find_existing("sessions", "session-1.json") is None

    current = tmp_path / "var" / "runtime" / "sessions" / "session-1.json"
    current.parent.mkdir(parents=True)
    current.write_text("current", encoding="utf-8")

    assert paths.find_existing("sessions", "session-1.json") == current.resolve()
    assert tuple(paths.iter_existing("sessions", "session-1.json")) == (current.resolve(),)


def test_migration_can_explicitly_enable_read_only_legacy_lookup(tmp_path):
    paths = _runtime(tmp_path, allow_legacy=True)
    legacy = tmp_path / "sessions" / "session-1.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy", encoding="utf-8")

    assert paths.find_existing("sessions", "session-1.json") == legacy.resolve()


def test_legacy_lookup_does_not_create_or_modify_directories(tmp_path):
    paths = _runtime(tmp_path, allow_legacy=True)

    assert paths.find_existing("outputs", "missing.json") is None
    assert not (tmp_path / "outputs").exists()
    assert not (tmp_path / "var").exists()


def test_create_parent_only_mutates_new_runtime_root(tmp_path):
    paths = _runtime(tmp_path)
    target = paths.write_path(
        "outputs",
        "reports",
        "task-1",
        "result.csv",
        create_parent=True,
    )

    assert target.parent.is_dir()
    assert not (tmp_path / "geometry_generate").exists()


@pytest.mark.parametrize("part", ["../escape", Path("..") / "escape"])
def test_runtime_paths_reject_traversal(tmp_path, part):
    paths = _runtime(tmp_path)
    with pytest.raises(ValueError, match="escapes"):
        paths.write_path("sessions", part)
    with pytest.raises(ValueError, match="escapes"):
        paths.read_candidates("sessions", part)


def test_runtime_paths_reject_unknown_area(tmp_path):
    paths = _runtime(tmp_path)
    with pytest.raises(ValueError, match="Unknown runtime area"):
        paths.write_path("unknown")


def test_runtime_area_symlink_cannot_escape_data_root(tmp_path):
    data_dir = tmp_path / "var" / "runtime"
    outside = tmp_path / "outside"
    data_dir.mkdir(parents=True)
    outside.mkdir()
    linked_area = data_dir / "sessions"
    try:
        linked_area.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symbolic links are unavailable")

    paths = RuntimePaths(project_root=tmp_path, data_dir=data_dir)

    with pytest.raises(ValueError, match="outside configured data root"):
        paths.write_path("sessions", "escaped.json")
    assert not (outside / "escaped.json").exists()


def test_legacy_area_symlink_cannot_escape_project_root(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    linked_area = project_root / "sessions"
    try:
        linked_area.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symbolic links are unavailable")

    paths = RuntimePaths(
        project_root=project_root,
        data_dir=project_root / "var" / "runtime",
        allow_legacy=True,
    )

    with pytest.raises(ValueError, match="outside configured project root"):
        paths.read_candidates("sessions", "legacy.json")


def test_compressor_paths_own_asset_roots_and_reject_escape(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path)
    assets = CompressorPaths.from_settings(settings)

    assert (
        assets.root("models") == (tmp_path / "var" / "assets" / "compressor" / "models").resolve()
    )
    assert (
        assets.path("geometry", "1.5.geomTurbo")
        == (tmp_path / "var" / "assets" / "compressor" / "geometry" / "1.5.geomTurbo").resolve()
    )
    with pytest.raises(ValueError, match="escapes"):
        assets.path("cfx", "..", "outside.def")
    with pytest.raises(ValueError, match="Unknown compressor asset area"):
        assets.root("turbine")
