"""Object-neutral task and execution contracts for registered tools.

The tooling layer owns validation and result adaptation.  Engineering algorithms receive
validated inputs plus an :class:`ExecutionContext`; they do not reach into Flask,
LangGraph, or process-global callback state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import re
import threading
from types import MappingProxyType
from typing import Any, Callable, Mapping, Protocol, TypeAlias

from pydantic import BaseModel

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SAFE_CONTEXT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_RUN_ID = re.compile(r"^r_[0-9a-f]{16}$")


class TaskStatus(str, Enum):
    """Object-neutral lifecycle states returned by every registered tool."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    ERROR = "error"
    STOPPED = "stopped"
    WAITING_FOR_USER = "waiting_for_user"


@dataclass(frozen=True, slots=True)
class TaskResult:
    """Structured result shared by tooling, agents, and engineering components."""

    status: TaskStatus
    message: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)
    artifacts: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.status, TaskStatus):
            object.__setattr__(self, "status", TaskStatus(self.status))
        if not isinstance(self.message, str):
            raise TypeError("TaskResult.message must be a string")
        object.__setattr__(self, "data", dict(self.data))
        object.__setattr__(self, "artifacts", dict(self.artifacts))

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "message": self.message,
            "data": dict(self.data),
            "artifacts": dict(self.artifacts),
        }


class ExecutionCancelled(RuntimeError):
    """Raised when a cooperative tool execution has been cancelled."""


