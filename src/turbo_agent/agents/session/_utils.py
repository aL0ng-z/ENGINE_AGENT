"""Private helpers shared by the session model and versioning mixin."""

from __future__ import annotations

from functools import wraps
import hashlib
import json
from uuid import uuid4

MEMORY_SCHEMA_VERSION = 1
LEGACY_PARAM_KEY_MIGRATIONS = {
    "root_SWA（叶根最大相对厚度位置[m]）": "root_SWA（叶根掠[m]）",
    "root_BOWA（叶根掠[m]）": "root_BOWA（叶根弯[m]）",
    "mid_SWA（叶中最大相对厚度位置[m]）": "mid_SWA（叶中掠[m]）",
    "mid_BOWA（叶中掠[m]）": "mid_BOWA（叶中弯[m]）",
    "tip_SWA（叶顶最大相对厚度位置[m]）": "tip_SWA（叶顶掠[m]）",
    "tip_BOWA（叶顶掠[m]）": "tip_BOWA（叶顶弯[m]）",
}


def migrate_legacy_param_keys(value):
    """Recursively migrate the early swapped SWA/BOWA long labels."""

    if isinstance(value, list):
        return [migrate_legacy_param_keys(item) for item in value]
    if not isinstance(value, dict):
        return value

    migrated = {}
    for key, item in value.items():
        if key not in LEGACY_PARAM_KEY_MIGRATIONS:
            migrated[key] = migrate_legacy_param_keys(item)
    for key, item in value.items():
        if key in LEGACY_PARAM_KEY_MIGRATIONS:
            migrated.setdefault(
                LEGACY_PARAM_KEY_MIGRATIONS[key],
                migrate_legacy_param_keys(item),
            )
    return migrated


def safe_fmt(value, fmt=".3f"):
    """Format a possibly missing or non-numeric value safely."""

    if value is None or value == "N/A":
        return "N/A"
    try:
        return f"{float(value):{fmt}}"
    except (ValueError, TypeError):
        return str(value)


def synchronized(method):
    """Guard a compound model mutation with its instance re-entrant lock."""

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


def _legacy_message_id(message: dict, *, index: int) -> str:
    """Derive a deterministic legacy ID from the original message content.

    Legacy messages predate the stable ``message_id`` field.  The ID is derived
    from the message's original ordering and existing metadata so that identical
    content from different tasks still receives different IDs and restarting
    never changes an existing ID.
    """

    ordered = {
        "index": index,
        "role": message.get("role"),
        "event_type": message.get("event_type"),
        "content": message.get("content"),
        "timestamp": message.get("timestamp"),
        "turn_id": message.get("turn_id"),
    }
    payload = json.dumps(ordered, ensure_ascii=False, sort_keys=True, default=str)
    return "legacy_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def new_message_id() -> str:
    """Return a fresh, collision-resistant message ID."""

    return "m_" + uuid4().hex


def ensure_message_id(message: dict, *, index: int | None = None) -> str:
    """Return an existing stable ``message_id`` or assign one deterministically.

    New writes without an ID receive a fresh ``m_`` ID.  Legacy loaded messages
    (identified by the absence of a ``message_id``) are stamped in place with a
    deterministic ``legacy_`` ID derived from the message and its original index.
    """

    current = message.get("message_id")
    if isinstance(current, str) and current:
        return current
    if index is not None and isinstance(index, int) and index >= 0:
        message["message_id"] = _legacy_message_id(message, index=index)
        return message["message_id"]
    message["message_id"] = new_message_id()
    return message["message_id"]


__all__ = [
    "MEMORY_SCHEMA_VERSION",
    "migrate_legacy_param_keys",
    "safe_fmt",
    "synchronized",
    "ensure_message_id",
    "new_message_id",
]
