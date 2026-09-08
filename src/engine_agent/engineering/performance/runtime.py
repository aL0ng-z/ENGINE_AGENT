"""总体性能组件的运行时与装配结果类型。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import ComponentModule, ToolSpec


@dataclass(frozen=True, slots=True)
class PerformanceRuntime:
    settings: Settings
    runtime_paths: RuntimePaths
    image_path: Path


@dataclass(frozen=True, slots=True)
class BuiltPerformanceComponent:
    module: ComponentModule
    runtime: PerformanceRuntime
    tool_specs: tuple[ToolSpec, ...]
    operations: Mapping[str, Callable[..., Any]]


def default_engine_cutaway_image_path() -> Path:
    """打包资源中的发动机剖面示意图（presentation asset）。"""
    return (
        Path(__file__).resolve().parents[2]
        / "web"
        / "static"
        / "images"
        / "performance"
        / "engine_cutaway.png"
    ).resolve()
