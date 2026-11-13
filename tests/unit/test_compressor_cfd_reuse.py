from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine_agent.agents.session import ConversationMemory
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor import run_lifecycle
from engine_agent.engineering.compressor.cfd import stage, step_solve
from engine_agent.engineering.compressor.cfd.published_inputs import published_cfd_inputs
from engine_agent.engineering.compressor.cfd.service import cfd_simulation_tool
from engine_agent.engineering.compressor.tool_support import tool_spec_from_function
from engine_agent.platform import Settings
from engine_agent.platform.process import CommandResult
from engine_agent.tooling import TaskStatus

_CCL = """FLOW: Flow Analysis 1
  DOMAIN: impeller
    TURBULENCE MODEL:
      Option = SST
    END
  END
  DOMAIN: diff_rad
    TURBULENCE MODEL:
      Option = SST
    END
  END
  DOMAIN: diff_ax
    TURBULENCE MODEL:
      Option = SST
    END
  END
  SOLVER CONTROL:
    CONVERGENCE CONTROL:
      Minimum Number of Iterations = 100
      Maximum Number of Iterations = 100
    END
  END
END
BCPsOut = 1.8 [atm]
BCPtIn = 0.4 [atm]
BCRotSpeed = 61000 [rev min^-1]
BCTtIn = 251 [K]
"""


@pytest.fixture
def stack(tmp_path):
    container = create_application_container(
        Settings.from_env(
            {"ENGINE_AGENT_DATA_DIR": "runtime", "ENGINE_AGENT_CFD_DRY_RUN": "true"},
            project_root=tmp_path,
            warn_legacy=False,
        )
    )
    runtime = container.component_runtime("compressor")
    assets = Path(runtime.paths.cfx_seed_dir)
    assets.mkdir(parents=True)
    (assets / "initial.res").write_bytes(b"initial")
    (assets / "centrifugal_template.ccl").write_text(_CCL, encoding="utf-8")
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory("review", ConversationMemory(), expected_revision=0)
    yield container, runtime
    container.close()


def _context(container, turn):
    container.session_repository.begin_turn("review", turn, status="running")
    return container.execution_context(session_id="review", execution_id=turn, turn_id=turn,
        metadata={"settings": container.component_runtime("compressor").settings})


