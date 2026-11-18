"""本机工程服务的连接、凭据与进程生命周期。"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit

from filelock import FileLock
import httpx

SERVICE = "EngineAgent Engineering"
VERSION = 1


def service_url(settings):
    url = settings.environment_value("ENGINE_AGENT_MCP_URL", "http://127.0.0.1:8765/mcp")
    parts = urlsplit(url)
    if (
        parts.scheme != "http"
        or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
        or parts.username
        or parts.password
        or parts.path != "/mcp"
        or parts.query
        or parts.fragment
        or not parts.port
    ):
        raise ValueError("ENGINE_AGENT_MCP_URL 必须为含端口且以 /mcp 结尾的本机 HTTP 地址")
    return url


def service_credentials(settings):
    directory = settings.data_dir / "control"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "credentials.json"
    with FileLock(str(path.with_suffix(".lock"))):
        if not path.exists():
            tokens = {role: secrets.token_urlsafe(32) for role in ("host", "tools")}
            temp = path.with_suffix(".tmp")
            with os.fdopen(os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w") as f:
                json.dump(tokens, f)
            temp.replace(path)
        return json.loads(path.read_text(encoding="utf-8"))


def connection_settings(settings):
    return service_url(settings), service_credentials(settings)["host"]


def service_identity(settings):
    return {"service": SERVICE, "version": VERSION, "runtime": str(settings.data_dir.resolve())}


def service_status(settings):
    url, token = connection_settings(settings)
    with httpx.Client(trust_env=False, timeout=2) as client:
        try:
            response = client.get(url.removesuffix("/mcp") + "/health")
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return None
        if response.status_code != 200 or response.text != SERVICE:
            raise RuntimeError("MCP 端口已由其他服务占用")
        response = client.get(
            url.removesuffix("/mcp") + "/identity", headers={"Authorization": f"Bearer {token}"}
        )
        if response.status_code != 200 or response.json() != service_identity(settings):
            raise RuntimeError("工程服务身份、凭据、合同版本或数据目录不匹配")
        return response.json()


def ensure_service(settings):
    if service_status(settings):
        return
    control = settings.data_dir / "control"
    with FileLock(str(control / "start.lock"), timeout=90):
        if service_status(settings):
            return
        log_path = control / "engineering.log"
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        env = {
            **os.environ,
            **settings.environment,
            "ENGINE_AGENT_DATA_DIR": str(settings.data_dir),
            "ENGINE_AGENT_MCP_URL": service_url(settings),
        }
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "engine_agent.engineering.command",
                    "serve",
                    "--project-root",
                    str(settings.project_root),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                env=env,
                creationflags=flags,
                start_new_session=os.name != "nt",
            )
        until = time.monotonic() + 75
        while time.monotonic() < until:
            if service_status(settings):
                return
            if process.poll() is not None:
                break
            time.sleep(0.25)
        raise RuntimeError(f"工程服务未就绪，请检查 {log_path}")
