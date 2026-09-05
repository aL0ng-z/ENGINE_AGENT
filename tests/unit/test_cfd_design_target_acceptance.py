from __future__ import annotations

import pytest

from engine_agent.agents.compressor.cfd_acceptance import (
    DEFAULT_PERFORMANCE_TOLERANCE,
    assess_cfd_design_targets,
    assess_cfd_solver_convergence,
)
from engine_agent.engineering.compressor.cfd.performance import read_cfd_performance_tsv


def _result(*, solve_status: str = "success", converged=True) -> dict:
    solve = {"status": solve_status}
    if converged is not None:
        solve["converged"] = converged
    return {"results": {"solve": solve}}


def _targets() -> dict:
    return {
        "MassOut": 0.83,
        "PressRatio": 4.67,
        "IsEff2": 0.75,
    }


def test_cfd_performance_uses_two_percent_relative_tolerance() -> None:
    assessment = assess_cfd_design_targets(
        _result(converged=False),
        performance={
            "MassOut": 0.82834,
            "PressRatio": 4.66066,
            "IsEff2": 0.76,
        },
        targets=_targets(),
    )

    assert DEFAULT_PERFORMANCE_TOLERANCE == 0.02
    assert assessment["passed"] is True
    assert assessment["checks"]["MassOut"]["relative_error"] == pytest.approx(0.002)
    assert assessment["checks"]["PressRatio"]["relative_error"] == pytest.approx(0.002)
    assert assessment["checks"]["IsEff2"]["passed"] is True
    assert assessment["solver_convergence"]["status"] == "not_converged"
    assert "convergence" not in assessment["checks"]


def test_cfd_relative_tolerance_accepts_exact_boundary() -> None:
    assessment = assess_cfd_design_targets(
        _result(),
        performance={
            "MassOut": 0.8466,
            "PressRatio": 4.5766,
            "IsEff2": 0.75,
        },
        targets=_targets(),
    )

    assert assessment["passed"] is True
    assert assessment["checks"]["MassOut"] == {
        "passed": True,
        "actual": 0.8466,
        "target": 0.83,
        "absolute_error": pytest.approx(0.0166),
        "relative_error": pytest.approx(0.02),
        "tolerance": 0.02,
    }


def test_cfd_relative_tolerance_rejects_outside_boundary_and_efficiency() -> None:
    assessment = assess_cfd_design_targets(
        _result(),
        performance={
            "MassOut": 0.847,
            "PressRatio": 4.67,
            "IsEff2": 0.749,
        },
        targets=_targets(),
    )

    assert assessment["passed"] is False
    assert assessment["checks"]["MassOut"]["absolute_error"] == pytest.approx(0.017)
    assert assessment["checks"]["MassOut"]["relative_error"] == pytest.approx(0.017 / 0.83)
    assert "error" not in assessment["checks"]["MassOut"]
    assert assessment["reasons"] == [
        "流量相对误差超过容差",
        "效率低于设计目标",
    ]


@pytest.mark.parametrize(
    ("solve_status", "converged", "expected"),
    [
        ("success", True, "converged"),
        ("success", False, "not_converged"),
        ("success", None, "unknown"),
        ("error", None, "not_converged"),
    ],
)
def test_solver_convergence_is_normalized_independently(
    solve_status,
    converged,
    expected,
) -> None:
    result = _result(solve_status=solve_status, converged=converged)
    convergence = assess_cfd_solver_convergence(result)
    assessment = assess_cfd_design_targets(
        result,
        performance={
            "MassOut": 0.83,
            "PressRatio": 4.67,
            "IsEff2": 0.76,
        },
        targets=_targets(),
    )

    assert convergence["status"] == expected
    assert assessment["passed"] is True
    assert assessment["solver_convergence"] == convergence


@pytest.mark.parametrize(
    ("converged", "nested", "expected"),
    [
        (True, False, True),
        (True, True, True),
        (None, False, None),
        (False, False, False),
    ],
)
def test_usable_partial_cfd_keeps_explicit_convergence_evidence(
    converged,
    nested,
    expected,
) -> None:
    evidence = (
        {"convergence_assessment": {"converged": converged}}
        if nested
        else ({"converged": converged} if converged is not None else {})
    )
    result = {
        "status": "partial",
        "usable": True,
        "result_file_valid": True,
        "publish_partial": True,
        "results": {"solve": {"status": "partial", **evidence}},
    }

    convergence = assess_cfd_solver_convergence(result)

    assert convergence["converged"] is expected


def test_cfd_acceptance_marks_missing_metrics_without_coercing_to_zero() -> None:
    assessment = assess_cfd_design_targets(
        _result(),
        performance={"MassOut": "invalid"},
        targets=_targets(),
    )

    assert assessment["metrics"] == {
        "MassOut": None,
        "PressRatio": None,
        "IsEff2": None,
    }
    assert assessment["passed"] is False
    assert assessment["reasons"] == [
        "CFD 流量结果缺失",
        "CFD 压比结果缺失",
        "CFD 效率结果缺失",
    ]


def test_cfd_acceptance_rejects_nonpositive_relative_target() -> None:
    assessment = assess_cfd_design_targets(
        _result(),
        performance={"MassOut": 0.0},
        targets={"MassOut": 0.0},
    )

    assert assessment["passed"] is False
    assert assessment["checks"]["MassOut"]["relative_error"] is None
    assert assessment["reasons"] == ["CFD 流量设计目标必须大于 0"]


def test_no_performance_target_is_not_applicable_and_does_not_block() -> None:
    assessment = assess_cfd_design_targets(
        _result(converged=None),
        performance={},
        targets={},
    )

    assert assessment["applicable"] is False
    assert assessment["passed"] is True
    assert assessment["checks"] == {}
    assert assessment["solver_convergence"]["status"] == "unknown"


def test_cfd_performance_export_reader_uses_first_tsv_record(tmp_path) -> None:
    performance_file = tmp_path / "performance.txt"
    performance_file.write_text(
        "IsEff2\tMassOut\tPressRatio\n"
        "0.76 [-]\t0.83 [kg/s]\t4.67 [-]\n"
        "0.10 [-]\t99.0 [kg/s]\t9.9 [-]\n",
        encoding="utf-8",
    )

    assert read_cfd_performance_tsv(str(performance_file)) == {
        "IsEff2": 0.76,
        "MassOut": 0.83,
        "PressRatio": 4.67,
    }
