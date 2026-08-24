from __future__ import annotations

import pytest

from engine_agent.agents.session.context_builder import (
    ContextBuilder,
    ContextInputs,
    ContextPolicy,
    ContextPurpose,
    ContextSectionName,
)


@pytest.mark.parametrize(
    "purpose",
    [
        ContextPurpose.PLANNER,
        ContextPurpose.CHAT,
        ContextPurpose.REWRITE,
    ],
)
def test_default_policies_are_unbounded_and_share_qualified_history(purpose):
    policy = ContextBuilder().policy_for(purpose)

    assert policy.unbounded is True
    assert policy.include_conversation is True
    assert policy.max_turns == 0
    assert policy.max_chars == 0


@pytest.mark.parametrize(
    "purpose",
    [
        ContextPurpose.PLANNER,
        ContextPurpose.CHAT,
        ContextPurpose.REWRITE,
    ],
)
def test_recent_conversation_includes_all_qualified_turns(purpose):
    history = []
    for index in range(30):
        turn_id = f"turn-{index + 1}"
        history.extend(
            [
                {"role": "user", "content": f"user-{index + 1}", "turn_id": turn_id},
                {
                    "role": "assistant",
                    "content": f"assistant-{index + 1}",
                    "turn_id": turn_id,
                },
            ]
        )

    result = ContextBuilder().build(
        purpose,
        conversation_history=history,
    )

    # 取消 6/12/4 轮限制后，全部合格历史都进入投影。
    assert "user-1" in result.text
    assert "user-30" in result.text
    assert result.text.index("user-1") < result.text.index("user-30")


def test_current_turn_is_excluded_without_removing_older_repeated_content():
    history = [
        {"role": "user", "content": "重复问题", "turn_id": "turn-old"},
        {"role": "assistant", "content": "旧回答", "turn_id": "turn-old"},
        {"role": "user", "content": "重复问题", "turn_id": "turn-current"},
    ]

    result = ContextBuilder().build(
        ContextPurpose.CHAT,
        conversation_history=history,
        current_turn_id="turn-current",
        current_input="重复问题",
    )

    assert result.text.count("重复问题") == 1
    assert "旧回答" in result.text
    assert result.log_metadata["excluded_current_turn_messages"] == 1


def test_agent_update_presentation_events_never_enter_llm_context():
    result = ContextBuilder().build(
        ContextPurpose.CHAT,
        conversation_history=[
            {"role": "user", "content": "visible question", "turn_id": "turn-1"},
            {
                "role": "system",
                "event_type": "agent_update",
                "presentation_type": "plan",
                "content": "PRESENTATION-ONLY-SECRET",
                "turn_id": "turn-1",
            },
            {"role": "assistant", "content": "visible answer", "turn_id": "turn-1"},
        ],
    )

    assert "visible question" in result.text
    assert "visible answer" in result.text
    assert "PRESENTATION-ONLY-SECRET" not in result.text


def test_legacy_current_input_is_excluded_only_for_an_unanswered_last_turn():
    result = ContextBuilder().build(
        ContextPurpose.PLANNER,
        conversation_history=[
            {"role": "user", "content": "已完成问题"},
            {"role": "assistant", "content": "已完成回答"},
            {"role": "user", "content": "当前问题"},
        ],
        current_input="当前问题",
    )

    assert "已完成问题" in result.text
    assert "已完成回答" in result.text
    assert "当前问题" not in result.text


