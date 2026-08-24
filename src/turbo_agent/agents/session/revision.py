"""Thread-safe monotonic revision tracking for durable session writes.

The tracker serializes checkpoint/session/memory revision increments for one
request.  Stale writers that carry an ``expected_revision`` which no longer
matches the current value are rejected, so an accepted or tool checkpoint can
never be overwritten by an older snapshot after a downstream failure.
"""

from __future__ import annotations

import threading
from typing import Optional


class RevisionConflictError(RuntimeError):
    """Raised when a stale writer attempts to advance a revision it does not own."""


class RevisionTracker:
    """Serialize revision advances and reject stale expected revisions."""

    def __init__(self, initial: int = 0) -> None:
        if initial < 0:
            raise ValueError("initial revision 不能为负数")
        self._lock = threading.RLock()
        self._revision = int(initial)

    @property
    def current(self) -> int:
        with self._lock:
            return self._revision

    def expected(self) -> int | None:
        """Return the expected revision a fresh writer must carry.

        Returns ``None`` for the very first write so a brand-new session can be
        created without a stale-revision guard, matching repository semantics.
        """

        with self._lock:
            return None if self._revision == 0 else self._revision

    def advance(self, expected: Optional[int] = None) -> int:
        """Advance the revision only when ``expected`` matches the current value.

        ``expected=None`` permits advancing from any state (used for the initial
        write after acceptance).  Returns the new revision.
        """

        with self._lock:
            if expected is not None and expected != self._revision:
                raise RevisionConflictError(
                    f"revision 冲突: 当前 {self._revision}，期望 {expected}"
                )
            self._revision += 1
            return self._revision

    def expect_then_advance(self) -> int:
        """Return the expected revision and advance atomically.

        This is used when a writer performs the read-check-write sequence against
        the SQLite row and needs the tracker to reflect the new value afterwards.
        """

        with self._lock:
            expected = None if self._revision == 0 else self._revision
            self._revision += 1
            return expected if expected is not None else 1


__all__ = ["RevisionConflictError", "RevisionTracker"]
