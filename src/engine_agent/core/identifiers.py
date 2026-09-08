"""框架无关的标识验证。

复用 ``tooling/contracts.py`` / ``platform/paths.py`` 的既有正则与验证规则，
纯函数原样下移；旧位置 re-export 同一类型与函数，不创建第二套不同正则
（PLAN.md Phase 2）。本模块只依赖标准库。
"""

from __future__ import annotations

import re

_RUN_ID_PATTERN = re.compile(r"^r_[0-9a-f]{16}$")
_DESIGN_ID_PATTERN = re.compile(r"^d_[0-9a-f]{16}$")
_SAFE_CONTEXT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_ARTIFACT_ID_PATTERN = re.compile(r"^a_[0-9a-f]{16}$")


def validate_run_id(value: str) -> str:
    """Validate and return a canonical ``r_<16hex>`` identifier."""

    if not isinstance(value, str) or _RUN_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"run_id must match {_RUN_ID_PATTERN.pattern}: {value!r}")
    return value


def validate_design_id(value: str) -> str:
    """Validate and return a canonical ``d_<16hex>`` identifier."""

    if not isinstance(value, str) or _DESIGN_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"design_id must match {_DESIGN_ID_PATTERN.pattern}: {value!r}")
    return value


def validate_artifact_id(value: str) -> str:
    """Validate and return a canonical ``a_<16hex>`` identifier."""

    if not isinstance(value, str) or _ARTIFACT_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"artifact_id must match {_ARTIFACT_ID_PATTERN.pattern}: {value!r}")
    return value


def validate_context_id(value: str, *, label: str) -> str:
    """Validate a bounded context identifier shared by ExecutionContext fields."""

    if not isinstance(value, str) or _SAFE_CONTEXT_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{label} must match {_SAFE_CONTEXT_ID_PATTERN.pattern}: {value!r}")
    return value


def validate_positive_index(value: int, *, label: str) -> int:
    """Validate a positive 1-based scheme/version/attempt index."""

    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 9999:
        raise ValueError(f"{label} must be an integer between 1 and 9999")
    return value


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


__all__ = [
    "validate_session_id",
    "SESSION_ID_MAX_LENGTH",
    "SESSION_ID_PATTERN",
    "_ARTIFACT_ID_PATTERN",
    "_DESIGN_ID_PATTERN",
    "_RUN_ID_PATTERN",
    "_SAFE_CONTEXT_ID_PATTERN",
    "validate_artifact_id",
    "validate_context_id",
    "validate_design_id",
    "validate_positive_index",
    "validate_run_id",
]
