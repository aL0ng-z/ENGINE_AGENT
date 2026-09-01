from __future__ import annotations

import pytest

from engine_agent.agents.compressor import optimization
from engine_agent.agents.compressor.optimization import (
    _current_optimization_scheme,
    _existing_design_bundle,
    _has_explicit_optimization_scheme_scope,
    _optimization_performance_targets,
    _project_selected_optimization_to_component_state,
    _prune_redundant_optimization_config_tasks,
    _synchronize_managed_scheme_versions,
    normalize_optimization_semantics,
)
from engine_agent.agents.session import ConversationMemory
from engine_agent.agents.compressor.planning import (
    normalize_optimization_algorithms,
    normalize_task_plan,
    parse_task_sequence,
    parse_optimization_algorithms,
)
from engine_agent.engineering.compressor.contracts import BLADE_22D_PARAM_NAMES


def test_pso_efficiency_optimization_uses_hard_design_constraints() -> None:
    extracted = {
        "algorithm": "ga",
        "IsEff2_target": "equal",
        "IsEff2_value": 0.85,
    }

    normalized = normalize_optimization_semantics(
        extracted,
        "在满足流量、压比设计目标的条件下，使用PSO优化效率",
        {
            "MassOut": 0.856,
            "IsEff2": 0.85,
            "PressRatio": 4.675,
        },
    )

    assert normalized == {
        "algorithm": "pso",
        "algorithms": ["pso"],
        "MassOut_target": "equal",
        "MassOut_value": 0.856,
        "IsEff2_target": "maximize",
        "PressRatio_target": "equal",
        "PressRatio_value": 4.675,
        "constraint_mode": "hard",
    }


def test_explicit_constraint_values_override_design_targets() -> None:
    normalized = normalize_optimization_semantics(
        {},
        "用PSO在流量15.2、压比1.55的条件下优化效率",
        {"MassOut": 0.856, "PressRatio": 4.675},
    )

    assert normalized["MassOut_value"] == 15.2
    assert normalized["PressRatio_value"] == 1.55
    assert normalized["IsEff2_target"] == "maximize"
    assert normalized["constraint_mode"] == "hard"


def test_explicit_efficiency_equality_is_not_overridden() -> None:
    normalized = normalize_optimization_semantics(
        {"IsEff2_target": "equal", "IsEff2_value": 0.87},
        "将效率达到0.87",
        {},
    )

    assert normalized["IsEff2_target"] == "equal"
    assert normalized["IsEff2_value"] == 0.87


def test_overall_target_alignment_uses_all_three_native_targets() -> None:
    targets = {
        "MassOut": 0.88102124267054,
        "PressRatio": 4.658687114715576,
        "IsEff2": 0.741701602935791,
    }

    normalized = normalize_optimization_semantics(
        {},
        "对压气机进行优化，使其目标性能与总体给的目标一致",
        targets,
    )

    assert normalized == {
        "MassOut_target": "equal",
        "MassOut_value": targets["MassOut"],
        "PressRatio_target": "equal",
        "PressRatio_value": targets["PressRatio"],
        "IsEff2_target": "equal",
        "IsEff2_value": targets["IsEff2"],
    }


def test_overall_targets_and_current_scheme_come_from_component_workspace() -> None:
    targets = {
        "MassOut": 0.88102124267054,
        "PressRatio": 4.658687114715576,
        "IsEff2": 0.741701602935791,
    }
    state = {
        "performance_targets": {},
        "selected_scheme_indices": list(range(1, 11)),
        "component_state": {
            "selected_scheme_index": 1,
            "overall_design_requirements": targets,
        },
    }

    assert _optimization_performance_targets(state) == targets
    assert _current_optimization_scheme(state, 10) == 1
    assert not _has_explicit_optimization_scheme_scope(
        "对压气机进行优化，使其目标性能与总体给的目标一致"
    )
    assert _has_explicit_optimization_scheme_scope("优化全部方案")
    assert _has_explicit_optimization_scheme_scope("优化方案2和方案5")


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


def test_generation_setting_is_not_planned_as_a_second_optimization() -> None:
    request = (
        "帮我优化压气机。流量、压比设为设计点目标，效率最大化。"
        "使用GA算法，种群50，优化100轮"
    )

    plan = parse_task_sequence(request, None, {})

    assert plan["tasks"] == ["optimize"]
    assert plan["task_parameters"] == {"optimize": {"algorithms": ["ga"]}}


