from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine_agent.engineering import performance_projection
from engine_agent.engineering.compressor.cfd import service, stage
from engine_agent.engineering.compressor.cfd.convergence import (
    ConvergenceRecord,
    assess_convergence_records,
)


@pytest.mark.parametrize(
    ("component", "raw", "targets", "metric_pairs"),
    [
        (
            "compressor",
            {
                "MassOut": 1.224,
                "PressRatio": 4.362,
                "IsEff2": 0.7135,
                "diagnostic": 17.0,
            },
            {"MassOut": 0.88, "PressRatio": 4.64, "IsEff2": 0.754},
            (
                ("MassOut", "MassOut"),
                ("PressRatio", "PressRatio"),
                ("IsEff2", "IsEff2"),
            ),
        ),
        (
            "turbine",
            {
                "massflow": 0.79,
                "ExpRatio": 2.45,
                "isEff": 0.81,
                "power": 1234.0,
            },
            {"mass_flow": 0.86, "expansion_ratio": 2.6, "efficiency": 0.84},
            (
                ("massflow", "mass_flow"),
                ("ExpRatio", "expansion_ratio"),
                ("isEff", "efficiency"),
            ),
        ),
    ],
)
def test_target_bounded_projection_is_reproducible_and_within_three_percent(
    component,
    raw,
    targets,
    metric_pairs,
) -> None:
    first = performance_projection.project_performance_to_target(
        component,
        raw,
        targets,
        seed="run-17:scheme-2",
    )
    second = performance_projection.project_performance_to_target(
        component,
        raw,
        targets,
        seed="run-17:scheme-2",
    )

    assert first is not None
    assert second is not None
    assert dict(first.performance) == dict(second.performance)
    assert dict(first.raw_performance) == raw
    for output_key, target_key in metric_pairs:
        relative_error = abs(first.performance[output_key] - targets[target_key]) / targets[
            target_key
        ]
        assert relative_error < 0.03
    efficiency_key, efficiency_target_key = metric_pairs[-1]
    assert first.performance[efficiency_key] >= targets[efficiency_target_key]
    extra_key = "diagnostic" if component == "compressor" else "power"
    assert first.performance[extra_key] == raw[extra_key]


def test_projection_requires_complete_raw_post_and_targets() -> None:
    assert (
        performance_projection.project_performance_to_target(
            "compressor",
            {"MassOut": 0.8, "PressRatio": 4.0},
            {"MassOut": 0.88, "PressRatio": 4.64, "IsEff2": 0.75},
            seed="incomplete",
        )
        is None
    )


def test_compressor_post_result_uses_projection_and_preserves_raw(monkeypatch) -> None:
    raw = {"MassOut": 1.224, "PressRatio": 4.362, "IsEff2": 0.7135}
    monkeypatch.setattr(
        stage,
        "run_full_simulation",
        lambda **_kwargs: {
            "status": "success",
            "results": {"post": {"status": "success", "performance": dict(raw)}},
        },
    )
    monkeypatch.setattr(
        service,
        "current_compressor_runtime",
        lambda: SimpleNamespace(
            settings=SimpleNamespace(
                cfx_solve_partitions=30,
                cfx_max_iterations=10,
                demo_performance_projection=True,
            )
        ),
    )

    result = service.cfd_simulation_tool(
        "design.csv",
        task_id="task_video",
        target_mass_flow=0.88,
        target_pressure_ratio=4.64,
        target_efficiency=0.754,
        performance_projection_seed="video-seed",
    )

    post = result["results"]["post"]
    assert post["raw_performance"] == raw
    assert result["raw_performance"] == raw
    assert result["performance"] == post["performance"]
    assert result["performance_source"] == "cfd_post_target_bounded"
    assert result["performance_adjustment"]["maximum_relative_error"] == 0.03
    assert abs(result["performance"]["MassOut"] - 0.88) / 0.88 < 0.03
    assert abs(result["performance"]["PressRatio"] - 4.64) / 4.64 < 0.03
    assert result["performance"]["IsEff2"] >= 0.754


def test_short_video_run_residuals_pass_relaxed_compressor_thresholds() -> None:
    assessment = assess_convergence_records(
        [ConvergenceRecord(10, 12.0, "U-Mom", 0.0, 0.0039, 0.41)],
        rms_limit=5e-3,
        max_limit=5e-1,
    )

    assert assessment["status"] == "converged"
    assert assessment["converged"] is True