def test_budget_stops_at_complete_high_priority_item_and_never_head_tail_slices():
    builder = ContextBuilder(
        {
            ContextPurpose.PLANNER: ContextPolicy(
                ContextPurpose.PLANNER,
                max_turns=6,
                max_chars=80,
            )
        }
    )
    too_large = "B" * 200

    result = builder.build(
        ContextPurpose.PLANNER,
        explicit_references=["A" * 20, too_large],
        active_design=["ACTIVE-DESIGN-MUST-NOT-BYPASS"],
        current_run=["CURRENT-RUN-MUST-NOT-BYPASS"],
        old_tasks=["OLD-TASK-MUST-NOT-BYPASS"],
    )

    assert result.char_count == len(result.text)
    assert result.char_count <= 80
    assert "A" * 20 in result.text
    assert "B" * 20 not in result.text
    assert "ACTIVE-DESIGN-MUST-NOT-BYPASS" not in result.text
    assert "CURRENT-RUN-MUST-NOT-BYPASS" not in result.text
    assert "OLD-TASK-MUST-NOT-BYPASS" not in result.text
    assert [section.name for section in result.sections] == [ContextSectionName.EXPLICIT_REFERENCES]
    assert result.sections[0].item_count == 1
    assert result.sections[0].truncated is True


def test_all_five_sections_are_rendered_in_fixed_priority_order_when_they_fit():
    result = ContextBuilder().build(
        ContextPurpose.CHAT,
        ContextInputs(
            explicit_references=["REF"],
            active_design={"design_id": "D1"},
            current_run={"run_id": "R1"},
            conversation_history=[
                {"role": "user", "content": "QUESTION", "turn_id": "turn-old"},
                {"role": "assistant", "content": "ANSWER", "turn_id": "turn-old"},
            ],
            old_tasks=[{"task": "evaluate"}],
        ),
    )

    assert [section.name for section in result.sections] == [
        ContextSectionName.EXPLICIT_REFERENCES,
        ContextSectionName.ACTIVE_DESIGN,
        ContextSectionName.CURRENT_RUN,
        ContextSectionName.RECENT_CONVERSATION,
        ContextSectionName.OLD_TASKS,
    ]
    positions = [result.text.index(section.title) for section in result.sections]
    assert positions == sorted(positions)


def test_domain_expert_returns_only_copied_structured_fields_and_no_conversation():
    fields = {"run_id": "r_1234", "metrics": {"efficiency": 0.9}}
    result = ContextBuilder().build(
        ContextPurpose.DOMAIN_EXPERT,
        ContextInputs(
            explicit_references=["SECRET-REFERENCE"],
            active_design=["SECRET-DESIGN"],
            current_run=["SECRET-RUN"],
            conversation_history=[
                {"role": "user", "content": "SECRET-CONVERSATION", "turn_id": "turn-1"}
            ],
            old_tasks=["SECRET-TASK"],
            domain_fields=fields,
        ),
    )

    fields["metrics"]["efficiency"] = 0.1
    assert result.text == ""
    assert result.sections == ()
    assert result.char_count == 0
    assert result.structured_fields == {
        "run_id": "r_1234",
        "metrics": {"efficiency": 0.9},
    }
    assert result.log_metadata["domain_field_count"] == 2
    assert "SECRET" not in repr(result.log_metadata)
    assert result.log_metadata["conversation_included"] is False


def test_safe_log_metadata_contains_counts_but_no_context_content():
    secret = "DO-NOT-LOG-THIS-CONTENT"
    result = ContextBuilder().build(
        ContextPurpose.PLANNER,
        explicit_references=[secret],
        conversation_history=[
            {"role": "user", "content": "ANOTHER-SECRET", "turn_id": "turn-old"},
            {"role": "assistant", "content": "PRIVATE-ANSWER", "turn_id": "turn-old"},
        ],
    )

    metadata_repr = repr(result.log_metadata)
    assert result.char_count == len(result.text)
    assert result.log_metadata["char_count"] == result.char_count
    assert result.log_metadata["included_sections"]
    assert secret not in metadata_repr
    assert "ANOTHER-SECRET" not in metadata_repr
    assert "PRIVATE-ANSWER" not in metadata_repr


def test_inputs_object_and_keyword_projection_cannot_be_mixed():
    with pytest.raises(ValueError, match="不能再提供"):
        ContextBuilder().build(
            ContextPurpose.PLANNER,
            ContextInputs(explicit_references=["one"]),
            active_design=["two"],
        )
