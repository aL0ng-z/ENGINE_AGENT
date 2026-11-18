from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10; pytest installs its conditional tomli dependency.
    import tomli as tomllib

import pytest

import engine_agent
from engine_agent import cli


def test_stable_package_and_infrastructure_imports():
    from engine_agent.platform import CommandRunner, RuntimePaths, Settings

    assert engine_agent.__version__
    assert CommandRunner.__module__.startswith("engine_agent.platform")
    assert RuntimePaths.__module__.startswith("engine_agent.platform")
    assert Settings.__module__.startswith("engine_agent.platform")


@pytest.mark.parametrize(
    "entry",
    [cli.web_main, cli.viewer_main, cli.storage_main],
)
def test_console_help_does_not_import_legacy_business_modules(entry):
    with pytest.raises(SystemExit) as captured:
        entry(["--help"])
    assert captured.value.code == 0


def test_removed_hpc_public_surfaces_are_absent():
    project_root = Path(__file__).resolve().parents[2]

    assert not hasattr(cli, "hpc_characteristic_main")
    assert not (
        project_root
        / "src/engine_agent/engineering/compressor/characteristic/hpc.py"
    ).exists()


def test_console_scripts_and_src_discovery_are_declared():
    project_root = Path(__file__).resolve().parents[2]
    configuration = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))

    assert configuration["project"]["scripts"] == {
        "engine-agent-mcp": "engine_agent.engineering.command:main",
        "engine-agent-web": "engine_agent.cli:web_main",
        "engine-agent-viewer": "engine_agent.cli:viewer_main",
        "engine-agent-storage": "engine_agent.cli:storage_main",
    }
    assert all("hpc" not in name.lower() for name in configuration["project"]["scripts"])
    package_find = configuration["tool"]["setuptools"]["packages"]["find"]
    assert "src" in package_find["where"]
    assert "engine_agent.*" in package_find["include"]
    assert configuration["tool"]["setuptools"]["include-package-data"] is True
