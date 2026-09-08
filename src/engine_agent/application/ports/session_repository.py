"""Session, turn, and conversation-state ports used by the chat turn use case."""

from __future__ import annotations

from typing import Any, Protocol

from .turn_unit_of_work import TurnUnitOfWork


class TurnRepository(Protocol):
    """Durable turn/checkpoint store plus its revision lifecycle helpers."""

    def get_turn(self, turn_id: str) -> dict[str, Any] | None: ...

    def get_checkpoint(self, session_id: str) -> dict[str, Any] | None: ...

    def update_turn(self, turn_id: str, **fields: Any) -> bool: ...

    def unit_of_work(self) -> TurnUnitOfWork: ...

    def new_revision_tracker(self, initial: int = 0) -> Any: ...

    def build_checkpoint_callback(
        self,
        *,
        session_id: str,
        turn_id: str,
        execution_id: str,
        revision_tracker: Any,
    ) -> Any: ...

    def advance_checkpoint_revision(
        self,
        revision_tracker: Any,
        *,
        expected: int | None,
        saved_revision: int,
    ) -> None: ...


class SessionRegistry(Protocol):
    """In-memory conversation cache and request-scoped activation."""

    def activate(self, session_id: str) -> Any: ...

    def get(self, session_id: str) -> Any: ...

    def set(self, instance: Any, session_id: str | None = None) -> Any: ...

    def deactivate(self, token: Any) -> None: ...


class CachedStateStore(Protocol):
    """Process-local cached LangGraph state projection."""

    def get_or_create_state(self, session_id: str) -> dict[str, Any]: ...
