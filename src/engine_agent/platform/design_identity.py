"""Deterministic, layer-neutral identities for design tasks."""

from __future__ import annotations

import hashlib
import re

_EXECUTION_TIMESTAMP = re.compile(r"^task_(\d{8})_(\d{6})(?:_|$)")
_VALID_TASK_ID = re.compile(r"^task_\d{8}_\d{6}(?:_[A-Za-z0-9_-]+)?$")


def design_task_id_for_execution(
    execution_id: str, task_ordinal: int = 1, *, tool_call_id: str | None = None
) -> str:
    """Derive one stable task id from an execution and its task ordinal."""

    if not isinstance(execution_id, str) or not execution_id.strip():
        raise ValueError("execution_id is required to derive a design task id")
    if isinstance(task_ordinal, bool) or not isinstance(task_ordinal, int) or task_ordinal < 1:
        raise ValueError("task_ordinal must be a positive integer")
    normalized_execution = execution_id.strip()
    match = _EXECUTION_TIMESTAMP.match(normalized_execution)
    timestamp = f"{match.group(1)}_{match.group(2)}" if match else "19700101_000000"
    identity = f"{normalized_execution}|design|{task_ordinal}"
    if tool_call_id is not None:
        if not isinstance(tool_call_id, str) or not tool_call_id:
            raise ValueError("tool_call_id must be a non-empty string")
        identity += f"|call|{tool_call_id}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    task_id = f"task_{timestamp}_design_{task_ordinal}_{digest}"
    if _VALID_TASK_ID.fullmatch(task_id) is None:  # Defensive invariant.
        raise RuntimeError("derived design task id is invalid")
    return task_id


__all__ = ["design_task_id_for_execution"]
