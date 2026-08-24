from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from engine_agent.engineering.compressor.cfd.result_validation import (
    capture_result_fingerprint,
    validate_result_file,
)
from engine_agent.engineering.compressor.cfd import step_solve


def test_missing_and_empty_result_files_are_never_usable(tmp_path):
    result_path = tmp_path / "case.res"
    before = capture_result_fingerprint(result_path)

    missing = validate_result_file(
        result_path,
        before=before,
        load_with_cfx_post=lambda _path: True,
    )
    result_path.write_bytes(b"")
    empty = validate_result_file(
        result_path,
        before=before,
        load_with_cfx_post=lambda _path: True,
    )

    assert not missing.valid
    assert not empty.valid
    assert "不存在" in missing.error
    assert "为空" in empty.error


def test_unchanged_old_result_is_not_misattributed_to_current_run(tmp_path):
    result_path = tmp_path / "case.res"
    result_path.write_bytes(b"old-result")
    before = capture_result_fingerprint(result_path)

    validation = validate_result_file(
        result_path,
        before=before,
        load_with_cfx_post=lambda _path: True,
    )

    assert not validation.valid
    assert not validation.changed
    assert "未由本次运行更新" in validation.error


def test_changed_nonempty_result_must_also_load_in_cfx_post(tmp_path):
    result_path = tmp_path / "case.res"
    before = capture_result_fingerprint(result_path)
    result_path.write_bytes(b"new-result")

    rejected = validate_result_file(
        result_path,
        before=before,
        load_with_cfx_post=lambda _path: False,
    )
    accepted = validate_result_file(
        result_path,
        before=before,
        load_with_cfx_post=lambda _path: True,
    )

    assert not rejected.valid
    assert rejected.changed
    assert not rejected.loadable
    assert accepted.valid
    assert accepted.changed
    assert accepted.loadable


def test_cfx_post_validation_normalizes_paths_and_requires_state_sentinel(
    tmp_path,
    monkeypatch,
):
    result_path = tmp_path / "case.res"
    result_path.write_bytes(b"result")
    captured = {}

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def run_batch(
            self,
            _executable,
            script,
            *,
            cwd,
            expected_outputs,
        ):
            captured["script"] = Path(script).read_text(encoding="utf-8")
            captured["cwd"] = cwd
            captured["expected_outputs"] = list(expected_outputs)
            Path(expected_outputs[0]).write_text("loaded state", encoding="utf-8")
            return SimpleNamespace(succeeded=True)

    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)
    runtime = SimpleNamespace(
        settings=SimpleNamespace(
            cfx_post_executable="cfdpost.exe",
            command_timeout_seconds=30.0,
        ),
        command_runner=object(),
    )

    loaded = step_solve._validate_cfx_post_load(
        result_path,
        str(tmp_path),
        runtime,
    )

    assert loaded is True
    load_line = next(
        line for line in captured["script"].splitlines() if line.startswith(">load ")
    )
    assert "\\" not in load_line
    assert ">savestate mode=overwrite" in captured["script"]
    assert captured["expected_outputs"] == [
        tmp_path / ".engine_agent_validate_result.cst"
    ]
    assert not captured["expected_outputs"][0].exists()
