from __future__ import annotations

import pytest

from engine_agent.agents.shared.chat import _guard_execution_claim


class _Memory:
    def __init__(self, assistant_text: str = "") -> None:
        self.assistant_text = assistant_text

    def snapshot(self) -> dict:
        history = []
        if self.assistant_text:
            history.append({"role": "assistant", "content": self.assistant_text})
        return {"conversation_history": history}


def _state() -> dict:
    return {
        "turn_id": "turn-current",
        "session_id": "session-current",
        "language": "zh",
        "user_input": "开始优化",
        "messages": [],
        "_task_dispatches": [],
    }


def test_execution_claim_without_dispatch_or_run_becomes_pending_confirmation() -> None:
    state = _state()

    response = _guard_execution_claim(
        "正在启动PSO优化。",
        state,
        _Memory(),
        run_records=[],
    )

    assert "尚未创建工程运行" in response
    assert "正在启动" not in response
    assert state["waiting_for_user"] is True
    assert state["pending_action"]["task_queue"] == ["optimize"]


def test_dispatch_without_run_is_reported_as_dispatch_only() -> None:
    state = _state()
    state["_task_dispatches"] = [
        {"task_id": "optimize", "task_type": "optimize", "subtype": None}
    ]

    response = _guard_execution_claim(
        "正在启动PSO优化。",
        state,
        _Memory(),
        run_records=[],
    )

    assert "已完成分派" in response
    assert "尚未创建" in response
    assert state.get("pending_action") is None


def test_unified_read_only_chat_never_creates_a_pending_engineering_action() -> None:
    state = _state()
    state["_unified_chat_query"] = True
    state["user_input"] = "这个方案的几何参数是什么？"

    response = _guard_execution_claim(
        "可视化已启动。",
        state,
        _Memory(),
        run_records=[],
    )

    assert "本轮是只读查询" in response
    assert state["waiting_for_user"] is False
    assert state.get("pending_action") is None


def test_matching_current_turn_run_allows_the_original_claim() -> None:
    state = _state()
    original = "Optimization is now running."

    response = _guard_execution_claim(
        original,
        state,
        _Memory(),
        run_records=[{"kind": "optimization", "turn_id": "turn-current"}],
    )

    assert response == original


def test_mismatched_run_does_not_authorize_a_claim() -> None:
    state = _state()

    response = _guard_execution_claim(
        "正在启动PSO优化。",
        state,
        _Memory(),
        run_records=[{"kind": "cfd", "turn_id": "turn-current"}],
    )

    assert "正在启动" not in response
    assert state["pending_action"]["task_queue"] == ["optimize"]


def test_task_first_chinese_started_claim_is_also_guarded() -> None:
    state = _state()
    state["user_input"] = "运行CFD仿真"

    response = _guard_execution_claim(
        "CFD仿真已启动。",
        state,
        _Memory(),
        run_records=[],
    )

    assert "已启动" not in response
    assert state["pending_action"]["task_subtypes"] == {"simulate": "cfd"}


def test_non_engineering_comparison_analysis_is_not_guarded() -> None:
    state = _state()
    original = "现在开始进行对比分析。"

    response = _guard_execution_claim(
        original,
        state,
        _Memory(),
        run_records=[],
    )

    assert response == original
    assert state.get("waiting_for_user") is None


def test_natural_chinese_optimization_claim_is_guarded() -> None:
    state = _state()

    response = _guard_execution_claim(
        "我现在为您启动 PSO 优化。",
        state,
        _Memory(),
        run_records=[],
    )

    assert "尚未创建工程运行" in response
    assert state["waiting_for_user"] is True
    assert state["pending_action"]["task_queue"] == ["optimize"]


def test_generic_simulation_claim_rejects_unrelated_run() -> None:
    state = _state()
    state["user_input"] = "运行仿真"
    original = "仿真任务正在运行。"

    response = _guard_execution_claim(
        original,
        state,
        _Memory(),
        run_records=[{"kind": "optimization", "turn_id": "turn-current"}],
    )

    assert response != original
    assert "正在运行" not in response


@pytest.mark.parametrize("run_kind", ["cfd", "structural", "characteristic"])
def test_generic_simulation_claim_accepts_simulation_run(run_kind: str) -> None:
    state = _state()
    original = "仿真任务正在运行。"

    response = _guard_execution_claim(
        original,
        state,
        _Memory(),
        run_records=[{"kind": run_kind, "turn_id": "turn-current"}],
    )

    assert response == original


def test_bare_english_analysis_claim_is_not_guarded() -> None:
    state = _state()
    original = "Analysis is now running."

    response = _guard_execution_claim(
        original,
        state,
        _Memory(),
        run_records=[{"kind": "optimization", "turn_id": "turn-current"}],
    )

    assert response == original
    assert state.get("waiting_for_user") is None
