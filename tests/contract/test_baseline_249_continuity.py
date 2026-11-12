"""Machine-check the exact historical baseline against 0.3 replacements."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_ROOT = PROJECT_ROOT / "tests" / "golden"
BASELINE_PATH = GOLDEN_ROOT / "baseline_249_ids.json"
DISPOSITION_PATH = GOLDEN_ROOT / "baseline_249_disposition.json"
BASELINE_COMMIT = "7f23002edccb8416671917a71793c18fa4a73d5d"


def _normalise_nodeid(nodeid: str) -> str:
    file_part, separator, remainder = nodeid.partition("::")
    if not separator:
        raise AssertionError(f"not a pytest node ID: {nodeid!r}")
    return file_part.replace("\\", "/") + separator + remainder


def _collect_current_nonexternal_ids() -> set[str]:
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(PROJECT_ROOT / "src")
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "--ignore=tests/external",
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    collected = set()
    for line in completed.stdout.splitlines():
        file_part, separator, _remainder = line.partition("::")
        if separator and file_part.replace("\\", "/").startswith("tests/"):
            collected.add(_normalise_nodeid(line.strip()))
    return collected


def test_baseline_249_manifest_and_dispositions_are_live():
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    dispositions = json.loads(DISPOSITION_PATH.read_text(encoding="utf-8"))

    assert baseline["schema_version"] == 1
    assert baseline["baseline_commit"] == BASELINE_COMMIT
    assert baseline["collected_count"] == 249
    baseline_ids = baseline["node_ids"]
    assert len(baseline_ids) == len(set(baseline_ids)) == 249
    assert all(nodeid == _normalise_nodeid(nodeid) for nodeid in baseline_ids)

    assert dispositions["schema_version"] == 1
    assert dispositions["baseline_commit"] == BASELINE_COMMIT
    assert set(dispositions["disposition_definitions"]) == {
        "unchanged",
        "replaced",
        "superseded_by_PLAN",
        "removed_by_request",
    }
    assert all(
        isinstance(definition, str) and definition.strip()
        for definition in dispositions["disposition_definitions"].values()
    )

    entries = dispositions["entries"]
    assert len(entries) == 249
    assert {entry["baseline_id"] for entry in entries} == set(baseline_ids)
    counts = Counter(entry["disposition"] for entry in entries)
    assert counts == Counter(
        {"unchanged": 166, "replaced": 26, "superseded_by_PLAN": 29, "removed_by_request": 28}
    )
    assert dispositions["counts"] == {
        "replaced": 26,
        "superseded_by_PLAN": 29,
        "total": 249,
        "unchanged": 166,
        "removed_by_request": 28,
    }

    current_ids = _collect_current_nonexternal_ids()
    unchanged_ids = {
        entry["baseline_id"] for entry in entries if entry["disposition"] == "unchanged"
    }
    assert set(baseline_ids) & current_ids == unchanged_ids

    for entry in entries:
        assert isinstance(entry["reason_code"], str) and entry["reason_code"].strip()
        assert isinstance(entry["reason"], str) and entry["reason"].strip()
        replacements = entry["replacement_ids"]
        if entry["disposition"] == "removed_by_request":
            assert replacements == []
            assert entry["baseline_id"] not in current_ids
            assert entry["reason_code"] == "scripts_removed_by_user_20261112"
            continue
        assert isinstance(replacements, list) and replacements
        assert len(replacements) == len(set(replacements))
        assert set(replacements) <= current_ids
        if entry["disposition"] == "unchanged":
            assert replacements == [entry["baseline_id"]]


def test_baseline_249_goldens_are_canonical_json():
    for path in (BASELINE_PATH, DISPOSITION_PATH):
        raw = path.read_text(encoding="utf-8")
        canonical = json.dumps(json.loads(raw), ensure_ascii=False, indent=2) + "\n"
        assert raw == canonical
