"""Progress publisher port for the Web/SSE transport boundary."""

from __future__ import annotations

from typing import Any, Protocol


class ProgressPublisher(Protocol):
    """Publish turn progress without depending on the Web transport."""

    def discard_inactive_turns(
        self,
        session_id: str,
        *,
        keep_turn_id: str | None = None,
    ) -> None: ...

    def clear(self, session_id: str, *, turn_id: str | None = None) -> None: ...

    def publish(
        self,
        session_id: str,
        payload: dict[str, Any],
        *,
        turn_id: str | None = None,
    ) -> None: ...

    def execution_sink(self, session_id: str, turn_id: str | None = None) -> Any: ...
