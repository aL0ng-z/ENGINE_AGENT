from __future__ import annotations

from engine_agent.agents.compressor.optimization import (
    _merge_optimization_warnings,
    _select_committed_optimization_result,
    _select_global_optimization_context,
)


def test_committed_fallback_reselects_best_of_multiple_saved_outputs() -> None:
    committed = [
        {
            "algorithm": "pso",
            "version": 3,
            "objective": -0.88,
            "selected": False,
        },
        {
            "algorithm": "de",
            "version": 4,
            "objective": -0.91,
            "selected": False,
        },
    ]

    selected, used_fallback = _select_committed_optimization_result(
        committed,
        "ga",
    )

    assert used_fallback is True
    assert selected is committed[1]
    assert [item["selected"] for item in committed] == [False, True]


def test_version_commit_failure_is_added_to_partial_warnings_without_duplicates() -> None:
    diagnostics = [
        {"algorithm": "ga", "status": "success"},
        {
            "algorithm": "pso",
            "status": "error",
            "error": "优化完成但版本保存失败",
        },
    ]

    warnings = _merge_optimization_warnings(
        ["de: synthetic failure"],
        diagnostics,
    )

    assert warnings == [
        "de: synthetic failure",
        "PSO: 优化完成但版本保存失败",
    ]


def test_global_selection_keeps_one_winner_across_base_schemes() -> None:
    contexts = [
        {
            "candidate": {
                "scheme_idx": 1,
                "version": 2,
                "algorithm": "ga",
                "objective": -0.88,
                "selected": False,
            },
            "result": {"scheme_idx": 1, "selected": False},
        },
        {
            "candidate": {
                "scheme_idx": 2,
                "version": 3,
                "algorithm": "de",
                "objective": -0.91,
                "selected": False,
            },
            "result": {"scheme_idx": 2, "selected": False},
        },
    ]

    selected = _select_global_optimization_context(contexts)

    assert selected is contexts[1]
    assert [item["candidate"]["selected"] for item in contexts] == [False, True]
    assert [item["result"]["selected"] for item in contexts] == [False, True]
