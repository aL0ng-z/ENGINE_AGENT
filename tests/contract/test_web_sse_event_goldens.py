"""Golden field schemas for progress SSE and the chat-stream JSON producer."""

from __future__ import annotations

import ast
from contextlib import contextmanager
import importlib
import inspect
import json
from pathlib import Path
import queue
import textwrap

import pytest

from engine_agent.bootstrap import create_application_container
from engine_agent.platform import Settings
from engine_agent.web.app import create_app
from engine_agent.web.blueprints.chat import _sanitize_public_payload
from engine_agent.platform.public_payload import PUBLIC_PATH_REDACTION
from engine_agent.web.services.progress import ProgressBroker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GOLDEN = json.loads(
    (PROJECT_ROOT / "tests" / "golden" / "web_sse_events.json").read_text(encoding="utf-8")
)
CENSUS_GOLDEN = json.loads(
    (PROJECT_ROOT / "tests" / "golden" / "web_event_producer_census.json").read_text(
        encoding="utf-8"
    )
)
SCHEMAS = {schema["id"]: schema for schema in GOLDEN["event_schemas"]}
SOURCE_ROOT = PROJECT_ROOT / "src" / "engine_agent"
EVENT_SOURCE_DIRS = tuple(SOURCE_ROOT / child for child in ("agents", "orchestration", "engineering", "web"))
PRODUCER_DEFINITIONS = {
    (
        contract["callable"].rsplit(".", 1)[0].removeprefix("engine_agent.").replace(".", "/")
        + ".py",
        contract["callable"].rsplit(".", 1)[1],
    )
    for contract in GOLDEN["producer_contracts"]
}
DIRECT_ENGINEERING_REPORTERS = {
    ("engineering/compressor/characteristic/service.py", "characteristic_line_tool"),
    ("engineering/compressor/characteristic/service.py", "report_characteristic"),
}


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
    raise AssertionError(f"non-JSON event value: {value!r}")


def _assert_type(value, expected) -> None:
    choices = expected if isinstance(expected, list) else [expected]
    assert _json_type(value) in choices


def _assert_schema(event, schema_id: str) -> None:
    schema = SCHEMAS[schema_id]
    assert all(event.get(name) == value for name, value in schema["selector"].items())
    required = schema["required_fields"]
    optional = dict(schema["optional_fields"])
    if schema["transport"] == "progress_sse" and schema_id != "heartbeat":
        optional = {
            **GOLDEN["common_progress_optional_fields"],
            **GOLDEN["progress_transport_fields"],
            **optional,
        }
    assert set(required) <= set(event)
    assert set(event) <= set(required) | set(optional)
    for field, expected in required.items():
        _assert_type(event[field], expected)
    for field, expected in optional.items():
        if field in event:
            _assert_type(event[field], expected)


def _sse_events(response):
    prefix = GOLDEN["transports"]["progress_sse"]["frame_prefix"]
    frames = []
    for frame in response.get_data(as_text=True).strip().split("\n\n"):
        data = [line[len(prefix) :] for line in frame.splitlines() if line.startswith(prefix)]
        assert data
        frames.append(json.loads("\n".join(data)))
    return frames


