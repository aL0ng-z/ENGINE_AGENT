"""Keep validation runs from leaving bytecode caches in the source tree."""

from __future__ import annotations

import os
import sys
from pathlib import Path
import shutil

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CACHE_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
SCANNED_ROOTS = tuple(
    PROJECT_ROOT / name for name in (".github", "docs", "resources", "scripts", "src", "tests")
)


def _remove_validation_caches() -> None:
    targets = []
    root_cache = PROJECT_ROOT / ".pytest_cache"
    if root_cache.is_dir():
        targets.append(root_cache)
    for root in SCANNED_ROOTS:
        if root.is_dir():
            targets.extend(
                path for path in root.rglob("*") if path.is_dir() and path.name in CACHE_NAMES
            )
    for target in sorted(set(targets), key=lambda path: len(path.parts), reverse=True):
        shutil.rmtree(target, ignore_errors=True)


def pytest_sessionstart(session) -> None:  # noqa: ARG001
    _remove_validation_caches()


def pytest_sessionfinish(session, exitstatus) -> None:  # noqa: ARG001
    _remove_validation_caches()
