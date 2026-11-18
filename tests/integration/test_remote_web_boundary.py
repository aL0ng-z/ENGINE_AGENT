"""干净的 Web 解释器使用真实 MCP 目录编排，不加载本机工程组件。"""

import os
from pathlib import Path
import subprocess
import sys

from test_engineering_mcp_http import engineering_endpoint


def exercise_web(base, runtime_root):
    from engine_agent.composition.agent import create_agent_container
    from engine_agent.orchestration.agent_catalog import build_agent_catalog
    from engine_agent.platform.settings import Settings
    from engine_agent.web.factory import create_app
    from test_native_graph import ScriptedModel, call, report, state, turn_report

    settings = Settings.from_env(
        {
            "ENGINE_AGENT_MCP_URL": base + "/mcp",
            "ENGINE_AGENT_DATA_DIR": str(runtime_root),
            "OPENAI_API_KEY": "controlled",
            "OPENAI_MODEL_NAME": "scripted",
            "OPENAI_BASE_URL": "https://example.com/v1",
        },
        project_root=runtime_root.parent,
    )
    container = create_agent_container(settings)
    app = create_app(container=container)
    services = app.extensions["engine_agent.web_services"]
    try:
        registry = container.tool_registry
        catalog = build_agent_catalog(registry)
        groups = [agent for agent in catalog.values() if agent.tools]
        assert len(groups) == 19
        assert sum(len(agent.tools) for agent in groups) == len(registry.tools) == 38
        for expert in groups:
            for key in expert.tools:
                assert key[0] == ("performance" if expert.role == "chief" else expert.role)
                assert registry.get(*key).specialty == expert.specialty
        assert "host_confirm" not in {key[1] for key in registry.tools}
        models = {
            "chief": ScriptedModel(
                responses=[
                    call("delegate_turbine", {"goal": "涡轮仿真", "allow_solver": True}),
                    turn_report(),
                ]
            ),
            "turbine": ScriptedModel(
                responses=[
                    call("delegate_turbine_simulation", {"goal": "仿真", "allow_solver": True}),
                    report(),
                ]
            ),
            "turbine.simulation": ScriptedModel(
                responses=[
                    call("turbine_solve_stop_tool", {"run_id": "invalid-id"}),
                    call("turbine_simulation_tool", {"cores": 99, "maximum_iterations": 9999}),
                    report(),
                ]
            ),
        }
        workflow = services.runtime_config.workflow
        workflow.model_factory = lambda identity, mode: models.get(identity, models["chief"])
        client = container.engineering
        defaults = client.call("host_settings_get", {})["values"]
        with container.agent_execution_scope(
            session_id="s_test", execution_id="e_test", turn_id="t_test"
        ):
            pending = workflow.run_turn(state("涡轮仿真使用 3 核"))
            prompt = pending["pending_interaction"]
            assert prompt["payload"]["cores"] == 3
            assert prompt["payload"]["maximum_iterations"] == defaults["cfx_max_iterations"]
            outcome = workflow.run_turn(state("取消"))
            assert [(fact["tool"], fact["status"]) for fact in outcome["tool_results"]] == [
                ("turbine_solve_stop_tool", "error"), ("turbine_simulation_tool", "stopped"),
            ]
        assert (
            client.call("call_get", {"context_id": "s_test", "call_id": prompt["call_id"]})[
                "run_ids"
            ]
            == []
        )
        forbidden = (
            "engine_agent.engineering.compressor",
            "engine_agent.engineering.performance",
            "engine_agent.engineering.combustion",
            "engine_agent.engineering.turbine",
            "engine_agent.engineering.server",
            "engine_agent.viewer",
        )
        assert not [name for name in sys.modules if name.startswith(forbidden)]
    finally:
        services.close()


def test_fresh_web_graph_uses_remote_engineering(engineering_endpoint, tmp_path):
    base, _ = engineering_endpoint
    tests = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), base, str(tmp_path / "runtime")],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONPATH": os.pathsep.join([str(tests / "unit"), str(tests.parent / "src")]),
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


if __name__ == "__main__":
    exercise_web(sys.argv[1], Path(sys.argv[2]))