def _application(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    return create_app(
        {"TESTING": True},
        container=create_application_container(settings),
        initialize=False,
    )


ENGINEERING_SAMPLES = {
    "progress": {
        "artifact_id": "a_1111111111111111",
        "current_scheme": 1,
        "history_path": "/api/artifacts/a_1111111111111112",
        "json_path": "/api/artifacts/a_1111111111111113",
        "label": "sample",
        "message": "sampling",
        "plot_path": "/api/artifacts/a_1111111111111114",
        "progress": 35.5,
        "scheme_index": 2,
        "stage": "sampling",
        "target_task": "cfd_visualization",
        "task_id": "task_20260711_120000_contract",
        "thinking_type": "info",
        "token_usage": {"total": 3},
        "total_schemes": 3,
        "timestamp": "2026-11-16T09:30:00+08:00",
        "version": 2,
        "viz_type": "cfd",
        "visualization_url": "http://127.0.0.1:5002/?artifact_id=a_1111111111111111",
        "web_monitor_port": 5001,
        "web_monitor_url": "http://127.0.0.1:5001",
    },
    "thinking": {
        "message": "reasoning",
        "progress": 10,
        "stage": "thinking",
        "thinking_type": "analysis",
    },
    "llm_stream": {
        "message": "streaming",
        "progress": 20,
        "stage": "llm_stream",
        "token": "token",
    },
    "task_result": {
        "image_path": "/api/artifacts/a_1111111111111115",
        "json_path": "/api/artifacts/a_1111111111111116",
        "message": "task complete",
        "phase": "completed",
        "progress": 50,
        "result": "task output",
        "stage": "task_result",
        "task": "design",
        "task_index": 1,
        "total_tasks": 2,
    },
    "agent_status": {
        "action": "delegate",
        "active_agent": "design_expert",
        "current_task_index": 0,
        "from_agent": "coordinator",
        "message": "delegating",
        "progress": 15,
        "stage": "agent_status",
        "task_queue": ["design", "evaluate"],
        "task_subtypes": {"design": "diffusion"},
        "to_agent": "design_expert",
    },
    "visualization_image": {
        "display_target": "chat_and_gallery",
        "image_path": "/api/artifacts/a_1111111111111117",
        "json_path": "/api/artifacts/a_1111111111111118",
        "label": "Blade 1",
        "message": "image ready",
        "progress": 70,
        "source_run_id": "r_1111111111111117",
        "stage": "visualization_image",
    },
    "visualization_interactive": {
        "artifact_id": "a_2222222222222222",
        "message": "scene ready",
        "progress": 75,
        "scheme_index": 2,
        "stage": "visualization_interactive",
        "visualization_url": "http://127.0.0.1:5002/?artifact_id=a_2222222222222222",
        "viz_type": "structural",
    },
    "visualization_unavailable": {
        "analysis_type": "cfd",
        "artifact_id": "a_2222222222222223",
        "message": "viewer unavailable",
        "progress": 99,
        "retryable": True,
        "run_id": "r_2222222222222222",
        "scheme_index": 2,
        "stage": "visualization_unavailable",
        "viewer_status": "unavailable",
        "viz_type": "cfd",
    },
    "optimization_scheme_complete": {
        "algorithm": "pso",
        "current_scheme": 2,
        "history_path": "/api/artifacts/a_1111111111111119",
        "message": "scheme complete",
        "plot_path": "/api/artifacts/a_111111111111111a",
        "progress": 80,
        "result": "optimized",
        "scheme_index": 2,
        "selected": False,
        "source_version": 1,
        "stage": "optimization_scheme_complete",
        "task": "optimize",
        "task_id": "task_20260711_120000_contract",
        "total_schemes": 3,
        "version": 4,
    },
    "optimization_batch_selected": {
        "algorithm": "ga",
        "current_scheme": 2,
        "history_path": "/api/artifacts/a_1111111111111119",
        "message": "batch winner selected",
        "plot_path": "/api/artifacts/a_111111111111111a",
        "progress": 80,
        "result": "optimized",
        "scheme_index": 2,
        "selected": True,
        "stage": "optimization_batch_selected",
        "task": "optimize",
        "task_id": "task_20260711_120000_contract",
        "total_schemes": 3,
        "version": 2,
    },
    "characteristic_progress": {
        "event": "speed_complete",
        "message": "speed complete",
        "num_points": 8,
        "progress": 90,
        "rpm": 61000,
        "scheme_index": 1,
        "speed_fraction": 0.9,
        "speed_index": 2,
        "stage": "characteristic_progress",
        "total_speeds": 3,
    },
    "simulation_start": {
        "message": "simulation started",
        "progress": 0,
        "stage": "simulation_start",
        "target_task": "cfd_visualization",
    },
    "solver_monitor_ready": {
        "analysis_type": "cfd",
        "message": "monitor ready",
        "monitor_id": "cfx-11111111111111111111",
        "progress": 55,
        "run_id": "r_2222222222222222",
        "scheme_index": 2,
        "stage": "solver_monitor_ready",
        "version": 4,
        "web_monitor_port": 5001,
        "web_monitor_url": "http://127.0.0.1:5001",
    },
    "simulation_solve_end": {
        "message": "solve completed",
        "progress": 75,
        "scheme_index": 2,
        "solve_status": "success",
        "stage": "simulation_solve_end",
    },
    "simulation_complete": {
        "analysis_type": "cfd",
        "component_id": "turbine",
        "message": "completed with rejected operating points",
        "progress": 100,
        "run_id": "r_2222222222222222",
        "stage": "simulation_complete",
        "status": "partial",
    },
    "complete": {
        "message": "done",
        "progress": 100,
        "stage": "all_complete",
        "token_usage": {"total": 3},
    },
    "error": {
        "message": "failed",
        "progress": 0,
        "stage": "error",
    },
}


@pytest.mark.parametrize("schema_id", ENGINEERING_SAMPLES)
def test_engineering_event_schema_through_real_progress_sse(schema_id, tmp_path):
    application = _application(tmp_path)
    services = application.extensions["engine_agent.web_services"]
    session_id = f"golden-{schema_id.replace('_', '-')}"
    services.progress.forward_engineering_event(session_id, ENGINEERING_SAMPLES[schema_id])
    if schema_id not in {"complete", "error"}:
        services.progress.publish(
            session_id,
            {
                "message": "done",
                "progress": 100,
                "stage": "all_complete",
                "type": "complete",
            },
        )

    transport = GOLDEN["transports"]["progress_sse"]
    response = application.test_client().get(f"/api/progress/{session_id}", buffered=True)
    try:
        assert response.status_code == 200
        assert response.mimetype == transport["mimetype"]
        for name, expected in transport["headers"].items():
            assert response.headers[name] == expected
        event = _sse_events(response)[0]
        _assert_schema(event, schema_id)
        if "timestamp" in ENGINEERING_SAMPLES[schema_id]:
            # 续传/恢复使用生产者时间；经过 SSE 适配不能重写或丢弃。
            assert event["timestamp"] == ENGINEERING_SAMPLES[schema_id]["timestamp"]
        if schema_id == "simulation_complete":
            assert event["status"] == ENGINEERING_SAMPLES[schema_id]["status"]
    finally:
        response.close()
        services.progress.remove(session_id)


@pytest.mark.parametrize(
    "unsafe_reference",
    [
        "/outputs/optimization/curve.png",
        "/static/images/curve.png",
        r"C:\runtime\runs\r_1111111111111111\curve.png",
    ],
)
def test_progress_sse_rejects_legacy_and_server_paths(unsafe_reference):
    broker = ProgressBroker()
    session_id = "artifact-boundary"
    broker.forward_engineering_event(
        session_id,
        {
            "stage": "visualization_image",
            "message": "unsafe references",
            "image_path": unsafe_reference,
            "json_path": unsafe_reference,
            "plot_path": unsafe_reference,
            "history_path": unsafe_reference,
            "artifact_id": unsafe_reference,
        },
    )

    event = json.loads(broker.backlogs[session_id][0])
    for field in ("image_path", "json_path", "plot_path", "history_path", "artifact_id"):
        assert event.get(field) is None
    assert unsafe_reference not in json.dumps(event)


def test_progress_logging_never_prints_payload_values(capsys):
    broker = ProgressBroker()
    secret_path = r"C:\private\solver\result.dat"
    broker.forward_engineering_event(
        "artifact-log-boundary",
        {
            "stage": "task_result",
            "progress": 50,
            "message": secret_path,
            "result": f"solver output at {secret_path}",
            "task": "cfd",
        },
    )

    output = capsys.readouterr().out
    assert secret_path not in output
    assert "task_result" in output
    assert "fields" in output
    event = json.loads(broker.backlogs["artifact-log-boundary"][0])
    assert event["message"] == PUBLIC_PATH_REDACTION
    assert event["result"] == f"solver output at {PUBLIC_PATH_REDACTION}"


def test_heartbeat_and_subscription_error_variants_use_real_sse_endpoint(tmp_path, monkeypatch):
    application = _application(tmp_path)
    services = application.extensions["engine_agent.web_services"]
    session_id = "golden-heartbeat"
    services.progress.publish(
        session_id,
        {
            "message": "done",
            "progress": 100,
            "stage": "all_complete",
            "type": "complete",
        },
    )

    original_get = queue.Queue.get
    first_timed_get = True

    def heartbeat_once(target, *args, **kwargs):
        nonlocal first_timed_get
        if kwargs.get("timeout") == 5 and first_timed_get:
            first_timed_get = False
            raise queue.Empty
        return original_get(target, *args, **kwargs)

    monkeypatch.setattr(queue.Queue, "get", heartbeat_once)
    heartbeat_response = application.test_client().get(f"/api/progress/{session_id}", buffered=True)
    try:
        heartbeat, complete = _sse_events(heartbeat_response)
        _assert_schema(heartbeat, "heartbeat")
        _assert_schema(complete, "complete")
    finally:
        heartbeat_response.close()
        services.progress.remove(session_id)

    limited_session = "golden-limited"
    services.progress.max_subscribers = 1
    services.progress.subscribe(limited_session)
    limited_response = application.test_client().get(
        f"/api/progress/{limited_session}", buffered=True
    )
    try:
        _assert_schema(_sse_events(limited_response)[0], "transport_error")
    finally:
        limited_response.close()
        services.progress.remove(limited_session)

    for number in range(105):
        services.progress.publish(
            "golden-gap", {"type": "progress", "message": str(number)}, turn_id="turn-gap"
        )
    gap = application.test_client().get(
        "/api/progress/golden-gap?turn_id=turn-gap&after=0", buffered=False
    )
    try:
        frame = next(iter(gap.response)).decode("utf-8")
        data = next(line[6:] for line in frame.splitlines() if line.startswith("data: "))
        _assert_schema(json.loads(data), "resync_required")
    finally:
        gap.close()
        services.progress.remove("golden-gap")


class _ChatWorkflow:
    def __init__(self, mode: str) -> None:
        self.mode = mode

    def run_turn(self, state, **kwargs):
        if self.mode == "exception":
            raise RuntimeError("fake chat failure")
        if self.mode == "question":
            return {
                **state,
                "intent": "design",
                "pending_agent": "design_expert",
                "user_question": "Which pressure ratio?",
                "waiting_for_user": True,
            }
        if self.mode == "domain_error":
            return {
                **state,
                "error_message": "fake domain rejection",
                "final_result": "rejected",
                "intent": "design",
                "waiting_for_user": False,
            }
        return {
            **state,
            "error_message": None,
            "final_result": "fake response",
            "intent": "chat",
            "waiting_for_user": False,
        }


class _ArtifactBoundaryWorkflow:
    def run_turn(self, state, **kwargs):
        return {
            **state,
            "error_message": None,
            "final_result": "artifact response",
            "intent": "visualization",
            "waiting_for_user": False,
            "design_params": {
                "csv_path": "/srv/engine-agent/design.csv",
                "scheme_csv_paths": {
                    "1": "/srv/engine-agent/scheme-1.csv",
                    "2": "/api/artifacts/a_3333333333333335",
                },
                "plt_files": [
                    r"C:\runtime\scheme-1.plt",
                    "/api/artifacts/a_3333333333333336",
                ],
                "description": "keep ordinary text C:\\notes\\design.txt",
            },
            "evaluation_results": {
                "source_file": r"C:\runtime\evaluation.dat",
                "summary": "result text /srv/engine-agent/evaluation.dat stays readable",
            },
            "agent_messages": [
                {
                    "content": "ordinary message /srv/engine-agent/message.txt",
                    "source_file": "/srv/engine-agent/private.log",
                }
            ],
            "collaboration_log": [
                {
                    "action": "publish",
                    "details": {"output_dir": r"C:\runtime\publication"},
                }
            ],
            "visualization_path": "/static/images/result.png",
            "visualization_json_path": "/api/artifacts/a_3333333333333331",
            "_visualization_all_schemes": [
                {
                    "scheme": 1,
                    "artifact_id": "not-an-artifact-id",
                    "image_path": "/api/artifacts/a_3333333333333332",
                    "json_path": "/outputs/visualization/result.json",
                    "dat_path": "/srv/engine-agent/result.dat",
                    "nested": [
                        {
                            "plot_path": "/api/artifacts/a_3333333333333333",
                            "history_path": r"C:\runtime\history.json",
                            "visualization_path": "/static/images/nested.png",
                            "visualization_json_path": "/api/artifacts/a_3333333333333334",
                        }
                    ],
                }
            ],
        }


@contextmanager
def _no_callbacks(_session_id, _turn_id=None):
    yield


@pytest.mark.parametrize(
    ("mode", "schema_id", "status", "terminal_schema"),
    [
        ("response", "response", 200, "complete"),
        ("question", "question", 200, "complete"),
        ("domain_error", "chat_domain_error", 422, "error"),
        ("exception", "chat_exception", 500, "error"),
        ("busy", "busy", 409, None),
    ],
)
def test_chat_stream_json_events_and_paired_progress_sse(
    mode, schema_id, status, terminal_schema, tmp_path, monkeypatch
):
    application = _application(tmp_path)
    services = application.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = _ChatWorkflow(mode)
    services.callbacks.bind = _no_callbacks
    session_id = f"golden-chat-{mode.replace('_', '-')}"
    if mode == "busy":
        monkeypatch.setattr(services.state, "begin_exclusive", lambda *_args: False)

    transport = GOLDEN["transports"]["chat_stream_json"]
    response = application.test_client().post(
        transport["endpoint"],
        json={"language": "en", "message": "hello", "session_id": session_id},
    )
    response_payload = response.get_json()
    try:
        assert response.status_code == status
        assert response.mimetype == transport["mimetype"]
        _assert_schema(response_payload, schema_id)
        if schema_id == "busy":
            assert response.headers["Retry-After"] == "5"
    finally:
        response.close()

    if terminal_schema is None:
        assert services.progress.backlogs.get(session_id) is None
        return
    progress_response = application.test_client().get(
        f"/api/progress/{session_id}",
        query_string={"turn_id": response_payload["turn_id"]},
        buffered=True,
    )
    try:
        frames = _sse_events(progress_response)
        _assert_schema(frames[0], "progress")
        _assert_schema(frames[-1], terminal_schema)
    finally:
        progress_response.close()
        services.progress.remove(session_id)


def test_chat_response_recursively_rejects_non_artifact_paths(tmp_path):
    application = _application(tmp_path)
    services = application.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = _ArtifactBoundaryWorkflow()
    services.callbacks.bind = _no_callbacks

    response = application.test_client().post(
        "/api/chat/stream",
        json={"language": "en", "message": "show results", "session_id": "artifact-chat"},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["design_params"] == {
        "csv_path": None,
        "scheme_csv_paths": {
            "1": None,
            "2": "/api/artifacts/a_3333333333333335",
        },
        "plt_files": [None, "/api/artifacts/a_3333333333333336"],
        "description": f"keep ordinary text {PUBLIC_PATH_REDACTION}",
    }
    assert payload["evaluation_results"] == {
        "source_file": None,
        "summary": f"result text {PUBLIC_PATH_REDACTION}",
    }
    assert payload["agent_messages"] == [
        {
            "content": f"ordinary message {PUBLIC_PATH_REDACTION}",
            "source_file": None,
        }
    ]
    assert payload["collaboration_log"] == [{"action": "publish", "details": {"output_dir": None}}]
    assert payload["visualization_path"] is None
    assert payload["visualization_json_path"] == "/api/artifacts/a_3333333333333331"

    scheme = payload["visualization_all_schemes"][0]
    assert scheme["artifact_id"] is None
    assert scheme["image_path"] == "/api/artifacts/a_3333333333333332"
    assert scheme["json_path"] is None
    assert scheme["dat_path"] is None
    nested = scheme["nested"][0]
    assert nested == {
        "plot_path": "/api/artifacts/a_3333333333333333",
        "history_path": None,
        "visualization_path": None,
        "visualization_json_path": "/api/artifacts/a_3333333333333334",
    }
    structured_references = json.dumps(
        {
            "design_params": payload["design_params"],
            "evaluation_source_file": payload["evaluation_results"]["source_file"],
            "visualization_path": payload["visualization_path"],
            "visualization_all_schemes": payload["visualization_all_schemes"],
        }
    )
    assert "/outputs" not in structured_references
    assert "/static/images" not in structured_references
    assert "/srv/engine-agent" not in structured_references
    assert r"C:\runtime" not in structured_references


def test_chat_exception_redacts_embedded_paths_from_http_and_progress_sse(tmp_path):
    application = _application(tmp_path)
    services = application.extensions["engine_agent.web_services"]
    windows_secret = r"C:\private\solver\case.def"
    posix_secret = "/srv/engine-agent/runs/result.res"

    class FailingWorkflow:
        @staticmethod
        def run_turn(_state, **kwargs):
            raise RuntimeError(
                f"solver failed at {windows_secret}; fallback {posix_secret} unavailable"
            )

    services.runtime_config.workflow = FailingWorkflow()
    services.callbacks.bind = _no_callbacks
    response = application.test_client().post(
        "/api/chat",
        json={"language": "en", "message": "run", "session_id": "path-error-chat"},
    )

    assert response.status_code == 500
    response_text = json.dumps(response.get_json(), ensure_ascii=False)
    assert windows_secret not in response_text
    assert posix_secret not in response_text
    assert PUBLIC_PATH_REDACTION in response_text

    progress_text = "\n".join(
        event
        for channel, backlog in services.progress.backlogs.items()
        if channel == "path-error-chat"
        or isinstance(channel, tuple)
        and channel[0] == "path-error-chat"
        for event in backlog
    )
    assert windows_secret not in progress_text
    assert posix_secret not in progress_text
    assert PUBLIC_PATH_REDACTION in progress_text


def test_location_collections_sanitize_values_under_integer_keys():
    assert _sanitize_public_payload(
        {
            "scheme_csv_paths": {
                1: "/srv/engine-agent/scheme-1.csv",
                2: "/api/artifacts/a_4444444444444444",
            }
        }
    ) == {
        "scheme_csv_paths": {
            1: None,
            2: "/api/artifacts/a_4444444444444444",
        }
    }


def test_unknown_keys_redact_exact_and_embedded_absolute_paths():
    assert _sanitize_public_payload(
        {
            "artifacts": {
                "plot": r"C:\runtime\plot.png",
                "mesh": r"\\solver\share\mesh.dat",
                "report": "/srv/engine-agent/report.txt",
                "published": "/api/artifacts/a_5555555555555555",
                "description": "report remains at /srv/engine-agent/report.txt",
            }
        }
    ) == {
        "artifacts": {
            "plot": PUBLIC_PATH_REDACTION,
            "mesh": PUBLIC_PATH_REDACTION,
            "report": PUBLIC_PATH_REDACTION,
            "published": "/api/artifacts/a_5555555555555555",
            "description": f"report remains at {PUBLIC_PATH_REDACTION}",
        }
    }


def test_history_and_restore_sanitize_structured_message_locations(tmp_path):
    application = _application(tmp_path)
    services = application.extensions["engine_agent.web_services"]
    memory = services.container.session_registry.get("artifact-history")
    memory.conversation_history.append(
        {
            "role": "assistant",
            "content": {
                "source_file": "/srv/engine-agent/private/result.dat",
                "message": "ordinary text /srv/engine-agent/private/result.dat remains",
            },
            "timestamp": "2026-07-21T12:00:00+00:00",
            "turn_id": "turn-artifact-history",
        }
    )
    services.container.session_registry.save("artifact-history")

    history_response = application.test_client().get("/api/history?session_id=artifact-history")
    assert history_response.status_code == 200
    history_content = history_response.get_json()["history"][0]["assistant_response"]
    assert history_content == {
        "source_file": None,
        "message": f"ordinary text {PUBLIC_PATH_REDACTION}",
    }

    restore_response = application.test_client().post("/api/sessions/artifact-history/restore")
    assert restore_response.status_code == 200
    restored_content = restore_response.get_json()["conversation_history"][0]["content"]
    assert restored_content == history_content


def test_golden_common_optional_fields_match_progress_adapter_source():
    source = textwrap.dedent(inspect.getsource(ProgressBroker.forward_engineering_event))
    tree = ast.parse(source)
    actual = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if any(
            isinstance(target, ast.Name) and target.id == "passthrough_fields"
            for target in node.targets
        ):
            actual = {
                element.value
                for element in node.value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            }
            break
    assert actual == set(GOLDEN["common_progress_optional_fields"])
    assert {schema["transport"] for schema in GOLDEN["event_schemas"]} == {
        "chat_stream_json",
        "progress_sse",
    }
    assert len(GOLDEN["event_schemas"]) == 25


def _static_payload_contract(function):
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    fields = set()
    literal_stages = set()
    stage_parameters = set()
    allows_dynamic_fields = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if key is None:
                    allows_dynamic_fields = True
                    continue
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    continue
                fields.add(key.value)
                if key.value == "stage":
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        literal_stages.add(value.value)
                    elif isinstance(value, ast.Name):
                        stage_parameters.add(value.id)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if not isinstance(target, ast.Subscript):
                    continue
                key = target.slice
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    fields.add(key.value)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
        ):
            allows_dynamic_fields = True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "report"
        ):
            for keyword in node.keywords:
                if keyword.arg is None:
                    if not (isinstance(keyword.value, ast.Name) and keyword.value.id == "event"):
                        allows_dynamic_fields = True
                    continue
                fields.add(keyword.arg)
                if keyword.arg == "stage":
                    if isinstance(keyword.value, ast.Constant) and isinstance(
                        keyword.value.value, str
                    ):
                        literal_stages.add(keyword.value.value)
                    elif isinstance(keyword.value, ast.Name):
                        stage_parameters.add(keyword.value.id)
    return {
        "allows_dynamic_fields": allows_dynamic_fields,
        "fields": fields,
        "literal_stages": literal_stages,
        "stage_parameters": stage_parameters,
    }


