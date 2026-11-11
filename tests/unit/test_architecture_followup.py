"""后续架构边界使用真实入口与可替换的工程端口验证。"""

from dataclasses import fields
import json
from pathlib import Path
import subprocess
import sys
from types import MappingProxyType

from engine_agent.application.turns.responses import ChatTurnResponse, ChatTurnKind
from engine_agent.core.identifiers import validate_session_id
from engine_agent.web.factory import create_app


def test_application_results_have_no_http_policy_and_ids_are_injected(
    isolated_container, monkeypatch
):
    from engine_agent.web.services.chat_turn import WebIdGenerator

    assert {field.name for field in fields(ChatTurnResponse)} == {
        "kind",
        "payload",
        "retry_after_seconds",
    }
    assert ChatTurnResponse(ChatTurnKind.COMPLETED, {}).kind is ChatTurnKind.COMPLETED
    monkeypatch.setattr(WebIdGenerator, "new_turn_id", lambda self: "injected-turn")

    class Workflow:
        def run_turn(self, state, **_kwargs):
            assert state["turn_id"] == "injected-turn"
            return {**state, "final_result": "done", "waiting_for_user": False}

    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    app.extensions["engine_agent.web_services"].runtime_config.workflow = Workflow()
    response = app.test_client().post("/api/chat", json={"message": "hello"})
    assert response.status_code == 200
    assert response.get_json()["turn_id"] == "injected-turn"


def test_session_identity_is_a_single_pure_core_contract():
    from engine_agent.agents.session import validate_session_id as compatibility

    assert compatibility is validate_session_id
    assert validate_session_id("  test-session  ") == "test-session"
    script = "import sys; import engine_agent.platform.settings; assert 'langchain_core' not in sys.modules"
    completed = subprocess.run(
        [sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=30
    )
    assert completed.returncode == 0, completed.stderr


def test_workspace_presenters_accept_immutable_input():
    from engine_agent.orchestration.presentation.workspace_projection import (
        component_stage_workspace_projection,
        pipeline_state_projection,
    )

    original = MappingProxyType({"component_workspaces": {}})
    patch, update = component_stage_workspace_projection(
        original, "performance", {"target": {"mach": 0.8}}
    )
    assert original["component_workspaces"] == {}
    assert update["component_state"]["target"] == {"mach": 0.8}
    assert "performance" in patch["component_workspaces"]
    result = pipeline_state_projection(original, {}, {"pipeline_status": "success"})
    assert result["component_state"]["whole_engine_pipeline"]["pipeline_status"] == "success"
    assert "component_state" not in original


def test_turbine_explicit_runtime_never_rereads_machine_env(
    isolated_container, monkeypatch, tmp_path
):
    from engine_agent.engineering.turbine import config, runtime

    def forbidden(path):
        raise AssertionError("unexpected machine env read")

    monkeypatch.setattr(config, "_read_dotenv", forbidden)
    settings = runtime._pipeline_settings(isolated_container.component_runtime("turbine"), tmp_path)
    assert settings.maximum_iterations == 30


def test_structural_adapter_preserves_command_and_publishes_only_durable_results(
    isolated_container, monkeypatch, tmp_path
):
    from engine_agent.engineering.turbine.adapters.outbound import engineering_io

    source = tmp_path / "source"
    (source / "geometry").mkdir(parents=True)
    (source / "cfd").mkdir()
    (source / "geometry/blade.geomTurbo").write_text("geometry", encoding="utf-8")
    (source / "cfd/design.res").write_text("CFD", encoding="utf-8")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    calls, progress = [], []

    def solver(argv):
        calls.append(argv)
        output = Path(argv[argv.index("--output-dir") + 1])
        (output / "results").mkdir(parents=True)
        mesh = output / "results/stress.vtu"
        mesh.write_text("stress", encoding="utf-8")
        (output / "private.exe").write_text("private", encoding="utf-8")
        (output / "resolved_config.json").write_text("{}", encoding="utf-8")
        (output / "summary.json").write_text(
            json.dumps({"results": {"stress": str(mesh)}, "stress": {"max": 42}}), encoding="utf-8"
        )

    monkeypatch.setattr(engineering_io.structural_service, "main", solver)
    adapter = isolated_container.component_runtime("turbine").engineering_io
    summary = adapter.structural(
        source,
        bundle,
        61000,
        on_start=lambda: progress.append(35),
        on_complete=lambda: progress.append(80),
    )
    assert progress == [35, 80]
    assert len(calls) == 1 and calls[0][-2:] == ["--rpm", "61000"]
    assert summary["results"] == {"stress": "results/stress.vtu"}
    assert (bundle / "structural/results/stress.vtu").is_file()
    assert not (bundle / "structural/private.exe").exists()
