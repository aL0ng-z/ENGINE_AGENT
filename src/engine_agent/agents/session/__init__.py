"""Public session model, context, persistence, and registry API."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

from ._utils import MEMORY_SCHEMA_VERSION
from .context import (
    DEFAULT_SESSION_ID,
    SESSION_ID_MAX_LENGTH,
    SessionContext,
    validate_session_id,
)
from .context_builder import (
    ContextBuildResult,
    ContextBuilder,
    ContextInputs,
    ContextPolicy,
    ContextPurpose,
    ContextSection,
    ContextSectionName,
    DEFAULT_CONTEXT_POLICIES,
)
from .codec import (
    CHECKPOINT_CODEC_VERSION,
    CHECKPOINT_STAGES,
    MAX_CHECKPOINT_BYTES,
    CheckpointCodec,
    CheckpointCodecError,
    CheckpointTooLargeError,
    UnsupportedCheckpointValue,
    dumps_checkpoint,
    loads_checkpoint,
    validate_checkpoint_stage,
)
from .model import ConversationMemory
from .repository import (
    RevisionConflictError,
    SessionRepositoryError,
    SessionUnitOfWork,
    SqliteSessionRepository,
    UnsupportedSchemaVersionError,
)
from .registry import SessionRegistry
from .store import JsonSessionStore, SessionStore, atomic_write_json, load_json_file

_active_registry: ContextVar[SessionRegistry | None] = ContextVar(
    "engine_agent_session_registry",
    default=None,
)


def get_default_registry() -> SessionRegistry:
    registry = _active_registry.get()
    if registry is None:
        raise RuntimeError(
            "session registry is not bound; use ApplicationContainer.agent_execution_scope() "
            "or use_session_registry()"
        )
    return registry


def set_default_registry(registry: SessionRegistry) -> SessionRegistry | None:
    """Bind a registry in the current context and return the previous value."""

    if not isinstance(registry, SessionRegistry):
        raise TypeError("registry 必须是 SessionRegistry")
    previous = _active_registry.get()
    _active_registry.set(registry)
    return previous


@contextmanager
def use_session_registry(registry: SessionRegistry) -> Iterator[SessionRegistry]:
    if not isinstance(registry, SessionRegistry):
        raise TypeError("registry 必须是 SessionRegistry")
    token = _active_registry.set(registry)
    try:
        yield registry
    finally:
        _active_registry.reset(token)


def activate_memory_session(session_id: str):
    return get_default_registry().activate(session_id)


def deactivate_memory_session(token) -> None:
    get_default_registry().deactivate(token)


@contextmanager
def memory_session(session_id: str) -> Iterator[ConversationMemory]:
    with get_default_registry().session(session_id) as instance:
        yield instance


def get_memory(session_id: Optional[str] = None) -> ConversationMemory:
    return get_default_registry().get(session_id)


def set_memory(
    instance: ConversationMemory,
    session_id: Optional[str] = None,
) -> ConversationMemory:
    return get_default_registry().set(instance, session_id)


def reset_memory(session_id: Optional[str] = None) -> ConversationMemory:
    return get_default_registry().reset(session_id)


def discard_memory(session_id: str) -> None:
    get_default_registry().discard(session_id)


def save_session(session_id: str) -> str:
    return get_default_registry().save(session_id)


def load_session(session_id: str) -> Optional[ConversationMemory]:
    return get_default_registry().load(session_id)


def list_saved_sessions():
    return get_default_registry().list()


def legacy_session_exists(session_id: str) -> bool:
    return get_default_registry().legacy_exists(session_id)


def delete_session(session_id: str) -> bool:
    return get_default_registry().delete(session_id)


__all__ = [
    "ContextBuildResult",
    "ContextBuilder",
    "ContextInputs",
    "ContextPolicy",
    "ContextPurpose",
    "ContextSection",
    "ContextSectionName",
    "DEFAULT_CONTEXT_POLICIES",
    "DEFAULT_SESSION_ID",
    "CHECKPOINT_CODEC_VERSION",
    "CHECKPOINT_STAGES",
    "MAX_CHECKPOINT_BYTES",
    "CheckpointCodec",
    "CheckpointCodecError",
    "CheckpointTooLargeError",
    "JsonSessionStore",
    "MEMORY_SCHEMA_VERSION",
    "SESSION_ID_MAX_LENGTH",
    "SessionContext",
    "SessionRegistry",
    "SessionRepositoryError",
    "SessionUnitOfWork",
    "SessionStore",
    "SqliteSessionRepository",
    "RevisionConflictError",
    "UnsupportedCheckpointValue",
    "UnsupportedSchemaVersionError",
    "ConversationMemory",
    "activate_memory_session",
    "atomic_write_json",
    "deactivate_memory_session",
    "delete_session",
    "dumps_checkpoint",
    "discard_memory",
    "get_default_registry",
    "get_memory",
    "legacy_session_exists",
    "list_saved_sessions",
    "load_json_file",
    "loads_checkpoint",
    "load_session",
    "memory_session",
    "reset_memory",
    "save_session",
    "set_default_registry",
    "set_memory",
    "use_session_registry",
    "validate_checkpoint_stage",
    "validate_session_id",
]
