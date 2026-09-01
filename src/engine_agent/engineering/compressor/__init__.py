"""压气机工程组件的轻量公共入口。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import CompressorConfig
    from .context import CompressorExecutionContext, CompressorRuntime

IMPLEMENTED = True


def __getattr__(name: str) -> Any:
    """Lazy-load runtime types so neutral contracts do not import the CFD stack."""

    if name == "CompressorConfig":
        from .config import CompressorConfig

        return CompressorConfig
    if name in {"CompressorExecutionContext", "CompressorRuntime"}:
        from .context import CompressorExecutionContext, CompressorRuntime

        return {
            "CompressorExecutionContext": CompressorExecutionContext,
            "CompressorRuntime": CompressorRuntime,
        }[name]
    raise AttributeError(name)

__all__ = [
    "CompressorConfig",
    "CompressorExecutionContext",
    "CompressorRuntime",
    "IMPLEMENTED",
]
