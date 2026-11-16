"""Stable EngineAgent 0.3 console entry points with delayed heavy imports."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from typing import Sequence


def _settings():
    """Compatibility probe for callers that only need the CLI settings snapshot."""

    from .platform.settings import load_settings

    return load_settings()


def _application_container(*, recover_runtime: bool = True):
    """Assemble CLI dependencies through the sole application composition root."""

    from .composition.container import create_application_container

    return create_application_container(recover_runtime=recover_runtime)


def _harden_console() -> None:
    """Console entry points print rich Unicode; never let GBK redirects raise."""

    from .platform.console import harden_console_streams

    harden_console_streams()


def _web_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the EngineAgent Web service")
    parser.add_argument("--host", help="listen address (defaults to ENGINE_AGENT_HOST)")
    parser.add_argument("--port", type=int, help="listen port (defaults to ENGINE_AGENT_PORT)")
    parser.add_argument(
        "--debug",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="enable Flask debug mode",
    )
    return parser


def web_main(argv: Sequence[str] | None = None) -> int:
    """Start the packaged Web app through its WSGI factory."""

    _harden_console()
    arguments = _web_parser().parse_args(argv)
    container = _application_container()
    services = None
    try:
        settings = container.settings
        host = arguments.host or settings.web_host
        port = settings.web_port if arguments.port is None else arguments.port
        if not 1 <= port <= 65535:
            _web_parser().error("--port must be between 1 and 65535")
        debug = settings.web_debug if arguments.debug is None else arguments.debug
        # Runtime configuration is activated only around bounded workflow calls.
        # Keeping a process-wide activation open around ``application.run`` would
        # retain its RLock on the server thread, so worker threads could not enter
        # a chat/workflow scope.
        from engine_agent.web.factory import create_app

        application = create_app(container=container)
        services = application.extensions["engine_agent.web_services"]
        if arguments.host and host not in {"0.0.0.0", "::"}:
            application.config["TRUSTED_HOSTS"] = list(dict.fromkeys(
                [*(application.config.get("TRUSTED_HOSTS") or []), host]
            ))
        application.run(
            host=host,
            port=port,
            debug=debug,
            use_reloader=False,
            threaded=True,
        )
        return 0
    finally:
        if services is None:
            container.close()
        else:
            # close异常或等待中断时，不从另一个finally提前释放运行目录锁。
            services.close()


def _viewer_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the EngineAgent CFD/structural viewer")
    parser.add_argument("--host", help="listen address (defaults to ENGINE_AGENT_VIZ_HOST)")
    parser.add_argument("--port", type=int, help="listen port (defaults to ENGINE_AGENT_VIZ_PORT)")
    parser.add_argument(
        "--artifact-id",
        help="initial directory artifact ID",
    )
    parser.add_argument(
        "--debug",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="enable Flask debug mode on a loopback address",
    )
    return parser


def viewer_main(argv: Sequence[str] | None = None) -> int:
    """Start the packaged viewer without importing it during CLI discovery."""

    _harden_console()
    arguments = _viewer_parser().parse_args(argv)
    from .agents.session import SqliteSessionRepository
    from .platform.paths import RuntimePaths
    from .platform.settings import load_settings

    settings = load_settings()
    runtime_paths = RuntimePaths.from_settings(settings)
    runtime_paths.ensure_layout()
    repository = SqliteSessionRepository(
        runtime_paths.state_db,
        runtime_root=runtime_paths.data_dir,
    )
    host = arguments.host or settings.viewer_host
    port = settings.viewer_port if arguments.port is None else arguments.port
    if not 1 <= port <= 65535:
        _viewer_parser().error("--port must be between 1 and 65535")
    requested_debug = settings.viewer_debug if arguments.debug is None else arguments.debug
    debug = requested_debug and host in {"127.0.0.1", "localhost", "::1"}
    artifact_id = arguments.artifact_id
    if artifact_id is None:
        artifact_id = (
            settings.environment_value("ENGINE_AGENT_VIZ_DEFAULT_ARTIFACT_ID", "") or ""
        ).strip() or None

    module = importlib.import_module("engine_agent.viewer.app")
    viewer_runtime = module.ViewerRuntime.from_settings(
        settings,
        runtime_paths,
        repository=repository,
    )
    if hasattr(module, "run_cfd_web_viewer"):
        module.run_cfd_web_viewer(
            artifact_id=artifact_id,
            host=host,
            port=port,
            debug=debug,
            viewer_runtime=viewer_runtime,
        )
    elif hasattr(module, "create_app"):
        module.create_app(
            viewer_runtime=viewer_runtime,
        ).run(
            host=host,
            port=port,
            debug=debug,
            use_reloader=False,
            threaded=True,
        )
    else:  # pragma: no cover - defensive packaging diagnostic.
        raise RuntimeError("engine_agent.viewer.app has no supported application entry point")
    return 0


def _storage_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect and maintain EngineAgent storage")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inspect", help="report manifests and filesystem drift")
    commands.add_parser("reconcile", help="repair recoverable manifest drift")
    prune = commands.add_parser("prune", help="apply the runtime retention policy")
    prune.add_argument(
        "--apply",
        action="store_true",
        help="delete listed candidates (the default is a dry run)",
    )
    recovery = commands.add_parser(
        "recover-visualizations",
        help="publish recoverable Viewer snapshots from failed simulation runs",
    )
    recovery.add_argument("--session-id", required=True)
    recovery.add_argument(
        "--run-id",
        action="append",
        required=True,
        dest="run_ids",
        help="failed CFD/structural run ID (repeat for multiple runs)",
    )
    recovery.add_argument(
        "--apply",
        action="store_true",
        help="copy and publish snapshots (the default is a dry run)",
    )
    return parser


def _storage_maintenance():
    """Build the lightweight storage service after CLI argument discovery."""

    from .agents.session import SqliteSessionRepository
    from .platform.maintenance import StorageMaintenance
    from .platform.paths import RuntimePaths
    from .platform.run_manager import RunManager
    from .platform.settings import load_settings

    settings = load_settings()
    runtime_paths = RuntimePaths.from_settings(settings)
    runtime_paths.ensure_layout()
    repository = SqliteSessionRepository(
        runtime_paths.state_db,
        runtime_root=runtime_paths.data_dir,
    )
    run_manager = RunManager(runtime_paths, repository)
    return StorageMaintenance(
        runtime_paths,
        repository,
        run_manager=run_manager,
        viewer_port=settings.viewer_port,
    )


def storage_main(argv: Sequence[str] | None = None) -> int:
    """Run a storage operation and emit one stable JSON document."""

    _harden_console()
    arguments = _storage_parser().parse_args(argv)
    owner = None
    try:
        maintenance = _storage_maintenance()
        if arguments.command == "reconcile" or getattr(arguments, "apply", False):
            from .platform.runtime_owner import RuntimeOwner

            owner = RuntimeOwner.acquire(maintenance.runtime_paths.data_dir)
        if arguments.command == "inspect":
            result = maintenance.inspect()
        elif arguments.command == "reconcile":
            result = maintenance.reconcile()
        elif arguments.command == "prune":
            result = maintenance.prune(apply=arguments.apply)
        else:
            result = maintenance.recover_visualizations(
                session_id=arguments.session_id,
                run_ids=arguments.run_ids,
                apply=arguments.apply,
            )
    except Exception as exc:  # CLI boundary: always return machine-readable failure.
        print(
            json.dumps(
                {
                    "ok": False,
                    "operation": arguments.command,
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    finally:
        if owner is not None:
            owner.close()
    print(
        json.dumps(
            {"ok": True, **result},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


__all__ = ["storage_main", "viewer_main", "web_main"]
