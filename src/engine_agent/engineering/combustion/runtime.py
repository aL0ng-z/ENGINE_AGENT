"""燃烧室组件的运行时与装配结果类型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import subprocess
from threading import RLock, Event
from typing import Any, Callable, Mapping

from engine_agent.engineering.combustion.common import ProjectPaths
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import ComponentModule, ToolSpec


@dataclass(slots=True)
class CombustionRuntime:
    settings: Settings
    runtime_paths: RuntimePaths
    paths: ProjectPaths
    fluent_executable: Path
    _lock: RLock = field(default_factory=RLock, repr=False)
    _processes: dict[str, subprocess.Popen[bytes]] = field(default_factory=dict, repr=False)
    _stop_events: dict[str, Event] = field(default_factory=dict, repr=False)

    def register_process(self, run_id: str, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._processes[run_id] = process

    def unregister_process(self, run_id: str) -> None:
        with self._lock:
            self._processes.pop(run_id, None)

    def active_process(self, run_id: str) -> subprocess.Popen[bytes] | None:
        with self._lock:
            process = self._processes.get(run_id)
            if process is not None and process.poll() is not None:
                self._processes.pop(run_id, None)
                return None
            return process


@dataclass(frozen=True, slots=True)
class BuiltCombustionComponent:
    module: ComponentModule
    runtime: CombustionRuntime
    tool_specs: tuple[ToolSpec, ...]
    operations: Mapping[str, Callable[..., Any]]
