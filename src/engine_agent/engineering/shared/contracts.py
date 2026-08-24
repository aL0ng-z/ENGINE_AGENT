"""Backend-neutral contracts for simulation execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Mapping, Protocol

from engine_agent.tooling.contracts import TaskResult

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True, slots=True)
class SimulationRequest:
    """Validated request passed from a component domain to a solver backend."""

    component: str
    analysis: str
    working_directory: Path
    parameters: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for label, value in (("component", self.component), ("analysis", self.analysis)):
            if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
                raise ValueError(f"invalid simulation {label}: {value!r}")
        directory = Path(self.working_directory).expanduser().resolve()
        object.__setattr__(self, "working_directory", directory)
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))


class SimulationContext(Protocol):
    """Structural context implemented by the tool-layer ExecutionContext."""

    session_id: str
    task_id: str

    def check_cancelled(self) -> None: ...

    def report(self, **event: Any) -> None: ...


class SimulationBackend(Protocol):
    """Injectable solver boundary used by compressor simulation orchestration."""

    def run(
        self,
        request: SimulationRequest,
        context: SimulationContext,
    ) -> TaskResult: ...


__all__ = ["SimulationBackend", "SimulationContext", "SimulationRequest"]