class CancellationToken:
    """Thread-safe cooperative cancellation token shared by one task execution."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise ExecutionCancelled("tool execution was cancelled")


class ProgressSink(Protocol):
    """Receives structured progress events from a tool execution."""

    def emit(self, event: Mapping[str, Any]) -> None: ...


class ArtifactStore(Protocol):
    """Publishes a local artifact and returns its stable browser-facing URI."""

    def publish(
        self,
        source: Path,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str,
        category: str,
        name: str | None = None,
        run_context: RunContext | None = None,
    ) -> str: ...


class NullProgressSink:
    """Default sink used by non-interactive and test executions."""

    def emit(self, event: Mapping[str, Any]) -> None:
        del event


class UnavailableArtifactStore:
    """Explicit default that prevents accidental writes without an injected store."""

    def publish(
        self,
        source: Path,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str,
        category: str,
        name: str | None = None,
        run_context: RunContext | None = None,
    ) -> str:
        del source, session_id, execution_id, turn_id, category, name, run_context
        raise RuntimeError("artifact store is not configured for this execution")


class _RunPathResolver(Protocol):
    def run_dir(self, run_id: str, *parts: str | Path) -> Path: ...


def _validate_context_id(value: str, *, label: str) -> str:
    if not isinstance(value, str) or _SAFE_CONTEXT_ID.fullmatch(value) is None:
        raise ValueError(f"{label} must match {_SAFE_CONTEXT_ID.pattern}: {value!r}")
    return value


def _validate_positive_index(value: int, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 9999:
        raise ValueError(f"{label} must be an integer between 1 and 9999")
    return value


@dataclass(frozen=True, slots=True)
class RunContext:
    """Immutable identity for one concrete engineering run attempt."""

    run_id: str
    design_task_id: str
    scheme_index: int
    design_version: int
    attempt: int
    parent_run_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or _RUN_ID.fullmatch(self.run_id) is None:
            raise ValueError(f"RunContext.run_id must match {_RUN_ID.pattern}: {self.run_id!r}")
        _validate_context_id(self.design_task_id, label="RunContext.design_task_id")
        _validate_positive_index(self.scheme_index, label="RunContext.scheme_index")
        _validate_positive_index(self.design_version, label="RunContext.design_version")
        _validate_positive_index(self.attempt, label="RunContext.attempt")
        if self.parent_run_id is not None:
            if (
                not isinstance(self.parent_run_id, str)
                or _RUN_ID.fullmatch(self.parent_run_id) is None
            ):
                raise ValueError(
                    "RunContext.parent_run_id must be None or match "
                    f"{_RUN_ID.pattern}: {self.parent_run_id!r}"
                )
            if self.parent_run_id == self.run_id:
                raise ValueError("RunContext.parent_run_id must differ from run_id")

    def input_path(self, runtime_paths: _RunPathResolver, *parts: str | Path) -> Path:
        return runtime_paths.run_dir(self.run_id, "input", *parts)

    def work_path(self, runtime_paths: _RunPathResolver, *parts: str | Path) -> Path:
        return runtime_paths.run_dir(self.run_id, "work", *parts)

    def result_path(self, runtime_paths: _RunPathResolver, *parts: str | Path) -> Path:
        return runtime_paths.run_dir(self.run_id, "result", *parts)

    def logs_path(self, runtime_paths: _RunPathResolver, *parts: str | Path) -> Path:
        return runtime_paths.run_dir(self.run_id, "logs", *parts)

    def input_dir(self, runtime_paths: _RunPathResolver) -> Path:
        return self.input_path(runtime_paths)

    def work_dir(self, runtime_paths: _RunPathResolver) -> Path:
        return self.work_path(runtime_paths)

    def result_dir(self, runtime_paths: _RunPathResolver) -> Path:
        return self.result_path(runtime_paths)

    def logs_dir(self, runtime_paths: _RunPathResolver) -> Path:
        return self.logs_path(runtime_paths)

    def paths(self, runtime_paths: _RunPathResolver) -> Mapping[str, Path]:
        """Return derived run roots without creating or retaining filesystem state."""

        return MappingProxyType(
            {
                "input": self.input_dir(runtime_paths),
                "work": self.work_dir(runtime_paths),
                "result": self.result_dir(runtime_paths),
                "logs": self.logs_dir(runtime_paths),
            }
        )


@dataclass(frozen=True, slots=True, init=False)
class ExecutionContext:
    """Per-invocation dependencies shared by every registered tool handler."""

    session_id: str
    execution_id: str
    turn_id: str
    progress_sink: ProgressSink
    cancellation_token: CancellationToken
    artifact_store: ArtifactStore
    run_context: RunContext | None
    metadata: Mapping[str, Any]

    def __init__(
        self,
        session_id: str,
        execution_id: str | None = None,
        turn_id: str | None = None,
        progress_sink: ProgressSink | None = None,
        cancellation_token: CancellationToken | None = None,
        artifact_store: ArtifactStore | None = None,
        run_context: RunContext | None = None,
        metadata: Mapping[str, Any] | None = None,
        *,
        task_id: str | None = None,
    ) -> None:
        """Build a context, accepting task_id only as a migration alias."""

        if execution_id is None:
            execution_id = task_id
        elif task_id is not None and task_id != execution_id:
            raise ValueError("task_id compatibility alias must equal execution_id")
        if execution_id is None:
            raise ValueError("ExecutionContext.execution_id must be provided")
        # Legacy callers did not have a turn identity. Keeping their execution
        # identity as the turn identity is deterministic until those call sites
        # are migrated to pass both values explicitly.
        if turn_id is None:
            turn_id = execution_id

        object.__setattr__(
            self,
            "session_id",
            _validate_context_id(session_id, label="ExecutionContext.session_id"),
        )
        object.__setattr__(
            self,
            "execution_id",
            _validate_context_id(execution_id, label="ExecutionContext.execution_id"),
        )
        object.__setattr__(
            self,
            "turn_id",
            _validate_context_id(turn_id, label="ExecutionContext.turn_id"),
        )
        object.__setattr__(
            self,
            "progress_sink",
            NullProgressSink() if progress_sink is None else progress_sink,
        )
        object.__setattr__(
            self,
            "cancellation_token",
            CancellationToken() if cancellation_token is None else cancellation_token,
        )
        object.__setattr__(
            self,
            "artifact_store",
            UnavailableArtifactStore() if artifact_store is None else artifact_store,
        )
        object.__setattr__(self, "metadata", MappingProxyType(dict(metadata or {})))

        if run_context is not None and not isinstance(run_context, RunContext):
            raise TypeError("ExecutionContext.run_context must be a RunContext or None")
        object.__setattr__(self, "run_context", run_context)

    @property
    def task_id(self) -> str:
        """Read-only compatibility alias for the former ambiguous field."""

        return self.execution_id

    def report(self, **event: Any) -> None:
        self.cancellation_token.raise_if_cancelled()
        self.progress_sink.emit(MappingProxyType(dict(event)))

    def publish_artifact(
        self,
        source: Path,
        *,
        category: str,
        name: str | None = None,
    ) -> str:
        """Publish one invocation artifact through the configured store."""

        self.cancellation_token.raise_if_cancelled()
        return self.artifact_store.publish(
            source,
            session_id=self.session_id,
            execution_id=self.execution_id,
            turn_id=self.turn_id,
            category=category,
            name=name,
            run_context=self.run_context,
        )

    def check_cancelled(self) -> None:
        self.cancellation_token.raise_if_cancelled()


ToolHandler: TypeAlias = Callable[[BaseModel, ExecutionContext], TaskResult]
ToolRegistration: TypeAlias = Callable[["ToolRegistry"], None]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Validated metadata and handler for one stable component tool."""

    name: str
    component: str
    capability: str
    input_model: type[BaseModel]
    handler: ToolHandler
    description: str = ""

    def __post_init__(self) -> None:
        for label, value in (
            ("name", self.name),
            ("component", self.component),
            ("capability", self.capability),
        ):
            if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
                raise ValueError(f"ToolSpec.{label} must match {_IDENTIFIER.pattern}: {value!r}")
        if not isinstance(self.input_model, type) or not issubclass(self.input_model, BaseModel):
            raise TypeError("ToolSpec.input_model must be a pydantic BaseModel subclass")
        if not callable(self.handler):
            raise TypeError("ToolSpec.handler must be callable")

    @property
    def key(self) -> tuple[str, str]:
        return self.component, self.name

    def invoke(
        self,
        payload: BaseModel | Mapping[str, Any],
        context: ExecutionContext,
    ) -> TaskResult:
        validated = (
            payload
            if isinstance(payload, self.input_model)
            else self.input_model.model_validate(payload)
        )
        context.check_cancelled()
        result = self.handler(validated, context)
        if not isinstance(result, TaskResult):
            raise TypeError(
                f"handler for {self.component}/{self.name} returned "
                f"{type(result).__name__}, expected TaskResult"
            )
        preserves_partial = (
            result.status is TaskStatus.PARTIAL
            and isinstance(result.data, Mapping)
            and result.data.get("publish_partial") is True
        )
        if not preserves_partial:
            context.check_cancelled()
        return result