def test_engineering_producer_payloads_are_statically_locked_to_event_goldens():
    assert len(GOLDEN["producer_contracts"]) == 10
    for contract in GOLDEN["producer_contracts"]:
        module_name, attribute = contract["callable"].rsplit(".", 1)
        function = getattr(importlib.import_module(module_name), attribute)
        actual = _static_payload_contract(function)
        assert actual["fields"] == set(contract["fields"]), contract["callable"]
        assert actual["allows_dynamic_fields"] is contract.get(
            "allows_dynamic_fields", False
        ), contract["callable"]
        if "stage" in contract:
            assert actual["literal_stages"] == {contract["stage"]}
            assert actual["stage_parameters"] == set()
        else:
            assert actual["literal_stages"] == set()
            assert actual["stage_parameters"] == {contract["stage_parameter"]}

        schema = SCHEMAS[contract["schema"]]
        assert schema["selector"]["type"] == contract["event_type"]
        allowed_event_fields = (
            set(schema["required_fields"])
            | set(schema["optional_fields"])
            | set(GOLDEN["common_progress_optional_fields"])
        )
        assert set(contract["fields"]) <= allowed_event_fields


def _callee_tail(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _is_event_exit(callee: str | None) -> bool:
    if not callee or callee.startswith(("set_", "_set_", "get_")):
        return False
    return callee in {
        "_agent_status_callback",
        "_task_result_callback",
        "forward_engineering_event",
        "progress_callback",
        "publish",
        "task_result_callback",
    } or callee.endswith("_progress_callback")


def _expression_kind(value: ast.AST) -> str:
    if isinstance(value, ast.Constant):
        return _json_type(value.value)
    if isinstance(value, ast.JoinedStr):
        return "string"
    if isinstance(value, ast.Dict):
        return "object"
    if isinstance(value, (ast.List, ast.Set, ast.Tuple)):
        return "array"
    if isinstance(value, ast.IfExp):
        choices = {_expression_kind(value.body), _expression_kind(value.orelse)}
        return next(iter(choices)) if len(choices) == 1 else "|".join(sorted(choices))
    return "dynamic"


def _string_constants(value: ast.AST) -> set[str]:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return {value.value}
    if isinstance(value, ast.IfExp):
        return _string_constants(value.body) | _string_constants(value.orelse)
    return set()


def _literal_dict_source(payload: ast.Dict) -> dict:
    fields = {}
    stages = set()
    event_types = set()
    dynamic_payload = False
    for key, value in zip(payload.keys, payload.values):
        if key is None:
            dynamic_payload = True
            continue
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            continue
        fields[key.value] = _expression_kind(value)
        if key.value == "stage":
            stages.update(_string_constants(value))
        elif key.value == "type":
            event_types.update(_string_constants(value))
    source = {"fields": dict(sorted(fields.items()))}
    if dynamic_payload:
        source["dynamic_payload"] = True
    if event_types:
        source["event_types"] = sorted(event_types)
    if stages:
        source["stages"] = sorted(stages)
    return dict(sorted(source.items()))


def _event_payload(call: ast.Call, callee: str) -> ast.AST | None:
    if callee in {"forward_engineering_event", "publish"}:
        return call.args[1] if len(call.args) > 1 else None
    if callee in {"_characteristic_progress_callback", "progress_callback"}:
        return call.args[1] if len(call.args) > 1 else None
    if callee == "report":
        if call.args:
            return call.args[0]
        if call.keywords:
            return ast.Dict(
                keys=[
                    ast.Constant(keyword.arg) if keyword.arg is not None else None
                    for keyword in call.keywords
                ],
                values=[keyword.value for keyword in call.keywords],
            )
    return call.args[0] if call.args else None


def _event_exit_census() -> list[dict]:
    census = []
    for source_dir in EVENT_SOURCE_DIRS:
        for path in sorted(source_dir.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            parents = {
                child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
            }
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                callee = _callee_tail(node)
                owner = "<module>"
                ancestor = node
                while ancestor in parents:
                    ancestor = parents[ancestor]
                    if isinstance(ancestor, (ast.AsyncFunctionDef, ast.FunctionDef)):
                        owner = ancestor.name
                        break
                relative = path.relative_to(SOURCE_ROOT).as_posix()
                definition = (relative, owner)
                is_scoped_callback = (
                    callee == "callback" and definition in PRODUCER_DEFINITIONS
                ) or (
                    callee == "emit_task_result"
                    and definition == ("orchestration/adapters/langgraph/shared/callbacks.py", "_send_task_result")
                )
                is_scoped_report = callee == "report" and (
                    definition in PRODUCER_DEFINITIONS or definition in DIRECT_ENGINEERING_REPORTERS
                )
                is_transport_exit = _is_event_exit(callee)
                if callee == "publish" and not relative.startswith("web/"):
                    is_transport_exit = False
                if not (is_transport_exit or is_scoped_callback or is_scoped_report):
                    continue
                site = {
                    "callee": callee,
                    "file": relative,
                    "function": owner,
                    "line": node.lineno,
                }
                payload = _event_payload(node, callee)
                if isinstance(payload, ast.Dict):
                    source = _literal_dict_source(payload)
                else:
                    source = {
                        "payload_kind": (
                            type(payload).__name__.lower() if payload is not None else "missing"
                        )
                    }
                if callee in {"_characteristic_progress_callback", "progress_callback"}:
                    event_names = _string_constants(node.args[0]) if node.args else set()
                    if event_names:
                        source["event_names"] = sorted(event_names)
                if (
                    relative == "engineering/compressor/characteristic/service.py"
                    and owner == "characteristic_line_tool"
                    and callee == "report"
                    and isinstance(payload, ast.Dict)
                ):
                    event_names = set()
                    for key, value in zip(payload.keys, payload.values):
                        if isinstance(key, ast.Constant) and key.value == "event":
                            event_names.update(_string_constants(value))
                    fields = dict(source.get("fields", {}))
                    for bridge_field in ("event", "scheme_index", "stage"):
                        fields.pop(bridge_field, None)
                    source = {"fields": fields}
                    if event_names:
                        source["event_names"] = sorted(event_names)
                census.append({"site": site, "source": dict(sorted(source.items()))})
    return sorted(
        census,
        key=lambda value: (
            value["site"]["file"],
            value["site"]["line"],
            value["site"]["callee"],
        ),
    )


def _site_key(site: dict) -> tuple:
    return (site["file"], site["function"], site["callee"])


def _indexed_callsites(entries: list[dict]) -> dict[tuple, dict]:
    """按同一函数内的调用顺序区分重复出口；行号仅用于排序与诊断。"""
    occurrences = {}
    indexed = {}
    for entry in sorted(entries, key=lambda value: value["site"]["line"]):
        key = _site_key(entry["site"])
        occurrence = occurrences.get(key, 0)
        occurrences[key] = occurrence + 1
        indexed[(*key, occurrence)] = entry
    return indexed


def test_ast_census_requires_a_contract_or_transport_exemption_for_every_event_exit():
    actual = _indexed_callsites(_event_exit_census())
    producer_entries = CENSUS_GOLDEN["producer_callsites"]
    exemption_entries = CENSUS_GOLDEN["transport_exemptions"]
    expected_entries = [*producer_entries, *exemption_entries]
    expected = _indexed_callsites(expected_entries)

    assert len(actual) == 40
    assert len(producer_entries) == 34
    assert len(exemption_entries) == 6
    assert len(expected) == len(expected_entries)
    assert set(actual) == set(expected)
    for key, entry in expected.items():
        if "event_schemas" in entry or entry in exemption_entries:
            assert actual[key]["source"] == entry["source"], actual[key]["site"]

    callable_contracts = {value["callable"]: value for value in GOLDEN["producer_contracts"]}
    for entry in producer_entries:
        assert bool(entry.get("producer_contract")) != bool(entry.get("event_schemas"))
        if "producer_contract" in entry:
            contract = callable_contracts[entry["producer_contract"]]
            assert contract["event_type"] == SCHEMAS[contract["schema"]]["selector"]["type"]
        else:
            assert all(schema_id in SCHEMAS for schema_id in entry["event_schemas"])
            source_types = set(entry["source"].get("event_types", []))
            schema_types = {
                SCHEMAS[schema_id]["selector"]["type"] for schema_id in entry["event_schemas"]
            }
            if source_types:
                assert source_types == schema_types
        if entry["source"].get("dynamic_payload"):
            assert entry.get("dynamic_fields")
            assert entry.get("dynamic_source")

    characteristic_fields = set()
    for entry in producer_entries:
        if "characteristic_progress" in entry.get("event_schemas", []) and entry["source"].get(
            "event_names"
        ):
            characteristic_fields.update(entry["source"].get("fields", {}))
    dynamic_bridge = next(
        entry
        for entry in producer_entries
        if entry.get("dynamic_source") == "characteristic_event_payload"
    )
    assert set(dynamic_bridge["dynamic_fields"]) == characteristic_fields
    assert all(entry["reason"].strip() for entry in exemption_entries)


def _builder_invocations(contract: dict) -> tuple[set[str], set[str], set[str]]:
    function_name = contract["callable"].rsplit(".", 1)[1]
    expected_stages = set(contract["stages"])
    base_fields = set(contract["fields"])
    dependency_fields = {"context", "reporter", "runtime"}
    stage_callees = {
        function_name,
        "_report",
        "_report_progress",
        "_report_published_result",
        "_report_visualization_progress",
        "report",
        "reporter",
        "task_result_callback",
    }
    files = set()
    stages = set()
    dynamic_fields = set()
    for source_dir in EVENT_SOURCE_DIRS:
        for path in sorted(source_dir.rglob("*.py")):
            relative = path.relative_to(SOURCE_ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                callee = _callee_tail(node)
                if callee not in stage_callees:
                    continue
                call_stages = set()
                call_fields = set()
                for value in node.args:
                    call_stages.update(_string_constants(value) & expected_stages)
                    if isinstance(value, ast.Dict):
                        payload_source = _literal_dict_source(value)
                        call_stages.update(set(payload_source.get("stages", ())) & expected_stages)
                        call_fields.update(payload_source.get("fields", {}))
                for keyword in node.keywords:
                    if keyword.arg == "stage":
                        call_stages.update(_string_constants(keyword.value) & expected_stages)
                    elif keyword.arg is not None:
                        call_fields.add(keyword.arg)
                if not call_stages:
                    continue
                stages.update(call_stages)
                dynamic_fields.update(call_fields - base_fields - dependency_fields)
                files.add(relative)
    return files, stages, dynamic_fields


def test_dynamic_builder_callers_lock_stage_and_keyword_field_unions():
    contracts = [value for value in GOLDEN["producer_contracts"] if "invocation_files" in value]
    assert len(contracts) == 4
    for contract in contracts:
        files, stages, dynamic_fields = _builder_invocations(contract)
        assert files == set(contract["invocation_files"]), contract["callable"]
        assert stages == set(contract["stages"]), contract["callable"]
        assert dynamic_fields == set(contract["dynamic_fields"]), contract["callable"]
        assert contract["allows_dynamic_fields"] is bool(dynamic_fields)
