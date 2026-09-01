import json
import importlib
import threading
from pathlib import Path

import pytest

from engine_agent.agents import session as memory_module
from engine_agent.agents.session import ConversationMemory
from engine_agent.agents.session import JsonSessionStore, SessionRegistry
from engine_agent.agents.session import store as session_store


@pytest.fixture(autouse=True)
def isolate_memory_registry(monkeypatch, tmp_path):
    """Keep unit tests away from real user sessions and process-global state."""
    registry = SessionRegistry(
        JsonSessionStore(
            tmp_path / "sessions",
            tmp_path / "legacy-sessions",
        ),
        max_instances=100,
    )
    with memory_module.use_session_registry(registry):
        yield registry


@pytest.mark.parametrize(
    "session_id",
    ["session-1", "Session_20260711", "a", "9" * 128],
)
def test_validate_session_id_accepts_safe_values(session_id):
    assert memory_module.validate_session_id(session_id) == session_id


@pytest.mark.parametrize(
    "session_id",
    ["", "../escape", "a/b", "a\\b", ".hidden", "has space", "汉字", "x" * 129],
)
def test_validate_session_id_rejects_unsafe_values(session_id):
    with pytest.raises(ValueError):
        memory_module.validate_session_id(session_id)


def test_memory_instances_are_isolated_and_context_bound():
    first = memory_module.get_memory("first")
    second = memory_module.get_memory("second")
    first.add_user_message("only in first")

    assert first is not second
    assert second.conversation_history == []

    with memory_module.memory_session("second") as active:
        assert active is second
        assert memory_module.get_memory() is second

    assert memory_module.get_memory() is memory_module.get_memory("default")


def test_session_round_trip_uses_safe_location(tmp_path):
    instance = memory_module.get_memory("round-trip")
    instance.add_user_message("persist me")

    saved_path = memory_module.save_session("round-trip")
    memory_module.discard_memory("round-trip")
    restored = memory_module.load_session("round-trip")

    assert saved_path == str(tmp_path / "sessions" / "round-trip.json")
    assert restored is not None
    assert restored.conversation_history[0]["content"] == "persist me"
    assert list((tmp_path / "sessions").glob(".session-*.tmp")) == []


def test_root_import_is_the_packaged_module_object():
    packaged = importlib.import_module("engine_agent.agents.session")

    assert memory_module is packaged
    assert memory_module.ConversationMemory is packaged.ConversationMemory


def test_legacy_session_is_read_only_fallback(tmp_path):
    legacy_dir = tmp_path / "legacy-sessions"
    legacy_dir.mkdir()
    legacy_memory = ConversationMemory()
    legacy_memory.add_user_message("legacy message")
    legacy_path = legacy_dir / "legacy-only.json"
    legacy_memory.save_to_file(str(legacy_path))
    original_bytes = legacy_path.read_bytes()

    restored = memory_module.load_session("legacy-only")
    listed = memory_module.list_saved_sessions()
    deleted = memory_module.delete_session("legacy-only")

    assert restored is not None
    assert restored.conversation_history[0]["content"] == "legacy message"
    assert [item["session_id"] for item in listed] == ["legacy-only"]
    assert deleted is False
    assert "legacy-only" not in memory_module.get_default_registry().instances
    assert memory_module.legacy_session_exists("legacy-only") is True
    assert legacy_path.read_bytes() == original_bytes
    assert not (tmp_path / "sessions" / "legacy-only.json").exists()


