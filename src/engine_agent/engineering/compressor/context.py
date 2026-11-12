"""压气机组件的长期运行时与调用级绑定。"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
import threading
from typing import Any, Callable, Iterator, Mapping

from engine_agent.tooling.contracts import ExecutionContext

from .cfd.control import SimulationController
from .config import CompressorConfig


@dataclass(frozen=True, slots=True)
class CompressorExecutionContext:
    """将对象运行时与通用 ExecutionContext 组合为工程上下文。"""

    runtime: "CompressorRuntime"
    execution: ExecutionContext

    @property
    def session_id(self) -> str:
        return self.execution.session_id

    @property
    def task_id(self) -> str:
        return self.execution.task_id

    @property
    def metadata(self) -> Mapping[str, Any]:
        return self.execution.metadata

    def check_cancelled(self) -> None:
        self.execution.check_cancelled()

    def report(self, **event: Any) -> None:
        self.execution.report(**event)

    def publish_artifact(
        self,
        source: Path,
        *,
        category: str,
        name: str | None = None,
    ) -> str:
        return self.execution.publish_artifact(source, category=category, name=name)

    def record_presentation(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        sink = self.metadata.get("presentation_sink")
        if sink is None:
            return {}
        recorded = sink.record(payload)
        if not isinstance(recorded, Mapping):
            raise TypeError('presentation sink must return a mapping')
        return dict(recorded)


@dataclass(slots=True)
class CompressorRuntime:
    """一个 ApplicationContainer 独占的压气机依赖集合。"""

    config: CompressorConfig
    paths: Any
    model_loader: Any
    geometry_data_loader: Callable[..., Any]
    geometry_artifact_writer: Callable[..., str]
    optimization_llm_factory: Callable[..., Any]
    optimization_artifact_writer: Any
    visualization_artifact_writer: Callable[..., tuple[str, str]]
    command_runner: Any
    viewer_launcher: Callable[..., Any]
    monitor_launcher: Callable[..., Any]
    simulation_controller: SimulationController = field(default_factory=SimulationController)
    evaluation_cache: dict[Any, Any] = field(default_factory=dict)
    evaluation_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    cfx_pre_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @property
    def settings(self):
        return self.config.settings

    @contextmanager
    def bind(self, execution: ExecutionContext) -> Iterator[CompressorExecutionContext]:
        scoped_paths = execution.metadata.get("compressor_paths")
        scoped_settings = execution.metadata.get("compressor_settings") or execution.metadata.get("settings")
        bound_runtime = self
        if scoped_paths is not None or scoped_settings is not None:
            bound_runtime = replace(
                self,
                paths=scoped_paths or self.paths,
                config=(
                    CompressorConfig.from_settings(scoped_settings)
                    if scoped_settings is not None
                    else self.config
                ),
            )
        context = CompressorExecutionContext(bound_runtime, execution)
        runtime_token = _active_runtime.set(bound_runtime)
        execution_token = _active_execution.set(context)
        try:
            yield context
        finally:
            _active_execution.reset(execution_token)
            _active_runtime.reset(runtime_token)


_active_runtime: ContextVar[CompressorRuntime | None] = ContextVar(
    "engine_agent_compressor_runtime",
    default=None,
)
_active_execution: ContextVar[CompressorExecutionContext | None] = ContextVar(
    "engine_agent_compressor_execution",
    default=None,
)


def current_compressor_runtime() -> CompressorRuntime:
    runtime = _active_runtime.get()
    if runtime is None:
        raise RuntimeError("compressor runtime is not bound to this execution")
    return runtime


def current_engineering_context(*, required: bool = True) -> CompressorExecutionContext | None:
    context = _active_execution.get()
    if context is None and required:
        raise RuntimeError("compressor execution context is not bound")
    return context


__all__ = [
    "CompressorExecutionContext",
    "CompressorRuntime",
    "current_compressor_runtime",
    "current_engineering_context",
]
