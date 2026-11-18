"""Application-scoped Web services assembled from the composition container."""

from __future__ import annotations

from dataclasses import dataclass, field
import atexit
from threading import RLock

from flask import current_app

from engine_agent.agents.session import validate_session_id
from engine_agent.bootstrap import ApplicationContainer

from .artifacts import ArtifactService
from .callbacks import EngineeringCallbackBinder
from .monitor_activation import MonitorActivationService
from .progress import ProgressBroker
from .runtime import RuntimeConfigService
from .state import SessionStateService

WEB_SERVICES_EXTENSION = "engine_agent.web_services"
APPLICATION_CONTAINER_EXTENSION = "engine_agent.container"


@dataclass(slots=True)
class WebServices:
    container: ApplicationContainer
    progress: ProgressBroker
    state: SessionStateService
    runtime_config: RuntimeConfigService
    artifacts: ArtifactService
    monitor_activation: MonitorActivationService
    callbacks: EngineeringCallbackBinder
    max_user_message_chars: int
    background_tasks: object = None
    _close_lock: object = field(default_factory=RLock, init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    @property
    def engineering(self):
        return getattr(self.container, "engineering", None)

    @property
    def engineering_results(self):
        if self.engineering is None:
            return self.container.session_repository
        from .remote_engineering import RemoteResults
        return RemoteResults(self.engineering)

    def close(self):
        """所有写入者退出后才关闭资源和释放目录所有权；允许重复调用。"""
        from .simulation_stop import STOP_TOOLS, request_solve_stop

        with self._close_lock:
            if self._closed:
                return
            self.runtime_config.begin_close()
            active_session = self.state.active_job_session_id
            sessions = self.background_tasks.request_shutdown() if self.engineering is None else set()
            if self.engineering is None and active_session is not None:
                sessions.add(active_session)
            workflow = self.runtime_config.workflow
            if callable(getattr(workflow, "request_shutdown", None)):
                workflow.request_shutdown()
            stop_errors = []
            for session_id in sessions:
                for run in self.container.session_repository.list_runs(
                    session_id=session_id, status="running"
                ):
                    if run["kind"] not in STOP_TOOLS:
                        continue
                    try:
                        request_solve_stop(self, session_id=session_id, run_id=run["run_id"])
                    except Exception as exc:
                        stop_errors.append(exc)
            # 不持有生命周期锁或任务锁，避免阻止worker和请求的finally收尾。
            self.background_tasks.close()
            self.runtime_config.wait_for_requests()
            if stop_errors:
                raise RuntimeError("工程停止请求失败，运行目录所有权尚未释放") from stop_errors[0]
            self.runtime_config.close_workflow()
            self.container.close()
            self._closed = True
            atexit.unregister(self.close)

    @classmethod
    def from_container(cls, container: ApplicationContainer) -> "WebServices":
        environment = container.settings.environment
        progress = ProgressBroker(
            max_events=int(environment.get("ENGINE_AGENT_MAX_PROGRESS_EVENTS", "1000")),
            max_subscribers=int(environment.get("ENGINE_AGENT_MAX_PROGRESS_SUBSCRIBERS", "8")),
            validate_session=validate_session_id,
        )
        state = SessionStateService(
            container.session_registry,
            progress,
            max_sessions=int(environment.get("ENGINE_AGENT_MAX_IN_MEMORY_SESSIONS", "100")),
        )
        runtime_config = RuntimeConfigService(
            state,
            settings_factory=lambda: container.settings,
        )
        engineering = getattr(container, "engineering", None)
        runtime_config.engineering = engineering
        if engineering is not None:
            from .remote_engineering import RemoteArtifacts
            artifacts = RemoteArtifacts(engineering, container.settings)
        else:
            artifacts = ArtifactService(
                container.settings, container.runtime_paths, container.session_repository, container.artifact_store
            )
        services = cls(
            container=container,
            progress=progress,
            state=state,
            runtime_config=runtime_config,
            artifacts=artifacts,
            monitor_activation=None,  # type: ignore[arg-type]
            callbacks=EngineeringCallbackBinder(
                progress,
                container.session_registry,
                artifacts,
            ),
            max_user_message_chars=max(
                1, int(environment.get("ENGINE_AGENT_MAX_MESSAGE_CHARS", "20000"))
            ),
        )
        if engineering is not None:
            from .remote_engineering import RemoteMonitor
            services.monitor_activation = RemoteMonitor(engineering)
        else:
            services.monitor_activation = MonitorActivationService(services)
        from .background_tasks import BackgroundTaskService

        services.background_tasks = BackgroundTaskService(services)
        atexit.register(services.close)
        return services


def get_web_services() -> WebServices:
    try:
        services = current_app.extensions[WEB_SERVICES_EXTENSION]
    except KeyError as exc:  # pragma: no cover - factory wiring diagnostic.
        raise RuntimeError("EngineAgent Web services were not installed") from exc
    if not isinstance(services, WebServices):
        raise RuntimeError("invalid EngineAgent Web service extension")
    return services


__all__ = [
    "APPLICATION_CONTAINER_EXTENSION",
    "WEB_SERVICES_EXTENSION",
    "MonitorActivationService",
    "WebServices",
    "get_web_services",
]
