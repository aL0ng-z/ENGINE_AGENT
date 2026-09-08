"""Execution lease port serialising one active chat turn."""

from __future__ import annotations

from typing import Protocol


class ExecutionLease(Protocol):
    """Own the process-wide exclusive execution lock for one turn."""

    def acquire(self, session_id: str) -> bool:
        """Try to acquire the exclusive lease for ``session_id``.

        Returns ``False`` when another turn already holds the lock.
        """

    def release(self) -> None:
        """Release the lease and clear any active-job marker."""
