"""Context-local session identity and active-session accounting."""

from __future__ import annotations

from contextlib import contextmanager
import contextvars
import re
import threading
from typing import Iterator, Optional

DEFAULT_SESSION_ID = "default"
SESSION_ID_MAX_LENGTH = 128
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def validate_session_id(session_id: str) -> str:
    """Validate a bounded identifier before it can become a cache or path key."""

    if not isinstance(session_id, str):
        raise ValueError("session_id 必须是字符串")
    session_id = session_id.strip()
    if not session_id or len(session_id) > SESSION_ID_MAX_LENGTH:
        raise ValueError(f"session_id 长度必须为 1-{SESSION_ID_MAX_LENGTH} 个字符")
    if not SESSION_ID_PATTERN.fullmatch(session_id):
        raise ValueError(
            "session_id 只能包含英文字母、数字、下划线和连字符，" "且必须以字母或数字开头"
        )
    return session_id


class SessionContext:
    """Bind a session id to the current thread/task context."""

    def __init__(self, default_session_id: str = DEFAULT_SESSION_ID) -> None:
        self.default_session_id = validate_session_id(default_session_id)
        self._active_session_id: contextvars.ContextVar[str] = contextvars.ContextVar(
            f"engine_agent_session_id_{id(self)}",
            default=self.default_session_id,
        )
        self._active_counts: dict[str, int] = {}
        self._lock = threading.RLock()

    @property
    def active_counts(self) -> dict[str, int]:
        """Expose the live mapping for diagnostics and compatibility tests."""

        return self._active_counts

    def resolve(self, session_id: Optional[str] = None) -> str:
        return validate_session_id(session_id or self._active_session_id.get())

    def activate(self, session_id: str) -> contextvars.Token:
        safe_id = validate_session_id(session_id)
        with self._lock:
            self._active_counts[safe_id] = self._active_counts.get(safe_id, 0) + 1
        return self._active_session_id.set(safe_id)

    def deactivate(self, token: contextvars.Token) -> None:
        safe_id = self._active_session_id.get()
        self._active_session_id.reset(token)
        with self._lock:
            remaining = self._active_counts.get(safe_id, 0) - 1
            if remaining > 0:
                self._active_counts[safe_id] = remaining
            else:
                self._active_counts.pop(safe_id, None)

    def is_active(self, session_id: str) -> bool:
        safe_id = validate_session_id(session_id)
        with self._lock:
            return self._active_counts.get(safe_id, 0) > 0

    @contextmanager
    def bind(self, session_id: str) -> Iterator[str]:
        token = self.activate(session_id)
        try:
            yield validate_session_id(session_id)
        finally:
            self.deactivate(token)


__all__ = [
    "DEFAULT_SESSION_ID",
    "SESSION_ID_MAX_LENGTH",
    "SessionContext",
    "validate_session_id",
]
