import csv
import json
from dataclasses import replace

import pytest

from engine_agent.engineering.performance.application import overall_design
from engine_agent.engineering.performance.model_adapter import (
    CONDITION_NAMES,
    DESIGN_NAMES,
    PERFORMANCE_NAMES,
)
from engine_agent.orchestration.presentation.overall_inputs import bind_overall_inputs


@pytest.mark.parametrize("component,tool,targets", [
    ("compressor", "blade_design_tool", {"MassOut": 0.8809467696558547, "IsEff2": 0.741472601890564, "PressRatio": 4.658295631408691}),
    ("turbine", "turbine_design_tool", {"mass_flow_kg_s": 0.8809467696558547}),
    ("combustion", "combustion_design_tool", {"air_mass_flow_kg_s": 0.17618935393117094}),
])
def test_inherited_design_targets_override_model_copied_values(component, tool, targets):
    refs = {"overall_run_id": "r_selected", "candidate_id": 41}
    facts = [{"component": "performance", "tool": "overall_design_tool", "data": {
        "run_id": "r_selected", "candidates": [
            {"candidate_id": 41, "target_bridge": {component: targets}}
        ]
    }}]
    copied = {key: 0.88 for key in targets}
    payload = {**copied, "top_k": 2}
    inherited, bound_refs = bind_overall_inputs(component, tool, payload, refs, facts)
    assert inherited == {**targets, "top_k": 2}
    assert bound_refs["overall_design_requirements"] == targets
    assert payload == {**copied, "top_k": 2}
    # 未绑定总体候选的独立部件设计仍使用用户提供的目标。
    assert bind_overall_inputs(component, tool, payload, {}, facts)[0] == payload


