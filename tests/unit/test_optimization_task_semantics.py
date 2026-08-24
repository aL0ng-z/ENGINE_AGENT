from __future__ import annotations

import pytest

from engine_agent.agents.compressor.optimization import normalize_optimization_semantics
from engine_agent.agents.compressor.planning import (
    normalize_optimization_algorithms,
    normalize_task_plan,
    parse_optimization_algorithms,
)


def test_pso_efficiency_optimization_uses_hard_design_constraints() -> None:
    extracted = {
        "algorithm": "ga",
        "efficiency_target": "equal",
        "efficiency_value": 0.85,
    }

    normalized = normalize_optimization_semantics(
        extracted,
        "在满足流量、压比设计目标的条件下，使用PSO优化效率",
        {
            "flow_rate": 15.0,
            "efficiency": 0.85,
            "pressure_ratio": 1.5,
        },
    )

    assert normalized == {
        "algorithm": "pso",
        "algorithms": ["pso"],
        "flow_target": "equal",
        "flow_value": 15.0,
        "efficiency_target": "maximize",
        "pressure_ratio_target": "equal",
        "pressure_ratio_value": 1.5,
        "constraint_mode": "hard",
    }


def test_explicit_constraint_values_override_design_targets() -> None:
    normalized = normalize_optimization_semantics(
        {},
        "用PSO在流量15.2、压比1.55的条件下优化效率",
        {"flow_rate": 15.0, "pressure_ratio": 1.5},
    )

    assert normalized["flow_value"] == 15.2
    assert normalized["pressure_ratio_value"] == 1.55
    assert normalized["efficiency_target"] == "maximize"
    assert normalized["constraint_mode"] == "hard"


def test_explicit_efficiency_equality_is_not_overridden() -> None:
    normalized = normalize_optimization_semantics(
        {"efficiency_target": "equal", "efficiency_value": 0.87},
        "将效率达到0.87",
        {},
    )

    assert normalized["efficiency_target"] == "equal"
    assert normalized["efficiency_value"] == 0.87


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("用PSO+GA分别优化方案3", ["pso", "ga"]),
        ("使用GA、PSO和DE独立优化", ["ga", "pso", "de"]),
        ("遗传算法、粒子群、遗传算法", ["ga", "pso"]),
        ("对比所有优化算法", ["ga", "de", "pso", "es", "isres", "llm"]),
    ],
)
def test_algorithm_parser_preserves_user_order_and_deduplicates(
    text: str,
    expected: list[str],
) -> None:
    assert parse_optimization_algorithms(text) == expected


def test_structured_algorithm_list_rejects_all_and_unknown_names() -> None:
    with pytest.raises(ValueError, match="all 只允许"):
        normalize_optimization_algorithms(["ga", "all"])
    with pytest.raises(ValueError, match="不支持"):
        normalize_optimization_algorithms(["ga", "random"])
    with pytest.raises(ValueError, match="最多允许六项"):
        normalize_optimization_algorithms(["ga", "de", "pso", "es", "isres", "llm", "ga"])


def test_optimize_plan_persists_deterministic_algorithm_parameters() -> None:
    request = "对方案3使用GA、PSO和DE独立优化，然后做CFD"
    normalized = normalize_task_plan(
        {
            "task_instances": [
                {
                    "type": "optimize",
                    "context": "使用GA、PSO和DE独立优化方案3",
                    "parameters": {"algorithms": ["de"]},
                },
                {"type": "simulate", "subtype": "cfd", "context": "做CFD"},
            ]
        },
        request,
    )

    assert normalized["task_parameters"]["optimize"] == {"algorithms": ["ga", "pso", "de"]}


def test_repeated_optimize_instances_keep_their_algorithms_isolated() -> None:
    normalized = normalize_task_plan(
        {
            "task_instances": [
                {
                    "type": "optimize",
                    "context": "用GA优化方案1",
                    "parameters": {"algorithms": ["pso"]},
                },
                {
                    "type": "optimize",
                    "context": "用PSO优化方案2",
                    "parameters": {"algorithms": ["ga"]},
                },
            ]
        },
        "先用GA优化方案1，再用PSO优化方案2",
    )

    assert normalized["task_parameters"] == {
        "optimize": {"algorithms": ["ga"]},
        "optimize_2": {"algorithms": ["pso"]},
    }


def test_semantics_replaces_llm_scalar_with_all_deterministic_algorithms() -> None:
    normalized = normalize_optimization_semantics(
        {"algorithm": "de"},
        "用PSO和GA优化",
        {},
    )

    assert normalized["algorithms"] == ["pso", "ga"]
    assert normalized["algorithm"] == "pso"
