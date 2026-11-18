"""独立工程服务进程的 CLI 与 HTTP 入口。"""

import argparse
import hmac
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from engine_agent.engineering.access import host_request
from engine_agent.engineering.connection import (
    SERVICE,
    connection_settings,
    ensure_service,
    service_credentials,
    service_identity,
    service_status,
    service_url,
)
from engine_agent.platform.settings import load_project_settings


def serve(settings):
    import uvicorn
    from starlette.responses import JSONResponse, PlainTextResponse
    from engine_agent.engineering.server import create_server_app

    app = create_server_app(settings)
    tokens = service_credentials(settings)
    parts = urlsplit(service_url(settings))

    async def secured(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        path = scope["path"]
        if path == "/health":
            return await PlainTextResponse(SERVICE)(scope, receive, send)
        headers = dict(scope["headers"])
        bearer = headers.get(b"authorization", b"")
        is_host = hmac.compare_digest(bearer, ("Bearer " + tokens["host"]).encode())
        valid = is_host or hmac.compare_digest(bearer, ("Bearer " + tokens["tools"]).encode())
        if not valid or (path in {"/identity", "/shutdown"} and not is_host):
            return await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
        if path == "/identity":
            return await JSONResponse(service_identity(settings))(scope, receive, send)
        if path == "/shutdown" and scope["method"] == "POST":
            server.should_exit = True
            return await JSONResponse({"state": "stopping"})(scope, receive, send)
        with host_request(is_host):
            await app(scope, receive, send)

    server = uvicorn.Server(
        uvicorn.Config(
            secured, host=parts.hostname, port=parts.port, access_log=False, log_level="info"
        )
    )
    server.run()


def main(argv=None):
    parser = argparse.ArgumentParser(description="管理本机 EngineAgent 工程 MCP 服务")
    parser.add_argument("action", choices=("start", "status", "stop", "serve"))
    parser.add_argument("--project-root", type=Path)
    args = parser.parse_args(argv)
    settings = load_project_settings(project_root=args.project_root)
    if args.action == "serve":
        serve(settings)
        return 0
    if args.action == "start":
        ensure_service(settings)
    state = service_status(settings)
    if args.action == "stop" and state:
        url, token = connection_settings(settings)
        with httpx.Client(trust_env=False) as client:
            client.post(
                url.removesuffix("/mcp") + "/shutdown", headers={"Authorization": f"Bearer {token}"}
            ).raise_for_status()
        state = {"state": "stopping"}
    print(json.dumps(state or {"state": "offline"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
