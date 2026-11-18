"""标准 MCP 客户端通过本机 HTTP 验证工程目录、受理、部分结果及产物。"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time

import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest


@pytest.fixture
def engineering_endpoint(tmp_path, request):
    if "published_candidate" in request.fixturenames:
        request.getfixturevalue("published_candidate")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    environment = {
        **os.environ,
        "ENGINE_AGENT_MCP_URL": base + "/mcp",
        "ENGINE_AGENT_DATA_DIR": str(tmp_path / "runtime"),
        "PYTHONUTF8": "1",
    }
    log_path = tmp_path / "server.log"
    with log_path.open("wb") as output:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "engine_agent.engineering.command",
                "serve",
                "--project-root",
                str(tmp_path),
            ],
            cwd=tmp_path,
            env=environment,
            stdout=output,
            stderr=output,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    try:
        with httpx.Client(trust_env=False) as client:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    if client.get(base + "/health", timeout=1).is_success:
                        break
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    pass
                time.sleep(0.15)
            else:
                pytest.fail(log_path.read_text(encoding="utf-8", errors="replace")[-4000:])
            tokens = json.loads((tmp_path / "runtime/control/credentials.json").read_text())
            try:
                yield base, tokens
            finally:
                client.post(
                    base + "/shutdown", headers={"Authorization": "Bearer " + tokens["host"]}
                )
                process.wait(timeout=15)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


async def protocol(base, token):
    headers = {"Authorization": "Bearer " + token}
    async with (
        httpx2.AsyncClient(headers=headers, trust_env=False) as http,
        streamable_http_client(base + "/mcp", http_client=http) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        catalog = (await session.list_tools()).tools
        domain = {
            tool.name: tool
            for tool in catalog
            if "component" in (tool.meta or {}).get("engine_agent", {})
        }
        assert len(domain) == 38
        assert (
            len(
                {
                    (t.meta["engine_agent"]["component"], t.meta["engine_agent"]["specialty"])
                    for t in domain.values()
                }
            )
            == 19
        )
        assert all(t.input_schema and t.output_schema for t in domain.values())
        assert (
            domain["overall_pipeline_summary_tool"].meta["engine_agent"]["specialty"]
            == "visualization"
        )
        assert (await session.call_tool("host_settings_get", {})).is_error
        context = (await session.call_tool("context_create", {})).structured_content["context_id"]
        args = {
            "pipeline_status": "partial",
            "overall_run_id": "r_0000000000000001",
            "target": {"target_thrust_n": 413.10980797848873},
            "target_bridge": {},
            "component_runs": {},
            "component_statuses": {},
            "component_performance": {"overall": {"Actual_Thrust": 413.10980797848873}},
            "component_designs": {"compressor": {"candidates": [
                {"predicted_performance": {"MassOut": 0.8809467696558547}}
            ]}},
            "solver_policy": {},
        }
        request = {"context_id": context, "request_id": "publish_report", "arguments": args}

        async def call(name, arguments):
            reply = await session.call_tool(name, arguments)
            assert not reply.is_error, reply.content
            return reply.structured_content

        name = "overall_pipeline_summary_tool"
        accepted = await call(name, request)
        assert (await call(name, request))["call_id"] == accepted["call_id"]
        assert (
            await session.call_tool(
                name, {**request, "arguments": {**args, "pipeline_status": "failed"}}
            )
        ).is_error
        for _ in range(100):
            finished = await call(
                "call_get", {"context_id": context, "request_id": "publish_report"}
            )
            if finished["result"]:
                break
            await asyncio.sleep(0.1)
        result = finished["result"]
        assert result["status"] == "partial" and result["data"]["run_id"] in finished["run_ids"]
        artifact = next(
            a for a in result["data"]["artifacts"] if a["name"] == "whole_engine_summary.json"
        )
        artifact_id = artifact["artifact_id"]
        resource = await session.read_resource("engine-artifact://files/" + artifact_id)
        assert json.loads(resource.contents[0].text)["pipeline_status"] == "partial"
        response = await http.get(base + "/artifacts/" + artifact_id)
        assert response.json()["pipeline_status"] == "partial"
        assert response.json()["target"] == args["target"]
        assert response.json()["component_designs"] == args["component_designs"]
        report = next(
            a for a in result["data"]["artifacts"] if a["name"] == "whole_engine_design_report.md"
        )
        markdown = (await http.get(base + "/artifacts/" + report["artifact_id"])).text
        assert "| 推力 (N) | 413.11 | 413.11 |" in markdown
        assert "0.88095" in markdown and "0.8809467696558547" not in markdown
        return context, artifact_id


def test_standard_client_discovers_calls_and_downloads(engineering_endpoint, tmp_path):
    base, tokens = engineering_endpoint
    context, artifact = asyncio.run(protocol(base, tokens["tools"]))

    from engine_agent.composition.agent import create_agent_container
    from engine_agent.platform.settings import Settings
    from engine_agent.web.factory import create_app

    settings = Settings.from_env(
        {"ENGINE_AGENT_MCP_URL": base + "/mcp", "ENGINE_AGENT_DATA_DIR": str(tmp_path / "runtime")},
        project_root=tmp_path,
    )
    container = create_agent_container(settings)
    app = create_app(container=container, initialize=False)
    try:
        browser = app.test_client()
        assert browser.get("/api/status").status_code == 200
        config = browser.patch("/api/config/runtime", json={"values": {"design_batch_size": 33}})
        assert config.status_code == 200 and config.json["values"]["design_batch_size"] == 33
        response = browser.get("/api/artifacts/" + artifact)
        assert (
            response.status_code == 200
            and json.loads(response.data)["pipeline_status"] == "partial"
        )
        response.close()
        assert (
            browser.post(
                "/api/sessions/save", json={"session_id": context, "full_access_mode": False}
            ).status_code
            == 200
        )
        session_path = "/api/sessions/" + context
        restored = browser.post(session_path + "/restore")
        assert restored.status_code == 200 and restored.json["artifact_bytes"] > 0
        assert browser.post(session_path + "/archive").status_code == 200
        assert browser.delete(session_path, json={"confirm": context}).status_code == 200
        assert browser.get("/api/artifacts/" + artifact).status_code == 404
        untrashed = browser.post(session_path + "/untrash")
        assert untrashed.status_code == 200 and untrashed.json["session_status"] == "archived"
        assert browser.delete(session_path, json={"confirm": context}).status_code == 200
        purged = browser.delete(
            "/api/sessions/trashed", json={"confirm": "purge_all_trashed_sessions"}
        )
        assert purged.status_code == 200 and purged.json["purged_count"] == 1
    finally:
        app.extensions["engine_agent.web_services"].close()
    with httpx.Client(trust_env=False) as client:
        assert client.get(base + "/health").is_success


def test_external_solver_confirmation_is_bound_to_the_saved_call(engineering_endpoint):
    """标准客户端可确认或拒绝已冻结调用；本测试仅发送拒绝。"""
    from mcp import types

    async def negotiate(base, token):
        async def decline(*args):
            return types.ElicitResult(action="decline")

        async with (
            httpx2.AsyncClient(
                headers={"Authorization": "Bearer " + token}, trust_env=False
            ) as http,
            streamable_http_client(base + "/mcp", http_client=http) as streams,
            ClientSession(*streams, elicitation_callback=decline) as session,
        ):
            await session.discover()
            ctx = (await session.call_tool("context_create", {})).structured_content["context_id"]
            inputs = {"context_id": ctx, "request_id": "decline", "arguments": {"cores": 3}}
            prompt = await session.call_tool(
                "turbine_simulation_tool", inputs, allow_input_required=True
            )
            assert isinstance(prompt, types.InputRequiredResult), prompt
            assert '"cores": 3' in prompt.input_requests["solver"].params.message
            reply = await session.call_tool(
                "turbine_simulation_tool",
                inputs,
                request_state=prompt.request_state,
                input_responses={"solver": types.ElicitResult(action="decline")},
            )
            assert reply.structured_content["state"] == "stopped", reply
            assert reply.structured_content["run_ids"] == []

    base, tokens = engineering_endpoint
    asyncio.run(negotiate(base, tokens["tools"]))


@pytest.fixture
def published_candidate(tmp_path):
    from engine_agent.composition.container import create_engineering_container
    from engine_agent.engineering.component_runtime import (
        begin_component_run,
        publish_component_run,
    )
    from engine_agent.platform.settings import Settings

    container = create_engineering_container(
        Settings.from_env(
            {"ENGINE_AGENT_DATA_DIR": str(tmp_path / "runtime")}, project_root=tmp_path
        )
    )
    try:
        ctx = container.session_repository.create_context()["context_id"]
        context = container.execution_context(session_id=ctx, execution_id="seed")
        run = begin_component_run(context, component_id="performance", kind="design")
        candidate = {
            "rank": 1,
            "candidate_id": 41,
            "target_bridge": {
                "component_simulation_boundaries": {"combustion": {"air_mass_flow_kg_s": 0.213}},
                "component_simulation_controls": {"combustion": {"cores": 11}},
            },
        }
        (run.bundle_dir / "candidate_targets.json").write_text(
            json.dumps([candidate]), encoding="utf-8"
        )
        publish_component_run(run, result_name="design", include_all_files=True)
        return ctx, run.run_id
    finally:
        container.close()


def test_remote_source_inherits_boundaries_and_uses_current_controls(
    engineering_endpoint, published_candidate
):
    base, tokens = engineering_endpoint
    ctx, run_id = published_candidate

    async def preflight():
        async with (
            httpx2.AsyncClient(
                headers={"Authorization": "Bearer " + tokens["host"]}, trust_env=False
            ) as http,
            streamable_http_client(base + "/mcp", http_client=http) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            saved = await session.call_tool(
                "host_settings_update", {"values": {"fluent_solve_cores": 9}}
            )
            assert saved.structured_content["values"]["fluent_solve_cores"] == 9
            for arguments, cores in (({}, 9), ({"cores": 7}, 7)):
                reply = await session.call_tool(
                    "combustion_preflight_tool",
                    {
                        "context_id": ctx,
                        "request_id": f"preflight_{cores}",
                        "arguments": arguments,
                        "input_refs": {
                            "overall_run_id": run_id,
                            "candidate_id": 41,
                            "combustion": {"geometry_id": "scheme_09", "scheme_index": 2},
                        },
                    },
                )
                assert not reply.is_error, reply.content
                effective = reply.structured_content["result"]["data"]["effective_inputs"]
                assert effective["geometry_id"] == "scheme_09"
                assert effective["air_mass_flow_kg_s"] == 0.213
                assert effective["cores"] == cores

    asyncio.run(preflight())
