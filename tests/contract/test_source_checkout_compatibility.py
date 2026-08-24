"""Canonical 0.2 CLI discovery works directly from a source checkout."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("function", "expected"),
    [
        ("web_main", "EngineAgent Web service"),
        ("viewer_main", "EngineAgent CFD/structural viewer"),
        ("storage_main", "EngineAgent storage"),
    ],
)
def test_canonical_cli_help_from_source_checkout(function, expected):
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(PROJECT_ROOT / "src")
    script = f"from engine_agent.cli import {function}; " f"{function}(['--help'])"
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
    assert expected in completed.stdout


def test_removed_0_1_direct_launchers_are_absent():
    removed = (
        "conversation_memory.py",
        "i18n_messages.py",
        "langgraph_multi_agent_config.py",
        "langgraph_multi_agent_nodes.py",
        "langgraph_multi_agent_workflow.py",
        "langgraph_tools.py",
        "web_app_multi_agent.py",
        "Tools",
        "Web_flow _visualization_V3/app.py",
        "Web_flow _visualization_V3/core.py",
        "Web_flow _visualization_V3/core_structural.py",
    )
    assert [name for name in removed if (PROJECT_ROOT / name).exists()] == []
