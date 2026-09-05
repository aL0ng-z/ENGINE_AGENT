from __future__ import annotations

from contextlib import contextmanager
import os

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.structural import atomic as structural
from engine_agent.platform import Settings


@contextmanager
def _bound_runtime(tmp_path, environment):
    container = create_application_container(
        Settings.from_env(environment, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    runtime = container.component_runtime("compressor")
    context = container.execution_context(
        session_id="structural-env",
        task_id="task_20260720_131000_structural",
    )
    with runtime.bind(context):
        yield runtime


def test_without_extra_path_env_is_inherited(tmp_path):
    with _bound_runtime(tmp_path, {}):
        assert structural._structural_subprocess_env() is None


def test_extra_path_is_prepended_for_private_solver_dll_resolution(monkeypatch, tmp_path):
    extra = os.path.join("C:", os.sep, "vendor", "openmp-bin")
    monkeypatch.setenv("PATH", "existing-entry")

    with _bound_runtime(
        tmp_path,
        {"ENGINE_AGENT_STRUCTURAL_EXTRA_PATH": extra},
    ):
        env = structural._structural_subprocess_env()

    assert env is not None
    assert env["PATH"] == f"{extra}{os.pathsep}existing-entry"


def test_blank_extra_path_is_treated_as_unset(tmp_path):
    with _bound_runtime(
        tmp_path,
        {"ENGINE_AGENT_STRUCTURAL_EXTRA_PATH": "   "},
    ):
        assert structural._structural_subprocess_env() is None
