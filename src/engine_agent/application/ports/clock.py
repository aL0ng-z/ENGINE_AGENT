"""Clock port for wall-clock timestamps and turn identifiers."""

from __future__ import annotations

from typing import Protocol


class Clock(Protocol):
    def now(self) -> str:
        """Return the current UTC ISO-8601 timestamp."""

    def new_turn_id(self) -> str:
        """Return a fresh, unique turn identifier."""
