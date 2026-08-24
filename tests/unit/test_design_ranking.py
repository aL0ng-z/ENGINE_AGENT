from __future__ import annotations

import numpy as np
import pytest

from engine_agent.engineering.compressor.design.service import rank_generated_candidates


def test_generated_candidates_are_ranked_by_tolerance_score_then_efficiency() -> None:
    candidates = np.arange(4 * 21, dtype=float).reshape(4, 21)
    predictions = np.asarray(
        [
            [15.50, 0.80, 1.500],  # score 1.0
            [15.25, 0.90, 1.525],  # score 1.0, higher efficiency wins tie
            [15.00, 0.84, 1.510],  # score 0.2
            [15.25, 0.90, 1.525],  # exact tie with row 1, original order wins
        ]
    )

    selected, predicted, ranking = rank_generated_candidates(
        candidates,
        predictions,
        target_flow=15.0,
        target_pressure_ratio=1.5,
        top_k=3,
    )

    assert [row["index"] for row in ranking] == [2, 1, 3]
    assert selected.tolist() == candidates[[2, 1, 3]].tolist()
    assert predicted.tolist() == predictions[[2, 1, 3]].tolist()
    assert ranking[0]["score"] == pytest.approx(0.2)


def test_generated_candidate_ranking_rejects_invalid_or_insufficient_inputs() -> None:
    candidates = np.zeros((2, 21))
    predictions = np.zeros((2, 3))

    with pytest.raises(ValueError, match="top_k"):
        rank_generated_candidates(
            candidates,
            predictions,
            target_flow=15.0,
            target_pressure_ratio=1.5,
            top_k=3,
        )

    predictions[0, 0] = np.nan
    with pytest.raises(ValueError, match="NaN"):
        rank_generated_candidates(
            candidates,
            predictions,
            target_flow=15.0,
            target_pressure_ratio=1.5,
            top_k=1,
        )
