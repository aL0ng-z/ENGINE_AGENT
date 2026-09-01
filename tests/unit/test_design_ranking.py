from __future__ import annotations

import numpy as np
import pytest

from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
from engine_agent.engineering.compressor.design.service import rank_generated_candidates


def test_generated_candidates_rank_feasible_designs_then_efficiency() -> None:
    candidates = np.tile(np.asarray(BLADE_22D_BASELINE, dtype=float), (4, 1))
    predictions = np.asarray(
        [
            [0.80, 0.8560, 4.675],  # feasible
            [0.95, 0.9000, 4.900],  # higher efficiency, but infeasible
            [0.84, 0.8560, 4.675],  # feasible
            [0.90, 0.8560, 4.675],  # feasible and best efficiency
        ]
    )

    selected, predicted, ranking = rank_generated_candidates(
        candidates,
        predictions,
        target_IsEff2=0.82,
        target_MassOut=0.856,
        target_PressRatio=4.675,
        top_k=3,
    )

    assert [row["index"] for row in ranking] == [3, 2, 0]
    assert selected.tolist() == candidates[[3, 2, 0]].tolist()
    assert predicted.tolist() == predictions[[3, 2, 0]].tolist()
    assert ranking[0]["feasible"] is True
    assert ranking[0]["MassOut_relative_error"] == pytest.approx(0.0)


def test_generated_candidate_ranking_rejects_invalid_or_insufficient_inputs() -> None:
    candidates = np.tile(np.asarray(BLADE_22D_BASELINE, dtype=float), (2, 1))
    predictions = np.asarray([[0.8, 0.856, 4.675], [0.81, 0.856, 4.675]])

    with pytest.raises(ValueError, match="top_k"):
        rank_generated_candidates(
            candidates,
            predictions,
            target_IsEff2=0.8,
            target_MassOut=0.856,
            target_PressRatio=4.675,
            top_k=3,
        )

    predictions[0, 0] = np.nan
    with pytest.raises(ValueError, match="NaN"):
        rank_generated_candidates(
            candidates,
            predictions,
            target_IsEff2=0.8,
            target_MassOut=0.856,
            target_PressRatio=4.675,
            top_k=1,
        )
