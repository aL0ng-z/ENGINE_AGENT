"""Process-local Web job and presentation state with explicit ownership."""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

from engine_agent.agents.session import SessionRegistry, validate_session_id

from .progress import ProgressBroker


class SessionStateService:
    """Own active jobs, LangGraph snapshots, and browser presentation history."""

    def __init__(
        self,
        session_registry: SessionRegistry,
        progress: ProgressBroker,
        *,
        max_sessions: int = 100,
    ) -> None:
        self.session_registry = session_registry
        self.progress = progress
        self.max_sessions = max(1, int(max_sessions))
        self.sessions: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        self.execution_lock = threading.RLock()
        self.active_job_session_id: str | None = None

    def begin_exclusive(self, session_id: str | None = None) -> bool:
        acquired = self.execution_lock.acquire(blocking=False)
        if acquired and session_id is not None:
            self.active_job_session_id = validate_session_id(session_id)
        return acquired

    def end_exclusive(self, *, clear_active_job: bool = False) -> None:
        if clear_active_job:
            self.active_job_session_id = None
        self.execution_lock.release()

    def evict_oldest_if_needed(self, incoming_session_id: str) -> None:
        incoming_session_id = validate_session_id(incoming_session_id)
        if incoming_session_id in self.sessions:
            self.sessions.move_to_end(incoming_session_id)
            return
        while len(self.sessions) >= self.max_sessions:
            oldest_session_id = next(
                (
                    candidate
                    for candidate in self.sessions
                    if not self.session_registry.context.is_active(candidate)
                ),
                None,
            )
            if oldest_session_id is None:
                break
            self.sessions.pop(oldest_session_id)
            self.session_registry.discard(oldest_session_id)
            self.progress.remove(oldest_session_id)

    def get_or_create_state(self, session_id: str) -> dict[str, Any]:
        session_id = validate_session_id(session_id)
        self.evict_oldest_if_needed(session_id)
        state = self.sessions.setdefault(session_id, {"state": None})
        self.sessions.move_to_end(session_id)
        return state

    def clear_runtime_state(self, session_id: str) -> None:
        session_id = validate_session_id(session_id)
        self.sessions.pop(session_id, None)
        self.session_registry.discard(session_id)
        self.progress.clear(session_id)

    def clear_all_presentations(self) -> None:
        self.sessions.clear()

    @staticmethod
    def busy_payload() -> tuple[dict[str, str], int, dict[str, str]]:
        return (
            {
                "error": "系统正在执行另一个工程任务，请稍后重试",
                "type": "busy",
            },
            409,
            {"Retry-After": "5"},
        )


__all__ = ["SessionStateService"]
