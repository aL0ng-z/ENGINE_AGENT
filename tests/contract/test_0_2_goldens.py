"""Golden contracts that the 0.3 refactor must preserve.

The probes in this module are deliberately side-effect free: they inspect
schemas and model topology, use Flask's in-process test client, and never
invoke a LangChain tool, LLM, engineering executable, or network service.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_ROOT = PROJECT_ROOT / "tests" / "golden"


def _load_golden(name: str):
    return json.loads((GOLDEN_ROOT / name).read_text(encoding="utf-8"))


def _json_type(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise AssertionError(f"value is not JSON-compatible: {value!r}")


def test_golden_files_are_canonical_utf8_json():
    expected_names = {
        "blade_parameters.json",
        "cli_entrypoints.json",
        "langchain_tools.json",
        "minimal_session.json",
        "model_state_dict_keys.json",
        "web_http.json",
    }
    assert expected_names <= {path.name for path in GOLDEN_ROOT.glob("*.json")}
    for path in sorted(GOLDEN_ROOT.glob("*.json")):
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        text = raw.decode("utf-8")
        parsed = json.loads(text)
        canonical = (
            json.dumps(
                parsed,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
        assert text == canonical, f"{path.name} is not canonical UTF-8 JSON"


def test_web_route_and_method_golden():
    from engine_agent.web.app import create_app

    application = create_app({"TESTING": True}, initialize=False)
    actual = [
        {
            "route": rule.rule,
            "methods": sorted(set(rule.methods) - {"HEAD", "OPTIONS"}),
        }
        for rule in application.url_map.iter_rules()
    ]
    actual.sort(key=lambda item: item["route"])
    assert actual == _load_golden("web_http.json")["routes"]


def test_web_json_field_goldens(monkeypatch, tmp_path):
    from engine_agent.web import app as web_module
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings

    contract = _load_golden("web_http.json")
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    application = web_module.create_app(
        {"TESTING": True}, container=container, initialize=False
    )
    services = application.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = object()
    services.runtime_config.initialized = False
    services.state.active_job_session_id = None
    monkeypatch.setattr(services.container.session_repository, "list_sessions", lambda **_kwargs: [])
    for session_id in (
        "golden-history",
        "golden-collaboration",
        "golden-solutions",
        "golden-visualization",
        "golden-archive",
        "golden-trash",
        "golden-stop",
    ):
        services.state.sessions.pop(session_id, None)
        services.progress.remove(session_id)

    client = application.test_client()
    special_requests = {
        "chat_invalid_json": {"data": "not-json", "content_type": "text/plain"},
        "stop_without_active_job": {"json": {"session_id": "golden-stop"}},
        "visualization_add_invalid_json": {
            "data": "not-json",
            "content_type": "text/plain",
        },
        "empty_trash": {
            "json": {"confirm": "purge_all_trashed_sessions"},
        },
    }

    for case in contract["json_cases"]:
        response = client.open(
            case["path"],
            method=case["method"],
            **special_requests.get(case["id"], {}),
        )
        assert response.status_code == case["status"], case["id"]
        payload = response.get_json()
        assert isinstance(payload, dict), case["id"]
        assert set(payload) == set(case["fields"]), case["id"]
        assert {field: _json_type(payload[field]) for field in case["fields"]} == case[
            "fields"
        ], case["id"]


def test_sse_field_and_transport_golden():
    from engine_agent.web import app as web_module

    contract = _load_golden("web_http.json")["sse"]
    application = web_module.create_app({"TESTING": True}, initialize=False)
    broker = application.extensions["engine_agent.web_services"].progress
    session_id = "golden-sse"
    broker.remove(session_id)
    broker.publish(
        session_id,
        {
            "type": "complete",
            "stage": "all_complete",
            "progress": 100,
            "message": "done",
        },
    )
    try:
        client = application.test_client()
        response = client.get(
            contract["path_template"].format(session_id=session_id),
            buffered=True,
        )
        assert response.status_code == 200
        assert response.mimetype == contract["mimetype"]
        for name, value in contract["headers"].items():
            assert response.headers[name] == value
        frame = response.get_data(as_text=True).strip()
        assert frame.startswith(contract["frame_prefix"])
        id_line, data_line = frame.splitlines()
        assert data_line.startswith(contract["data_prefix"])
        event = json.loads(data_line[len(contract["data_prefix"]) :])
        assert int(id_line[len(contract["frame_prefix"]) :]) == event["sequence"]
        assert set(event) == set(contract["core_fields"])
        assert {field: _json_type(event[field]) for field in contract["core_fields"]} == contract[
            "core_fields"
        ]
        assert event["type"] in contract["terminal_types"]
    finally:
        broker.remove(session_id)


def test_langchain_tool_name_and_full_input_schema_golden():
    from engine_agent.engineering.compressor.component import build_compressor_component
    from engine_agent.platform import RuntimePaths, Settings
    from engine_agent.tooling import ExecutionContext
    from engine_agent.tooling.langchain import tool_specs_to_structured_tools

    settings = Settings.from_env({}, project_root=PROJECT_ROOT, warn_legacy=False)
    component = build_compressor_component(settings, RuntimePaths.from_settings(settings))
    tools = tool_specs_to_structured_tools(
        component.tool_specs,
        ExecutionContext(session_id="golden", task_id="task_20260720_140000"),
    )

    actual = {
        "contract": "engine-agent-0.1-langchain-tools",
        "count": len(tools),
        "tools": [
            {
                "name": value.name,
                "input_schema": value.args_schema.model_json_schema(),
            }
            for value in tools
        ],
    }
    assert actual == _load_golden("langchain_tools.json")


def test_cli_entrypoint_golden():
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - Python 3.10 CI
        import tomli as tomllib

    configuration = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert (
        configuration["project"]["scripts"] == _load_golden("cli_entrypoints.json")["entrypoints"]
    )


def test_viewer_and_storage_cli_surface_contract(capsys):
    from engine_agent import cli

    with pytest.raises(SystemExit) as viewer_exit:
        cli.viewer_main(["--help"])
    assert viewer_exit.value.code == 0
    viewer_help = capsys.readouterr().out
    assert "--artifact-id" in viewer_help
    assert "--folder" not in viewer_help

    with pytest.raises(SystemExit) as storage_exit:
        cli.storage_main(["--help"])
    assert storage_exit.value.code == 0
    storage_help = capsys.readouterr().out
    assert "inspect" in storage_help
    assert "reconcile" in storage_help
    assert "prune" in storage_help


def test_minimal_session_json_and_schema_golden():
    from engine_agent.agents.session import ConversationMemory, MEMORY_SCHEMA_VERSION

    expected = _load_golden("minimal_session.json")
    assert set(expected) == {
        "_schema_version",
        "conversation_history",
        "current_state",
        "session_start_time",
        "task_executions",
        "visualization_history",
    }
    assert expected["_schema_version"] == MEMORY_SCHEMA_VERSION
    assert _json_type(expected["conversation_history"]) == "array"
    assert _json_type(expected["task_executions"]) == "array"
    assert _json_type(expected["current_state"]) == "object"
    assert _json_type(expected["visualization_history"]) == "array"
    assert _json_type(expected["session_start_time"]) == "string"
    assert ConversationMemory.from_dict(expected).to_dict() == expected


def test_centrifugal_22d_blade_parameter_order_golden():
    from engine_agent.engineering.compressor.contracts.blade import BLADE_PARAMETER_SPECS

    actual = {
        "contract": "centrifugal-22d-v1",
        "dimension": len(BLADE_PARAMETER_SPECS),
        "ordered_parameters": [
            {
                "index": index,
                "name": spec.name,
                "unit": spec.unit,
                "minimum": spec.minimum,
                "maximum": spec.maximum,
                "default": spec.default,
            }
            for index, spec in enumerate(BLADE_PARAMETER_SPECS)
        ],
    }
    assert actual == _load_golden("blade_parameters.json")


def test_model_state_dict_key_goldens_without_loading_weights():
    torch = pytest.importorskip("torch")
    from engine_agent.engineering.compressor.models.centrifugal_vit import (
        CentrifugalViT,
    )
    from engine_agent.engineering.compressor.models.flow_matching import (
        ConditionalFlowMatching,
    )

    with torch.device("meta"):
        models = {
            "fm_cfg": ConditionalFlowMatching(
                geom_dim=22,
                cond_dim=3,
                hidden_dim=64,
                n_blocks=2,
            ),
            "performance_vit": CentrifugalViT(
                channels=22,
                config={
                    "dim": 64,
                    "depth": 2,
                    "heads": 4,
                    "mlp_dim": 128,
                    "dim_head": 16,
                },
            ),
        }
    actual = {
        "contract": "engine-agent-0.3-centrifugal-model-state-dict-keys",
        "models": {
            name: {
                "key_count": len(model.state_dict()),
                "keys": sorted(model.state_dict()),
            }
            for name, model in models.items()
        },
    }
    assert actual == _load_golden("model_state_dict_keys.json")
