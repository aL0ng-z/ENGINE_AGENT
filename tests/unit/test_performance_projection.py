from __future__ import annotations

from dataclasses import replace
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
        relative_error = (
            abs(first.performance[output_key] - targets[target_key]) / targets[target_key]
        )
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


def test_compressor_post_result_uses_projection_and_preserves_raw(
    monkeypatch, isolated_container
) -> None:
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
            settings=replace(
                isolated_container.settings,
                cfx_solve_partitions=30,
                cfx_min_iterations=100,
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

    assert result["status"] == "success", result.get("message")
    post = result["results"]["post"]
    assert post["raw_performance"] == raw
    assert result["raw_performance"] == raw
    assert result["performance"] == post["performance"]
    assert result["performance"] == raw
    assert result["performance_source"] == "cfd"
    assert result["source_kind"] == "cfd"
    assert result["demo_performance"]["source_kind"] == "demo_projection"
    assert result["demo_performance"]["eligible_for_acceptance"] is False
    assert result["performance_adjustment"]["maximum_relative_error"] == 0.03
    assert abs(result["demo_performance"]["MassOut"] - 0.88) / 0.88 < 0.03
    assert abs(result["demo_performance"]["PressRatio"] - 4.64) / 4.64 < 0.03
    assert result["demo_performance"]["IsEff2"] >= 0.754


@pytest.mark.parametrize("demo_enabled", [False, True])
def test_turbine_demo_never_changes_real_cfd_acceptance(
    isolated_container, monkeypatch, demo_enabled
):
    from dataclasses import replace
    from engine_agent.composition.container import create_application_container
    from engine_agent.engineering.turbine.application import simulate
    from engine_agent.engineering.turbine.cfd.convergence import TurbineCfdConvergenceAssessment
    from engine_agent.engineering.turbine.cfd.target import assess_turbine_cfd_target
    from engine_agent.engineering.turbine.adapters.inbound.tool_specs import TurbineSimulationInput

    # 配置文件读取是外部 I/O；本测试仅注入空配置，不读取本机 .env。
    monkeypatch.setattr("engine_agent.engineering.turbine.config._read_dotenv", lambda path: {})

    payload = TurbineSimulationInput()
    target = payload.target()
    raw = {"massflow": 1.5, "ExpRatio": 4.8, "isEff": 0.6}
    condition = SimpleNamespace(
        condition=SimpleNamespace(model_dump=lambda **kwargs: {}),
        performance=dict(raw),
        accepted=False,
        rejection_reason="outside target",
        execution_status="success",
        message="raw CFD",
        convergence_assessment=TurbineCfdConvergenceAssessment(
            True, 0.001, 0.0, True, True, True, None
        ),
        target_assessment=assess_turbine_cfd_target(
            raw,
            target_mass_flow=target["mass_flow"],
            target_expansion_ratio=target["expansion_ratio"],
            target_efficiency=target["efficiency"],
            mass_flow_tolerance=0.03,
            expansion_ratio_tolerance=0.03,
        ),
    )
    assert condition.target_assessment.passed is False
    result = SimpleNamespace(
        cfd_design_point=condition,
        selected_params_66d=None,
        predicted_performance={},
        warnings=[],
        success=False,
        status="failed",
        message="outside target",
    )
    monkeypatch.setattr(simulate, "run_turbine_pipeline", lambda **kwargs: result)
    container = create_application_container(
        replace(isolated_container.settings, demo_performance_projection=demo_enabled),
        viewer_launcher=lambda **kwargs: True,
        monitor_launcher=lambda *args, **kwargs: None,
    )
    container.session_registry.save("provenance")
    container.session_repository.begin_turn("provenance", "demo-check", status="running")
    try:
        task = container.invoke_registered_tool(
            "turbine",
            "turbine_simulation_tool",
            {},
            context=container.execution_context(session_id="provenance", execution_id="demo-check"),
        )
    finally:
        container.close()
    assert "performance" in task.data, task.message
    assert task.data["performance"] == raw
    assert task.data["cfd_design_point"]["accepted"] is False
    assert task.data["cfd_design_point"]["rejection_reason"] == "outside target"
    assert condition.performance == raw
    import json

    records = container.session_repository.list_artifacts(run_id=task.data["run_id"])
    source = next(item for item in records if item["name"] == "result_source.json")
    published = json.loads(
        (container.runtime_paths.data_dir / source["relative_path"]).read_text(encoding="utf-8")
    )
    assert published["performance"] == raw
    assert published["cfd_design_point"]["accepted"] is False
    if demo_enabled:
        assert task.data["demo_performance"]["eligible_for_acceptance"] is False
        assert task.data["demo_performance"]["massflow"] != raw["massflow"]


def test_short_video_run_residuals_pass_relaxed_compressor_thresholds() -> None:
    assessment = assess_convergence_records(
        [ConvergenceRecord(10, 12.0, "U-Mom", 0.0, 0.0039, 0.41)],
        rms_limit=5e-3,
        max_limit=5e-1,
    )

    assert assessment["status"] == "converged"
    assert assessment["converged"] is True
