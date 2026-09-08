"""Clock port for wall-clock timestamps and turn identifiers."""

from __future__ import annotations

from typing import Protocol


class Clock(Protocol):
    def now(self) -> str:
        """Return the current UTC ISO-8601 timestamp."""
