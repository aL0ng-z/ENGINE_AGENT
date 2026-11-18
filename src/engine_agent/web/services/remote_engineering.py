"""Web 使用的工程结果查询及同源文件转发。"""

from pathlib import Path

import httpx
from flask import Response, request
from werkzeug.utils import secure_filename

from engine_agent.engineering.connection import connection_settings
from .artifacts import ArtifactService, viewer_artifact_type
from .monitor_activation import MonitorActivationError


class RemoteResults:
    def __init__(self, client):
        self.client = client

    def list_artifacts(self, *, session_id):
        return self.client.call("host_web_artifacts", {"context_id": session_id})["items"]

    def list_runs(self, *, session_id):
        return self.client.call("host_web_runs", {"context_id": session_id})["items"]

    def get_run(self, run_id):
        return self.client.call("host_web_run", {"run_id": run_id})["run"]


class RemoteArtifacts:
    visualization_url = ArtifactService.visualization_url
    visualization_public_base_url = ArtifactService.visualization_public_base_url

    def __init__(self, client, settings):
        self.client = client
        self.settings = settings

    def resolve_artifact(self, artifact_id):
        record = self.client.call("host_web_artifact", {"artifact_id": artifact_id})["artifact"]
        return (None, record) if record else None

    def validate_visualization_artifact(self, artifact_id, *, session_id):
        resolved = self.resolve_artifact(artifact_id)
        if resolved:
            _, record = resolved
            if record.get("session_id") == session_id and viewer_artifact_type(record):
                return record
        return None

    def download(self, artifact_id, record):
        url, token = connection_settings(self.settings)
        client = httpx.Client(trust_env=False, timeout=60)
        try:
            headers = {"Authorization": f"Bearer {token}"}
            for name in ("Range", "If-None-Match", "If-Modified-Since", "If-Range"):
                if name in request.headers:
                    headers[name] = request.headers[name]
            req = client.build_request(
                request.method,
                url.removesuffix("/mcp") + "/artifacts/" + artifact_id,
                headers=headers,
            )
            source = client.send(req, stream=True)
        except BaseException:
            client.close()
            raise

        def close():
            source.close()
            client.close()

        def chunks():
            try:
                yield from source.iter_bytes(65536)
            finally:
                close()

        response = Response(
            chunks(),
            status=source.status_code,
            content_type=record.get("media_type") or "application/octet-stream",
        )
        response.call_on_close(close)
        for name in ("Content-Length", "Content-Range", "Accept-Ranges", "ETag", "Last-Modified"):
            if name in source.headers:
                response.headers[name] = source.headers[name]
        name = record.get("name") or artifact_id
        attachment = Path(name).suffix.lower() in {".svg", ".html", ".htm"} or request.args.get(
            "download", ""
        ).lower() in {"1", "true", "yes"}
        response.headers.set(
            "Content-Disposition",
            "attachment" if attachment else "inline",
            filename=secure_filename(name) or artifact_id,
        )
        response.headers["Content-Security-Policy"] = "sandbox"
        return response


class RemoteMonitor:
    def __init__(self, client):
        self.client = client

    def activate(self, session_id, run_id):
        result = self.client.call("monitor_activate", {"context_id": session_id, "run_id": run_id})
        if "error" in result:
            error = MonitorActivationError(result["error"])
            error.status_code = result["status_code"]
            raise error
        return result

    def close_session(self, session_id):
        self.client.call("host_web_monitor_close", {"context_id": session_id})


class RemoteSessionLifecycle:
    def __init__(self, services):
        self.services = services
        self.repo = services.container.session_repository
        self.client = services.engineering

    def set_status(self, session_id, status):
        from engine_agent.platform.session_trash import SessionTrashError

        meta = self.repo.get_session_metadata(session_id)
        if not meta:
            raise SessionTrashError("会话不存在")
        if status in {"purged", "restored"} and meta["status"] != "trashed":
            raise SessionTrashError("会话未在回收站中")
        if status == "archived" and meta["status"] != "active":
            raise SessionTrashError("仅可归档活动会话")
        if status in {"archived", "trashed"}:
            from .chat_turn import cancel_chat_turn
            checkpoint = self.repo.get_checkpoint(session_id)
            if checkpoint and checkpoint["stage"] == "waiting":
                cancel_chat_turn(self.services, self.services.runtime_config.workflow, session_id)
            for task in self.repo.list_tasks(session_id=session_id):
                if task["status"] in {"waiting", "running", "queued", "stopping"}:
                    self.services.background_tasks.cancel(session_id, task["run_id"])
            self.client.call("context_create", {"context_id": session_id})
        return self.client.call(
            "host_context_status",
            {
                "context_id": session_id,
                "status": status,
                "operation_id": f"{session_id}/{status}/{meta.get('updated_at', '')}",
            },
        )

    def trash(self, session_id):
        self.set_status(session_id, "trashed")
        return self.repo.trash_session(session_id)

    def untrash(self, session_id):
        self.set_status(session_id, "restored")
        return self.repo.untrash_session(session_id)

    def purge(self, session_id):
        from engine_agent.platform.native_checkpoints import delete_native_thread

        result = self.set_status(session_id, "purged")
        graph_db = self.services.container.runtime_paths.graph_state_db
        for task in self.repo.list_tasks(session_id=session_id):
            delete_native_thread(graph_db, task["run_id"])
        delete_native_thread(graph_db, session_id)
        self.repo.purge_trashed_session(session_id)
        return result
