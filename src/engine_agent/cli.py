"""Stable EngineAgent 0.3 console entry points with delayed heavy imports."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from typing import Sequence


def _settings():
    """Load the project snapshot without assembling Web services."""

    from .platform.settings import load_project_settings

    return load_project_settings()


def _application_container(*, recover_runtime: bool = True):
    """Assemble CLI dependencies through the sole application composition root."""

    from .composition.agent import create_agent_container

    return create_agent_container()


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
    from .engineering.storage import EngineeringRepository
    from .platform.paths import RuntimePaths

    settings = _settings()
    runtime_paths = RuntimePaths.for_engineering(settings)
    runtime_paths.ensure_layout()
    repository = EngineeringRepository(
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

    from .engineering.storage import EngineeringRepository
    from .platform.maintenance import StorageMaintenance
    from .platform.paths import RuntimePaths
    from .platform.run_manager import RunManager

    settings = _settings()
    runtime_paths = RuntimePaths.for_engineering(settings)
    runtime_paths.ensure_layout()
    repository = EngineeringRepository(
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


def _prune_offline(maintenance, agent_paths, *, apply):
    """清理两库都已回收的会话，工程侧完成后再释放聊天和图记录。"""
    from .agents.session.repository import SqliteAgentRepository
    from .platform.session_trash import SessionTrashManager

    if not agent_paths.state_db.exists():
        return maintenance.prune(apply=apply)
    chat = SqliteAgentRepository(agent_paths.state_db, runtime_root=agent_paths.data_dir)
    engineering = maintenance.repository
    engineering_expired = set(maintenance.expired_trash_sessions())
    chat_expired = set(maintenance.expired_trash_sessions(chat))
    retained = frozenset(sid for sid in engineering_expired
                         if sid not in chat_expired and chat.get_session_status(sid) is not None)
    # 工程侧已清除而聊天侧保留的过期记录，是上次清理的恢复入口。
    chat_candidates = sorted(sid for sid in chat_expired
                             if sid in engineering_expired or engineering.get_context(sid) is None)
    result = maintenance.prune(apply=apply, retain_sessions=retained)
    result["agent_purge_sessions"] = chat_candidates
    result["agent_purged_sessions"] = []
    if apply:
        manager = SessionTrashManager(agent_paths, chat)
        for session_id in chat_candidates:
            manager.purge(session_id)
            result["agent_purged_sessions"].append(session_id)
    return result


def storage_main(argv: Sequence[str] | None = None) -> int:
    """Run a storage operation and emit one stable JSON document."""

    _harden_console()
    arguments = _storage_parser().parse_args(argv)
    owners = []
    try:
        maintenance = _storage_maintenance()
        agent_paths = None
        if arguments.command == "prune" and maintenance.runtime_paths.owner == "engineering":
            from .platform.paths import RuntimePaths

            paths = maintenance.runtime_paths
            agent_paths = RuntimePaths(paths.project_root, paths.data_dir.parent / "agent", owner="agent")
        if arguments.command == "reconcile" or getattr(arguments, "apply", False):
            from .platform.runtime_owner import RuntimeOwner

            if agent_paths is not None:
                owners.append(RuntimeOwner.acquire(agent_paths.data_dir))
            owners.append(RuntimeOwner.acquire(maintenance.runtime_paths.data_dir))
        if arguments.command == "inspect":
            result = maintenance.inspect()
        elif arguments.command == "reconcile":
            result = maintenance.reconcile()
        elif arguments.command == "prune":
            result = (_prune_offline(maintenance, agent_paths, apply=arguments.apply) if agent_paths is not None
                      else maintenance.prune(apply=arguments.apply))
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
        for owner in reversed(owners):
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
