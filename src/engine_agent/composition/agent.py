"""Web 与编排进程装配。工程工作区通过 MCP 上下文编号关联。"""

from contextlib import contextmanager
from dataclasses import dataclass
import logging
from types import SimpleNamespace

from engine_agent.agents.session import SessionRegistry, use_session_registry
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.runtime_owner import RuntimeOwner
from engine_agent.platform.settings import load_project_settings
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution, new_execution_task_id
from engine_agent.tooling.contracts import ExecutionContext


@dataclass
class AgentContainer:
    settings: object
    runtime_paths: RuntimePaths
    session_repository: object
    session_registry: SessionRegistry
    engineering: object
    tool_registry: object
    runtime_owner: RuntimeOwner
    log_handler: logging.Handler

    def close(self):
        try:
            self.engineering.close()
        finally:
            logging.getLogger("engine_agent.web").removeHandler(self.log_handler)
            self.log_handler.close()
            self.runtime_owner.close()

    def execution_context(
        self, *, session_id, execution_id=None, task_id=None, metadata=None, **kwargs
    ):
        progress = kwargs.get("progress_sink")
        metadata = {
            "settings": self.settings,
            "engineering_context_id": session_id,
            "session_repository": self.session_repository,
            **(metadata or {}),
        }
        turn_id = kwargs.get("turn_id")
        persisted = progress and turn_id and self.session_repository.get_turn(turn_id)
        if persisted:
            metadata["engineering_cursors"] = self.session_repository.call_cursors(turn_id)
        if progress is not None:

            def emit(event):
                if event.get("stage") == "engineering_call":
                    logging.getLogger("engine_agent.web").info(
                        "session=%s call=%s request=%s",
                        session_id,
                        event.get("call_id"),
                        event.get("request_id"),
                    )
                if event.get("stage") == "token_usage" and event.get("call_id"):
                    memory = self.session_registry.get(session_id)
                    with memory._lock:
                        cursors = memory.current_state.setdefault("optimization_usage_cursors", {})
                        if event["cursor"] > cursors.get(event["call_id"], 0):
                            memory.record_token_usage(
                                event["input_tokens"],
                                event["output_tokens"],
                                event["caller"],
                                event["task_label"],
                            )
                            cursors[event["call_id"]] = event["cursor"]
                            self.session_registry.save(session_id)
                progress.emit(event)
                if persisted and event.get("call_id") and event.get("cursor") is not None:
                    self.session_repository.save_call_progress(turn_id, event)

            kwargs["progress_sink"] = SimpleNamespace(emit=emit)
        return ExecutionContext(
            session_id=session_id, execution_id=execution_id or task_id, metadata=metadata, **kwargs
        )

    @contextmanager
    def agent_execution_scope(self, *, session_id, execution_id=None, task_id=None, **kwargs):
        self.engineering.call("context_create", {"context_id": session_id})
        context = self.execution_context(
            session_id=session_id,
            execution_id=execution_id or task_id or new_execution_task_id("agent"),
            **kwargs,
        )
        with (
            use_session_registry(self.session_registry),
            bind_tool_execution(self.tool_registry, context) as execution,
        ):
            yield execution


def create_agent_container(settings=None):
    from engine_agent.agents.session.repository import SqliteAgentRepository
    from engine_agent.engineering.client import EngineeringClient, build_remote_registry
    from engine_agent.engineering.connection import connection_settings, ensure_service

    settings = settings or load_project_settings()
    paths = RuntimePaths.for_agent(settings)
    owner = RuntimeOwner.acquire(paths.data_dir)
    client = None
    try:
        ensure_service(settings)
        client = EngineeringClient(*connection_settings(settings))
        registry = build_remote_registry(client)
        paths.ensure_layout()
        repo = SqliteAgentRepository(paths.state_db, runtime_root=paths.data_dir)
        memory = SessionRegistry(
            repo,
            max_instances=max(
                1, int(settings.environment_value("ENGINE_AGENT_MAX_MEMORY_INSTANCES", "100"))
            ),
        )
        handler = logging.FileHandler(paths.data_dir / "web.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger = logging.getLogger("engine_agent.web")
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        logger.info("Web 已连接工程服务，发现 %d 个领域工具", len(registry.tools))
        return AgentContainer(settings, paths, repo, memory, client, registry, owner, handler)
    except BaseException:
        if client is not None:
            client.close()
        owner.close()
        raise
