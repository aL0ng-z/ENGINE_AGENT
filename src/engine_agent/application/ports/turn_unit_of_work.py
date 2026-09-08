"""Transaction port for atomic session, turn, and checkpoint writes."""

from __future__ import annotations

from typing import Any, Protocol


class TurnUnitOfWork(Protocol):
    """One atomic transaction spanning memory, turn, and checkpoint writes."""

    def __enter__(self) -> "TurnUnitOfWork": ...

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> bool: ...

    def save_memory(
        self,
        session_id: str,
        memory: Any,
        *,
        expected_revision: int | None = None,
        status: str | None = None,
    ) -> int: ...

    def begin_turn(
        self,
        session_id: str,
        turn_id: str,
        *,
        status: str = "accepted",
        intent: str | None = None,
        started_at: Any = None,
    ) -> None: ...

    def save_checkpoint(
        self,
        session_id: str,
        state: Any,
        stage: str,
        *,
        expected_revision: int | None = None,
    ) -> int: ...

    def update_turn(
        self,
        turn_id: str,
        *,
        status: str | None = None,
        intent: Any = None,
        error: Any = None,
        finished_at: Any = None,
    ) -> bool: ...
