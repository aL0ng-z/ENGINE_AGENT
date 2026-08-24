from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from engine_agent.agents.session import ConversationMemory
from engine_agent.agents.session import use_session_registry
from engine_agent.agents.session.context import SessionContext
from engine_agent.agents.session.registry import SessionRegistry
from engine_agent.agents.session.store import JsonSessionStore, SessionStore


class InMemorySessionStore:
    def __init__(self):
        self.documents = {}
        self.deleted = []

    def save(self, session_id, payload):
        self.documents[session_id] = deepcopy(dict(payload))
        return f"memory://{session_id}"

    def load(self, session_id):
        document = self.documents.get(session_id)
        return deepcopy(document) if document is not None else None

    def list(self):
        return [{"session_id": key} for key in sorted(self.documents)]

    def delete(self, session_id):
        self.deleted.append(session_id)
        return self.documents.pop(session_id, None) is not None

    def legacy_exists(self, session_id):
        return False


def test_registry_depends_on_session_store_protocol_not_json_paths():
    store = InMemorySessionStore()
    assert isinstance(store, SessionStore)
    registry = SessionRegistry(store, max_instances=2)

    registry.get("one").add_user_message("persist through interface")
    assert registry.save("one") == "memory://one"
    registry.discard("one")
    restored = registry.load("one")

    assert restored is not None
    assert restored.conversation_history[0]["content"] == "persist through interface"
    assert registry.list() == [{"session_id": "one"}]
    assert registry.delete("one") is True
    assert store.deleted == ["one"]


def test_registry_context_is_instance_scoped_and_protects_active_session():
    first = SessionRegistry(InMemorySessionStore(), max_instances=1)
    second = SessionRegistry(InMemorySessionStore(), max_instances=1)

    with first.session("protected") as protected:
        first.get("other")
        assert first.get("protected") is protected
        assert first.context.active_counts == {"protected": 1}
        assert second.context.active_counts == {}

    assert first.context.active_counts == {}


def test_json_store_contains_paths_and_keeps_legacy_read_only(tmp_path):
    current = tmp_path / "runtime" / "sessions"
    legacy = tmp_path / "legacy" / "sessions"
    legacy.mkdir(parents=True)
    store = JsonSessionStore(current, legacy)
    memory = ConversationMemory()
    memory.add_user_message("legacy")
    memory.save_to_file(legacy / "same.json")
    legacy_bytes = (legacy / "same.json").read_bytes()

    assert store.legacy_exists("same") is True
    assert store.load("same")["conversation_history"][0]["content"] == "legacy"
    assert store.delete("same") is False
    assert (legacy / "same.json").read_bytes() == legacy_bytes
    with pytest.raises(ValueError):
        store.save("../escape", memory.to_dict())


def test_json_store_new_document_shadows_legacy_and_is_atomically_replaceable(tmp_path):
    current = tmp_path / "runtime" / "sessions"
    legacy = tmp_path / "legacy" / "sessions"
    store = JsonSessionStore(current, legacy)
    legacy.mkdir(parents=True)

    old = ConversationMemory()
    old.add_user_message("legacy")
    old.save_to_file(legacy / "same.json")
    new = ConversationMemory()
    new.add_user_message("current")
    saved = Path(store.save("same", new.to_dict()))

    assert saved == current / "same.json"
    assert store.load("same")["conversation_history"][0]["content"] == "current"
    assert store.delete("same") is True
    assert not saved.exists()
    assert (legacy / "same.json").exists()


def test_json_store_rejects_session_file_symlink_escape(tmp_path):
    current = tmp_path / "runtime" / "sessions"
    current.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"sentinel": true}', encoding="utf-8")
    link = current / "escape.json"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("file symbolic links are unavailable")

    store = JsonSessionStore(current)
    with pytest.raises(ValueError, match="非法会话文件路径"):
        store.save("escape", ConversationMemory().to_dict())
    assert outside.read_text(encoding="utf-8") == '{"sentinel": true}'


def test_optimization_token_usage_is_injected_into_context_session():
    from engine_agent.agents.shared import callbacks as agent_callbacks
    from engine_agent.engineering.compressor.optimization import llm as optimization_llm

    class FakeResponse:
        usage_metadata = {"input_tokens": 7, "output_tokens": 5}

    class FakeLlm:
        def invoke(self, prompt):
            assert prompt == "safe-local-prompt"
            return FakeResponse()

    registry = SessionRegistry(InMemorySessionStore())
    with use_session_registry(registry), registry.session("optimization-session"):
        response = optimization_llm._invoke_and_report_tokens(
            FakeLlm(),
            "safe-local-prompt",
            token_reporter=agent_callbacks._record_optimization_token_usage,
            task_label="unit-test",
        )
        usage = registry.get().get_token_summary()

    assert isinstance(response, FakeResponse)
    assert usage["total"] == {"input": 7, "output": 5, "total": 12}
    assert usage["by_agent"]["optimization_expert"]["calls"] == 1
    assert agent_callbacks._record_optimization_token_usage is not None


def test_session_convenience_api_requires_an_injected_registry(monkeypatch):
    from engine_agent.agents import session as session_api

    del monkeypatch
    with pytest.raises(RuntimeError, match="session registry is not bound"):
        session_api.get_memory()
