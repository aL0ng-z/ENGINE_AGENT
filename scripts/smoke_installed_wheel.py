"""Smoke-test an installed 0.3 wheel without starting external services."""

from __future__ import annotations

from importlib import import_module
from importlib.metadata import version


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> int:
    from engine_agent.agents.session import ConversationMemory
    from engine_agent.bootstrap import create_application_container

    container = create_application_container()
    web_module = import_module("engine_agent.web.app")
    viewer_module = import_module("engine_agent.viewer.app")

    web = web_module.create_app({"TESTING": True}, initialize=False, container=container)
    _require(
        web is not web_module.create_app({"TESTING": True}, initialize=False),
        "Web application factory reused an application instance",
    )
    web_client = web.test_client()
    _require(web_client.get("/").status_code == 200, "Web index is unavailable")
    _require(
        web_client.get("/static/css/main.css").status_code == 200,
        "packaged Web CSS is unavailable",
    )
    _require(
        web_client.get("/static/js/app/core.js").status_code == 200,
        "packaged Web JavaScript is unavailable",
    )
    _require(
        web_client.get("/api/status").status_code == 200,
        "Web status endpoint is unavailable",
    )
    services = web.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = object()

    generated_image = container.runtime_paths.outputs_dir / "images" / "smoke.png"
    generated_image.parent.mkdir(parents=True, exist_ok=True)
    generated_image.write_bytes(b"wheel-smoke")
    generated_image_response = web_client.get("/static/images/smoke.png")
    _require(
        generated_image_response.status_code == 404
        and generated_image_response.data != b"wheel-smoke",
        "runtime image leaked through the packaged static route",
    )

    _require(
        web_client.post("/api/chat", data="not-json").status_code == 400,
        "non-JSON chat input was not rejected",
    )
    _require(
        web_client.post("/api/chat", json={"message": ""}).status_code == 400,
        "empty chat input was not rejected",
    )

    session_id = "installed-wheel-smoke"
    services.progress.remove(session_id)
    services.progress.forward_engineering_event(
        session_id,
        {"type": "complete", "stage": "all_complete", "message": "done"},
    )
    stream = web_client.get(f"/api/progress/{session_id}", buffered=True)
    _require(stream.status_code == 200, "SSE progress endpoint is unavailable")
    _require(b'"type": "complete"' in stream.data, "SSE completion event is absent")
    reconnected = web_client.get(f"/api/progress/{session_id}", buffered=True)
    _require(reconnected.status_code == 200, "SSE reconnect failed")
    _require(
        b'"type": "complete"' in reconnected.data,
        "SSE reconnect did not replay completion",
    )
    services.progress.remove(session_id)

    live_session_id = "installed-wheel-live-sse"
    first_queue = services.progress.subscribe(live_session_id)
    second_queue = services.progress.subscribe(live_session_id)
    services.progress.publish(
        live_session_id,
        {"type": "progress", "stage": "running", "message": "working"},
    )
    _require(
        first_queue.get_nowait() == second_queue.get_nowait(),
        "SSE broadcast subscribers received different events",
    )
    services.progress.remove(live_session_id)

    viewer = viewer_module.create_app({"TESTING": True})
    _require(
        viewer is not viewer_module.create_app({"TESTING": True}),
        "Viewer application factory reused an application instance",
    )
    health = viewer.test_client().get("/healthz")
    _require(health.status_code == 200, "Viewer health endpoint is unavailable")
    _require(
        health.get_json()["service"] == "engine-agent-visualization-v3",
        "Viewer health payload has the wrong service identity",
    )

    memory = ConversationMemory()
    memory.add_user_message("wheel smoke")
    _require(
        memory.conversation_history[-1]["content"] == "wheel smoke",
        "conversation memory did not retain the user message",
    )
    _require(
        len(container.tool_registry.query(component="compressor")) == 11,
        "installed compressor tool registry is incomplete",
    )
    _require(
        tuple(container.components) == ("compressor",),
        "unimplemented components leaked into the runtime registry",
    )
    for layer in ("agents", "engineering"):
        for component in ("turbine", "combustion", "performance"):
            skeleton = import_module(f"engine_agent.{layer}.{component}")
            _require(
                skeleton.IMPLEMENTED is False,
                f"{layer}/{component} skeleton has the wrong implementation marker",
            )
    print(f"engine-agent {version('engine-agent')} installed-wheel smoke test passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("::error title=Installed wheel smoke failed::" f"{type(exc).__name__}: {exc}")
        raise
