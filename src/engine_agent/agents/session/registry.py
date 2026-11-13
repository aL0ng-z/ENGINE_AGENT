"""In-memory session cache coordinated with an injected persistence store."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import threading
from typing import Dict, Iterator, List, Optional

from .context import SessionContext, validate_session_id
from .model import ConversationMemory
from .store import SessionStore


class SessionRegistry:
    """Own session identity, bounded cache, and persistence orchestration."""

    def __init__(
        self,
        store: SessionStore,
        *,
        context: SessionContext | None = None,
        max_instances: int = 100,
    ) -> None:
        if max_instances < 1:
            raise ValueError("max_instances 必须是正整数")
        self.store = store
        self.context = context or SessionContext()
        self.max_instances = max_instances
        self._instances: "OrderedDict[str, ConversationMemory]" = OrderedDict()
        self._lock = threading.RLock()

    @property
    def instances(self) -> "OrderedDict[str, ConversationMemory]":
        """Return the live cache for diagnostics; callers must not replace it."""

        return self._instances

    def _evict_locked(self) -> None:
        while len(self._instances) > self.max_instances:
            evicted = False
            for candidate in list(self._instances):
                if not self.context.is_active(candidate):
                    self._instances.pop(candidate, None)
                    evicted = True
                    break
            if not evicted:
                break

    def get(self, session_id: Optional[str] = None) -> ConversationMemory:
        safe_id = self.context.resolve(session_id)
        with self._lock:
            instance = self._instances.get(safe_id)
            if instance is not None:
                self._instances.move_to_end(safe_id)
                return instance
        # 磁盘读取与反序列化不占全局缓存锁；竞争加载只发布一个实例。
        payload = self.store.load(safe_id)
        loaded = ConversationMemory.from_dict(payload) if payload is not None else ConversationMemory()
        with self._lock:
            instance = self._instances.setdefault(safe_id, loaded)
            self._instances.move_to_end(safe_id)
            self._evict_locked()
            return instance

    def set(
        self,
        instance: ConversationMemory,
        session_id: Optional[str] = None,
    ) -> ConversationMemory:
        if not isinstance(instance, ConversationMemory):
            raise TypeError("instance 必须是 ConversationMemory")
        safe_id = self.context.resolve(session_id)
        with self._lock:
            self._instances[safe_id] = instance
            self._instances.move_to_end(safe_id)
            self._evict_locked()
        return instance

    def reset(self, session_id: Optional[str] = None) -> ConversationMemory:
        safe_id = self.context.resolve(session_id)
        return self.set(ConversationMemory(), safe_id)

    def discard(self, session_id: str) -> None:
        safe_id = validate_session_id(session_id)
        with self._lock:
            self._instances.pop(safe_id, None)

    def save(self, session_id: str) -> str:
        safe_id = validate_session_id(session_id)
        memory = self.get(safe_id)
        with memory._lock:
            return self.store.save(safe_id, memory.snapshot())

    def load(self, session_id: str) -> Optional[ConversationMemory]:
        safe_id = validate_session_id(session_id)
        payload = self.store.load(safe_id)
        if payload is None:
            return None
        return self.set(ConversationMemory.from_dict(payload), safe_id)

    def list(self) -> List[Dict]:
        return self.store.list()

    def legacy_exists(self, session_id: str) -> bool:
        return self.store.legacy_exists(validate_session_id(session_id))

    def delete(self, session_id: str) -> bool:
        safe_id = validate_session_id(session_id)
        deleted = self.store.delete(safe_id)
        self.discard(safe_id)
        return deleted

    def activate(self, session_id: str):
        return self.context.activate(session_id)

    def deactivate(self, token) -> None:
        self.context.deactivate(token)

    @contextmanager
    def session(self, session_id: str) -> Iterator[ConversationMemory]:
        with self.context.bind(session_id) as safe_id:
            yield self.get(safe_id)


def default_max_instances() -> int:
    from engine_agent.platform.settings import load_settings

    return max(
        1,
        int(load_settings().environment_value("ENGINE_AGENT_MAX_MEMORY_INSTANCES", "100") or "100"),
    )


__all__ = ["SessionRegistry", "default_max_instances"]