@dataclass(frozen=True, slots=True)
class ComponentModule:
    """Registration descriptor for a platform component such as ``compressor``."""

    component_id: str
    display_name: str
    capabilities: frozenset[str]
    prompt_config: Mapping[str, str]
    register_tools: ToolRegistration

    def __post_init__(self) -> None:
        if not isinstance(self.component_id, str) or not _IDENTIFIER.fullmatch(self.component_id):
            raise ValueError(
                f"ComponentModule.component_id must match {_IDENTIFIER.pattern}: "
                f"{self.component_id!r}"
            )
        if not isinstance(self.display_name, str) or not self.display_name.strip():
            raise ValueError("ComponentModule.display_name must be a non-empty string")
        normalized_capabilities = frozenset(self.capabilities)
        if not normalized_capabilities:
            raise ValueError("ComponentModule.capabilities must not be empty")
        invalid = sorted(
            value for value in normalized_capabilities if not _IDENTIFIER.fullmatch(value)
        )
        if invalid:
            raise ValueError(f"invalid component capabilities: {invalid}")
        if not callable(self.register_tools):
            raise TypeError("ComponentModule.register_tools must be callable")
        object.__setattr__(self, "capabilities", normalized_capabilities)
        object.__setattr__(self, "prompt_config", MappingProxyType(dict(self.prompt_config)))


__all__ = [
    "ArtifactStore",
    "CancellationToken",
    "ComponentModule",
    "ExecutionCancelled",
    "ExecutionContext",
    "NullProgressSink",
    "ProgressSink",
    "RunContext",
    "TaskResult",
    "TaskStatus",
    "ToolHandler",
    "ToolSpec",
    "UnavailableArtifactStore",
]
