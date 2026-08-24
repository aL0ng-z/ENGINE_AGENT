"""Path primitives remain low-level and have no application import side effects."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = PROJECT_ROOT / "src" / "turbo_agent"


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def test_path_modules_have_no_agent_web_or_legacy_dependencies():
    forbidden = (
        "Tools",
        "conversation_memory",
        "turbo_agent.agents",
        "turbo_agent.web",
        "turbo_agent.viewer",
        "turbo_agent.domains",
        "turbo_agent.infrastructure",
        "turbo_agent.simulation",
        "turbo_agent.tools",
    )
    for relative in ("platform/paths.py", "engineering/compressor/paths.py"):
        imports = _imports(PACKAGE_ROOT / relative)
        assert not [
            name
            for name in imports
            if any(name == item or name.startswith(f"{item}.") for item in forbidden)
        ]


def test_importing_path_primitives_does_not_load_orchestration_or_web():
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(PROJECT_ROOT / "src")
    script = """
import sys
from turbo_agent.platform.paths import RuntimePaths
from turbo_agent.engineering.compressor.paths import CompressorPaths, CFDPaths, VersionedPaths
assert not any(name.startswith('turbo_agent.web') for name in sys.modules)
assert 'turbo_agent.engineering.compressor.pipeline' not in sys.modules
assert not any(name == 'Tools' or name.startswith('Tools.') for name in sys.modules)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
