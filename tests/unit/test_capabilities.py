from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.compressor.capabilities import (
    capability_status,
    missing_cfd_configuration,
)
from engine_agent.platform import Settings


def _strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def test_capability_status_is_path_free_and_separates_llm_from_engineering(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)

    capabilities = capability_status(settings, llm_initialized=True)

    assert set(capabilities) == {
        "llm",
        "design",
        "quick_visualization",
        "geometry",
        "cfd",
        "structural",
        "characteristic",
    }
    assert capabilities["llm"] == {
        "ready": True,
        "missing_configuration": [],
    }
    assert capabilities["quick_visualization"] == {
        "ready": True,
        "missing_configuration": [],
    }
    assert capabilities["characteristic"] == capabilities["cfd"]
    assert all("HPC" not in value for value in _strings(capabilities))
    assert all(set(item) == {"ready", "missing_configuration"} for item in capabilities.values())
    assert not any(Path(value).is_absolute() for value in _strings(capabilities))


def test_cfd_executable_preflight_returns_only_canonical_configuration_keys(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)

    assert missing_cfd_configuration(settings) == [
        "ENGINE_AGENT_NUMECA_EXE",
        "ENGINE_AGENT_CFX_PRE_EXE",
        "ENGINE_AGENT_CFX_SOLVE_EXE",
        "ENGINE_AGENT_CFX_POST_EXE",
        "ENGINE_AGENT_CFX_STOP_EXE",
    ]


def test_cfd_preflight_does_not_treat_legacy_aliases_as_ready(tmp_path):
    executable = tmp_path / "solver.exe"
    executable.write_bytes(b"stub")
    settings = Settings.from_env(
        {
            "NUMECA_EXE": str(executable),
            "CFX_PRE_EXE": str(executable),
            "CFX_SOLVER_EXE": str(executable),
            "CFX_POST_EXE": str(executable),
            "CFX_STOP_EXE": str(executable),
        },
        project_root=tmp_path,
        warn_legacy=False,
    )

    assert all(
        getattr(settings, attribute)
        for _variable, attribute in (
            ("ENGINE_AGENT_NUMECA_EXE", "numeca_executable"),
            ("ENGINE_AGENT_CFX_PRE_EXE", "cfx_pre_executable"),
            ("ENGINE_AGENT_CFX_SOLVE_EXE", "cfx_solve_executable"),
            ("ENGINE_AGENT_CFX_POST_EXE", "cfx_post_executable"),
            ("ENGINE_AGENT_CFX_STOP_EXE", "cfx_stop_executable"),
        )
    )
    assert missing_cfd_configuration(settings) == [
        "ENGINE_AGENT_NUMECA_EXE",
        "ENGINE_AGENT_CFX_PRE_EXE",
        "ENGINE_AGENT_CFX_SOLVE_EXE",
        "ENGINE_AGENT_CFX_POST_EXE",
        "ENGINE_AGENT_CFX_STOP_EXE",
    ]
