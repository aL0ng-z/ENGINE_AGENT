from __future__ import annotations

from engine_agent.agents.session.context_builder import (
    ContextBuilder,
    ContextInputs,
    ContextPurpose,
    ContextSectionName,
)
from engine_agent.agents.session.context_projection import build_memory_context
from engine_agent.agents.session.model import ConversationMemory


def test_planner_keeps_large_single_item_and_all_sections_without_budget_skip() -> None:
    result = ContextBuilder().build(
        ContextPurpose.PLANNER,
        ContextInputs(
            active_design={"oversized": "x" * 20_000},
            conversation_history=[
                {"role": "user", "content": "完整旧问题", "turn_id": "turn-old"},
                {"role": "assistant", "content": "完整旧回答", "turn_id": "turn-old"},
                {"role": "user", "content": "当前问题", "turn_id": "turn-current"},
            ],
            current_turn_id="turn-current",
            current_input="当前问题",
        ),
    )

    # 超长单条目不再使后续结构化章节消失：ContextBuilder 不再做预算跳过，
    # 完整请求超窗由 ContextCompressionService 处理。
    assert result.sections[0].name is ContextSectionName.RECENT_CONVERSATION
    assert "完整旧问题" in result.text
    assert "完整旧回答" in result.text
    assert "当前问题" not in result.text
    assert "x" * 100 in result.text
    assert {section.name for section in result.sections} == {
        ContextSectionName.RECENT_CONVERSATION,
        ContextSectionName.ACTIVE_DESIGN,
    }


def test_planner_projection_uses_compact_active_design_summary() -> None:
    memory = ConversationMemory()
    memory.add_user_message("请比较上次设计", turn_id="turn-old")
    memory.add_assistant_message("上次共有五个方案", turn_id="turn-old")
    memory.current_state["active_task_id"] = "design-task"
    memory.current_state["active_design_ref"] = {
        "task_id": "design-task",
        "scheme_index": 3,
        "version": 2,
    }
    memory.current_state["design_params"] = [
        {f"parameter-{index}": f"secret-full-vector-{scheme}-{index}" for index in range(21)}
        for scheme in range(5)
    ]
    memory.current_state["performance_by_scheme"] = {
        str(index): {"efficiency": 0.85 + index / 100} for index in range(1, 6)
    }

    result = build_memory_context(
        memory,
        {
            "turn_id": "turn-current",
            "user_input": "当前问题",
            "selected_scheme_indices": [3],
            "performance_targets": {"efficiency": 0.89},
        },
        ContextPurpose.PLANNER,
    )

    assert result.char_count <= 8_000
    assert "请比较上次设计" in result.text
    assert "上次共有五个方案" in result.text
    assert "scheme_count: 5" in result.text
    assert "secret-full-vector" not in result.text


def test_chat_projection_resolves_legacy_cfd_performance_without_mutating_memory(
    monkeypatch,
) -> None:
    memory = ConversationMemory()
    memory.task_executions.append(
        {
            "task_type": "simulate",
            "request": {
                "task_id": "task_20260727_120004",
                "scheme_index": 2,
                "version": 3,
                "analysis_type": "cfd",
            },
            "result": {
                "status": "success",
                "performance": None,
                "run_id": None,
            },
        }
    )
    calls = []

    def resolve(component, operation, **kwargs):
        calls.append((component, operation, kwargs))
        return {
            "flow_rate": 14.93,
            "efficiency": 0.8608,
            "pressure_ratio": 1.501,
        }

    monkeypatch.setattr(
        "engine_agent.agents.session.context_projection.invoke_component_operation",
        resolve,
    )

    result = build_memory_context(memory, {}, ContextPurpose.CHAT)

    assert '"flow_rate":14.93' in result.text
    assert calls == [
        (
            "compressor",
            "resolve_cfd_performance",
            {
                "run_id": None,
                "design_task_id": "task_20260727_120004",
                "scheme_index": 2,
                "design_version": 3,
            },
        )
    ]
    assert memory.task_executions[0]["result"]["performance"] is None
