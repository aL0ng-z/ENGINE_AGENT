"""Bounded redaction for values crossing public presentation boundaries."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

PUBLIC_PATH_REDACTION = "[server-path-redacted]"
PUBLIC_TRUNCATION_MARKER = "...[truncated]"
MAX_PUBLIC_TEXT_CHARS = 65_536
MAX_PUBLIC_DEPTH = 24
MAX_PUBLIC_COLLECTION_ITEMS = 4_096

_ARTIFACT_ID = re.compile(r"^a_[0-9a-f]{16}$")
_ARTIFACT_URL = re.compile(r"/api/artifacts/a_[0-9a-f]{16}")
_MONITOR_ACTIVATION_URL = re.compile(
    r"/api/sessions/[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
    r"/simulation-runs/r_[0-9a-f]{16}/monitor/activate"
)
_PROTECTED_ARTIFACT = re.compile(r"\x00artifact-url-(\d+)\x00")

# These patterns deliberately require an absolute root. Relative filenames,
# ordinary backslash escapes, HTTP(S) URLs, and artifact URLs remain readable.
# Whitespace remains part of a rooted path match: an absolute path such as
# ``C:\Program Files\...`` must never leak a suffix just because it contains spaces.
_ABSOLUTE_PATHS = (
    re.compile(r"(?<![\w:/])/(?![/\s])" r"[^<>\r\n|,;()\[\]{}]{1,4096}"),
    re.compile(
        r"(?<![A-Za-z0-9_])\\\\[^\\/\s]{1,255}[\\/][^\\/\s]{1,255}[\\/]"
        r"[^<>\x22|?*\r\n,;()\[\]{}]{0,4096}"
    ),
    re.compile(
        r"(?<![A-Za-z0-9_])\\\\[^\\/\s]{1,255}[\\/][^\\/\s]{1,255}"
        r"(?:[\\/][^\s<>|?*\r\n,;()\[\]{}]{0,4096})?"
    ),
    re.compile(
        r"(?<![A-Za-z0-9_])"
        r"(?:[A-Za-z]:[\\/]|\\\\[^\\/\s]{1,255}[\\/][^\\/\s]{1,255}[\\/])"
        r"[^<>\"|?*\r\n,;()\[\]{}]{0,4096}"
    ),
    re.compile(r"(?<![\w:/])/(?!/)" r"[^\s<>\"'`|,;()\[\]{}]{1,4096}"),
)

_PUBLIC_ARTIFACT_PATH_FIELDS = frozenset(
    {
        "plot_path",
        "history_path",
        "image_path",
        "json_path",
        "visualization_path",
        "visualization_json_path",
    }
)


def public_artifact_url_or_none(value: object) -> str | None:
    if not isinstance(value, str) or _ARTIFACT_URL.fullmatch(value) is None:
        return None
    return value


def artifact_id_or_none(value: object) -> str | None:
    if not isinstance(value, str) or _ARTIFACT_ID.fullmatch(value) is None:
        return None
    return value


def sanitize_public_text(
    value: str,
    *,
    max_chars: int = MAX_PUBLIC_TEXT_CHARS,
) -> str:
    """Redact absolute filesystem paths embedded anywhere in bounded text."""

    if not isinstance(value, str):
        raise TypeError("public text must be a string")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 0:
        raise ValueError("max_chars must be a non-negative integer")
    truncated = len(value) > max_chars
    text = value[:max_chars]
    protected: list[str] = []

    def protect(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x00artifact-url-{len(protected) - 1}\x00"

    for pattern in (_ARTIFACT_URL, _MONITOR_ACTIVATION_URL):
        text = pattern.sub(protect, text)
    for pattern in _ABSOLUTE_PATHS:
        text = pattern.sub(PUBLIC_PATH_REDACTION, text)

    def restore(match: re.Match[str]) -> str:
        index = int(match.group(1))
        return protected[index] if index < len(protected) else PUBLIC_PATH_REDACTION

    text = _PROTECTED_ARTIFACT.sub(restore, text)
    return text + (PUBLIC_TRUNCATION_MARKER if truncated else "")


def _is_server_location_field(key: object) -> bool:
    if not isinstance(key, str):
        return False
    normalized = key.lower()
    location_names = (
        "path",
        "paths",
        "file",
        "files",
        "dir",
        "dirs",
        "folder",
        "folders",
        "root",
        "roots",
    )
    return normalized in location_names or normalized.endswith(
        tuple(f"_{name}" for name in location_names)
    )


def _sanitize_location_value(
    value: object,
    *,
    depth: int,
    active: set[int],
) -> object:
    if depth > MAX_PUBLIC_DEPTH:
        return None
    if isinstance(value, Mapping):
        return _sanitize_mapping(value, depth=depth, active=active, location_values=True)
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_location_value(item, depth=depth + 1, active=active)
            for item in value[:MAX_PUBLIC_COLLECTION_ITEMS]
        ]
    if isinstance(value, (set, frozenset)):
        return [
            _sanitize_location_value(item, depth=depth + 1, active=active)
            for item in sorted(value, key=str)[:MAX_PUBLIC_COLLECTION_ITEMS]
        ]
    return public_artifact_url_or_none(value)


def _sanitize_mapping(
    value: Mapping[Any, Any],
    *,
    depth: int,
    active: set[int],
    location_values: bool = False,
) -> dict[Any, object]:
    identity = id(value)
    if identity in active or depth > MAX_PUBLIC_DEPTH:
        return {}
    active.add(identity)
    try:
        result: dict[Any, object] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_PUBLIC_COLLECTION_ITEMS:
                break
            safe_key = sanitize_public_text(key) if isinstance(key, str) else key
            if location_values:
                result[safe_key] = _sanitize_location_value(
                    item,
                    depth=depth + 1,
                    active=active,
                )
            elif _is_server_location_field(key) or key in _PUBLIC_ARTIFACT_PATH_FIELDS:
                result[safe_key] = _sanitize_location_value(
                    item,
                    depth=depth + 1,
                    active=active,
                )
            elif isinstance(key, str) and (key == "artifact_id" or key.endswith("_artifact_id")):
                result[safe_key] = artifact_id_or_none(item)
            else:
                result[safe_key] = _sanitize_public_payload(
                    item,
                    depth=depth + 1,
                    active=active,
                )
        return result
    finally:
        active.remove(identity)


def _sanitize_public_payload(
    value: object,
    *,
    depth: int,
    active: set[int],
) -> object:
    if depth > MAX_PUBLIC_DEPTH:
        return None
    if isinstance(value, str):
        return sanitize_public_text(value)
    if isinstance(value, Mapping):
        return _sanitize_mapping(value, depth=depth, active=active)
    if isinstance(value, (list, tuple)):
        identity = id(value)
        if identity in active:
            return []
        active.add(identity)
        try:
            return [
                _sanitize_public_payload(item, depth=depth + 1, active=active)
                for item in value[:MAX_PUBLIC_COLLECTION_ITEMS]
            ]
        finally:
            active.remove(identity)
    if isinstance(value, (set, frozenset)):
        return [
            _sanitize_public_payload(item, depth=depth + 1, active=active)
            for item in sorted(value, key=str)[:MAX_PUBLIC_COLLECTION_ITEMS]
        ]
    return value


def sanitize_public_payload(value: object) -> object:
    """Recursively sanitize one JSON-like public projection."""

    return _sanitize_public_payload(value, depth=0, active=set())


__all__ = [
    "MAX_PUBLIC_COLLECTION_ITEMS",
    "MAX_PUBLIC_DEPTH",
    "MAX_PUBLIC_TEXT_CHARS",
    "PUBLIC_PATH_REDACTION",
    "PUBLIC_TRUNCATION_MARKER",
    "artifact_id_or_none",
    "public_artifact_url_or_none",
    "sanitize_public_payload",
    "sanitize_public_text",
]
