from __future__ import annotations

from pathlib import Path
import zipfile

import pytest

from scripts.audit_wheel import WheelAuditError, audit_wheel, main


def _write_wheel(path: Path, *, extra: dict[str, str] | None = None) -> Path:
    files = {
        "engine_agent/bootstrap.py": "value = 1\n",
        "engine_agent/cli.py": "value = 1\n",
        "engine_agent/platform/settings.py": "value = 1\n",
        "engine_agent/tooling/contracts.py": "value = 1\n",
        "engine_agent/tooling/registry.py": "value = 1\n",
        "engine_agent/tooling/langchain.py": "value = 1\n",
        "engine_agent/tooling/mcp.py": "value = 1\n",
        "engine_agent/engineering/compressor/component.py": "value = 1\n",
        "engine_agent/engineering/compressor/cfd/centrifugal.py": "value = 1\n",
        "engine_agent/engineering/compressor/contracts/blade.py": "value = 1\n",
        "engine_agent/engineering/compressor/contracts/model_input_parameter_ranges.csv": (
            "order,column_name,lower_bound,upper_bound,baseline_value\n"
        ),
        "engine_agent/engineering/compressor/geometry/assembly.py": "value = 1\n",
        "engine_agent/engineering/compressor/models/centrifugal_vit.py": "value = 1\n",
        "engine_agent/engineering/compressor/models/flow_matching.py": "value = 1\n",
        "engine_agent/web/app.py": "value = 1\n",
        "engine_agent/web/static/vendor/PLOTLY-LICENSE.txt": "The MIT License\n",
        "engine_agent/web/static/vendor/plotly-basic-2.27.0.min.js": (
            "/*! plotly.js (basic - minified) v2.27.0 */\n"
        ),
        "engine_agent/viewer/app.py": "value = 1\n",
        "engine_agent-0.3.0.dist-info/METADATA": (
            "Metadata-Version: 2.4\nName: engine-agent\nVersion: 0.3.0\n"
        ),
        "engine_agent-0.3.0.dist-info/entry_points.txt": (
            "[console_scripts]\n"
            "engine-agent-storage = engine_agent.cli:storage_main\n"
            "engine-agent-viewer = engine_agent.cli:viewer_main\n"
            "engine-agent-web = engine_agent.cli:web_main\n"
        ),
    }
    files.update(extra or {})
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def test_audit_wheel_accepts_minimal_0_3_distribution(tmp_path):
    wheel = _write_wheel(tmp_path / "engine_agent-0.3.0-py3-none-any.whl")
    report = audit_wheel(wheel)
    assert report["entry_count"] == 20
    assert main([str(wheel)]) == 0


def test_audit_wheel_rejects_removed_hpc_entrypoint(tmp_path):
    wheel = _write_wheel(
        tmp_path / "engine_agent-0.3.0-py3-none-any.whl",
        extra={
            "engine_agent-0.3.0.dist-info/entry_points.txt": (
                "[console_scripts]\n"
                "engine-agent-characteristic-hpc = engine_agent.cli:storage_main\n"
                "engine-agent-storage = engine_agent.cli:storage_main\n"
                "engine-agent-viewer = engine_agent.cli:viewer_main\n"
                "engine-agent-web = engine_agent.cli:web_main\n"
            )
        },
    )

    with pytest.raises(WheelAuditError, match="removed console entry points"):
        audit_wheel(wheel)


def test_audit_wheel_rejects_full_plotly_distribution(tmp_path):
    wheel = _write_wheel(
        tmp_path / "engine_agent-0.3.0-py3-none-any.whl",
        extra={
            "engine_agent/web/static/vendor/plotly-basic-2.27.0.min.js": (
                "/*! plotly.js v2.27.0 */\n"
            )
        },
    )

    with pytest.raises(WheelAuditError, match="basic 2.27.0"):
        audit_wheel(wheel)


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("engine_agent/simulation/old.py", "value = 1\n", "forbidden wheel entries"),
        ("engine_agent/BadName.py", "value = 1\n", "non-lowercase modules"),
        ("engine_agent/leak.py", "import Tools\n", "legacy imports"),
        ("engine_agent/path.py", "import sys\nsys.path.insert(0, 'x')\n", "sys.path mutation"),
        ("engine_agent/model.pth", "weights", "local machine assets"),
        (
            "engine_agent/engineering/compressor/models/vit.py",
            "value = 1\n",
            "forbidden wheel entries",
        ),
    ],
)
def test_audit_wheel_rejects_release_boundary_violation(tmp_path, name, content, message):
    wheel = _write_wheel(
        tmp_path / "engine_agent-0.3.0-py3-none-any.whl",
        extra={name: content},
    )
    with pytest.raises(WheelAuditError, match=message):
        audit_wheel(wheel)