def test_formal_overall_tool_publishes_candidate_boundaries_and_binds_nonfirst_candidate(
    isolated_container, monkeypatch
):
    container = isolated_container

    def generate(*args, run_dir, **kwargs):
        for name in ("generated_schemes.csv", "design_summary.csv"):
            (run_dir / name).write_text("fixture\n", encoding="utf-8")

    def sort(run_dir, **kwargs):
        (run_dir / "pareto_front.png").write_bytes(b"isolated plot")
        rows = []
        for candidate_id, rank, mass in ((11, 1, 0.8), (22, 2, 0.83), (33, "", 0.81)):
            row = {key: 1.0 for key in (*CONDITION_NAMES, *DESIGN_NAMES, *PERFORMANCE_NAMES)}
            row.update(
                candidate_id=candidate_id,
                rank=rank,
                selected_for_offdesign="true" if rank == 1 else "false",
                design_status="success" if rank else "failed",
                design_converged="true" if rank else "false",
                FlightInFlow_alt=10000,
                FlightInFlow_ma=0.8,
                Burner_fhv=43080,
                Compressor_mfr_in=mass,
                calculated_Compressor_mfr_in=mass,
                Intake_mfr_cor_in=mass,
                Compressor_pr=4.66,
                Compressor_eff=0.75,
                Turbine_eff=0.85,
                ExpanRatio_Turb=2.08,
                Burner_tt_ex=1100,
                Burner_eff=0.98,
                Burner_tprc=0.95,
                design_detail_path=f"design_details/{candidate_id}.json",
            )
            details = run_dir / row["design_detail_path"]
            details.parent.mkdir(exist_ok=True)
            details.write_text(
                json.dumps(
                    {
                        "result": {
                            "port_and_bleed": {
                                "port_ex_intake": {"tt": 320, "pt": 81060},
                                "port_ex_comp": {"tt": 450, "pt": 350000},
                                "port_ex_burner": {
                                    "tt": 1100 + candidate_id,
                                    "pt": 330000 + candidate_id,
                                },
                                "port_ex_turbine": {"ps": 159000},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            rows.append(row)
        with (run_dir / "ranked_schemes.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    monkeypatch.setattr(overall_design, "generate_schemes", generate)
    monkeypatch.setattr(overall_design, "calculate_design_points", lambda *args: None)
    monkeypatch.setattr(overall_design, "sort_schemes", sort)
    container.session_registry.save("inheritance")
    container.session_repository.begin_turn("inheritance", "turn_overall", status="running")
    result = container.invoke_registered_tool(
        "performance",
        "overall_design_tool",
        {"candidate_count": 3},
        context=container.execution_context(
            session_id="inheritance", execution_id="overall", turn_id="turn_overall",
            metadata={"settings": replace(container.settings, fluent_solve_cores=8, fluent_iterations=60)},
        ),
    )
    assert result.status.value == "success", result.message
    assert result.data["selected_candidate_id"] == 11
    candidates = result.data["candidates"]
    assert "target_bridge" not in candidates[2]
    refs = candidates[1]["input_refs"]
    facts = [{"component": "performance", "tool": "overall_design_tool", "data": result.data}]
    payload, inherited = bind_overall_inputs("turbine", "turbine_simulation_tool", {}, refs, facts)
    assert payload["mass_flow_kg_s"] == 0.83
    assert payload["inlet_total_temperature_k"] == 1122
    assert payload["inlet_total_pressure_pa"] == 330022
    assert inherited["candidate_id"] == 22
    combustion, _ = bind_overall_inputs("combustion", "combustion_simulation_tool", {}, refs, facts)
    assert combustion["air_mass_flow_kg_s"] == pytest.approx(0.83 / 5)
    assert combustion["fuel_lower_heating_value_j_kg"] == 43080000
    for key, expected in (("cores", 8), ("iterations", 60)):
        bridge = candidates[1]["target_bridge"]
        assert bridge["combustion_fixed_cfd"][key] == expected
        assert bridge["component_simulation_controls"]["combustion"][key] == expected
        assert combustion[key] == expected
    compressor, _ = bind_overall_inputs("compressor", "cfd_simulation_tool", {}, refs, facts)
    assert compressor["target_mass_flow"] == 0.83
    explicit, _ = bind_overall_inputs(
        "compressor",
        "cfd_simulation_tool",
        {"outlet_pressure": 2.0, "target_mass_flow": 0.9},
        refs,
        facts,
    )
    assert explicit["outlet_pressure"] == 2.0
    assert explicit["target_mass_flow"] == 0.9
    artifacts = container.session_repository.list_artifacts(run_id=result.data["run_id"])
    record = next(item for item in artifacts if item["name"] == "candidate_targets.json")
    saved = json.loads(
        (container.runtime_paths.data_dir / record["relative_path"]).read_text(encoding="utf-8")
    )
    assert saved[1]["target_bridge"] == candidates[1]["target_bridge"]
    recovered_facts = container.invoke_component_operation(
        "performance",
        "load_candidate_facts",
        refs,
        context=container.execution_context(session_id="inheritance", execution_id="later"),
    )
    restored, _ = bind_overall_inputs(
        "turbine", "turbine_simulation_tool", {}, refs, recovered_facts
    )
    assert restored["inlet_total_temperature_k"] == 1122
    with pytest.raises(ValueError, match="当前会话"):
        container.invoke_component_operation(
            "performance",
            "load_candidate_facts",
            refs,
            context=container.execution_context(session_id="foreign", execution_id="later"),
        )
    with pytest.raises(ValueError, match="总体候选"):
        bind_overall_inputs(
            "turbine", "turbine_simulation_tool", {}, {**refs, "candidate_id": 33}, facts
        )
    assert bind_overall_inputs("compressor", "blade_design_tool", {"MassOut": 0.9}, {}, facts)[
        0
    ] == {"MassOut": 0.9}


@pytest.mark.parametrize("fixed,expected", [
    ({"cores": 8, "iterations": 60}, {"cores": 8, "iterations": 60}),
    ({"cores": 8}, {"cores": 8, "iterations": 10}),
])
def test_saved_combustion_controls_use_candidate_values_without_rewriting(tmp_path, fixed, expected):
    refs = {"overall_run_id": "r_selected", "candidate_id": 41}
    saved = tmp_path / "candidate_targets.json"
    saved.write_text(json.dumps([{
        "component": "performance", "tool": "overall_design_tool", "data": {
            "run_id": "r_selected", "candidates": [{"candidate_id": 41, "target_bridge": {
                "combustion_fixed_cfd": fixed,
                "component_simulation_controls": {"combustion": {"cores": 24, "iterations": 10}},
                "component_simulation_boundaries": {"combustion": {"operating_pressure_pa": 183559}},
            }}],
        },
    }]), encoding="utf-8")
    before = saved.read_bytes()
    facts = json.loads(before)
    for tool in ("combustion_simulation_tool", "combustion_preflight_tool"):
        payload, bound = bind_overall_inputs("combustion", tool, {}, refs, facts)
        assert payload == {"operating_pressure_pa": 183559, **expected}
        assert bound["overall_simulation_controls"] == expected
        explicit, _ = bind_overall_inputs(
            "combustion", tool, {"cores": 4, "iterations": 20}, refs, facts
        )
        assert explicit == {"operating_pressure_pa": 183559, "cores": 4, "iterations": 20}
    assert facts == json.loads(before)
    assert saved.read_bytes() == before