def test_new_session_shadows_same_named_legacy_session(tmp_path):
    current_dir = tmp_path / "sessions"
    legacy_dir = tmp_path / "legacy-sessions"
    current_dir.mkdir()
    legacy_dir.mkdir()

    for directory, message in ((legacy_dir, "legacy"), (current_dir, "current")):
        instance = ConversationMemory()
        instance.add_user_message(message)
        instance.save_to_file(str(directory / "same-id.json"))

    restored = memory_module.load_session("same-id")
    listed = memory_module.list_saved_sessions()

    assert restored is not None
    assert restored.conversation_history[0]["content"] == "current"
    assert len([item for item in listed if item["session_id"] == "same-id"]) == 1
    assert listed[0]["last_message"] == "current"
    assert memory_module.legacy_session_exists("same-id") is True

    assert memory_module.delete_session("same-id") is True
    assert not (current_dir / "same-id.json").exists()
    assert (legacy_dir / "same-id.json").exists()
    assert "same-id" not in memory_module.get_default_registry().instances


def test_atomic_save_preserves_existing_file_when_replace_fails(monkeypatch, tmp_path):
    target = tmp_path / "session.json"
    target.write_text('{"sentinel": true}', encoding="utf-8")
    instance = ConversationMemory()
    instance.add_user_message("new data")

    def fail_replace(source, destination):
        raise OSError("injected replace failure")

    monkeypatch.setattr(session_store.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected replace failure"):
        instance.save_to_file(str(target))

    assert json.loads(target.read_text(encoding="utf-8")) == {"sentinel": True}
    assert list(tmp_path.glob(".session-*.tmp")) == []


def test_context_generation_obeys_hard_character_limit():
    instance = ConversationMemory()
    for index in range(80):
        instance.add_user_message(f"message-{index}-" + "x" * 300)

    context = instance.generate_context_for_llm(
        max_history_turns=100,
        max_task_records=0,
        max_context_chars=1024,
    )

    assert len(context) <= 1024
    assert "中间内容已截断" in context
    with pytest.raises(ValueError):
        instance.generate_context_for_llm(max_context_chars=128)


def test_simulation_memory_keeps_validated_run_id_and_structured_cfd_performance():
    instance = ConversationMemory()
    task_id = "task_20260727_120003"
    performance = {
        "MassOut": 0.879786372184753,
        "IsEff2": 0.754687190055847,
        "PressRatio": 4.68271732330322,
    }

    instance.record_simulation_task(
        scheme_index=1,
        analysis_type="cfd",
        target_task="post",
        completed_steps=["solve", "post"],
        status="success",
        config_used={},
        task_id=task_id,
        version=1,
        performance_data=performance,
        run_id="r_1111111111111111",
    )

    record = instance.current_state["simulation_results"][f"{task_id}::1::v1::cfd"]
    assert record["run_id"] == "r_1111111111111111"
    assert record["performance"] == performance
    context = instance.generate_context_for_llm()
    assert "性能结果: 流量=0.880, 效率=0.755, 压比=4.683" in context

    with pytest.raises(ValueError, match="run_id"):
        instance.record_simulation_task(
            scheme_index=1,
            analysis_type="cfd",
            target_task="post",
            completed_steps=[],
            status="error",
            config_used={},
            task_id=task_id,
            version=2,
            run_id="../other",
        )


def test_concurrent_message_writes_are_not_lost():
    instance = ConversationMemory()

    def writer(prefix):
        for index in range(200):
            instance.add_user_message(f"{prefix}-{index}")

    threads = [threading.Thread(target=writer, args=(str(index),)) for index in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(instance.conversation_history) == 800


def test_invalid_scheme_version_does_not_mutate_state(tmp_path):
    instance = ConversationMemory()
    outside_csv = tmp_path / "scheme1_v2.csv"
    outside_csv.write_text("header\nvalue\n", encoding="utf-8")

    with pytest.raises(ValueError):
        instance.create_scheme_version(
            "task_20260711_120000",
            1,
            str(outside_csv),
            "invalid location",
        )

    assert instance.current_state["scheme_versions"] == {}


def test_optimization_version_metadata_and_selected_output_are_persisted():
    instance = ConversationMemory()
    task_id = "task_20260727_120000_multi"
    instance.current_state["scheme_versions"][f"{task_id}::3"] = {
        "current_version": 1,
        "versions": [{"version": 1, "selected": False}],
    }

    instance.record_scheme_version(
        task_id,
        3,
        2,
        "a_1111111111111111",
        "GA optimization",
        algorithm="ga",
        source_version=1,
        selected=False,
        feasible=True,
        constraint_violation=0.0,
    )
    instance.record_scheme_version(
        task_id,
        3,
        3,
        "a_2222222222222222",
        "PSO optimization",
        algorithm="pso",
        source_version=1,
        selected=True,
        feasible=True,
        constraint_violation=0.0,
    )
    selected = {
        "scheme_index": 3,
        "version": 3,
        "algorithm": "pso",
        "artifact_id": "a_2222222222222222",
    }
    instance.set_selected_optimization_output(selected)

    versions = instance.get_scheme_version_info(task_id, 3)["versions"]
    assert [item.get("algorithm") for item in versions] == [None, "ga", "pso"]
    assert [item.get("source_version") for item in versions] == [None, 1, 1]
    assert [item.get("selected", False) for item in versions] == [False, False, True]
    assert instance.current_state["selected_optimization_output"] == selected


def test_scheme_version_registration_retry_is_idempotent_for_same_artifact():
    instance = ConversationMemory()
    task_id = "task_20260727_120000_retry"
    instance.current_state["scheme_versions"][f"{task_id}::1"] = {
        "current_version": 1,
        "versions": [{"version": 1, "artifact_id": "a_0000000000000001"}],
    }
    arguments = (
        task_id,
        1,
        2,
        "a_1111111111111111",
        "GA optimization",
    )

    assert instance.record_scheme_version(*arguments, algorithm="ga") == 2
    first_record = dict(instance.get_scheme_version_info(task_id, 1)["versions"][-1])
    assert (
        instance.record_scheme_version(
            *arguments,
            algorithm="pso",
            selected=True,
        )
        == 2
    )

    versions = instance.get_scheme_version_info(task_id, 1)["versions"]
    assert len(versions) == 2
    assert versions[-1] == first_record
    with pytest.raises(ValueError, match="其他 Artifact"):
        instance.record_scheme_version(
            task_id,
            1,
            2,
            "a_2222222222222222",
            "conflicting retry",
        )


def test_selected_scheme_version_can_be_reassigned_after_commit_fallback():
    instance = ConversationMemory()
    task_id = "task_20260727_120000_fallback"
    instance.current_state["scheme_versions"][f"{task_id}::1"] = {
        "current_version": 3,
        "versions": [
            {"version": 1, "selected": False},
            {"version": 2, "algorithm": "pso", "selected": False},
            {"version": 3, "algorithm": "de", "selected": True},
        ],
    }

    instance.set_selected_scheme_version(task_id, 1, 2)

    versions = instance.get_scheme_version_info(task_id, 1)["versions"]
    assert [item["selected"] for item in versions] == [False, True, False]


def test_selected_scheme_version_is_unique_across_one_design_task():
    instance = ConversationMemory()
    task_id = "task_20260727_120000_global"
    instance.current_state["scheme_versions"] = {
        f"{task_id}::1": {
            "current_version": 2,
            "versions": [
                {"version": 1, "selected": False},
                {"version": 2, "selected": True},
            ],
        },
        f"{task_id}::2": {
            "current_version": 3,
            "versions": [
                {"version": 1, "selected": False},
                {"version": 2, "selected": False},
                {"version": 3, "selected": False},
            ],
        },
    }

    instance.set_selected_scheme_version(task_id, 2, 3)

    selected = [
        (scheme_key, record["version"])
        for scheme_key, version_info in instance.current_state["scheme_versions"].items()
        for record in version_info["versions"]
        if record.get("selected")
    ]
    assert selected == [(f"{task_id}::2", 3)]


def test_legacy_swa_bowa_labels_are_migrated_without_overwriting_new_keys():
    old_swa = "root_SWA（叶根最大相对厚度位置[m]）"
    old_bowa = "root_BOWA（叶根掠[m]）"
    new_swa = "root_SWA（叶根掠[m]）"
    new_bowa = "root_BOWA（叶根弯[m]）"
    restored = ConversationMemory.from_dict(
        {
            "current_state": {
                "design_schemes": [{old_swa: 1.0, old_bowa: 2.0, new_swa: 3.0}],
            }
        }
    )

    scheme = restored.current_state["design_schemes"][0]
    assert old_swa not in scheme
    assert old_bowa not in scheme
    assert scheme[new_swa] == 3.0
    assert scheme[new_bowa] == 2.0
    assert restored.to_dict()["_schema_version"] == memory_module.MEMORY_SCHEMA_VERSION


def test_from_dict_rejects_invalid_top_level_shapes():
    with pytest.raises(ValueError, match="conversation_history"):
        ConversationMemory.from_dict({"conversation_history": {}})
    with pytest.raises(ValueError, match="current_state"):
        ConversationMemory.from_dict({"current_state": []})


def test_recalculation_flags_are_cleared_per_scheme_only():
    instance = ConversationMemory()
    instance.current_state["scheme_versions"] = {
        "task_20260711_120000::1": {"current_version": 1, "versions": []},
        "task_20260711_120000::2": {"current_version": 1, "versions": []},
    }
    result = instance.update_simulation_config("cfd", {"outlet_pressure": 7000.0})
    assert result["success"] is True
    assert instance.needs_recalculation("cfd", "task_20260711_120000", 1)
    assert instance.needs_recalculation("cfd", "task_20260711_120000", 2)

    instance.clear_recalculation_flag("cfd", "task_20260711_120000", 1)

    assert not instance.needs_recalculation("cfd", "task_20260711_120000", 1)
    assert instance.needs_recalculation("cfd", "task_20260711_120000", 2)


def test_recalculation_snapshot_does_not_include_later_designs():
    instance = ConversationMemory()
    old_key = "task_20260711_120000::1"
    instance.current_state["scheme_versions"][old_key] = {
        "current_version": 1,
        "versions": [],
    }

    instance.update_simulation_config("cfd", {"outlet_pressure": 7000.0})
    instance.register_design_task(
        task_id="task_20260711_120100_new",
        targets={},
        scheme_count=1,
        csv_path="combined.csv",
        scheme_csv_paths={1: "scheme1_v1.csv"},
    )

    assert instance.needs_recalculation("cfd", "task_20260711_120000", 1)
    assert not instance.needs_recalculation("cfd", "task_20260711_120100_new", 1)


def test_missing_current_csv_never_falls_back_to_v1(monkeypatch, tmp_path):
    from engine_agent.engineering.compressor.paths import VersionedPaths

    monkeypatch.setattr(VersionedPaths, "GEOMETRY_DIR", str(tmp_path / "geometry"))
    task_id = "task_20260711_120000"
    v1_path = VersionedPaths.get_versioned_csv_path(task_id, 1, 1)
    with open(v1_path, "w", encoding="utf-8") as handle:
        handle.write("header\nvalue\n")

    instance = ConversationMemory()
    instance.current_state["scheme_versions"][f"{task_id}::1"] = {
        "current_version": 3,
        "versions": [{"version": 1, "csv_path": v1_path}],
    }

    created = instance.create_simulation_version(
        task_id=task_id,
        scheme_index=1,
        analysis_type="cfd",
        config_used={"outlet_pressure": 7000.0},
    )

    assert created is None
    assert instance.get_current_scheme_version(task_id, 1) == 3
    assert not Path(VersionedPaths.get_versioned_csv_path(task_id, 1, 4)).exists()


def test_memory_registry_is_bounded_without_evicting_active_session(monkeypatch):
    memory_module.get_default_registry().max_instances = 2
    with memory_module.memory_session("protected") as protected:
        memory_module.get_memory("other-1")
        memory_module.get_memory("other-2")
        assert memory_module.get_memory("protected") is protected
        assert len(memory_module.get_default_registry().instances) <= 2