def test_integrated_compressor_candidates_are_reused_by_optimizer() -> None:
    names = list(BLADE_22D_PARAM_NAMES)
    candidates = []
    for rank in range(1, 4):
        values = [rank + index / 100 for index in range(len(names))]
        candidates.append(
            {
                "rank": rank,
                "params_22d": values,
                "params_by_name": dict(zip(names, values, strict=True)),
                "predicted_performance": {
                    "MassOut": 0.83,
                    "PressRatio": 4.67,
                    "IsEff2": 0.75,
                },
            }
        )
    state = {
        "design_params": dict(candidates[0]["params_by_name"]),
        "component_state": {
            "design_task_id": "task_saved_compressor_design",
            "candidates": candidates,
        },
        "active_design_ref": {
            "design_task_id": "task_saved_compressor_design",
            "schemes": [{"scheme_index": 1, "design_version": 1}],
        },
        "task_results": {},
    }

    bundle = _existing_design_bundle(state)

    assert bundle is not None
    assert bundle["task_id"] == "task_saved_compressor_design"
    assert bundle["scheme_count"] == 3
    assert [item["rank"] for item in bundle["designs"]] == [1, 2, 3]
    assert all(len(item["params_22d"]) == 22 for item in bundle["designs"])


def test_active_duplicate_generation_task_is_pruned_before_retry() -> None:
    state = {
        "task_mode": "sequential",
        "task_queue": ["optimize", "optimize_2"],
        "task_contexts": {
            "optimize": "帮我优化压气机",
            "optimize_2": "优化100轮",
        },
        "task_parameters": {
            "optimize": {"algorithms": ["ga"]},
            "optimize_2": {"algorithms": ["ga"]},
        },
        "task_subtypes": {},
        "task_conditions": {},
    }

    _prune_redundant_optimization_config_tasks(state)

    assert state["task_mode"] == "single"
    assert state["task_queue"] == ["optimize"]
    assert state["task_contexts"] == {"optimize": "帮我优化压气机"}
    assert state["task_parameters"] == {"optimize": {"algorithms": ["ga"]}}


def test_integrated_design_and_orphan_optimization_versions_are_reconciled(
    monkeypatch,
) -> None:
    task_id = "task_20260901_120000_integrated"
    values_v1 = [float(index) for index in range(22)]
    values_v2 = [value + 0.1 for value in values_v1]
    published = {1: values_v1, 2: values_v2}

    def fake_component_operation(_component, operation, *args, **_kwargs):
        assert operation == "describe_design_version"
        assert args[:2] == (task_id, 1)
        version = int(args[2])
        if version not in published:
            raise ValueError("design version is not registered")
        return {
            "artifact_id": f"a_{version:016x}",
            "scheme_index": 1,
            "design_version": version,
        }

    def fake_read_design_params(_task_id, _scheme_index, version):
        return published[int(version)]

    monkeypatch.setattr(optimization, "invoke_component_operation", fake_component_operation)
    monkeypatch.setattr(optimization, "read_design_params", fake_read_design_params)
    memory = ConversationMemory()

    current = _synchronize_managed_scheme_versions(
        memory,
        task_id,
        1,
        list(BLADE_22D_PARAM_NAMES),
        fallback_v1_params=values_v1,
    )

    assert current == 2
    info = memory.get_scheme_version_info(task_id, 1)
    assert info is not None
    assert [record["version"] for record in info["versions"]] == [1, 2]
    assert [record["source"] for record in info["versions"]] == [
        "design",
        "optimization_recovery",
    ]
    assert info["versions"][1]["params"] == dict(
        zip(BLADE_22D_PARAM_NAMES, values_v2, strict=True)
    )


def test_selected_compressor_optimization_updates_workspace_and_invalidates_old_runs() -> None:
    old_values = [float(index) for index in range(22)]
    optimized = [value + 0.25 for value in old_values]
    performance = {"MassOut": 0.82, "PressRatio": 4.65, "IsEff2": 0.78}
    state = {
        "component_state": {
            "candidates": [
                {"rank": 1, "params_22d": old_values, "selected": True},
                {"rank": 2, "params_22d": [value + 1 for value in old_values]},
            ],
            "geometry_provenance": {"design_version": 1},
            "visualization_path": "/api/artifacts/a_0000000000000001",
            "cfd_performance": {"MassOut": 0.81},
            "simulation_run_id": "r_0000000000000001",
            "structural_result": {"status": "success"},
        },
        "performance_by_scheme": {},
    }

    _project_selected_optimization_to_component_state(
        state,
        task_id="task_20260901_120000_integrated",
        scheme_idx=1,
        version=2,
        optimized_design=optimized,
        optimized_performance=performance,
    )

    component_state = state["component_state"]
    assert component_state["params_22d"] == optimized
    assert component_state["design_version"] == 2
    assert component_state["predicted_performance"] == performance
    assert component_state["candidates"][0]["params_22d"] == optimized
    assert component_state["candidates"][0]["selected"] is True
    assert component_state["candidates"][1]["selected"] is False
    assert state["performance_by_scheme"]["1"] == performance
    for stale_key in (
        "geometry_provenance",
        "visualization_path",
        "cfd_performance",
        "simulation_run_id",
        "structural_result",
    ):
        assert stale_key not in component_state
