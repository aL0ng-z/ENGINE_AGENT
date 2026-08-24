"""Container-owned launcher for the optional Viewer implementation."""

from __future__ import annotations

import threading
from typing import Any, Callable

from engine_agent.platform import RuntimePaths, Settings


def launch_packaged_viewer_background(
    *,
    settings: Settings | None = None,
    runtime_paths: RuntimePaths | None = None,
    repository: Any | None = None,
    **kwargs: Any,
) -> Any:
    """Import the heavy Viewer app only when a visualization is requested."""

    from .app import start_visualization_server_background

    return start_visualization_server_background(
        settings=settings,
        runtime_paths=runtime_paths,
        repository=repository,
        **kwargs,
    )


def build_packaged_viewer_launcher(
    settings: Settings,
    runtime_paths: RuntimePaths,
    *,
    repository: Any | None = None,
) -> Callable[..., Any]:
    """Build a launcher with a lazily created, container-local Viewer runtime."""

    runtime = None
    runtime_lock = threading.Lock()

    def launch(**kwargs: Any) -> Any:
        nonlocal runtime
        if runtime is None:
            with runtime_lock:
                if runtime is None:
                    from .app import ViewerRuntime

                    runtime = ViewerRuntime.from_settings(
                        settings,
                        runtime_paths,
                        repository=repository,
                    )
        from .app import start_visualization_server_background

        return start_visualization_server_background(
            viewer_runtime=runtime,
            **kwargs,
        )

    return launch


__all__ = [
    "build_packaged_viewer_launcher",
    "launch_packaged_viewer_background",
]
