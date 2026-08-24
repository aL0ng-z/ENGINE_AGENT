from __future__ import annotations

from pathlib import Path
import zipfile

import pytest

from scripts.audit_wheel import WheelAuditError, audit_wheel, main


def _write_wheel(path: Path, *, extra: dict[str, str] | None = None) -> Path:
    files = {
        "turbo_agent/bootstrap.py": "value = 1\n",
        "turbo_agent/cli.py": "value = 1\n",
        "turbo_agent/platform/settings.py": "value = 1\n",
        "turbo_agent/tooling/contracts.py": "value = 1\n",
        "turbo_agent/tooling/registry.py": "value = 1\n",
        "turbo_agent/tooling/langchain.py": "value = 1\n",
        "turbo_agent/tooling/mcp.py": "value = 1\n",
        "turbo_agent/engineering/compressor/component.py": "value = 1\n",
        "turbo_agent/web/app.py": "value = 1\n",
        "turbo_agent/web/static/vendor/PLOTLY-LICENSE.txt": "The MIT License\n",
        "turbo_agent/web/static/vendor/plotly-basic-2.27.0.min.js": (
            "/*! plotly.js (basic - minified) v2.27.0 */\n"
        ),
        "turbo_agent/viewer/app.py": "value = 1\n",
        "turbo_agent-0.3.0.dist-info/METADATA": (
            "Metadata-Version: 2.4\nName: turbo-agent\nVersion: 0.3.0\n"
        ),
        "turbo_agent-0.3.0.dist-info/entry_points.txt": (
            "[console_scripts]\n"
            "turbo-agent-storage = turbo_agent.cli:storage_main\n"
            "turbo-agent-viewer = turbo_agent.cli:viewer_main\n"
            "turbo-agent-web = turbo_agent.cli:web_main\n"
        ),
    }
    files.update(extra or {})
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def test_audit_wheel_accepts_minimal_0_3_distribution(tmp_path):
    wheel = _write_wheel(tmp_path / "turbo_agent-0.3.0-py3-none-any.whl")
    report = audit_wheel(wheel)
    assert report["entry_count"] == 14
    assert main([str(wheel)]) == 0


def test_audit_wheel_rejects_removed_hpc_entrypoint(tmp_path):
    wheel = _write_wheel(
        tmp_path / "turbo_agent-0.3.0-py3-none-any.whl",
        extra={
            "turbo_agent-0.3.0.dist-info/entry_points.txt": (
                "[console_scripts]\n"
                "turbo-agent-characteristic-hpc = turbo_agent.cli:storage_main\n"
                "turbo-agent-storage = turbo_agent.cli:storage_main\n"
                "turbo-agent-viewer = turbo_agent.cli:viewer_main\n"
                "turbo-agent-web = turbo_agent.cli:web_main\n"
            )
        },
    )

    with pytest.raises(WheelAuditError, match="removed console entry points"):
        audit_wheel(wheel)


def test_audit_wheel_rejects_full_plotly_distribution(tmp_path):
    wheel = _write_wheel(
        tmp_path / "turbo_agent-0.3.0-py3-none-any.whl",
        extra={
            "turbo_agent/web/static/vendor/plotly-basic-2.27.0.min.js": (
                "/*! plotly.js v2.27.0 */\n"
            )
        },
    )

    with pytest.raises(WheelAuditError, match="basic 2.27.0"):
        audit_wheel(wheel)


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("turbo_agent/simulation/old.py", "value = 1\n", "forbidden wheel entries"),
        ("turbo_agent/BadName.py", "value = 1\n", "non-lowercase modules"),
        ("turbo_agent/leak.py", "import Tools\n", "legacy imports"),
        ("turbo_agent/path.py", "import sys\nsys.path.insert(0, 'x')\n", "sys.path mutation"),
        ("turbo_agent/model.pth", "weights", "local machine assets"),
    ],
)
def test_audit_wheel_rejects_release_boundary_violation(tmp_path, name, content, message):
    wheel = _write_wheel(
        tmp_path / "turbo_agent-0.3.0-py3-none-any.whl",
        extra={name: content},
    )
    with pytest.raises(WheelAuditError, match=message):
        audit_wheel(wheel)
