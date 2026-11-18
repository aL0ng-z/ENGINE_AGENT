"""Input DTO for one chat turn."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ChatTurnCommand:
    """Validated, HTTP-independent inputs for one chat turn."""

    session_id: str
    turn_id: str | None
    user_message: str
    language: str
    workspace_component_id: str
    planning_mode: str | None = None
