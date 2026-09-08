"""Id generator port for request-scoped execution identifiers."""

from __future__ import annotations

from typing import Protocol


class IdGenerator(Protocol):
    def new_execution_id(self, prefix: str = "agent") -> str:
        """Return a fresh request execution identifier with the given prefix."""
