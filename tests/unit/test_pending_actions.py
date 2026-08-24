from __future__ import annotations

import pytest

from engine_agent.agents.pending_actions import (
    classify_cfd_acceptance_reply,
    classify_pending_reply,
    format_pending_confirmation,
    infer_legacy_pending_actions,
    normalize_cfd_acceptance_decision,
    normalize_pending_action,
    restore_pending_plan,
)


def _action() -> dict:
    return {
        "kind": "execute_task_plan",
        "task_queue": ["simulate"],
        "task_contexts": {"simulate": "对方案3执行CFD仿真"},
        "task_subtypes": {"simulate": "cfd"},
        "task_conditions": {},
        "selected_scheme_indices": [3],
        "source_turn_id": "turn-old",
    }


def test_pending_action_normalization_is_bounded_and_detached() -> None:
    raw = _action()
    normalized = normalize_pending_action(raw)

    assert normalized == {
        **raw,
        "task_conditions": {"simulate": None},
    }
    raw["task_contexts"]["simulate"] = "mutated"
    assert normalized["task_contexts"]["simulate"] == "对方案3执行CFD仿真"
    assert normalize_pending_action({**_action(), "task_queue": ["shell"]}) is None
    assert normalize_pending_action({**_action(), "selected_scheme_indices": [True]}) is None


def test_pending_reply_classifier_is_deterministic() -> None:
    assert classify_pending_reply("请执行") == "confirm"
    assert classify_pending_reply("算了") == "reject"
    assert classify_pending_reply("请改成结构强度仿真") == "switch"
    assert classify_pending_reply("方案三") == "unclear"


def test_cfd_acceptance_decision_requires_explicit_branch_choice() -> None:
    decision = normalize_cfd_acceptance_decision(
        {
            "kind": "cfd_acceptance_decision",
            "scheme_indices": [2],
            "structural_action": {
                **_action(),
                "task_contexts": {"simulate": "对方案2执行结构强度校核"},
                "task_subtypes": {"simulate": "structural"},
                "selected_scheme_indices": [2],
            },
            "optimize_action": {
                **_action(),
                "task_queue": ["optimize", "simulate", "simulate_2"],
                "task_contexts": {
                    "optimize": "继续优化方案2",
                    "simulate": "重新执行方案2 CFD",
                    "simulate_2": "CFD达标后执行方案2结构强度校核",
                },
                "task_subtypes": {
                    "simulate": "cfd",
                    "simulate_2": "structural",
                },
                "selected_scheme_indices": [2],
            },
            "question": "方案2未达标，请选择继续强度校核或继续优化方案。",
        }
    )

    assert decision is not None
    assert decision["scheme_indices"] == [2]
    assert classify_cfd_acceptance_reply("继续强度校核") == "structural"
    assert classify_cfd_acceptance_reply("继续优化方案") == "optimize"
    assert classify_cfd_acceptance_reply("取消") == "cancel"
    assert classify_cfd_acceptance_reply("继续") == "unclear"


def test_legacy_inference_only_auto_resumes_a_unique_action() -> None:
    unique = infer_legacy_pending_actions("已准备方案3的PSO优化，是否现在执行？")
    ambiguous = infer_legacy_pending_actions("是否执行方案2的CFD仿真和结构强度校核？")
    none = infer_legacy_pending_actions("我们可以继续讨论结果。")

    assert unique["status"] == "unique"
    assert unique["actions"][0]["task_queue"] == ["optimize"]
    assert unique["actions"][0]["selected_scheme_indices"] == [3]
    assert ambiguous["status"] == "ambiguous"
    assert ambiguous["count"] == 2
    assert none == {"status": "none", "count": 0, "actions": []}


def test_legacy_inference_ignores_completed_action_before_pending_question() -> None:
    inferred = infer_legacy_pending_actions(
        "方案2的PSO优化已完成。是否现在执行方案3的CFD仿真？"
    )

    assert inferred["status"] == "unique"
    assert inferred["count"] == 1
    action = inferred["actions"][0]
    assert action["task_queue"] == ["simulate"]
    assert action["task_subtypes"] == {"simulate": "cfd"}
    assert action["selected_scheme_indices"] == [3]


def test_legacy_inference_does_not_inherit_scheme_from_completed_action() -> None:
    inferred = infer_legacy_pending_actions(
        "方案2的PSO优化已完成。是否现在执行CFD仿真？"
    )

    assert inferred["status"] == "unique"
    assert inferred["actions"][0]["task_queue"] == ["simulate"]
    assert inferred["actions"][0]["selected_scheme_indices"] == []


@pytest.mark.parametrize(
    "assistant_text",
    [
        "方案3的PSO优化已完成。是否继续讨论结果？",
        "完成了方案3的PSO优化。是否继续讨论结果？",
        "方案3的PSO优化执行完毕。是否继续讨论结果？",
        "Scheme 3 PSO optimization succeeded. Would you like to discuss the results?",
        "Scheme 3 PSO optimization completed. Would you like to discuss the results?",
    ],
)
def test_legacy_inference_does_not_restore_completed_actions(
    assistant_text: str,
) -> None:
    assert infer_legacy_pending_actions(assistant_text) == {
        "status": "none",
        "count": 0,
        "actions": [],
    }


def test_legacy_inference_keeps_new_action_after_completed_same_kind() -> None:
    inferred = infer_legacy_pending_actions(
        "方案3的PSO优化已完成，是否重新执行方案3的PSO优化？"
    )

    assert inferred["status"] == "unique"
    assert inferred["actions"][0]["task_queue"] == ["optimize"]
    assert inferred["actions"][0]["selected_scheme_indices"] == [3]


def test_restore_and_confirmation_preserve_truthful_execution_state() -> None:
    restored = restore_pending_plan(
        {
            "final_result": "stale",
            "error_message": "stale",
            "next_action": "done",
            "_task_dispatches": [{"task_id": "old"}],
        },
        _action(),
    )

    assert restored["task_queue"] == ["simulate"]
    assert restored["task_subtypes"] == {"simulate": "cfd"}
    assert restored["pending_action"] is None
    assert restored["final_result"] is None
    assert restored["_task_dispatches"] == []
    question = format_pending_confirmation(_action())
    assert "尚未创建工程运行" in question
    assert "CFD仿真" in question
