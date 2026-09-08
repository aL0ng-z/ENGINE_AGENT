"""Request execution scope port binding callbacks and the tool lifecycle."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ContextManager, Protocol


class RequestExecutionScope(Protocol):
    """Bind request-local callbacks and the formal tool execution context."""

    def bind(
        self,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str,
        progress_sink: Any,
        metadata: Mapping[str, Any],
    ) -> ContextManager[Any]: ...
