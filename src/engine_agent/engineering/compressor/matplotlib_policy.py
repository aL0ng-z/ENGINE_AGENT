"""Process-wide non-GUI Matplotlib policy for Web and worker threads."""

from __future__ import annotations

from functools import wraps
import threading
from typing import Any, Callable, TypeVar

import matplotlib

# This module must be imported before pyplot by every compressor plotting module.
matplotlib.use("Agg", force=True)

matplotlib_render_lock = threading.RLock()
_F = TypeVar("_F", bound=Callable[..., Any])


def matplotlib_serialized(function: _F) -> _F:
    """Serialize pyplot creation, rendering, saving and close operations."""

    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with matplotlib_render_lock:
            return function(*args, **kwargs)

    return wrapped  # type: ignore[return-value]


__all__ = ["matplotlib_render_lock", "matplotlib_serialized"]