def _publish_case(container, *, name="centrifugal_scheme1_v1", manifest=False, ambiguous=False):
    context = _context(container, "old")
    manager = container.run_manager
    run = manager.start(
        session_id="review",
        turn_id="old",
        execution_id="old",
        design_task_id="task_20261111_120000",
        scheme_index=1,
        design_version=1,
        kind="cfd",
    )
    source = run.work_path(container.runtime_paths, "bundle")
    source.mkdir()
    for stem in [name, "other"] if ambiguous else [name]:
        (source / f"{stem}.def").write_bytes(stem.encode())
        (source / f"{stem}.res").write_bytes(b"result")
        (source / f"{stem}.ccl").write_text(_CCL, encoding="utf-8")
    (source / f"{name}_base.def").write_bytes(b"template mesh")
    if manifest:
        (source / "result.json").write_text(
            json.dumps(
                {
                    "result": {
                        "data": {
                            "results": {
                                "solve": {
                                    "def_path": (
                                        "artifact-manifest://old-def"
                                        if manifest == "tokens"
                                        else f"{name}.def"
                                    ),
                                    "res_path": (
                                        "artifact-manifest://old-res"
                                        if manifest == "tokens"
                                        else f"{name}.res"
                                    ),
                                }
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
    manager.publish_from_work(
        run,
        source,
        session_id="review",
        turn_id="old",
        execution_id="old",
        kind="cfd",
    )
    return run, context


def _invoke(container, runtime, monkeypatch, turn, **values):
    monkeypatch.setattr(run_lifecycle, "missing_cfd_configuration", lambda _settings: [])
    spec = run_lifecycle._runtime_bound_spec(
        tool_spec_from_function(runtime, cfd_simulation_tool, capability="simulation"),
        runtime,
    )
    return spec.invoke(
        {
            "csv_path": "unused",
            "task_id": "task_20261111_120000",
            "version": 1,
            "target_task": "solve",
            "force_recalculate": True,
            "enable_web_monitor": False,
            **values,
        },
        _context(container, turn),
    )


def test_managed_reruns_apply_private_ccl_and_leave_published_source_unchanged(stack, monkeypatch):
    container, runtime = stack
    monkeypatch.setattr(
        runtime,
        "config",
        replace(runtime.config, settings=replace(runtime.settings, cfd_dry_run=False)),
    )
    commands = []

    def start(_executable, definition, **kwargs):
        commands.append((Path(definition), kwargs["ccl_file"]))
        assert Path(definition).parent == Path(kwargs["output_directory"])
        assert kwargs["ccl_file"].parent == Path(definition).parent
        Path(kwargs["expected_outputs"][0]).write_bytes(b"mock solver result")
        Path(kwargs["expected_outputs"][0]).with_suffix(".out").write_text(
            "mock solver completed", encoding="utf-8"
        )
        return SimpleNamespace(
            running=False,
            result=lambda: CommandResult(
                argv=("fake",),
                returncode=0,
                stdout="",
                stderr="",
                duration_seconds=0,
            ),
        )

    monkeypatch.setattr(
        step_solve, "CfxRunner", lambda **_kwargs: SimpleNamespace(start_solve_case=start)
    )
    old, _ = _publish_case(container)
    old_root = old.result_path(container.runtime_paths)
    before = {path: path.read_bytes() for path in old_root.rglob("*") if path.is_file()}
    for turn, pressure, maximum in [("rerun1", 3.0, 200), ("rerun2", 2.5, 50)]:
        result = _invoke(
            container, runtime, monkeypatch, turn, outlet_pressure=pressure, max_iterations=maximum
        )
        assert result.status is TaskStatus.SUCCESS, result.message
        assert result.data["run_id"] != old.run_id
        config = result.data["config"]
        assert config["outlet_pressure"] == pressure
        assert config["max_iterations"] == maximum
        assert config["min_iterations"] == min(runtime.settings.cfx_min_iterations, maximum)
        assert result.data["completed_steps"] == ["solve"]
        artifacts = container.session_repository.list_artifacts(run_id=result.data["run_id"])
        manifest = next(row for row in artifacts if row["name"] == "result.json")
        manifest_path = Path(container.run_manager.verify_artifact_record(manifest))
        encoded = manifest_path.read_text(encoding="utf-8")
        assert "artifact-manifest://" not in encoded
        solve = json.loads(encoded)["result"]["data"]["results"]["solve"]
        definition = manifest_path.parent / solve["def_path"]
        ccl = manifest_path.parent / solve["ccl_path"]
        assert definition.name == "centrifugal_scheme1_v1.def"
        assert definition.is_file() and ccl.is_file()
        assert f"BCPsOut = {pressure:g} [atm]" in ccl.read_text(encoding="utf-8")
        assert result.data["run_id"] in str(definition)
    assert all(path.read_bytes() == content for path, content in before.items())
    assert len(commands) == 2
    assert commands[0][0].parent != commands[1][0].parent


def test_formal_definition_reference_wins_over_other_files(stack):
    container, _runtime = stack
    _old, context = _publish_case(container, name="chosen", manifest=True, ambiguous=True)
    inputs = published_cfd_inputs(context, "task_20261111_120000", 1, 1)
    assert Path(inputs["def_path"]).name == "chosen.def"
    assert Path(inputs["res_path"]).name == "chosen.res"


def test_ambiguous_legacy_definitions_are_not_guessed(stack):
    container, _runtime = stack
    _old, context = _publish_case(container, name="legacy", ambiguous=True)
    with pytest.raises(ValueError, match="多个求解 DEF"):
        published_cfd_inputs(context, "task_20261111_120000", 1, 1)


def test_old_manifest_tokens_resolve_unique_legacy_case(stack):
    container, _runtime = stack
    _old, context = _publish_case(container, name="legacy", manifest="tokens")
    inputs = published_cfd_inputs(context, "task_20261111_120000", 1, 1)
    assert Path(inputs["def_path"]).name == "legacy.def"
    assert Path(inputs["res_path"]).name == "legacy.res"


def test_published_inputs_do_not_use_another_session(stack):
    container, _runtime = stack
    _publish_case(container)
    context = container.execution_context(session_id="other", execution_id="other", turn_id="other")
    assert published_cfd_inputs(context, "task_20261111_120000", 1, 1) == {}


def test_post_only_uses_source_config_and_does_not_start_solver(stack, monkeypatch):
    container, runtime = stack
    _publish_case(container)
    calls = []

    def post(*_args, **_kwargs):
        calls.append("post")
        return {"status": "success", "performance": {"MassOut": 1.0}}

    def forbidden(*_args, **_kwargs):
        raise AssertionError("post-only request must not start another engineering stage")

    monkeypatch.setattr(
        stage,
        "_default_steps",
        lambda: stage.CfdStageSteps(
            geometry=forbidden,
            mesh=forbidden,
            solve=forbidden,
            post=post,
            visualization=forbidden,
        ),
    )
    result = _invoke(
        container,
        runtime,
        monkeypatch,
        "post",
        target_task="post",
        force_recalculate=False,
        outlet_pressure=3.0,
        max_iterations=200,
    )
    assert result.status is TaskStatus.SUCCESS, result.message
    assert calls == ["post"]
    assert result.data["config"]["outlet_pressure"] == 1.8
    assert result.data["config"]["max_iterations"] == 100


def test_main_solve_timeout_terminates_tree_without_waiting(tmp_path, monkeypatch):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    definition = tmp_path / "case.def"
    definition.write_text("definition", encoding="utf-8")
    calls = []

    class Command:
        running = True
        timed_out = True

        def wait(self):
            raise AssertionError("wait would only terminate the launcher")

        def terminate_tree(self, **kwargs):
            calls.append(kwargs)
            self.running = False
            return CommandResult(
                argv=("fake",),
                returncode=None,
                stdout="",
                stderr="",
                duration_seconds=1,
                timed_out=True,
                terminated=True,
            )

    command = Command()
    monkeypatch.setattr(
        step_solve,
        "CfxRunner",
        lambda **_kwargs: SimpleNamespace(start_solve_case=lambda *_args, **_kw: command),
    )
    try:
        result = step_solve.run_cfd_solve(
            str(definition),
            1,
            "20261111_120000",
            enable_web_monitor=False,
            runtime=container.component_runtime("compressor"),
            context=_context(container, "timeout"),
        )
        assert result["status"] == "error"
        assert "timed out" in result["message"]
        assert calls == [{"timed_out": True}]
    finally:
        container.close()
