"""Application-scoped Web services assembled from the composition container."""

from __future__ import annotations

from dataclasses import dataclass
import atexit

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
        artifacts = ArtifactService(
            container.settings,
            container.runtime_paths,
            container.session_repository,
            container.artifact_store,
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
        services.monitor_activation = MonitorActivationService(services)
        from .background_tasks import BackgroundTaskService

        services.background_tasks = BackgroundTaskService(services)
        atexit.register(services.background_tasks.close)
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
