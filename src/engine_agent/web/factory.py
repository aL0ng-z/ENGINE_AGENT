"""Flask 应用工厂与 Web Blueprint 装配（不含 import 时的容器创建）。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flask import Flask, g, jsonify, request
from flask_cors import CORS

from engine_agent.composition.container import (
    ApplicationContainer,
    create_application_container,
)
from engine_agent.web import STATIC_ROOT, TEMPLATE_ROOT
from engine_agent.web.blueprints import BLUEPRINTS
from engine_agent.web.services import (
    APPLICATION_CONTAINER_EXTENSION,
    WEB_SERVICES_EXTENSION,
    WebServices,
)


def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def _configured_cors_origins(container: ApplicationContainer) -> list[str]:
    return [
        origin.strip()
        for origin in (
            container.settings.environment_value("ENGINE_AGENT_CORS_ORIGINS", "") or ""
        ).split(",")
        if origin.strip()
    ]


def create_app(
    config: Mapping[str, Any] | None = None,
    *,
    initialize: bool = True,
    container: ApplicationContainer | None = None,
    services: WebServices | None = None,
) -> Flask:
    """Build an owned Web service by default, or assemble around injected dependencies.

    An uninitialized app is useful for isolated tests. A server entering
    shutdown should call the Web services' close method before the process exits.
    """

    if services is not None:
        if container is not None and services.container is not container:
            raise ValueError("container and services must describe the same application")
        container = services.container
    created_container = container is None
    if container is None:
        if initialize:
            from engine_agent.composition.agent import create_agent_container

            container = create_agent_container()
        else:
            container = create_application_container(recover_runtime=False)
    try:
        if services is None:
            services = WebServices.from_container(container)
        return _assemble_flask_app(config, initialize, container, services)
    except BaseException:
        if created_container:
            if services is None:
                container.close()
            else:
                services.close()
        raise


def _assemble_flask_app(
    config: Mapping[str, Any] | None,
    initialize: bool,
    container: ApplicationContainer,
    services: WebServices,
) -> Flask:
    application = Flask(
        __name__,
        # The artifacts Blueprint owns the public ``/static`` contract so it
        # can serve both packaged UI assets and runtime scene artifacts.
        static_folder=None,
        template_folder=str(TEMPLATE_ROOT),
    )
    if config:
        application.config.update(config)
    cors_origins = _configured_cors_origins(container)
    from engine_agent.platform.http_security import install_http_security

    install_http_security(application, host=container.settings.web_host, allowed_origins=cors_origins)

    @application.before_request
    def acquire_write_request():
        # 会话保存/回收站同样会写运行目录，不能只等待模型请求结束。
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return None
        from engine_agent.web.services.runtime import ServiceClosing

        try:
            services.runtime_config.begin_write_request()
        except ServiceClosing as exc:
            return jsonify(error=str(exc), type="shutting_down"), 503
        g.engine_agent_write_request = True

    @application.teardown_request
    def release_write_request(_error):
        if g.pop("engine_agent_write_request", False):
            services.runtime_config.end_write_request()

    if cors_origins:
        CORS(application, resources={r"/api/*": {"origins": cors_origins}})
    application.extensions[APPLICATION_CONTAINER_EXTENSION] = container
    application.extensions[WEB_SERVICES_EXTENSION] = services

    application.after_request(add_security_headers)
    for blueprint in BLUEPRINTS:
        application.register_blueprint(blueprint)
    if initialize and not services.runtime_config.initialized:
        services.runtime_config.initialize_from_env()
        services.background_tasks.resume_pending(services.runtime_config.workflow)
    return application


__all__ = ["create_app"]
