"""Standalone CFD and structural visualization service.

The heavy PyVista dependency is imported lazily so core packages and CLI help
remain usable in environments that did not install the visualization extra.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "app",
    "create_app",
    "run_cfd_web_viewer",
    "start_visualization_server_background",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        app_module = import_module(".app", __name__)
        return getattr(app_module, name)
    raise AttributeError(name)
