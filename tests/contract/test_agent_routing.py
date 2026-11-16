"""Stable coordinator/expert routing contract."""

import json
from pathlib import Path

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("langchain_core")

from langgraph.graph import END

from engine_agent.agents import component_expert
from engine_agent.agents.compressor.design import _format_generated_design_response
from engine_agent.agents.compressor.planning import parse_task_sequence
from engine_agent.agents.shared import chat as shared_chat
from engine_agent.agents.shared.callbacks import bind_task_result_callback
from engine_agent.agents.state import (
    AgentNames,
    EdgeConditions,
    MultiAgentState,
    bind_agent_status_callback,
)
from engine_agent.agents.workflow import route_from_coordinator, route_from_expert
from engine_agent.engineering.compressor.contracts import BLADE_22D_PARAM_NAMES
from engine_agent.engineering.compressor.design.tool import BladeDesignInput
from engine_agent.engineering.combustion.component import _with_full_annulus_flow_display
from engine_agent.engineering.performance.component import (
    OverallDesignInput,
    OverallPipelineSummaryInput,
    _build_whole_engine_design_report,
    derive_component_targets,
)
from engine_agent.engineering.performance.model_adapter import (
    CONDITION_NAMES,
    GENERATED_DESIGN_NAMES,
    read_csv_rows,
    write_csv_rows,
)
from engine_agent.engineering.performance.sort_schemes import sort_schemes
from engine_agent.engineering.turbine.component import TurbineDesignInput


@pytest.mark.parametrize(
    ("target", "edge"),
    [
        (AgentNames.DESIGN_EXPERT, EdgeConditions.TO_DESIGN),
        (AgentNames.EVALUATION_EXPERT, EdgeConditions.TO_EVALUATION),
        (AgentNames.VISUALIZATION_EXPERT, EdgeConditions.TO_VISUALIZATION),
        (AgentNames.OPTIMIZATION_EXPERT, EdgeConditions.TO_OPTIMIZATION),
        (AgentNames.SIMULATION_EXPERT, EdgeConditions.TO_SIMULATION),
        (AgentNames.CHAT_EXPERT, EdgeConditions.TO_CHAT),
    ],
)
def test_coordinator_routes_each_stable_agent_name(target, edge):
    assert route_from_coordinator({"target_agent": target}) == edge


def test_stage_results_are_part_of_langgraph_state_for_session_restore():
    assert "_component_intermediate_results" in MultiAgentState.__annotations__


def test_coordinator_wait_and_error_precedence():
    assert route_from_coordinator({"waiting_for_user": True, "error_message": "late error"}) == END
    assert route_from_coordinator({"error_message": "failed"}) == EdgeConditions.TO_ERROR


def test_expert_error_precedes_result_and_sequence_continues_via_coordinator():
    assert (
        route_from_expert({"error_message": "failed", "final_result": "rendered message"})
        == EdgeConditions.TO_ERROR
    )
    assert route_from_expert({"next_action": "to_coordinator"}) == "to_coordinator"
    assert route_from_expert({"final_result": "done"}) == END


def _accepted_overall_best_design() -> dict[str, object]:
    return {
        "candidate_id": 2,
        "target": {
            "FlightInFlow_alt": 10000.0,
            "FlightInFlow_ma": 0.8,
            "Burner_fhv": 43080.0,
            "Thrust": 413.10980797848873,
            "Compressor_mfr_in": 0.88,
        },
        "compressor_inlet_actual_mass_flow_kg_s": 0.88,
        "design_params": {
            "Intake_mfr_cor_in": 2.06785409807341,
            "Compressor_pr": 4.68,
            "Compressor_eff": 0.75,
            "Burner_tt_ex": 1115.0,
            "Burner_eff": 0.99,
            "Burner_tprc": 0.936,
            "Turbine_eff": 0.87,
        },
        "performance": {
            "Actual_Thrust": 413.10980797848873,
            "ExpanRatio_Turb": 2.134635593936165,
        },
    }


def test_overall_candidate_maps_to_bounded_component_targets():
    bridge = derive_component_targets(_accepted_overall_best_design())

    assert bridge["bridge_version"] == "overall-component-physical-v3"
    assert bridge["mapping_mode"] == "physical_overall_values_with_training_bounds"
    assert bridge["clipped_fields"] == []
    assert bridge["compressor"] == pytest.approx(
        {
            "IsEff2": 0.75,
            "MassOut": 0.88,
            "PressRatio": 4.68,
        }
    )
    assert bridge["turbine"] == pytest.approx(
        {
            "mass_flow_kg_s": 0.88,
            "expansion_ratio": 2.134635593936165,
            "isentropic_efficiency": 0.87,
        }
    )
    assert bridge["combustion_fixed_cfd"]["cores"] == 24
    assert bridge["combustion_fixed_cfd"]["iterations"] == 10
    assert bridge["combustion"]["air_mass_flow_kg_s"] == pytest.approx(0.88)
    assert bridge["combustion_fixed_cfd"]["air_mass_flow_kg_s"] == pytest.approx(0.176)
    flow_contract = bridge["combustion_flow_contract"]
    assert flow_contract["sector_count"] == 5
    assert flow_contract["solver_scope"] == "one_fifth_sector"
    assert flow_contract["display_scope"] == "full_annulus"
    assert flow_contract["air_mass_flow_sector_kg_s"] == pytest.approx(0.176)
    assert flow_contract["air_mass_flow_full_annulus_kg_s"] == pytest.approx(0.88)
    assert flow_contract["fuel_mass_flow_sector_kg_s"] == pytest.approx(0.0032)
    assert flow_contract["fuel_mass_flow_full_annulus_kg_s"] == pytest.approx(0.016)
    assert bridge["combustion_fixed_cfd"]["fuel_lower_heating_value_j_kg"] == pytest.approx(
        43_080_000.0
    )


def test_combustion_result_preserves_sector_metrics_and_adds_full_annulus_flows():
    raw = {
        "raw_report_values": {
            "mass_flow_air_in_kg_s": 0.176,
            "mass_flow_fuel_in_kg_s": 0.0032,
            "mass_flow_out_kg_s": -0.1792,
        },
        "metrics": {
            "mass_flow_reference_kg_s": 0.1792,
            "mass_imbalance_fraction": 0.0001,
        },
    }

    displayed = _with_full_annulus_flow_display(
        raw,
        air_mass_flow_sector_kg_s=0.176,
        fuel_mass_flow_sector_kg_s=0.0032,
    )

    assert displayed is not None
    assert displayed["raw_report_values"] == raw["raw_report_values"]
    assert displayed["metrics"] == raw["metrics"]
    assert displayed["flow_contract"]["sector_count"] == 5
    assert displayed["sector_flow_rates_kg_s"] == pytest.approx(
        {"air_in": 0.176, "fuel_in": 0.0032, "outlet": 0.1792}
    )
    assert displayed["full_annulus_flow_rates_kg_s"] == pytest.approx(
        {"air_in": 0.88, "fuel_in": 0.016, "outlet": 0.896}
    )


def test_overall_bridge_preserves_solver_station_interfaces():
    best = _accepted_overall_best_design()
    best["component_interfaces"] = {
        "compressor": {
            "source": "overall_thermodynamic_design_point",
            "rotation_speed_rpm": 61000.0,
            "inlet": {
                "mass_flow_kg_s": 1.4,
                "total_temperature_k": 288.15,
                "total_pressure_pa": 100605.0,
            },
            "outlet": {
                "mass_flow_kg_s": 1.38,
                "total_temperature_k": 525.1,
                "total_pressure_pa": 706696.0,
                "static_pressure_pa": 680000.0,
            },
        },
        "turbine": {
            "source": "overall_thermodynamic_design_point",
            "rotation_speed_rpm": 61000.0,
            "inlet": {
                "total_temperature_k": 1461.8,
                "total_pressure_pa": 630000.0,
            },
            "outlet": {
                "total_temperature_k": 1120.0,
                "total_pressure_pa": 421000.0,
                "static_pressure_pa": 390000.0,
            },
        }
    }

    bridge = derive_component_targets(best)

    assert bridge["component_interfaces"]["compressor"]["inlet"][
        "total_pressure_pa"
    ] == pytest.approx(100605.0)
    assert bridge["component_interfaces"]["compressor"]["outlet"][
        "total_temperature_k"
    ] == pytest.approx(525.1)
    assert bridge["component_simulation_boundaries"]["compressor"] == pytest.approx(
        {
            "inlet_total_temperature_k": 288.15,
            "inlet_total_pressure_pa": 100605.0,
            "outlet_static_pressure_pa": 680000.0,
            "rotation_speed_rpm": 61000.0,
        }
    )
    assert bridge["component_simulation_boundaries"]["turbine"] == pytest.approx(
        {
            "inlet_total_temperature_k": 1461.8,
            "inlet_total_pressure_pa": 630000.0,
            "outlet_static_pressure_pa": 390000.0,
            "rotation_speed_rpm": 61000.0,
        }
    )
    assert "mass_flow_kg_s" not in bridge["component_simulation_boundaries"]["compressor"]
    assert bridge["component_simulation_boundaries"]["combustion"] == pytest.approx(
        {
            "air_mass_flow_kg_s": 0.176,
            "fuel_mass_flow_kg_s": 0.0032,
            "operating_pressure_pa": 183559.0,
            "fuel_temperature_k": 700.0,
            "air_temperature_k": 424.0,
            "fuel_lower_heating_value_j_kg": 43_080_000.0,
        }
    )
    assert bridge["component_simulation_controls"]["combustion"] == {
        "iterations": 10,
        "cores": 24,
    }


def test_overall_requirements_propagate_targets_boundaries_and_solver_controls():
    bridge = {
        "bridge_version": "overall-component-calibration-v1",
        "compressor": {"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.755},
        "turbine": {
            "mass_flow_kg_s": 0.86,
            "expansion_ratio": 2.07,
            "isentropic_efficiency": 0.874,
        },
        "combustion": {
            "efficiency_target": 0.99,
            "pressure_loss_target_pct": 4.0,
            "temperature_rise_target_k": 900.0,
            "air_mass_flow_kg_s": 0.88,
        },
        "component_simulation_boundaries": {
            "compressor": {
                "inlet_total_temperature_k": 251.8,
                "inlet_total_pressure_pa": 36795.0,
                "outlet_static_pressure_pa": 182500.0,
                "rotation_speed_rpm": 61000.0,
            },
            "turbine": {
                "inlet_total_temperature_k": 1461.8,
                "inlet_total_pressure_pa": 172200.0,
                "outlet_static_pressure_pa": 73300.0,
                "rotation_speed_rpm": 61000.0,
            },
            "combustion": {
                "air_mass_flow_kg_s": 0.17,
                "fuel_mass_flow_kg_s": 0.0032,
                "operating_pressure_pa": 183559.0,
                "fuel_temperature_k": 700.0,
                "air_temperature_k": 424.0,
                "fuel_lower_heating_value_j_kg": 43_080_000.0,
            },
        },
        "component_simulation_controls": {
            "combustion": {"iterations": 100, "cores": 30}
        },
        "component_simulation_boundary_sources": {
            "compressor": "overall_thermodynamic_design_point",
            "turbine": "overall_thermodynamic_design_point",
            "combustion": "fixed_component_design_point_with_overall_fuel_lhv",
        },
        "component_interfaces": {},
        "combustion_fixed_cfd": {"iterations": 100, "cores": 30},
    }

    workspaces = component_expert._propagate_overall_requirements(
        {"component_workspaces": {}},
        {
            "target_bridge": bridge,
            "last_design_run_id": "r_0000000000000402",
            "selected_scheme_index": 2,
        },
    )

    compressor = workspaces["compressor"]["component_state"]
    combustion = workspaces["combustion"]["component_state"]
    assert compressor["overall_simulation_boundaries"] == pytest.approx(
        bridge["component_simulation_boundaries"]["compressor"]
    )
    assert compressor["overall_simulation_boundary_source"] == (
        "overall_thermodynamic_design_point"
    )
    assert combustion["overall_simulation_boundaries"] == pytest.approx(
        bridge["component_simulation_boundaries"]["combustion"]
    )
    assert combustion["overall_simulation_controls"] == {
        "iterations": 100,
        "cores": 30,
    }
    assert combustion["overall_requirement_source"]["overall_scheme_index"] == 2


@pytest.mark.parametrize(
    ("text", "workspace", "previous", "expected"),
    [
        ("总体设计3个方案", "compressor", "compressor", "performance"),
        ("压气机的总压比是多少", "performance", "performance", "compressor"),
        ("生成3个涡轮方案", "compressor", "compressor", "turbine"),
        ("燃烧室生成一个方案", "turbine", "turbine", "combustion"),
        ("我想看燃烧室出口静温云图", "compressor", "compressor", "combustion"),
        ("按照当前总体方案继承的目标设计压气机", "performance", "performance", "compressor"),
        ("使用总体给出的边界条件设计涡轮", "performance", "performance", "turbine"),
        ("压气机和涡轮的进出口条件", "compressor", "compressor", "performance"),
        (
            "比较方案1和2的推力误差、压气机实际流量误差、双目标误差和与SFC",
            "performance",
            "performance",
            "performance",
        ),
        (
            "用总体边界仿真压气机",
            "performance",
            "performance",
            "compressor",
        ),
        ("这个方案的性能呢", "turbine", "turbine", "turbine"),
        ("设计三个方案", "combustion", "turbine", "combustion"),
    ],
)
def test_shared_chat_routes_each_turn_by_component_intent(
    text, workspace, previous, expected
):
    assert (
        component_expert.resolve_component_intent(
            text,
            workspace_component_id=workspace,
            previous_component_id=previous,
        )
        == expected
    )


def test_explicit_combustor_field_query_overrides_pending_compressor_agent(monkeypatch):
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    state = {
        "component_id": "compressor",
        "workspace_component_id": "compressor",
        "planning_mode": "deep",
        "language": "zh",
        "user_input": "我想看燃烧室出口静温云图",
        "waiting_for_user": True,
        "pending_agent": AgentNames.OPTIMIZATION_EXPERT,
        "component_state": {},
    }

    routed = component_expert.component_entry_node(state)

    assert routed["component_id"] == "combustion"
    assert routed["_unified_chat_query"] is False
    assert component_expert.route_from_component_entry(routed) == "component"


@pytest.mark.parametrize(
    ("component_id", "text", "expected_route"),
    [
        ("performance", "方案1和方案2哪个总体排名更好？", "chat"),
        ("compressor", "哪个压气机设计最接近目标？", "chat"),
        ("turbine", "涡轮方案2的参数和预测性能呢？", "chat"),
        ("combustion", "燃烧室现在有几个方案？", "chat"),
        ("performance", "生成3个总体方案", "component"),
        ("compressor", "生成2个压气机方案", "compressor"),
        ("turbine", "对涡轮方案2执行CFD仿真", "component"),
        ("turbine", "涡轮需要3个设计方案并且几何可视化", "component"),
        ("turbine", "给我3个涡轮方案", "component"),
        ("turbine", "涡轮需要哪些设计参数？", "chat"),
        ("turbine", "涡轮几何可视化需要哪些数据？", "chat"),
        ("compressor", "提取50%叶高马赫数云图", "compressor"),
        ("turbine", "绘制涡轮90%叶高总压等值线", "component"),
        ("compressor", "这个方案效率是多少？", "chat"),
        ("compressor", "压气机要3套方案", "compressor"),
        ("combustion", "燃烧室需要5个方案并展示几何", "component"),
        ("combustion", "显示燃烧室方案1的完整几何", "component"),
    ],
)
def test_component_entry_separates_unified_chat_from_engineering_workflows(
    monkeypatch, component_id, text, expected_route
):
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    state = {
        "component_id": component_id,
        "workspace_component_id": component_id,
        "user_input": text,
        "component_state": {"candidates": [{"rank": 1}, {"rank": 2}]},
    }

    entry = component_expert.component_entry_node(state)

    assert component_expert.route_from_component_entry({**state, **entry}) == expected_route
    assert entry["_unified_chat_query"] is (expected_route == "chat")
    assert entry["current_agent"] == (
        AgentNames.CHAT_EXPERT
        if expected_route == "chat"
        else AgentNames.COORDINATOR
    )


def test_non_compressor_plans_use_the_compressor_expert_format(monkeypatch):
    updates: list[tuple[str, str]] = []
    monkeypatch.setattr(
        component_expert,
        "_send_thinking",
        lambda message, kind: updates.append((message, kind)),
    )

    for component in ("performance", "turbine", "combustion"):
        component_expert._announce_component_plan(
            component,
            "design",
            "生成一个方案",
            {},
            task_plan=["design"],
            language="zh",
        )

    plans = [message for message, kind in updates if kind == "plan"]
    assert len(plans) == 3
    for component_name, message in zip(("总体", "涡轮", "燃烧室"), plans, strict=True):
        assert message.startswith("📋 **任务规划**")
        assert f"**{component_name} · 设计专家**" in message


def test_combustion_multistep_events_match_compressor_contract(monkeypatch):
    events: list[dict] = []

    def fake_tool_request(
        _component,
        action,
        _text,
        _target,
        _component_state,
        _state,
        *,
        language,
    ):
        assert language == "zh"
        if action == "design":
            return {
                "run_id": "r_0000000000000a01",
                "generated_count": 1,
                "geometry_id": "scheme_01",
                "design_params": {"scheme": 1},
                "candidates": [{"scheme_index": 1}],
            }
        assert action == "visualize"
        return {
            "run_id": "r_0000000000000a02",
            "geometry_id": "scheme_01",
            "visualization_path": "/api/artifacts/a_combustion_image",
            "visualization_json_path": "/api/artifacts/a_combustion_scene",
        }

    monkeypatch.setattr(component_expert, "_tool_request", fake_tool_request)
    with bind_task_result_callback(events.append), bind_agent_status_callback(events.append):
        result = component_expert.component_expert_node(
            {
                "component_id": "combustion",
                "user_input": "燃烧室生成1个方案并进行几何可视化",
                "component_state": {},
                "task_results": {},
                "performance_by_scheme": {},
            }
        )

    thinking = [event for event in events if event["stage"] == "thinking"]
    assert [event["thinking_type"] for event in thinking[:4]] == [
        "info",
        "info",
        "success",
        "plan",
    ]
    assert "正在分析您的意图" in thinking[0]["message"]
    assert "正在解析任务序列" in thinking[1]["message"]
    assert "识别到多任务序列" in thinking[2]["message"]
    assert "燃烧室 · 设计专家" in thinking[3]["message"]
    assert "燃烧室 · 可视化专家" in thinking[3]["message"]

    normalized = [event for event in events if event["stage"] == "task_plan_normalized"]
    assert normalized == [
        {
            "stage": "task_plan_normalized",
            "message": "任务计划已标准化",
            "task_count": 2,
            "task_ids": ["design", "visualize"],
            "source": "component_planner",
            "component_id": "combustion",
        }
    ]
    statuses = [event for event in events if event["stage"] == "agent_status"]
    assert [event["to_agent"] for event in statuses[::2]] == [
        AgentNames.DESIGN_EXPERT,
        AgentNames.VISUALIZATION_EXPERT,
    ]
    assert all(event["component_id"] == "combustion" for event in statuses)
    task_results = [event for event in events if event["stage"] == "task_result"]
    assert [event["task"] for event in task_results] == ["design", "visualize"]
    assert all(event["component_id"] == "combustion" for event in task_results)
    assert all(event.get("workspace_update") for event in task_results)
    assert task_results[0]["workspace_update"]["component_state"][
        "geometry_id"
    ] == "scheme_01"
    assert result["current_agent"] == AgentNames.VISUALIZATION_EXPERT
    assert result["task_queue"] == ["design", "visualize"]
    assert "所有任务已完成" in result["final_result"]
    assert "完整几何已加载" in result["final_result"]


def test_unified_requirement_query_uses_one_chat_plan(monkeypatch):
    updates: list[tuple[str, str]] = []
    monkeypatch.setattr(
        component_expert,
        "_send_thinking",
        lambda message, kind: updates.append((message, kind)),
    )
    result = component_expert.unified_chat_expert_node(
        {
            "component_id": "compressor",
            "user_input": "总体给压气机的设计目标和边界条件是什么？",
            "language": "zh",
            "_component_requirement_query": True,
            "component_state": {
                "overall_design_requirements": {
                    "MassOut": 0.88,
                    "PressRatio": 4.65,
                    "IsEff2": 0.75,
                },
                "overall_simulation_boundaries": {
                    "inlet_total_temperature_k": 251.8,
                    "inlet_total_pressure_pa": 39960.0,
                    "outlet_static_pressure_pa": 166500.0,
                    "rotation_speed_rpm": 61000.0,
                },
            },
        }
    )

    assert result["current_agent"] == AgentNames.CHAT_EXPERT
    assert result["intent"] == "chat"
    assert result["task_queue"] == ["chat"]
    assert "流量：0.88 kg/s" in result["final_result"]
    plan_updates = [message for message, kind in updates if kind == "plan"]
    assert len(plan_updates) == 1
    assert "统一聊天查询" in plan_updates[0]


def test_turbine_multi_candidate_report_exposes_every_saved_prediction():
    candidates = [
        {
            "scheme_index": index,
            "params_66d": [float(index)] * 66,
            "performance": {
                "mass_flow": 0.87 + index / 1000,
                "expansion_ratio": 2.0 + index / 100,
                "efficiency": 0.85 + index / 1000,
            },
        }
        for index in (1, 2, 3)
    ]
    component_state = {
        "selected_scheme_index": 1,
        "params_66d": candidates[0]["params_66d"],
        "predicted_performance": candidates[0]["performance"],
        "target": {
            "mass_flow_kg_s": 0.88,
            "expansion_ratio": 2.1,
            "isentropic_efficiency": 0.86,
        },
        "candidates": candidates,
    }

    report = component_expert._turbine_existing_report(
        "这3个涡轮方案中哪个最接近目标？", component_state
    )
    message = component_expert._turbine_summary_message("report", report)

    assert report["include_candidates"] is True
    assert "方案1：" in message
    assert "方案2：" in message
    assert "方案3：" in message
    assert "按目标综合误差" in message
    assert message.count("相对目标误差") == 3
    assert "个百分点" in message


def test_turbine_final_performance_query_uses_restored_cfd_and_compares_target(
    monkeypatch,
):
    query = "涡轮最终性能 与设计目标相比如何，误差是多少"
    component_state = {
        "selected_scheme_index": 1,
        "params_66d": [0.0] * 66,
        "simulation_run_id": "r_6a21ca7068e8349a",
        "overall_design_requirements": {
            "mass_flow_kg_s": 0.88102124267054,
            "expansion_ratio": 2.0777351010029235,
            "isentropic_efficiency": 0.8806,
        },
        "target": {
            "mass_flow_kg_s": 0.88102124267054,
            "expansion_ratio": 2.0777351010029235,
            "isentropic_efficiency": 0.8806,
        },
        # Restored completed turbine runs keep the raw CFX fields here.
        "performance": {
            "massflow": 0.8531,
            "ExpRatio": 2.012,
            "isEff": 0.8714,
        },
    }

    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    entry = component_expert.component_entry_node(
        {
            "component_id": "turbine",
            "workspace_component_id": "turbine",
            "user_input": query,
            "component_state": component_state,
        }
    )
    assert entry["component_id"] == "turbine"
    assert entry["_component_requirement_query"] is False
    assert entry["_unified_chat_query"] is True
    report = component_expert._turbine_existing_report(query, component_state)
    message = component_expert._turbine_summary_message("report", report)

    assert report["cfd_performance"] == component_state["performance"]
    assert report["include_target_comparison"] is True
    assert "CFD实际性能：" in message
    assert "流量：0.8531" in message
    assert "总压膨胀比：2.012" in message
    assert "等熵效率：87.1400%" in message
    assert "流量：-0.0279212 kg/s；相对误差 3.1692%" in message
    assert "总压膨胀比：-0.0657351；相对误差 3.1638%" in message
    assert "等熵效率：-0.9200 个百分点；相对误差 1.0447%" in message
    assert "计划采用的求解输入" not in message


def test_turbine_table_query_reads_saved_candidates_without_redesign(monkeypatch):
    candidates = [_turbine_candidate(1), _turbine_candidate(2)]
    component_state = {
        "selected_scheme_index": 1,
        "params_66d": candidates[0]["params_66d"],
        "predicted_performance": candidates[0]["performance"],
        "target": {
            "mass_flow_kg_s": 0.88,
            "expansion_ratio": 2.1,
            "isentropic_efficiency": 0.86,
        },
        "candidates": candidates,
    }
    monkeypatch.setattr(
        component_expert,
        "_invoke",
        lambda *_args, **_kwargs: pytest.fail("只读查询不得调用工程工具"),
    )
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)

    query = "表格形式列出各个设计及预测性能"
    assert component_expert._turbine_task_plan(query) == ["report"]
    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": query,
            "component_state": component_state,
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result["task_queue"] == ["evaluate"]
    assert "| 方案 | 流量 (kg/s) | 总压膨胀比 | 等熵效率 |" in result["final_result"]
    assert "| 1 |" in result["final_result"]
    assert "| 2 |" in result["final_result"]


def test_turbine_geometry_handler_allocates_run_for_requested_scheme():
    source = Path("src/engine_agent/engineering/turbine/application/geometry.py").read_text(
        encoding="utf-8"
    )

    assert "scheme_index=payload.scheme_index" in source


def test_overall_concept_query_recognizes_sfc_next_to_chinese_text():
    answer = component_expert._chat_message(
        "performance",
        "总体的SFC是什么意思？不要重新计算",
        {"selected_scheme_index": 1},
        "zh",
    )

    assert "单位推力燃油消耗率" in answer
    assert "kg/(h·N)" in answer


def test_overall_multi_component_requirement_query_reuses_selected_scheme():
    answer = component_expert._chat_message(
        "performance",
        "压气机和涡轮的设计需求及进出口条件分别是什么？不要重新设计",
        {
            "selected_scheme_index": 2,
            "target_bridge": {
                "compressor": {
                    "MassOut": 0.88,
                    "PressRatio": 4.68,
                    "IsEff2": 0.755,
                },
                "turbine": {
                    "mass_flow_kg_s": 0.86,
                    "expansion_ratio": 2.07,
                    "isentropic_efficiency": 0.874,
                },
                "combustion": {
                    "efficiency_target": 0.99,
                    "pressure_loss_target_pct": 4.0,
                },
                "component_interfaces": {
                    "compressor": {
                        "inlet": {"total_pressure_pa": 36795.0},
                        "outlet": {"total_pressure_pa": 172200.0},
                    },
                    "turbine": {
                        "inlet": {"total_temperature_k": 1200.0},
                        "outlet": {"total_temperature_k": 980.0},
                    },
                },
            },
        },
        "zh",
    )

    assert "复用当前总体方案2" in answer
    assert "未重新设计" in answer
    assert "压气机设计目标" in answer
    assert "涡轮设计目标" in answer
    assert "燃烧室设计目标" not in answer
    assert "仿真边界条件" in answer
    assert "进口总压：36795 Pa" in answer
    assert "出口静压：当前总体方案未提供" in answer
    assert "总体循环入口" not in answer


def test_component_requirement_query_is_read_only_and_uses_overall_interface(
    monkeypatch,
):
    updates: list[tuple[str, str]] = []
    monkeypatch.setattr(
        component_expert,
        "_send_thinking",
        lambda message, kind: updates.append((message, kind)),
    )
    state = {
        "component_id": "compressor",
        "user_input": "压气机的设计需求和进出口条件是什么？不要重新设计",
        "language": "zh",
        "component_state": {
            "overall_design_requirements": {
                "MassOut": 0.8798,
                "PressRatio": 4.6827,
                "IsEff2": 0.7547,
            },
            "overall_interface_conditions": {
                "rotation_speed_rpm": 61000.0,
                "inlet": {
                    "mass_flow_kg_s": 0.8972,
                    "total_temperature_k": 251.8,
                    "total_pressure_pa": 36795.0,
                },
                "outlet": {
                    "mass_flow_kg_s": 0.8490,
                    "total_temperature_k": 355.7,
                    "total_pressure_pa": 115720.0,
                    "static_pressure_pa": 110000.0,
                },
            },
            "overall_requirement_source": {
                "overall_scheme_index": 1,
                "overall_run_id": "r_0000000000000401",
            },
        },
    }

    entry = component_expert.component_entry_node(state)
    result = component_expert.component_requirement_node(state)

    assert entry["_component_requirement_query"] is True
    assert entry["_unified_chat_query"] is True
    assert component_expert.route_from_component_entry({**state, **entry}) == "chat"
    assert result["intent"] == "chat"
    assert result["task_queue"] == ["read_overall_requirements"]
    assert "未重新设计" in result["final_result"]
    assert "进口总温：251.8 K" in result["final_result"]
    assert "进口总压：36795 Pa" in result["final_result"]
    assert "出口静压：110000 Pa" in result["final_result"]
    assert "转速：61000 rpm" in result["final_result"]
    assert "出口总压" not in result["final_result"]
    assert "流量 0.8972 kg/s" not in result["final_result"]
    assert updates[-1][1] == "plan"

    followup_state = {
        **state,
        "user_input": "它的出口条件呢？",
    }
    followup_entry = component_expert.component_entry_node(followup_state)
    assert followup_entry["_component_requirement_query"] is True
    assert followup_entry["_unified_chat_query"] is True
    assert (
        component_expert.route_from_component_entry(
            {**followup_state, **followup_entry}
        )
        == "chat"
    )


def test_combustion_requirement_query_separates_boundaries_from_solver_controls(
    monkeypatch,
):
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_requirement_node(
        {
            "component_id": "combustion",
            "user_input": "燃烧室的设计目标、仿真边界和运行设置是什么？",
            "language": "zh",
            "component_state": {
                "overall_design_requirements": {
                    "efficiency_target": 0.99,
                    "pressure_loss_target_pct": 4.0,
                    "temperature_rise_target_k": 900.0,
                    "air_mass_flow_kg_s": 0.88,
                },
                "overall_simulation_boundaries": {
                    "air_mass_flow_kg_s": 0.17,
                    "fuel_mass_flow_kg_s": 0.0032,
                    "operating_pressure_pa": 183559.0,
                    "fuel_temperature_k": 700.0,
                    "air_temperature_k": 424.0,
                    "fuel_lower_heating_value_j_kg": 43_080_000.0,
                },
                "overall_simulation_controls": {"iterations": 100, "cores": 30},
                "overall_simulation_boundary_source": (
                    "fixed_component_design_point_with_overall_fuel_lhv"
                ),
            },
        }
    )

    answer = result["final_result"]
    assert "燃烧效率：99.0000%" in answer
    assert "1/5扇区空气质量流量：0.17 kg/s" in answer
    assert "1/5扇区燃料质量流量：0.0032 kg/s" in answer
    assert "操作压力：183559 Pa" in answer
    assert "最大迭代轮数" not in answer
    assert "并行核数：30" in answer
    assert "燃料低热值继承总体方案" in answer


def test_overall_integrated_intent_runs_components_in_order_without_characteristic(
    monkeypatch,
):
    calls: list[tuple[str, str, dict[str, object]]] = []
    presentation_events: list[dict[str, object]] = []
    agent_events: list[dict[str, object]] = []
    run_ids = iter(f"r_{index:016x}" for index in range(1, 80))
    best = _accepted_overall_best_design()
    best["component_interfaces"] = {
        "compressor": {
            "source": "overall_thermodynamic_design_point",
            "rotation_speed_rpm": 61000.0,
            "inlet": {
                "total_temperature_k": 251.8,
                "total_pressure_pa": 36795.0,
            },
            "outlet": {"static_pressure_pa": 182500.0},
        },
        "turbine": {
            "source": "overall_thermodynamic_design_point",
            "rotation_speed_rpm": 61000.0,
            "inlet": {
                "total_temperature_k": 1461.8,
                "total_pressure_pa": 630000.0,
            },
            "outlet": {"static_pressure_pa": 390000.0},
        },
    }

    def fake_invoke(component, tool, payload, _state):
        calls.append((component, tool, dict(payload)))
        run_id = next(run_ids)
        if tool == "overall_design_tool":
            return {
                "run_id": run_id,
                "best_design": best,
                "visualization_path": "/api/artifacts/a_overall_image",
            }
        if tool == "blade_design_tool":
            return {
                "run_id": run_id,
                "task_id": "task_integrated",
                "designs": [
                    {
                        "params_22d": [0.5] * 22,
                        "predicted_performance": {
                            "MassOut": 0.8798,
                            "PressRatio": 4.6827,
                            "IsEff2": 0.7547,
                        },
                    }
                ],
            }
        if tool == "blade_performance_evaluation_tool":
            return {
                "run_id": run_id,
                "predicted_performance": {
                    "MassOut": 0.8798,
                    "PressRatio": 4.6827,
                    "IsEff2": 0.7547,
                },
            }
        if tool == "blade_visualization_tool":
            return {
                "run_id": run_id,
                "image_path": "/api/artifacts/a_0000000000000101",
                "json_path": "/api/artifacts/a_0000000000000102",
            }
        if tool == "cfd_simulation_tool":
            return {
                "run_id": run_id,
                "results_usable": True,
                "results": {
                    "post": {
                        "performance": {
                            "MassOut": 0.88,
                            "PressRatio": 4.68,
                            "IsEff2": 0.75,
                        }
                    }
                },
            }
        if tool == "combustion_design_tool":
            return {
                "run_id": run_id,
                "geometry_id": "scheme_02",
                "candidate_count": 3,
            }
        if tool == "combustion_visualization_tool":
            return {
                "run_id": run_id,
                "visualization_path": "/api/artifacts/a_0000000000000201",
                "visualization_json_path": "/api/artifacts/a_0000000000000202",
            }
        if tool == "turbine_design_tool":
            return {
                "run_id": run_id,
                "params_66d": [0.5] * 66,
                "candidate_count": 3,
            }
        if tool == "turbine_performance_evaluation_tool":
            return {
                "run_id": run_id,
                "performance": {
                    "mass_flow": 0.863,
                    "expansion_ratio": 2.073,
                    "efficiency": 0.874,
                },
            }
        if tool == "turbine_visualization_tool":
            return {
                "run_id": run_id,
                "visualization_path": "/api/artifacts/a_0000000000000301",
                "visualization_json_path": "/api/artifacts/a_0000000000000302",
            }
        if tool == "turbine_simulation_tool":
            return {
                "run_id": run_id,
                "results_usable": True,
                "performance": {
                    "mass_flow": 0.863,
                    "expansion_ratio": 2.073,
                    "efficiency": 0.874,
                },
            }
        if tool == "characteristic_line_tool":
            return {
                "run_id": run_id,
                "characteristic_executed": True,
                "source_kind": "reference_map",
                "solver_executed": False,
                "eligible_for_acceptance": False,
                "results_usable": True,
                "source_map": "CompMap_WP100",
                "rotation_speed_rpm": 61000.0,
                "characteristic_points": [
                    {
                        "point_index": index,
                        "corrected_mass_flow_kg_s": 1.9 + index / 100.0,
                        "pressure_ratio": 3.0 + index / 10.0,
                        "isentropic_efficiency": 0.75,
                    }
                    for index in range(1, 23)
                ],
                "image_path": "/api/artifacts/a_compressor_characteristic",
            }
        if tool == "turbine_characteristic_line_tool":
            return {
                "run_id": run_id,
                "characteristic_executed": True,
                "source_kind": "reference_map",
                "solver_executed": False,
                "eligible_for_acceptance": False,
                "results_usable": True,
                "source_map": "TurbMap_WP100",
                "rotation_speed_rpm": 61000.0,
                "characteristic_points": [
                    {
                        "point_index": index,
                        "corrected_mass_flow_kg_s": 0.7 + index / 100.0,
                        "expansion_ratio": 1.0 + index / 10.0,
                        "isentropic_efficiency": 0.84,
                    }
                    for index in range(1, 23)
                ],
                "image_path": "/api/artifacts/a_turbine_characteristic",
            }
        if tool == "overall_weak_coupling_tool":
            return {
                "run_id": run_id,
                "weak_coupling_executed": True,
                "results_usable": True,
                "condition": {
                    "altitude_m": 10000.0,
                    "mach": 0.8,
                    "shaft_speed_rpm": 61000.0,
                },
                "compressor_inlet_mass_flow_kg_s": 0.8811054,
                "performance": {
                    "ExpanRatio_Turb": 2.12852,
                    "Actual_Thrust": 414.5061,
                    "SFC": 0.1358735,
                    "Thrust_Specific": 470.4387,
                },
                "error_total": 1.04e-5,
            }
        if tool == "combustion_simulation_tool":
            return {
                "run_id": run_id,
                "results_usable": True,
                "performance": {"pressure_loss_pct": 4.2},
            }
        if tool == "overall_visualization_tool":
            return {
                "run_id": run_id,
                "visualization_path": "/api/artifacts/a_0000000000000401",
                "visualization_json_path": "/api/artifacts/a_0000000000000402",
            }
        if tool == "overall_pipeline_summary_tool":
            return {
                "run_id": run_id,
                "summary": dict(payload),
                "summary_path": "/api/artifacts/a_whole_engine_summary",
                "design_report_path": "/api/artifacts/a_whole_engine_report",
                "visualization_path": "/api/artifacts/a_engine_image",
            }
        return {"run_id": run_id}

    def fake_operation(component, operation, *args):
        if (component, operation) == ("performance", "derive_component_targets"):
            return derive_component_targets(args[0])
        if (component, operation) == ("compressor", "resolve_design_version_csv"):
            return Path("C:/managed/design.csv")
        raise AssertionError(f"unexpected operation: {component}/{operation}")

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "invoke_component_operation", fake_operation)
    with bind_task_result_callback(
        presentation_events.append
    ), bind_agent_status_callback(agent_events.append):
        result = component_expert.component_expert_node(
            {
                "component_id": "performance",
                "execution_id": "agent_integrated_contract",
                "user_input": (
                    "请从总体开始设计一台航空发动机：飞行高度10000 m、马赫数0.8、"
                    "燃料RP3、目标推力425.982 N、压气机进口实际流量0.88 kg/s。"
                    "生成3个总体方案并自动选择"
                    "最优方案，然后根据总体结果依次完成压气机、燃烧室和涡轮的多方案设计、"
                    "最佳方案几何造型、10轮设计点仿真和后处理，最后生成整机三维可视化，"
                    "并汇总各部件的设计目标、设计参数和实际性能。使用30个核，不做特性线"
                    "和结构强度。请先规划完整任务，再连续执行。"
                ),
                "component_state": {},
                "task_results": {},
            }
        )

    tool_names = [tool for _component, tool, _payload in calls]
    assert tool_names == [
        "overall_design_tool",
        "blade_design_tool",
        "blade_performance_evaluation_tool",
        "blade_visualization_tool",
        "cfd_simulation_tool",
        "combustion_design_tool",
        "combustion_visualization_tool",
        "combustion_simulation_tool",
        "turbine_design_tool",
        "turbine_performance_evaluation_tool",
        "turbine_visualization_tool",
        "turbine_simulation_tool",
        "overall_visualization_tool",
        "overall_pipeline_summary_tool",
    ]
    assert not any("characteristic" in name for name in tool_names)
    stage_results = [
        event for event in presentation_events if event.get("stage") == "task_result"
    ]
    assert len(stage_results) == 14
    assert [event["component_id"] for event in stage_results] == [
        "performance",
        "compressor",
        "compressor",
        "compressor",
        "compressor",
        "combustion",
        "combustion",
        "combustion",
        "turbine",
        "turbine",
        "turbine",
        "turbine",
        "performance",
        "performance",
    ]
    assert all(event.get("workspace_update") for event in stage_results)
    assert stage_results[3]["image_path"] == "/api/artifacts/a_0000000000000101"
    routed_components = {
        event.get("component_id")
        for event in agent_events
        if event.get("stage") == "agent_status"
    }
    assert routed_components == {"performance", "compressor", "combustion", "turbine"}
    assert not any(
        event.get("component_id") == "performance"
        and event.get("action") == "分派仿真任务"
        for event in agent_events
    )
    assert set(result["component_workspaces"]) == {
        "performance",
        "compressor",
        "combustion",
        "turbine",
    }
    compressor_workspace = result["component_workspaces"]["compressor"][
        "component_state"
    ]
    assert compressor_workspace["visualization_path"] == (
        "/api/artifacts/a_0000000000000101"
    )
    assert compressor_workspace["cfd_performance"]["MassOut"] == pytest.approx(0.88)
    assert len(result["_component_intermediate_results"]) == 14
    assert any(
        "流量" in item["result"]
        for item in result["_component_intermediate_results"]
        if item["component_id"] == "compressor"
        and item["component_action"] == "simulate"
    )
    compressor_design_payload = next(
        payload for _, tool, payload in calls if tool == "blade_design_tool"
    )
    turbine_payload = next(payload for _, tool, payload in calls if tool == "turbine_simulation_tool")
    compressor_cfd_payload = next(
        payload for _, tool, payload in calls if tool == "cfd_simulation_tool"
    )
    combustion_design_payload = next(
        payload for _, tool, payload in calls if tool == "combustion_design_tool"
    )
    turbine_design_payload = next(
        payload for _, tool, payload in calls if tool == "turbine_design_tool"
    )
    combustion_payload = next(
        payload for _, tool, payload in calls if tool == "combustion_simulation_tool"
    )
    assert compressor_design_payload["design_task_id"].startswith(
        "task_19700101_000000_design_1_"
    )
    assert compressor_design_payload["top_k"] == 3
    assert compressor_design_payload["batch_size"] == 200
    assert compressor_design_payload["timesteps"] == 200
    assert compressor_cfd_payload["partition"] == 30
    assert compressor_cfd_payload["max_iterations"] == 10
    assert compressor_cfd_payload["outlet_pressure"] == pytest.approx(
        182500.0 / 101325.0
    )
    assert compressor_cfd_payload["target_mass_flow"] == pytest.approx(0.88)
    assert compressor_cfd_payload["target_pressure_ratio"] == pytest.approx(4.68)
    assert compressor_cfd_payload["target_efficiency"] == pytest.approx(0.75)
    assert turbine_payload["cores"] == 30
    assert turbine_payload["maximum_iterations"] == 10
    assert turbine_payload["inlet_total_temperature_k"] == pytest.approx(1461.8)
    assert turbine_payload["inlet_total_pressure_pa"] == pytest.approx(630000.0)
    assert turbine_payload["outlet_static_pressure_pa"] == pytest.approx(390000.0)
    assert turbine_payload["rotation_speed_rpm"] == pytest.approx(61000.0)
    assert combustion_design_payload["candidate_count"] == 3
    assert turbine_design_payload["candidate_count"] == 3
    assert turbine_design_payload["batch_size"] == 200
    assert turbine_design_payload["sampling_steps"] == 200
    assert combustion_payload["cores"] == 30
    assert combustion_payload["iterations"] == 10
    assert combustion_payload["air_mass_flow_kg_s"] == pytest.approx(0.176)
    pipeline = result["component_state"]["whole_engine_pipeline"]
    assert pipeline["pipeline_status"] == "success"
    assert pipeline["component_statuses"] == {
        "compressor": "success",
        "turbine": "success",
        "combustion": "success",
    }
    assert pipeline["characteristic_executed"] is False
    assert pipeline["solver_policy"]["overall_candidate_count"] == 3
    assert pipeline["solver_policy"]["component_candidate_count"] == 3
    assert pipeline["solver_policy"]["structural_enabled"] is False
    assert "compressor.structural" not in pipeline["stage_order"]
    assert "turbine.structural" not in pipeline["stage_order"]
    assert pipeline["stages"]["overall.visualization"]["status"] == "success"
    assert "每项最多" not in result["final_result"]
    assert "求解配置：30 核" in result["final_result"]
    assert "完整 Markdown 设计报告" in result["final_result"]
    summary_payload = next(
        payload for _, tool, payload in calls if tool == "overall_pipeline_summary_tool"
    )
    report = _build_whole_engine_design_report(
        OverallPipelineSummaryInput.model_validate(summary_payload),
        summary_run_id="r_0000000000000099",
    )
    assert "# 航空发动机目标驱动生成式设计报告" in report
    assert "总体 → 压气机 → 燃烧室 → 涡轮 → 整机装配 → 设计报告" in report
    assert "## 5. 总体到部件的设计需求与仿真边界" in report
    assert "## 9. 整机三维装配与汇总产物" in report
    assert "parameter_66" in report

    calls.clear()
    characteristic_state = {
        "component_id": "performance",
        "execution_id": "agent_integrated_characteristic_contract",
        "task_results": {},
    }
    characteristic_result = component_expert._run_whole_engine_pipeline(
        {
            "altitude_m": 10000.0,
            "mach": 0.8,
            "fuel_type": "RP3",
            "target_thrust_n": 425.982,
            "compressor_inlet_actual_mass_flow_kg_s": 0.88,
        },
        {},
        characteristic_state,
        request_text=(
            "Run an end-to-end whole engine design for compressor, combustor and turbine, "
            "calculate the 100% characteristic map, then weak coupling, final whole-engine "
            "visualization and report, using 30 cores and 10 iterations."
        ),
    )
    characteristic_tools = [tool for _component, tool, _payload in calls]
    assert characteristic_tools.index("cfd_simulation_tool") < characteristic_tools.index(
        "characteristic_line_tool"
    )
    assert characteristic_tools.index(
        "turbine_simulation_tool"
    ) < characteristic_tools.index(
        "turbine_characteristic_line_tool"
    ) < characteristic_tools.index(
        "overall_weak_coupling_tool"
    ) < characteristic_tools.index("overall_visualization_tool")
    characteristic_payload = next(
        payload for _, tool, payload in calls if tool == "characteristic_line_tool"
    )
    turbine_characteristic_payload = next(
        payload
        for _, tool, payload in calls
        if tool == "turbine_characteristic_line_tool"
    )
    assert characteristic_payload["reference_map_only"] is True
    assert turbine_characteristic_payload["reference_map_only"] is True
    assert characteristic_result["characteristic_executed"] is True
    assert characteristic_result["weak_coupling_executed"] is True
    assert characteristic_result["pipeline_status"] == "success"
    assert len(
        characteristic_result["characteristic_results"]["compressor"][
            "characteristic_points"
        ]
    ) == 22
    assert len(
        characteristic_result["characteristic_results"]["turbine"][
            "characteristic_points"
        ]
    ) == 22
    assert characteristic_result["weak_coupling"]["performance"][
        "Actual_Thrust"
    ] == pytest.approx(414.5061)
    assert characteristic_state["component_workspaces"]["compressor"][
        "characteristic_plot_path"
    ] == "/api/artifacts/a_compressor_characteristic"
    assert characteristic_state["component_workspaces"]["turbine"][
        "characteristic_plot_path"
    ] == "/api/artifacts/a_turbine_characteristic"
    characteristic_summary_payload = next(
        payload
        for _, tool, payload in calls
        if tool == "overall_pipeline_summary_tool"
    )
    characteristic_report = _build_whole_engine_design_report(
        OverallPipelineSummaryInput.model_validate(characteristic_summary_payload),
        summary_run_id="r_0000000000000098",
    )
    assert "已整理参考特性图" in characteristic_report
    assert "WP100" in characteristic_report
    assert "不作为本次 CFD 验收证据" in characteristic_report

    calls.clear()
    structural_result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "execution_id": "agent_integrated_structural_contract",
            "user_input": (
                "从总体出发串联压气机、燃烧室和涡轮全流程，并在涡轮气动设计与"
                "设计点CFD完成后进行结构强度分析"
            ),
            "component_state": {},
            "task_results": {},
        }
    )
    structural_tool_names = [tool for _component, tool, _payload in calls]
    assert structural_tool_names.index("turbine_design_tool") < structural_tool_names.index(
        "turbine_performance_evaluation_tool"
    ) < structural_tool_names.index("turbine_simulation_tool") < structural_tool_names.index(
        "turbine_structural_simulation_tool"
    )
    structural_turbine_payload = next(
        payload for _, tool, payload in calls if tool == "turbine_simulation_tool"
    )
    assert structural_turbine_payload["params_66d"] == [0.5] * 66
    structural_payload = next(
        payload
        for _, tool, payload in calls
        if tool == "turbine_structural_simulation_tool"
    )
    assert structural_payload["run_id"].startswith("r_")
    assert structural_result["component_state"]["whole_engine_pipeline"][
        "solver_policy"
    ]["structural_enabled"] is True
    structural_compressor_workspace = structural_result["component_workspaces"][
        "compressor"
    ]["component_state"]
    assert structural_compressor_workspace["simulation_run_id"]
    assert structural_compressor_workspace["structural_run_id"]
    assert structural_compressor_workspace["simulation_run_id"] != (
        structural_compressor_workspace["structural_run_id"]
    )


def _overall_candidate(candidate_id: int, rank: int, thrust: float) -> dict[str, object]:
    return {
        "candidate_id": candidate_id,
        "rank": rank,
        "selected": True,
        "design_status": "success",
        "design_converged": True,
        "target": {
            "FlightInFlow_alt": 10000.0,
            "FlightInFlow_ma": 0.8,
            "Burner_fhv": 43080.0,
            "Thrust": 425.982,
        },
        "design_params": {"Compressor_pr": 4.0 + rank},
        "performance": {
            "Actual_Thrust": thrust,
            "SFC": 0.2 + rank / 100.0,
            "Thrust_Specific": 490.0 - rank,
            "ExpanRatio_Turb": 1.5 + rank / 10.0,
        },
        "thrust_error_relative": abs(thrust - 425.982) / 425.982,
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("生成5个总体方案", 5),
        ("给我十二个整机设计方案", 12),
        ("generate 7 overall schemes", 7),
        ("这个方案的实际性能是多少", None),
    ],
)
def test_overall_candidate_count_is_extracted_only_from_scheme_quantity(text, expected):
    assert component_expert._requested_overall_candidate_count(text) == expected


def test_overall_five_condition_prototype_defaults_and_parsing():
    assert CONDITION_NAMES == (
        "FlightInFlow_alt",
        "FlightInFlow_ma",
        "Burner_fhv",
        "Thrust",
        "Compressor_mfr_in",
    )
    assert GENERATED_DESIGN_NAMES == (
        "Intake_mfr_cor_in",
        "Intake_tprc",
        "Compressor_pr",
        "Compressor_eff",
        "Compressor_bleed_ratio",
        "Burner_tt_ex",
        "Burner_eff",
        "Burner_tprc",
        "Turbine_eff",
        "Nozzle_tprc",
        "Shaft_eff",
    )
    payload = OverallDesignInput()
    assert payload.model_dump() == {
        "altitude_m": 10000.0,
        "mach": 0.8,
        "fuel_type": "RP3",
        "target_thrust_n": 413.10980797848873,
        "compressor_inlet_actual_mass_flow_kg_s": 0.88,
        "candidate_count": 10,
        "top_k": 5,
        "batch_size": 200,
        "sampling_steps": 200,
        "seed": 20260830,
        "device": None,
    }
    updates = component_expert._overall_target_updates(
        "高度10000m、马赫0.8、燃料RP3、推力413.10980797848873N、"
        "压气机进口实际流量0.88kg/s"
    )
    assert updates["fuel_type"] == "RP3"
    numeric_updates = {
        key: value for key, value in updates.items() if key != "fuel_type"
    }
    assert numeric_updates == pytest.approx(
        {
            "altitude_m": 10000.0,
            "mach": 0.8,
            "target_thrust_n": 413.10980797848873,
            "compressor_inlet_actual_mass_flow_kg_s": 0.88,
        }
    )
    assert (
        component_expert.resolve_component_intent(
            "请从总体生成1个方案：高度10000m、马赫0.8、燃料RP3、"
            "目标推力425.982N、压气机进口实际流量0.88kg/s",
            workspace_component_id="compressor",
            previous_component_id="compressor",
        )
        == "performance"
    )


def test_all_generative_components_default_to_200_samples_and_steps():
    compressor = BladeDesignInput(IsEff2=0.75, MassOut=0.86, PressRatio=4.67)
    turbine = TurbineDesignInput()

    assert compressor.batch_size == 200
    assert compressor.timesteps == 200
    assert turbine.batch_size == 200
    assert turbine.sampling_steps == 200


def test_generate_whole_engine_geometry_routes_to_interactive_visualization():
    text = "帮我生成整机几何"

    assert component_expert._detect_overall_action(text, {}) == "visualize"
    plan = component_expert._overall_plan_message("visualize", "zh", {})
    assert "压气机、燃烧室和涡轮几何" in plan
    assert "装配整机三维场景" in plan


def test_overall_ranking_uses_two_target_error_sum_then_sfc(tmp_path):
    fields = [
        "candidate_id",
        "design_status",
        "design_converged",
        "thrust_error_relative",
        "compressor_mfr_in_error_relative",
        "burner_tt_ex_within_training_bounds",
        "SFC",
    ]
    write_csv_rows(
        tmp_path / "design_summary.csv",
        fields,
        [
            {
                "candidate_id": 1,
                "design_status": "success",
                "design_converged": "true",
                "thrust_error_relative": 0.01,
                "compressor_mfr_in_error_relative": 0.02,
                "burner_tt_ex_within_training_bounds": "true",
                "SFC": 0.14,
            },
            {
                "candidate_id": 2,
                "design_status": "success",
                "design_converged": "true",
                "thrust_error_relative": 0.015,
                "compressor_mfr_in_error_relative": 0.015,
                "burner_tt_ex_within_training_bounds": "true",
                "SFC": 0.13,
            },
            {
                "candidate_id": 3,
                "design_status": "success",
                "design_converged": "true",
                "thrust_error_relative": 0.02,
                "compressor_mfr_in_error_relative": 0.02,
                "burner_tt_ex_within_training_bounds": "true",
                "SFC": 0.10,
            },
        ],
    )

    output = sort_schemes(tmp_path, top_k=2)
    _, rows = read_csv_rows(output)

    assert [int(row["candidate_id"]) for row in rows] == [2, 1, 3]
    assert float(rows[0]["two_target_relative_error_sum"]) == pytest.approx(0.03)
    assert float(rows[1]["two_target_relative_error_sum"]) == pytest.approx(0.03)
    assert rows[0]["selected_for_offdesign"] == "true"
    assert rows[1]["selected_for_offdesign"] == "true"


def test_overall_common_units_scheme_lists_and_contextual_target_update():
    updates = component_expert._overall_target_updates(
        "高度10km，马赫数0.8，热值43.08MJ/kg，目标推力0.425982kN"
    )
    assert updates["fuel_type"] == "RP3"
    numeric_updates = {
        key: value for key, value in updates.items() if key != "fuel_type"
    }
    assert numeric_updates == pytest.approx(
        {
            "altitude_m": 10000.0,
            "mach": 0.8,
            "target_thrust_n": 425.982,
        }
    )
    assert component_expert._requested_overall_candidate_count(
        "生成2个不同的总体方案"
    ) == 2
    assert component_expert._requested_overall_scheme_indices("比较方案1和2") == [1, 2]
    previous = {
        "target": dict(component_expert._OVERALL_DEFAULT_TARGET),
        "last_target_field": "target_thrust_n",
    }
    assert component_expert._updated_target(
        "performance", "改为450", previous
    )["target_thrust_n"] == pytest.approx(450.0)
    assert component_expert._detect_overall_action(
        "评估当前，不要重新生成", previous
    ) == "report"


def test_overall_scheme_numbers_are_not_parsed_as_target_values(monkeypatch):
    text = "比较方案1和方案2的推力误差、压气机实际流量误差、双目标误差和与SFC，并解释总体排名"
    previous_target = dict(component_expert._OVERALL_DEFAULT_TARGET)
    candidate = {
        "candidate_id": 1,
        "rank": 1,
        "performance": {
            "Actual_Thrust": 413.2,
            "Compressor_mfr_in": 0.8805,
            "SFC": 0.135,
        },
        "thrust_error_relative": 0.0002,
        "compressor_mass_flow_error_relative": 0.0006,
        "ranking_score": 0.0008,
        "design_params": {"Compressor_pr": 4.65},
    }
    candidate_two = {
        **candidate,
        "candidate_id": 2,
        "rank": 2,
        "performance": {**candidate["performance"], "Actual_Thrust": 414.0},
        "thrust_error_relative": 0.002,
        "ranking_score": 0.0026,
    }
    calls: list[str] = []
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "_invoke",
        lambda _component, tool, _payload, _state: calls.append(tool) or {},
    )

    assert component_expert._overall_target_updates(text) == {}
    result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "user_input": text,
            "language": "zh",
            "component_state": {
                "target": previous_target,
                "candidates": [candidate, candidate_two],
                "selected_scheme_index": 1,
            },
        }
    )

    assert calls == []
    assert result["error_message"] is None
    assert result["performance_targets"]["target_thrust_n"] == pytest.approx(
        previous_target["target_thrust_n"]
    )
    assert "总体方案" in result["final_result"]
    assert "方案2" in result["final_result"]


def test_read_only_overall_query_recovers_legacy_corrupted_target():
    valid_target = dict(component_expert._OVERALL_DEFAULT_TARGET)
    saved_target = {
        "FlightInFlow_alt": valid_target["altitude_m"],
        "FlightInFlow_ma": valid_target["mach"],
        "Burner_fhv": 43080.0,
        "Thrust": valid_target["target_thrust_n"],
        "Compressor_mfr_in": valid_target[
            "compressor_inlet_actual_mass_flow_kg_s"
        ],
    }
    recovered = component_expert._updated_target(
        "performance",
        "比较方案1和方案2的推力误差",
        {
            "target": {**valid_target, "target_thrust_n": 2.0},
            "selected_scheme_index": 1,
            "candidates": [{"rank": 1, "target": saved_target}],
        },
    )

    assert recovered == valid_target


def test_read_only_overall_report_uses_recovered_target_in_same_turn(monkeypatch):
    valid_target = dict(component_expert._OVERALL_DEFAULT_TARGET)
    candidate = _overall_candidate(1, 1, valid_target["target_thrust_n"])
    candidate["target"] = {
        "FlightInFlow_alt": valid_target["altitude_m"],
        "FlightInFlow_ma": valid_target["mach"],
        "Burner_fhv": 43080.0,
        "Thrust": valid_target["target_thrust_n"],
        "Compressor_mfr_in": valid_target[
            "compressor_inlet_actual_mass_flow_kg_s"
        ],
    }
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "_invoke",
        lambda *_args, **_kwargs: pytest.fail("read-only report must not invoke tools"),
    )

    result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "user_input": "比较方案1的推力误差",
            "component_state": {
                "target": {**valid_target, "target_thrust_n": 1.0},
                "candidates": [candidate],
                "selected_scheme_index": 1,
            },
        }
    )

    assert result["performance_targets"]["target_thrust_n"] == pytest.approx(
        valid_target["target_thrust_n"]
    )
    assert "413.11 N" in result["final_result"]
    assert "目标 1 N" not in result["final_result"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("最优设计方案的详细设计参数怎么样的，按照部件列出", "report"),
        ("这个设计方案的实际性能是多少", "report"),
        ("它的性能呢", "report"),
        ("当前方案参数呢", "report"),
        ("现在有几个方案？", "report"),
        ("把所有方案列出来", "report"),
        ("比较设计方案1和方案2", "report"),
        ("方案1和2哪个更好", "report"),
        ("为什么最优设计方案排名第一", "report"),
        ("三个部件的设计目标和边界条件分别是什么", "report"),
        ("当前设计方案的边界条件是什么", "report"),
        ("展示最优设计方案的总体结构图", "visualize"),
        ("优化当前设计方案", "optimize"),
        ("仿真当前设计方案", "simulate"),
        ("生成10个总体设计方案", "design"),
        ("请重新设计一批方案", "design"),
        ("设计一个总体方案并列出设计参数", "design"),
    ],
)
def test_overall_design_noun_does_not_override_requested_action(text, expected):
    assert component_expert._detect_overall_action(text, {"candidates": [{}]}) == expected


def test_overall_design_parameters_are_grouped_by_engine_component():
    candidate = {
        "rank": 1,
        "design_params": {
            "Intake_mfr_cor_in": 2.0,
            "Intake_tprc": 0.99,
            "Compressor_pr": 4.6,
            "Compressor_eff": 0.75,
            "Compressor_bleed_ratio": 0.03,
            "Burner_tt_ex": 1115.0,
            "Burner_eff": 0.99,
            "Burner_tprc": 0.94,
            "Turbine_eff": 0.87,
            "Nozzle_tprc": 0.98,
            "Shaft_eff": 0.985,
            "Shaft_offtake_ratio": 0.0,
        },
    }

    lines = component_expert._overall_parameter_lines([candidate], "zh")
    rendered = "\n".join(lines)

    assert "方案1按部件划分的设计参数" in rendered
    for heading in ("进气道", "压气机", "燃烧室", "涡轮", "喷管", "轴系"):
        assert f"**{heading}**" in rendered
    assert rendered.count("`Compressor_pr`") == 1


def test_overall_ranking_explanation_uses_public_flow_error_and_percent_score():
    lines = component_expert._overall_ranking_explanation_lines(
        [
            {
                "rank": 1,
                "thrust_error_relative": 0.00064,
                "compressor_mass_flow_error_relative": 0.00153,
                "ranking_score": 0.00217,
                "performance": {"SFC": 0.1355},
            }
        ],
        "zh",
    )
    rendered = "\n".join(lines)

    assert "压气机实际流量偏差 0.153%" in rendered
    assert "双目标误差和 0.217%" in rendered


def test_overall_knowledge_query_has_distinct_non_engineering_plan():
    plan = component_expert._overall_plan_message(
        "chat",
        "总体的SFC是什么意思？",
        {},
        "zh",
    )
    assert plan is not None
    assert "总体知识问答" in plan
    assert "不创建工程运行" in plan


def test_compressor_saved_scheme_comparison_is_not_intercepted_as_overall_requirement():
    state = {
        "overall_design_requirements": {
            "MassOut": 0.88,
            "PressRatio": 4.64,
            "IsEff2": 0.75,
        },
        "design_params": {"designs": [{"rank": 1}]},
    }
    query = "哪个设计最接近我的设计目标 其设计参数还有预测性能 表格列出"

    assert component_expert._is_component_requirement_query(query, state) is False
    assert component_expert._is_component_requirement_query(
        "总体给压气机的设计目标和进出口条件是什么？", state
    ) is True
    plan = parse_task_sequence(query, None, state)
    assert plan["tasks"] == ["chat"]
    assert "不重新设计或评估" in plan["thinking"]


def test_compressor_b2b_request_has_postprocess_subtype_without_llm():
    plan = parse_task_sequence("提取方案1的50%叶高马赫数云图", None, {})

    assert plan["tasks"] == ["simulate"]
    assert plan["task_subtypes"] == {"simulate": "postprocess"}
    assert "不重新求解" in plan["thinking"]


def test_turbine_b2b_request_uses_existing_result_without_simulation_confirmation(
    monkeypatch,
):
    calls = []

    def fake_operation(component, operation, **payload):
        calls.append((component, operation, payload))
        return {
            "status": "success",
            "run_id": "r_0000000000000902",
            "source_run_id": payload["source_run_id"],
            "images": [
                {
                    "span": 0.5,
                    "label_zh": "马赫数",
                    "image_path": "/api/artifacts/a_0000000000000902",
                }
            ],
            "visualization_path": "/api/artifacts/a_0000000000000902",
            "solver_started": False,
        }

    monkeypatch.setattr(component_expert, "invoke_component_operation", fake_operation)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "提取50%叶高马赫数云图",
            "component_state": {"simulation_run_id": "r_0000000000000901"},
            "language": "zh",
        }
    )

    assert result.get("waiting_for_user") is not True
    assert result["intent"] == "simulate"
    assert result["component_state"]["solver_started"] is False
    assert result["component_state"]["simulation_run_id"] == "r_0000000000000901"
    assert calls[0][0:2] == ("turbine", "render_b2b_contour")
    assert calls[0][2]["source_run_id"] == "r_0000000000000901"
    assert calls[0][2]["variable_keys"] == ["mach"]
    assert result["_visualization_all_schemes"] == [
        {
            "span": 0.5,
            "label_zh": "马赫数",
            "image_path": "/api/artifacts/a_0000000000000902",
            "type": "b2b_contour",
            "display_target": "chat_only",
        }
    ]

    followup = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "workspace_component_id": "turbine",
            "previous_component_id": "turbine",
            "user_input": "再看90%叶高的静压云图",
            "component_state": result["component_state"],
            "language": "zh",
        }
    )

    assert followup.get("waiting_for_user") is not True
    assert calls[1][0:2] == ("turbine", "render_b2b_contour")
    assert calls[1][2]["source_run_id"] == "r_0000000000000901"
    assert calls[1][2]["variable_keys"] == ["static_pressure"]
    assert calls[1][2]["spans"] == [0.9]


def test_simulation_boundary_wording_is_a_unified_requirement_query():
    component_state = {
        "overall_design_requirements": {"efficiency_target": 0.99},
        "overall_simulation_boundaries": {"air_mass_flow_kg_s": 0.17},
    }

    assert component_expert._is_component_requirement_query(
        "燃烧室从总体继承了哪些目标和固定仿真边界？只查询，不要启动Fluent",
        component_state,
    ) is True


def test_overall_cross_component_target_and_simulation_boundary_query_expands_bridge():
    candidate = {
        **_accepted_overall_best_design(),
        "rank": 1,
        "thrust_error_relative": 0.0,
        "compressor_mass_flow_error_relative": 0.0,
        "ranking_score": 0.0,
    }
    bridge = derive_component_targets(candidate)
    text = "压气机、涡轮和燃烧室各自的设计目标与仿真边界分别是什么？"
    report = component_expert._overall_existing_report(
        text,
        {
            "target": dict(component_expert._OVERALL_DEFAULT_TARGET),
            "candidates": [candidate],
            "selected_scheme_index": 1,
            "target_bridge": bridge,
        },
    )
    rendered = "\n".join(
        component_expert._overall_candidate_summary_lines(report, language="zh")
    )

    assert report["include_requirements"] is True
    assert "压气机设计目标" in rendered
    assert "涡轮设计目标" in rendered
    assert "燃烧室设计目标" in rendered
    assert "仿真边界条件" in rendered


def test_deepseek_interpretation_is_appended_without_rewriting_fact_table(monkeypatch):
    fact_table = "| 方案 | 推力 |\n|---|---:|\n| 方案1 | 413.373 |"
    calls: list[str] = []
    monkeypatch.setattr(shared_chat, "create_llm", lambda **_kwargs: object())
    monkeypatch.setattr(
        shared_chat,
        "track_llm_call",
        lambda _llm, messages, **_kwargs: (
            calls.append(messages[0].content)
            or type("Response", (), {"content": "- 方案1的双目标误差更低，因此排名第一。"})()
        ),
    )
    monkeypatch.setattr(
        shared_chat,
        "_guard_execution_claim",
        lambda text, _state, _memory: text,
    )
    monkeypatch.setattr(shared_chat, "get_memory", lambda: object())

    answer = shared_chat.organize_structured_chat_answer(
        "为什么方案1排名第一？",
        fact_table,
        {"_organize_structured_answer": True},
    )

    assert answer.startswith(fact_table)
    assert answer.count("413.373") == 1
    assert "DeepSeek 分析与结论" in answer
    assert calls and fact_table in calls[0]


def test_integrated_performance_query_compares_saved_target_without_rerun():
    component_state = {
        "run_id": "r_1234567890abcdef",
        "last_run_id": "r_1234567890abcdef",
        "latest_overall_result_type": "integrated",
        "target": {
            "altitude_m": 10000.0,
            "mach": 0.8,
            "fuel_type": "RP3",
            "target_thrust_n": 425.0,
            "compressor_inlet_actual_mass_flow_kg_s": 0.88,
        },
        "solver_policy": {
            "conditional_optimization": {"relative_error_tolerance": 0.03}
        },
        "component_performance": {
            "overall": {"Actual_Thrust": 424.312},
            "overall_weak_coupling": {"Actual_Thrust": 412.367},
            "compressor": {"MassOut": 0.88945},
        },
    }
    result = component_expert._overall_existing_report(
        "最终验证结果和我总体目标相比误差如何，有无进一步改进建议",
        component_state,
    )

    answer = component_expert._summary_message("performance", "report", result)

    assert result["target"] == component_state["target"]
    assert result["solver_policy"] == component_state["solver_policy"]
    assert "与本轮原始总体目标的误差" in answer
    assert "| 总体热力设计点推力 | 425 N | 424.312 N |" in answer
    assert "| 100%转速弱耦合推力 | 425 N | 412.367 N |" in answer
    assert "| 压气机 CFD 流量 | 0.88 kg/s | 0.88945 kg/s |" in answer
    assert "2.972%" in answer
    assert "当前可比较的 3 项最终验证结果均满足 3% 误差要求" in answer
    assert "没有重新运行" in answer


def test_multi_scheme_compressor_design_reply_leads_with_all_22d_parameters():
    names = list(BLADE_22D_PARAM_NAMES)
    designs = []
    for rank in range(1, 4):
        values = [rank + index / 100 for index in range(len(names))]
        designs.append(
            {
                "rank": rank,
                "params_22d": values,
                "params_by_name": dict(zip(names, values, strict=True)),
                "predicted_performance": {
                    "MassOut": 0.83 + rank / 1000,
                    "PressRatio": 4.66 + rank / 1000,
                    "IsEff2": 0.74 + rank / 1000,
                },
                "feasible": rank == 1,
            }
        )

    response = _format_generated_design_response(
        designs,
        {"MassOut": 0.88, "PressRatio": 4.64, "IsEff2": 0.754},
        "zh",
    )

    assert response.index("设计参数（22维，按模型输入顺序）") < response.index(
        "预测性能（代理模型预测，并非 CFD 实际结果）"
    )
    assert "| 参数 | 方案 1 | 方案 2 | 方案 3 |" in response
    assert response.count("| `") == 22
    assert all(f"`{name}`" in response for name in names)
    assert "| 方案 | 流量 (kg/s) | 总压比 | 等熵效率 |" in response
    assert "| 1 | 0.831 | 4.661 | 0.741 |" in response
    assert "可行" not in response


@pytest.mark.parametrize(
    "query",
    [
        "哪个设计最接近我的设计目标 其设计参数还有预测性能 表格列出",
        "哪个方案的流量最接近目标？",
        "把方案1和方案2的参数和预测性能对比一下",
        "列出当前设计的22维参数表格",
        "显示已有方案的预测性能",
    ],
)
def test_compressor_saved_scheme_question_is_planned_as_read_only_chat(query):
    state = {
        "design_params": {"designs": [{"rank": 1}]},
        "performance_by_scheme": {"1": {"MassOut": 0.88}},
    }
    assert parse_task_sequence(query, None, state)["tasks"] == ["chat"]


def test_compressor_saved_scheme_report_selects_closest_and_renders_exact_tables():
    names = list(shared_chat.BLADE_22D_PARAMS_ORDER)
    state = {
        "performance_targets": {
            "MassOut": 0.88,
            "PressRatio": 4.64,
            "IsEff2": 0.754,
        },
        "design_params": {
            "designs": [
                {
                    "rank": 1,
                    "params_by_name": dict(zip(names, [1.0] * 22, strict=True)),
                    "predicted_performance": {
                        "MassOut": 0.83,
                        "PressRatio": 4.70,
                        "IsEff2": 0.745,
                    },
                },
                {
                    "rank": 2,
                    "params_by_name": dict(zip(names, [2.0] * 22, strict=True)),
                    "predicted_performance": {
                        "MassOut": 0.87,
                        "PressRatio": 4.65,
                        "IsEff2": 0.752,
                    },
                },
            ]
        },
    }

    response = shared_chat._saved_compressor_scheme_report(
        "哪个设计最接近我的设计目标 其设计参数还有预测性能 表格列出",
        state,
    )

    assert response is not None
    assert "方案2（最接近目标）" in response
    assert "方案2的 22 维设计参数" in response
    assert "方案1的 22 维设计参数" not in response
    assert "| 参数 | 叶根 span=0 | 叶顶 span=1 |" in response
    assert "没有重新设计或重新运行性能评估" in response
    assert "ViT 代理模型预测值" in response


def test_compressor_saved_scheme_report_rejects_unknown_scheme_without_rerun():
    state = {
        "performance_targets": {
            "MassOut": 0.88,
            "PressRatio": 4.64,
            "IsEff2": 0.754,
        },
        "design_params": {
            "designs": [
                {
                    "rank": 1,
                    "predicted_performance": {
                        "MassOut": 0.83,
                        "PressRatio": 4.70,
                        "IsEff2": 0.745,
                    },
                },
                {
                    "rank": 2,
                    "predicted_performance": {
                        "MassOut": 0.87,
                        "PressRatio": 4.65,
                        "IsEff2": 0.752,
                    },
                },
            ]
        },
    }

    response = shared_chat._saved_compressor_scheme_report(
        "压气机方案99的实际性能是多少？",
        state,
    )

    assert response is not None
    assert "不存在方案99" in response
    assert "已保存的方案为：1、2" in response
    assert "没有重新设计、评估或启动仿真" in response


def test_overall_design_honors_requested_scheme_count_and_reports_all_performance(
    monkeypatch,
):
    calls: list[dict[str, object]] = []
    plans: list[tuple[str, str]] = []
    candidates = [
        _overall_candidate(index, index, 420.0 + index)
        for index in range(1, 6)
    ]

    def fake_invoke(component, tool, payload, _state):
        assert (component, tool) == ("performance", "overall_design_tool")
        calls.append(dict(payload))
        return {
            "run_id": "r_00000000000000aa",
            "target": {
                "altitude_m": 10000.0,
                "mach": 0.8,
                "fuel_type": "RP3",
                "fuel_lower_heating_value_kj_kg": 43080.0,
                "target_thrust_n": 425.982,
                "compressor_inlet_actual_mass_flow_kg_s": 0.88,
            },
            "candidate_count": 5,
            "valid_candidate_count": 5,
            "candidates": candidates,
            "best_design": candidates[0],
            "design_params": candidates[0]["design_params"],
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(
        component_expert,
        "_send_thinking",
        lambda message, thinking_type: plans.append((message, thinking_type)),
    )
    result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "user_input": (
                "飞行高度10000m、马赫数0.8、燃料RP3、目标推力425.982N、"
                "压气机进口实际流量0.88kg/s，生成5个总体方案"
            ),
            "component_state": {},
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert calls[0]["candidate_count"] == 5
    assert calls[0]["top_k"] == 5
    assert calls[0]["batch_size"] == 200
    assert calls[0]["sampling_steps"] == 200
    assert any(kind == "plan" for _message, kind in plans)
    assert any("生成 5 个总体候选方案" in message for message, _kind in plans)
    assert "5 个候选方案" in result["final_result"]
    assert "设计点计算推力 (N)" in result["final_result"]
    assert "未启动 GA、PSO" in result["final_result"]
    assert sorted(result["performance_by_scheme"]) == ["1", "2", "3", "4", "5"]


def test_overall_actual_performance_followup_reuses_previous_result_without_new_run(
    monkeypatch,
):
    candidates = [_overall_candidate(2, 1, 443.89173861335496)]
    invoked = False

    def fail_invoke(*_args, **_kwargs):
        nonlocal invoked
        invoked = True
        raise AssertionError("performance report must not invoke an engineering tool")

    monkeypatch.setattr(component_expert, "_invoke", fail_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "user_input": "这个方案的实际性能是多少",
            "component_state": {
                "target": {
                    "altitude_m": 10000.0,
                    "mach": 0.8,
                    "fuel_type": "RP3",
                    "target_thrust_n": 425.982,
                    "compressor_inlet_actual_mass_flow_kg_s": 0.88,
                },
                "candidates": candidates,
                "best_design": candidates[0],
                "last_design_run_id": "r_00000000000000ab",
            },
            "task_results": {},
            "performance_by_scheme": {"1": candidates[0]["performance"]},
        }
    )

    assert invoked is False
    assert result["last_task"] == "report"
    assert result["run_id"] == "r_00000000000000ab"
    assert "没有重新运行" in result["final_result"]
    assert "443.892" in result["final_result"]


def test_overall_best_design_parameter_followup_reads_existing_and_uses_query_plan(
    monkeypatch,
):
    candidate = _overall_candidate(2, 1, 413.0)
    candidate["design_params"] = {
        "Intake_mfr_cor_in": 2.0,
        "Intake_tprc": 0.99,
        "Compressor_pr": 4.6,
        "Compressor_eff": 0.75,
        "Compressor_bleed_ratio": 0.03,
        "Burner_tt_ex": 1115.0,
        "Burner_eff": 0.99,
        "Burner_tprc": 0.94,
        "Turbine_eff": 0.87,
        "Nozzle_tprc": 0.98,
        "Shaft_eff": 0.985,
        "Shaft_offtake_ratio": 0.0,
    }
    plans: list[str] = []
    monkeypatch.setattr(
        component_expert,
        "_invoke",
        lambda *_args, **_kwargs: pytest.fail("read-only report must not invoke a tool"),
    )
    monkeypatch.setattr(
        component_expert,
        "_send_thinking",
        lambda message, _thinking_type: plans.append(message),
    )

    result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "user_input": "最优设计方案的详细设计参数怎么样的，按照部件列出",
            "component_state": {
                "target": dict(component_expert._OVERALL_DEFAULT_TARGET),
                "candidates": [candidate],
                "best_design": candidate,
                "selected_scheme_index": 1,
                "last_design_run_id": "r_00000000000000ac",
            },
            "task_results": {},
            "performance_by_scheme": {"1": candidate["performance"]},
        }
    )

    assert result["last_task"] == "report"
    assert any("查询已有总体结果" in message for message in plans)
    assert "没有重新计算" in result["final_result"]
    assert "方案1按部件划分的设计参数" in result["final_result"]
    assert "**压气机**" in result["final_result"]


def _turbine_candidate(index: int) -> dict[str, object]:
    performance = {
        "mass_flow": 0.86 + index / 1000,
        "expansion_ratio": 2.05 + index / 100,
        "efficiency": 0.87 + index / 1000,
    }
    return {
        "scheme_index": index,
        "rank": index,
        "candidate_id": index,
        "params_66d": [index / 10] * 66,
        "design_params": {f"p{item + 1}": index / 10 for item in range(66)},
        "performance": performance,
        "predicted_performance": performance,
    }


def test_turbine_plan_honors_candidate_count_and_executes_composite_request(monkeypatch):
    calls: list[tuple[str, dict]] = []
    plans: list[str] = []

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        if tool == "turbine_design_tool":
            candidates = [_turbine_candidate(index) for index in range(1, 4)]
            return {
                "run_id": "r_0000000000000101",
                "target": {
                    "mass_flow": 0.8628,
                    "expansion_ratio": 2.073,
                    "efficiency": 0.8743,
                },
                "params_66d": candidates[0]["params_66d"],
                "design_params": candidates[0]["design_params"],
                "performance": candidates[0]["performance"],
                "predicted_performance": candidates[0]["performance"],
                "candidates": candidates,
                "generated_count": 3,
                "selected_scheme_index": 1,
            }
        if tool == "turbine_performance_evaluation_tool":
            return {"run_id": "r_0000000000000102", "performance": _turbine_candidate(1)["performance"]}
        assert tool == "turbine_visualization_tool"
        scheme_index = int(payload["scheme_index"])
        return {
            "run_id": f"r_000000000000010{scheme_index + 2}",
            "visualization_path": f"/api/artifacts/a_00000000000001{scheme_index}1",
            "visualization_json_path": f"/api/artifacts/a_00000000000001{scheme_index}2",
            "visualization_all_schemes": [
                {
                    "scheme": scheme_index,
                    "view": "full_annulus_3d",
                    "image_path": f"/api/artifacts/a_00000000000001{scheme_index}1",
                    "json_path": f"/api/artifacts/a_00000000000001{scheme_index}2",
                }
            ],
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(
        component_expert, "_send_thinking", lambda message, _kind: plans.append(message)
    )
    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "生成3个涡轮方案，评估后生成三维几何",
            "component_state": {},
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result["task_queue"] == ["design", "evaluate", "visualize"]
    assert [item[0] for item in calls] == [
        "turbine_design_tool",
        "turbine_performance_evaluation_tool",
        "turbine_visualization_tool",
        "turbine_visualization_tool",
        "turbine_visualization_tool",
    ]
    assert calls[0][1]["candidate_count"] == 3
    assert calls[0][1]["batch_size"] == 200
    assert calls[0][1]["sampling_steps"] == 200
    assert [item[1]["scheme_index"] for item in calls[-3:]] == [1, 2, 3]
    assert result["component_state"]["visualized_scheme_indices"] == [1, 2, 3]
    assert len(result["component_state"]["visualization_all_schemes"]) == 3
    assert any("任务规划" in message for message in plans)
    assert sorted(result["performance_by_scheme"]) == ["1", "2", "3"]


def test_turbine_negation_and_existing_result_queries_do_not_rerun_design(monkeypatch):
    calls: list[tuple[str, dict]] = []
    candidates = [_turbine_candidate(1), _turbine_candidate(2)]
    component_state = {
        "target": {
            "mass_flow_kg_s": 0.8628,
            "expansion_ratio": 2.073,
            "isentropic_efficiency": 0.8743,
        },
        "params_66d": candidates[0]["params_66d"],
        "design_params": candidates[0]["design_params"],
        "predicted_performance": candidates[0]["performance"],
        "candidates": candidates,
        "selected_scheme_index": 1,
        "last_design_run_id": "r_0000000000000201",
    }

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        return {
            "run_id": "r_0000000000000202",
            "visualization_path": "/api/artifacts/a_0000000000000202",
            "visualization_json_path": "/api/artifacts/a_0000000000000203",
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    report = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "选择方案2，这个方案的最终实际性能是多少",
            "component_state": component_state,
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls == []
    assert report["component_state"]["selected_scheme_index"] == 2
    assert "没有重新设计" in report["final_result"]
    assert "尚未执行设计点CFD" in report["final_result"]

    visual = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "不用做CFD，只显示第二个方案的三维几何",
            "component_state": report["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert visual["task_queue"] == ["visualize"]
    assert calls[-1][0] == "turbine_visualization_tool"
    assert calls[-1][1]["params_66d"] == candidates[1]["params_66d"]


def test_turbine_do_not_start_cfd_only_runs_requested_design(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        return {
            "run_id": "r_0000000000000250",
            "candidates": [_turbine_candidate(1), _turbine_candidate(2), _turbine_candidate(3)],
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": (
                "请按质量流量0.8628 kg/s、膨胀比2.073、等熵效率0.8743设计3个涡轮方案，"
                "先展示任务规划和各方案预测性能，不要开始CFD仿真"
            ),
            "component_state": {},
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert result.get("waiting_for_user") is not True
    assert [tool for tool, _ in calls] == ["turbine_design_tool"]


def test_turbine_design_output_wording_does_not_turn_into_history_or_structure_query():
    text = (
        "按照当前总体方案继承的目标，为涡轮生成2个设计方案，"
        "展示各方案代理预测性能和66维参数。不要优化，不要CFD、不要后处理、不要结构分析。"
    )

    assert component_expert._turbine_task_plan(text) == ["design"]


def test_turbine_coordinated_negative_list_does_not_append_solver_tasks():
    text = (
        "为当前涡轮方案生成完整两排涡轮几何并加载到工作区，只做几何可视化；"
        "不要启动NUMECA、CFX、仿真、后处理或结构分析。"
    )

    assert component_expert._turbine_task_plan(text) == ["visualize"]


def test_turbine_stale_error_does_not_block_valid_design_visualization(monkeypatch):
    calls: list[str] = []

    def fake_invoke(_component, tool, _payload, _state):
        calls.append(tool)
        return {
            "run_id": "r_0000000000000501",
            "visualization_path": "/api/artifacts/a_0000000000000501",
            "visualization_json_path": "/api/artifacts/a_0000000000000502",
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "只显示当前涡轮方案的三维几何",
            "component_state": {
                "error": "上一轮结构任务失败",
                "params_66d": [0.5] * 66,
                "selected_scheme_index": 1,
                "target": {
                    "mass_flow_kg_s": 0.8628,
                    "expansion_ratio": 2.073,
                    "isentropic_efficiency": 0.8743,
                },
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert calls == ["turbine_visualization_tool"]
    assert "error" not in result["component_state"]
    assert result["error_message"] is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "执行小规模PSO优化：迭代1次，种群大小4",
            {"algorithm": "pso", "population_size": 4, "generations": 1},
        ),
        (
            "用遗传算法优化，种群为五个个体，共两代",
            {"algorithm": "ga", "population_size": 5, "generations": 2},
        ),
        (
            "使用差分进化进行优化",
            {"algorithm": "de", "population_size": 40, "generations": 30},
        ),
    ],
)
def test_turbine_optimization_options_honor_explicit_small_run(text, expected):
    assert component_expert._turbine_optimization_options(text) == expected


def test_turbine_optimization_reuses_saved_candidate_without_redesign(monkeypatch):
    candidate = _turbine_candidate(1)
    calls: list[tuple[str, dict]] = []

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        assert tool == "turbine_optimization_tool"
        return {
            "run_id": "r_0000000000000223",
            "params_66d": list(payload["params_66d"]),
            "design_params": dict(candidate["design_params"]),
            "performance": dict(candidate["performance"]),
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)

    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "planning_mode": "fast",
            "user_input": "优化当前涡轮方案，使用GA算法，种群5，迭代1次",
            "component_state": {
                "target": {
                    "mass_flow_kg_s": 0.8628,
                    "expansion_ratio": 2.073,
                    "isentropic_efficiency": 0.8743,
                },
                "candidates": [candidate],
                "selected_scheme_index": 1,
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert [tool for tool, _ in calls] == ["turbine_optimization_tool"]
    assert calls[0][1]["params_66d"] == candidate["params_66d"]
    assert result["component_state"]["params_66d"] == candidate["params_66d"]
    assert result["error_message"] is None


def test_combustor_design_negations_do_not_select_simulation_or_optimization():
    text = "生成一个燃烧室方案并展示目标，不要优化、不要Fluent仿真和后处理"

    assert component_expert._detect_action("combustion", text, {}) == "design"


def test_turbine_simulation_uses_current_design_without_implicit_optimization(monkeypatch):
    calls: list[tuple[str, dict]] = []
    candidate = _turbine_candidate(1)

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        if tool == "turbine_simulation_tool":
            return {
                "run_id": "r_0000000000000301",
                "performance": candidate["performance"],
                "performance_source": "cfd",
                "results_usable": True,
            }
        assert tool == "turbine_structural_simulation_tool"
        return {"run_id": "r_0000000000000302"}

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    boundaries = {
        "inlet_total_temperature_k": 1127.56060595,
        "inlet_total_pressure_pa": 174881.810796,
        "outlet_static_pressure_pa": 73299.07545975,
        "rotation_speed_rpm": 61000.0,
    }
    monkeypatch.setattr(
        component_expert,
        "invoke_component_operation",
        lambda component, operation: (
            boundaries
            if (component, operation) == ("turbine", "read_design_boundary_conditions")
            else None
        ),
    )
    state = {
        "target": {
            "mass_flow_kg_s": 0.8628,
            "expansion_ratio": 2.073,
            "isentropic_efficiency": 0.8743,
        },
        "params_66d": candidate["params_66d"],
        "design_params": candidate["design_params"],
        "selected_scheme_index": 1,
    }
    confirmation = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "不要优化，直接进行100轮CFD仿真",
            "component_state": state,
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert confirmation["waiting_for_user"] is True
    assert calls == []
    assert "入口总温" in confirmation["user_question"]
    assert "特性线：不执行" in confirmation["user_question"]

    simulated = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "确认",
            "component_state": confirmation["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls[0][0] == "turbine_simulation_tool"
    assert calls[0][1]["run_optimization"] is False
    assert calls[0][1]["params_66d"] == candidate["params_66d"]
    assert calls[0][1]["inlet_total_pressure_pa"] == boundaries[
        "inlet_total_pressure_pa"
    ]

    component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "对刚才的仿真结果做结构强度分析",
            "component_state": simulated["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls[-1] == (
        "turbine_structural_simulation_tool",
        {"run_id": "r_0000000000000301"},
    )


def test_failed_turbine_scheme_can_switch_and_retry_with_explicit_controls(monkeypatch):
    calls: list[tuple[str, dict]] = []
    candidates = [_turbine_candidate(1), _turbine_candidate(2)]
    boundaries = {
        "inlet_total_temperature_k": 1127.56060595,
        "inlet_total_pressure_pa": 174881.810796,
        "outlet_static_pressure_pa": 73299.07545975,
        "rotation_speed_rpm": 61000.0,
    }

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        return {
            "run_id": "r_0000000000000399",
            "performance": candidates[1]["performance"],
            "performance_source": "cfd",
            "results_usable": True,
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "invoke_component_operation",
        lambda *_args: boundaries,
    )
    state = {
        "target": {
            "mass_flow_kg_s": 0.8628,
            "expansion_ratio": 2.073,
            "isentropic_efficiency": 0.8743,
        },
        "selected_scheme_index": 1,
        "params_66d": candidates[0]["params_66d"],
        "candidates": candidates,
        "simulation_run_id": "r_0000000000000398",
        "error": "方案1仿真失败",
    }

    confirmation = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "改用方案2重新做设计点仿真，30核、3轮，不做特性线",
            "component_state": state,
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert confirmation["waiting_for_user"] is True
    assert confirmation["component_state"]["selected_scheme_index"] == 2
    assert "error" not in confirmation["component_state"]
    assert "求解配置：30核" in confirmation["user_question"]
    assert "最多3轮" not in confirmation["user_question"]
    assert calls == []

    simulated = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "确认",
            "component_state": confirmation["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert calls[0][0] == "turbine_simulation_tool"
    assert calls[0][1]["params_66d"] == candidates[1]["params_66d"]
    assert calls[0][1]["cores"] == 30
    assert calls[0][1]["maximum_iterations"] == 3
    assert simulated["component_state"]["selected_scheme_index"] == 2


def test_turbine_boundary_confirmation_accepts_modification_and_cancel(monkeypatch):
    boundaries = {
        "inlet_total_temperature_k": 1127.56060595,
        "inlet_total_pressure_pa": 174881.810796,
        "outlet_static_pressure_pa": 73299.07545975,
        "rotation_speed_rpm": 61000.0,
    }
    monkeypatch.setattr(component_expert, "_invoke", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "invoke_component_operation",
        lambda *_args: boundaries,
    )
    first = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "执行设计点CFD仿真",
            "component_state": {},
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert first["component_state"]["pending_simulation_confirmation"]["controls"][
        "maximum_iterations"
    ] == 30
    modified = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "入口总温改为1130 K，出口静压改为73.5 kPa",
            "component_state": first["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    pending = modified["component_state"]["pending_simulation_confirmation"]
    assert pending["boundaries"]["inlet_total_temperature_k"] == 1130.0
    assert pending["boundaries"]["outlet_static_pressure_pa"] == 73500.0
    cancelled = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "取消，不启动仿真",
            "component_state": modified["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert cancelled["waiting_for_user"] is False
    assert "没有启动NUMECA或CFX" in cancelled["final_result"]


def test_turbine_confirmation_prefers_overall_derived_boundaries(monkeypatch):
    inherited = {
        "inlet_total_temperature_k": 1115.0,
        "inlet_total_pressure_pa": 172900.256,
        "outlet_static_pressure_pa": 76063.091,
        "rotation_speed_rpm": 61000.0,
    }
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "invoke_component_operation",
        lambda *_args: pytest.fail("存在总体派生边界时不得读取本地固定值"),
    )
    candidate = _turbine_candidate(1)

    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "对方案1执行设计点CFD，30核、3轮，不做特性线",
            "component_state": {
                "target": {
                    "mass_flow_kg_s": 0.8628,
                    "expansion_ratio": 2.073,
                    "isentropic_efficiency": 0.8743,
                },
                "params_66d": candidate["params_66d"],
                "candidates": [candidate],
                "overall_simulation_boundaries": inherited,
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result["waiting_for_user"] is True
    assert "1115.000000 K" in result["user_question"]
    assert "172900.256000 Pa" in result["user_question"]
    assert "76063.091000 Pa" in result["user_question"]


def test_full_access_mode_runs_turbine_without_confirmation(monkeypatch):
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        return {
            "run_id": "r_0000000000000401",
            "results_usable": True,
            "performance": {"isentropic_efficiency": 0.87},
        }

    candidate = _turbine_candidate(1)
    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "user_input": "对方案1执行设计点CFD，30核、10轮",
            "full_access_mode": True,
            "component_state": {
                "target": {
                    "mass_flow_kg_s": 0.8628,
                    "expansion_ratio": 2.073,
                    "isentropic_efficiency": 0.8743,
                },
                "params_66d": candidate["params_66d"],
                "candidates": [candidate],
                "overall_simulation_boundaries": {
                    "inlet_total_temperature_k": 1115.0,
                    "inlet_total_pressure_pa": 172900.256,
                    "outlet_static_pressure_pa": 76063.091,
                    "rotation_speed_rpm": 61000.0,
                },
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result.get("waiting_for_user") is not True
    assert "pending_simulation_confirmation" not in result["component_state"]
    assert calls[0][0] == "turbine_simulation_tool"
    assert calls[0][1]["cores"] == 30
    assert calls[0][1]["maximum_iterations"] == 10


def test_combustion_confirmation_preserves_overall_lhv_and_requested_controls(
    monkeypatch,
):
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        return {
            "run_id": "r_0000000000000402",
            "results_usable": True,
            "performance": {"combustion_efficiency_pct": 99.0},
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    state = {
        "target": {
            "efficiency_target": 0.99,
            "pressure_loss_target_pct": 4.0,
            "temperature_rise_target_k": 900.0,
            "air_mass_flow_kg_s": 0.88,
        },
        "selected_scheme_index": 2,
        "geometry_id": "scheme_02",
        "candidates": [_combustion_candidate(1), _combustion_candidate(2)],
        "overall_fixed_cfd": {
            "fuel_lower_heating_value_j_kg": 43_080_000.0,
            "iterations": 10,
            "cores": 24,
        },
    }
    confirmation = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "对燃烧室方案2执行 Fluent CFD，使用30核、最多3轮。",
            "component_state": state,
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert confirmation["waiting_for_user"] is True
    assert calls == []
    assert "4.308e+07" in confirmation["user_question"]
    assert "求解配置：30核" in confirmation["user_question"]
    assert "最多3轮" not in confirmation["user_question"]

    completed = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "确认",
            "component_state": confirmation["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert calls[0][0] == "combustion_simulation_tool"
    assert calls[0][1]["fuel_lower_heating_value_j_kg"] == 43_080_000.0
    assert calls[0][1]["cores"] == 30
    assert calls[0][1]["iterations"] == 3
    assert completed["component_state"]["selected_scheme_index"] == 2


def test_full_access_mode_runs_combustion_without_confirmation(monkeypatch):
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        return {
            "run_id": "r_0000000000000403",
            "results_usable": True,
            "performance": {"combustion_efficiency_pct": 99.0},
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "对燃烧室方案2执行 Fluent CFD，使用30核、最多10轮。",
            "full_access_mode": True,
            "component_state": {
                "target": {
                    "efficiency_target": 0.99,
                    "pressure_loss_target_pct": 4.0,
                    "temperature_rise_target_k": 900.0,
                    "air_mass_flow_kg_s": 0.88,
                },
                "selected_scheme_index": 2,
                "geometry_id": "scheme_02",
                "candidates": [_combustion_candidate(1), _combustion_candidate(2)],
                "overall_fixed_cfd": {
                    "fuel_lower_heating_value_j_kg": 43_080_000.0,
                    "iterations": 10,
                    "cores": 24,
                },
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result.get("waiting_for_user") is not True
    assert "pending_simulation_confirmation" not in result["component_state"]
    assert calls[0][0] == "combustion_simulation_tool"
    assert calls[0][1]["cores"] == 30
    assert calls[0][1]["iterations"] == 10
    assert calls[0][1]["fuel_lower_heating_value_j_kg"] == 43_080_000.0


def test_turbine_simulation_contract_defaults_to_selected_design_without_optimization(tmp_path):
    from engine_agent.engineering.turbine.component import TurbineSimulationInput
    from engine_agent.engineering.turbine.config import PipelineSettings
    from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space

    space = load_parameter_space()
    params = [(low + high) / 2 for low, high in zip(space.lower, space.upper, strict=True)]
    payload = TurbineSimulationInput(params_66d=params)

    assert payload.run_optimization is False
    assert payload.params_66d == params
    # 未指定的求解控制值在执行时取请求 Settings，不冻结为旧的 40 核。
    # test_runtime_settings 的真实入口合同另验证配置继承及显式参数优先。
    assert payload.cores is None
    assert payload.maximum_iterations is None
    pipeline_settings = PipelineSettings(_env_file=tmp_path / ".env", _environment={})
    assert pipeline_settings.minimum_iterations == 30
    assert pipeline_settings.maximum_iterations == 30


def _combustion_candidate(index: int) -> dict[str, object]:
    return {
        "scheme_index": index,
        "rank": index,
        "selected": index == 1,
        "geometry_id": f"scheme_{index:02d}",
        "design_params": {
            "main_hole_rows": [
                {
                    "diameter_mm": 3.0 + index,
                    "reference_center_xyz_mm": [200.0 + index, 109.0, 3.8],
                    "count": 20 + index,
                }
            ],
            "dilution_hole_rows": [
                {
                    "diameter_mm": 7.0,
                    "reference_center_xyz_mm": [296.0, 109.0, 12.5],
                    "count": 40,
                }
            ],
            "cooling_hole_diameter_mm": 1.5,
        },
    }


def test_combustion_parameter_table_obeys_explicit_output_format():
    candidates = [_combustion_candidate(1), _combustion_candidate(2)]
    component_state = {
        "target": {
            "efficiency_target": 0.98,
            "pressure_loss_target_pct": 5.0,
            "temperature_rise_target_k": 900.0,
            "air_mass_flow_kg_s": 0.17,
        },
        "selected_scheme_index": 1,
        "candidates": candidates,
        "design_params": candidates[0]["design_params"],
        "last_design_run_id": "r_0000000000000401",
    }

    report = component_expert._combustion_existing_report(
        "把燃烧室设计参数按照表格输出", component_state
    )
    message = component_expert._combustion_summary_message("report", report)

    assert report["mode"] == "parameters"
    assert report["table_requested"] is True
    assert "| 方案 | 几何方案 | 参数类别 | 排次 | 直径 (mm) | 数量 |" in message
    assert "| 1 | scheme_01 | 主燃孔 | 1 | 4 | 21 | 201, 109, 3.8 |" in message
    assert "| 1 | scheme_01 | 掺混孔 | 1 | 7 | 40 | 296, 109, 12.5 |" in message
    assert "| 1 | scheme_01 | 冷却孔 | — | 1.5 | — | — |" in message
    assert "设计目标：" not in message


def test_combustion_available_variable_query_is_read_only_and_explicit():
    assert component_expert._combustion_task_plan(
        "燃烧室现在可以通过对话查看哪些流场变量？", {}
    ) == ["report"]

    report = component_expert._combustion_existing_report(
        "燃烧室现在可以通过对话查看哪些流场变量？", {}
    )
    message = component_expert._combustion_summary_message("report", report)

    assert report["mode"] == "variables"
    assert "mid 截面总温" in message
    assert "静温、表压、速度模和混合分数" in message
    assert "燃烧效率、总压损失、温升" in message
    assert "云图属于 CFD 后处理结果" in message


def test_combustion_efficiency_query_reads_saved_performance_without_llm():
    candidate = _combustion_candidate(1)
    component_state = {
        "selected_scheme_index": 1,
        "candidates": [candidate],
        "cfd_performance": {
            "metrics": {
                "total_pressure_loss_pct": 4.2,
                "temperature_rise_k": 905.0,
                "combustion_efficiency_fraction": 0.982,
            }
        },
    }

    query = "燃烧室燃烧效率是多少"
    assert component_expert._combustion_task_plan(query, component_state) == [
        "report"
    ]
    assert (
        component_expert._unified_chat_report_action(
            "combustion", query, component_state
        )
        == "report"
    )
    report = component_expert._combustion_existing_report(query, component_state)
    message = component_expert._combustion_summary_message("report", report)

    assert report["mode"] == "performance"
    assert report["include_performance"] is True
    assert "燃烧效率：98.2000%" in message


@pytest.mark.parametrize(
    "query",
    [
        "我想看看燃烧室出口静温",
        "展示燃烧室出口温度云图",
        "我想看看燃烧室出口流场",
    ],
)
def test_combustion_specific_field_query_reads_existing_image_without_chat_or_solver(
    query,
):
    component_state = {
        "selected_scheme_index": 1,
        "simulation_run_id": "r_0000000000000402",
        "artifacts": [
            {
                "artifact_id": "a_0000000000000402",
                "name": "surface_fields.png",
                "url": "/api/artifacts/a_0000000000000402",
            }
        ],
    }
    assert component_expert._combustion_task_plan(query, component_state) == [
        "postprocess"
    ]
    assert component_expert.is_unified_chat_query(
        {
            "component_id": "combustion",
            "user_input": query,
            "component_state": component_state,
        }
    ) is False

    report = component_expert._combustion_existing_report(query, component_state)
    message = component_expert._summary_message("combustion", "postprocess", report)

    assert report["mode"] == "field_image"
    assert report["solver_started"] is False
    assert report["visualization_path"] == "/api/artifacts/a_0000000000000402"
    assert report["_visualization_all_schemes"][0]["type"] == "chat_only"
    assert report["_visualization_all_schemes"][0]["display_target"] == "chat_only"
    assert report["chat_image_history"][0]["artifact_id"] == "a_0000000000000402"
    assert "出口静温" in message
    assert "没有重新启动 Fluent" in message


def test_combustion_field_query_resolves_artifact_from_saved_run(monkeypatch):
    calls: list[tuple[str, str, str, str]] = []

    def resolve(component, operation, run_id, artifact_name):
        calls.append((component, operation, run_id, artifact_name))
        return {
            "artifact_id": "a_1234567890abcdef",
            "url": "/api/artifacts/a_1234567890abcdef",
        }

    monkeypatch.setattr(component_expert, "invoke_component_operation", resolve)

    artifact = component_expert._combustion_field_artifact(
        {
            "selected_scheme_index": 1,
            "simulation_run_id": "r_1234567890abcdef",
        },
        "surface_fields.png",
    )

    assert calls == [
        (
            "combustion",
            "resolve_postprocess_artifact",
            "r_1234567890abcdef",
            "surface_fields.png",
        )
    ]
    assert artifact == {
        "artifact_id": "a_1234567890abcdef",
        "image_path": "/api/artifacts/a_1234567890abcdef",
    }


@pytest.mark.parametrize("component", ["performance", "turbine", "combustion"])
def test_non_compressor_deep_mode_uses_one_validated_shared_planner(
    monkeypatch, component: str
) -> None:
    calls: list[tuple[str, str]] = []
    llm_options: list[dict[str, object]] = []
    monkeypatch.setattr(
        component_expert,
        "create_llm",
        lambda **kwargs: llm_options.append(dict(kwargs)) or object(),
    )
    monkeypatch.setattr(
        component_expert,
        "track_llm_call",
        lambda _llm, _messages, *, caller, task_label: calls.append(
            (caller, task_label)
        )
        or type("Response", (), {"content": '{"actions":["design"]}'})(),
    )

    plan = component_expert._deep_component_task_plan(
        component,
        "生成一个方案",
        {},
        ["chat"],
    )

    assert plan == ["design"]
    assert calls == [("component_coordinator", f"{component}_task_planning")]
    assert llm_options == [
        {
            "temperature": 0.1,
            "timeout_seconds": 120.0,
            "max_retries": 0,
            "max_tokens": 1024,
        }
    ]


def test_explicit_whole_engine_workflow_bypasses_llm_and_preserves_controls(
    monkeypatch,
) -> None:
    question = (
        "请从总体开始设计一台航空发动机：飞行高度10000 m、马赫数0.8、"
        "燃料RP3、目标推力425.982 N、压气机进口实际流量0.88 kg/s。"
        "生成3个总体方案并自动选择"
        "最优方案，然后根据总体结果依次完成压气机、燃烧室和涡轮的多方案设计、"
        "最佳方案几何造型、10轮设计点仿真和后处理，最后生成整机三维可视化，"
        "并汇总各部件的设计目标、设计参数和实际性能。使用30个核，不做特性线"
        "和结构强度。请先规划完整任务，再连续执行。"
    )
    captured: dict[str, object] = {}
    thinking_messages: list[str] = []
    monkeypatch.setattr(
        component_expert,
        "_deep_component_task_plan",
        lambda *_args, **_kwargs: pytest.fail("明确的整机流水线不得调用 LLM 规划器"),
    )
    monkeypatch.setattr(
        component_expert,
        "_send_thinking",
        lambda message, *_args: thinking_messages.append(str(message)),
    )

    entry = component_expert.component_entry_node(
        {
            "component_id": "compressor",
            "workspace_component_id": "compressor",
            "planning_mode": "deep",
            "user_input": question,
            "component_state": {},
        }
    )
    assert entry["component_id"] == "performance"
    assert entry["_unified_chat_query"] is False
    assert any("总师智能体意图识别" in message for message in thinking_messages)

    def fake_tool_request(component, action, text, target, *_args, **_kwargs):
        captured.update(
            component=component,
            action=action,
            text=text,
            target=dict(target),
        )
        return {
            "component_id": "performance",
            "pipeline_status": "success",
            "results_usable": True,
        }

    monkeypatch.setattr(component_expert, "_tool_request", fake_tool_request)
    result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "planning_mode": "deep",
            "user_input": question,
            "component_state": {},
            "task_results": {},
        }
    )

    assert component_expert._is_explicit_whole_engine_workflow(question) is True
    assert component_expert._detect_overall_action(question, {}) == "integrated"
    assert result["task_queue"] == ["simulate"]
    assert result["task_subtypes"] == {"simulate": "integrated"}
    assert captured["component"] == "performance"
    assert captured["action"] == "integrated"
    assert captured["target"] == {
        "altitude_m": 10000.0,
        "mach": 0.8,
        "fuel_type": "RP3",
        "target_thrust_n": 425.982,
        "compressor_inlet_actual_mass_flow_kg_s": 0.88,
    }
    assert component_expert._whole_engine_execution_options(question) == {
        "overall_candidate_count": 3,
        "component_candidate_count": 3,
        "requested_cores": 30,
        "requested_iterations": 10,
        "optimization_enabled": False,
        "optimization_tolerance": 0.03,
        "optimization_population_size": 50,
        "optimization_generations": 100,
        "structural_enabled": False,
        "characteristic_enabled": False,
        "weak_coupling_enabled": False,
    }
    plan_message = component_expert._overall_plan_message(
        "integrated", question, {}, "zh"
    )
    assert plan_message is not None
    assert "总师任务规划" in plan_message
    assert "3 个总体方案" in plan_message
    assert "压气机智能体" in plan_message
    assert plan_message.index("燃烧室智能体") < plan_message.index("涡轮智能体")
    assert "30 核" in plan_message
    assert "最多 10 轮" not in plan_message
    assert "跳过：特性线、结构强度" in plan_message


def test_whole_engine_conditional_optimization_uses_overall_targets_and_updates_downstream(
    monkeypatch,
) -> None:
    question = (
        "请设计一台航空发动机：飞行高度 10000 m、马赫数 0.8、燃料 RP3、"
        "目标推力 425.982 N、压气机进口目标流量 0.88 kg/s。生成10个总体方案"
        "并自动选择最优方案，然后根据总体结果依次完成压气机、燃烧室和涡轮的"
        "多方案设计、要求与总体目标误差3%以内，然后对最佳方案几何造型、"
        "10轮设计点仿真和后处理，最后生成整机三维可视化，并汇总各部件的"
        "设计目标、设计参数和实际性能。使用30个核，暂不进行特性线计算。"
        "请先规划完整任务，再连续执行。"
    )
    target = {
        "altitude_m": 10000.0,
        "mach": 0.8,
        "fuel_type": "RP3",
        "target_thrust_n": 425.982,
        "compressor_inlet_actual_mass_flow_kg_s": 0.88,
    }
    best = _accepted_overall_best_design()
    bridge = derive_component_targets(best)
    compressor_target = bridge["compressor"]
    turbine_target = bridge["turbine"]
    initial_compressor = {
        "MassOut": compressor_target["MassOut"] * 0.90,
        "PressRatio": compressor_target["PressRatio"] * 0.90,
        "IsEff2": compressor_target["IsEff2"] * 0.90,
    }
    initial_turbine = {
        "mass_flow": turbine_target["mass_flow_kg_s"] * 0.90,
        "expansion_ratio": turbine_target["expansion_ratio"] * 0.90,
        "efficiency": turbine_target["isentropic_efficiency"] * 0.90,
    }
    optimized_compressor_params = [0.6] * 22
    optimized_turbine_params = [0.6] * 66
    calls: list[tuple[str, str, dict[str, object]]] = []
    operations: list[tuple[str, str, tuple[object, ...]]] = []
    task_results: list[dict[str, object]] = []
    run_ids = iter(f"r_{index:016x}" for index in range(1, 40))

    def fake_invoke(component, tool, payload, _state):
        calls.append((component, tool, dict(payload)))
        run_id = next(run_ids)
        if tool == "overall_design_tool":
            return {
                "run_id": run_id,
                "best_design": best,
                "candidates": [best],
                "candidate_count": 10,
                "valid_candidate_count": 10,
            }
        if tool == "blade_design_tool":
            return {
                "run_id": run_id,
                "task_id": "task_optimized_pipeline",
                "designs": [
                    {
                        "rank": 1,
                        "selected": True,
                        "params_22d": [0.5] * 22,
                        "predicted_performance": initial_compressor,
                    }
                ],
            }
        if tool == "blade_performance_evaluation_tool":
            values = payload["params_22d"][0]
            performance = (
                dict(compressor_target)
                if values == optimized_compressor_params
                else initial_compressor
            )
            return {"run_id": run_id, "predicted_performance": performance}
        if tool == "blade_optimization_tool":
            return {
                "run_id": run_id,
                "algorithm": "ga",
                "optimized_design": optimized_compressor_params,
                "optimized_performance": dict(compressor_target),
                "plot_path": "/api/artifacts/a_0000000000000501",
            }
        if tool == "blade_visualization_tool":
            return {
                "run_id": run_id,
                "image_path": "/api/artifacts/a_0000000000000101",
                "json_path": "/api/artifacts/a_0000000000000102",
            }
        if tool == "cfd_simulation_tool":
            return {"run_id": run_id, "results_usable": True}
        if tool == "combustion_design_tool":
            return {
                "run_id": run_id,
                "geometry_id": "scheme_01",
                "candidate_count": 10,
                "candidates": [],
            }
        if tool == "combustion_visualization_tool":
            return {
                "run_id": run_id,
                "visualization_path": "/api/artifacts/a_0000000000000201",
                "visualization_json_path": "/api/artifacts/a_0000000000000202",
            }
        if tool == "combustion_simulation_tool":
            return {"run_id": run_id, "results_usable": True}
        if tool == "turbine_design_tool":
            candidate = {
                "rank": 1,
                "selected": True,
                "params_66d": [0.5] * 66,
                "design_params": {},
                "predicted_performance": initial_turbine,
            }
            return {
                "run_id": run_id,
                "params_66d": candidate["params_66d"],
                "predicted_performance": initial_turbine,
                "candidate_count": 10,
                "candidates": [candidate],
            }
        if tool == "turbine_performance_evaluation_tool":
            performance = (
                {
                    "mass_flow": turbine_target["mass_flow_kg_s"],
                    "expansion_ratio": turbine_target["expansion_ratio"],
                    "efficiency": turbine_target["isentropic_efficiency"],
                }
                if payload["params_66d"] == optimized_turbine_params
                else initial_turbine
            )
            return {"run_id": run_id, "performance": performance}
        if tool == "turbine_optimization_tool":
            return {
                "run_id": run_id,
                "params_66d": optimized_turbine_params,
                "design_params": {"optimized_parameter": 0.6},
                "performance": {
                    "mass_flow": turbine_target["mass_flow_kg_s"],
                    "expansion_ratio": turbine_target["expansion_ratio"],
                    "efficiency": turbine_target["isentropic_efficiency"],
                },
                "visualization_path": "/api/artifacts/a_0000000000000502",
            }
        if tool == "turbine_visualization_tool":
            return {
                "run_id": run_id,
                "visualization_path": "/api/artifacts/a_0000000000000301",
                "visualization_json_path": "/api/artifacts/a_0000000000000302",
            }
        if tool == "turbine_simulation_tool":
            return {"run_id": run_id, "results_usable": True}
        if tool == "overall_visualization_tool":
            return {
                "run_id": run_id,
                "visualization_path": "/api/artifacts/a_0000000000000401",
                "visualization_json_path": "/api/artifacts/a_0000000000000402",
            }
        if tool == "overall_pipeline_summary_tool":
            return {"run_id": run_id, "summary": dict(payload)}
        return {"run_id": run_id, "results_usable": True}

    def fake_operation(component, operation, *args):
        operations.append((component, operation, args))
        if (component, operation) == ("performance", "derive_component_targets"):
            return bridge
        if (component, operation) == ("compressor", "write_versioned_scheme_csv"):
            return Path("C:/managed/design_v2.csv")
        if (component, operation) == ("compressor", "resolve_design_version_csv"):
            return Path(f"C:/managed/design_v{args[2]}.csv")
        raise AssertionError(f"unexpected operation: {component}/{operation}")

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "invoke_component_operation", fake_operation)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "_send_task_result",
        lambda **kwargs: task_results.append(dict(kwargs)),
    )
    state = {
        "component_id": "performance",
        "execution_id": "agent_optimized_pipeline_contract",
        "task_results": {},
    }
    result = component_expert._run_whole_engine_pipeline(
        target,
        {},
        state,
        request_text=question,
    )

    options = component_expert._whole_engine_execution_options(question)
    assert options["optimization_enabled"] is True
    assert options["optimization_tolerance"] == pytest.approx(0.03)
    assert options["optimization_population_size"] == 50
    assert options["optimization_generations"] == 100
    assert options["requested_iterations"] == 10
    assert options["requested_cores"] == 30

    payloads = {tool: payload for _component, tool, payload in calls}
    compressor_optimization_payload = payloads["blade_optimization_tool"]
    assert compressor_optimization_payload["population_size"] == 50
    assert compressor_optimization_payload["max_generations"] == 100
    assert compressor_optimization_payload["optimization_config"]["MassOut_value"] == pytest.approx(
        compressor_target["MassOut"]
    )
    turbine_optimization_payload = payloads["turbine_optimization_tool"]
    assert turbine_optimization_payload["population_size"] == 50
    assert turbine_optimization_payload["generations"] == 100
    assert turbine_optimization_payload["mass_flow_kg_s"] == pytest.approx(
        turbine_target["mass_flow_kg_s"]
    )
    assert payloads["blade_visualization_tool"]["params_22d"] == optimized_compressor_params
    assert payloads["cfd_simulation_tool"]["version"] == 2
    assert payloads["cfd_simulation_tool"]["partition"] == 30
    assert payloads["cfd_simulation_tool"]["max_iterations"] == 10
    assert payloads["turbine_visualization_tool"]["params_66d"] == optimized_turbine_params
    assert payloads["turbine_simulation_tool"]["params_66d"] == optimized_turbine_params
    optimization_images = {
        item["component_id"]: item["image_path"]
        for item in task_results
        if item.get("task") == "optimize"
    }
    assert optimization_images == {
        "compressor": "/api/artifacts/a_0000000000000501",
        "turbine": "/api/artifacts/a_0000000000000502",
    }
    compressor_workspace = state["component_workspaces"]["compressor"]
    assert compressor_workspace["optimization_plot_path"] == (
        "/api/artifacts/a_0000000000000501"
    )
    assert state["component_workspaces"]["turbine"]["optimization_plot_path"] == (
        "/api/artifacts/a_0000000000000502"
    )
    assert any(operation == "write_versioned_scheme_csv" for _, operation, _ in operations)
    assert result["summary"]["component_designs"]["compressor"]["selected_design"][
        "params_22d"
    ] == optimized_compressor_params
    assert result["summary"]["component_designs"]["turbine"]["selected_design"][
        "params_66d"
    ] == optimized_turbine_params


def test_turbine_optimization_matches_flow_ratio_and_maximizes_efficiency() -> None:
    from engine_agent.engineering.turbine.optimization.problem import (
        TurbineDesignProblem,
    )

    problem = TurbineDesignProblem.__new__(TurbineDesignProblem)
    problem.target_mass_flow = 0.88
    problem.target_expansion_ratio = 2.1
    problem.target_efficiency = 0.87
    problem.mass_flow_tolerance = 0.03
    problem.expansion_ratio_tolerance = 0.03
    problem.efficiency_tolerance = 0.03
    problem.constraint_mode = "soft"
    problem.penalty_weight = 0.01

    exact = {
        "mass_flow": 0.88,
        "expansion_ratio": 2.1,
        "efficiency": 0.87,
    }
    higher_efficiency = {**exact, "efficiency": 0.95}
    exact_details = problem.objective_details(exact)
    improved_details = problem.objective_details(higher_efficiency)

    # 效率目标是单侧下限；超过目标应继续获得收益，不能被罚为不可行。
    assert exact_details["objective"] == pytest.approx(-0.87)
    assert exact_details["penalty"] == 0.0
    assert problem.constraint_violation(exact)["feasible"] is True
    assert improved_details["objective"] < exact_details["objective"]
    assert improved_details["efficiency_relative_error"] == 0.0
    assert improved_details["penalty"] == 0.0
    assert problem.constraint_violation(higher_efficiency)["feasible"] is True

    # 流量和膨胀比仍为双侧目标；效率低于容差也必须受到约束。
    for changed in (
        {"mass_flow": 0.80},
        {"mass_flow": 0.96},
        {"expansion_ratio": 1.9},
        {"expansion_ratio": 2.3},
        {"efficiency": 0.80},
    ):
        off_target = {**exact, **changed}
        assert problem.constraint_violation(off_target)["feasible"] is False
        details = problem.objective_details(off_target)
        assert details["penalty"] > 0.0
        assert details["objective"] > exact_details["objective"]


def test_unambiguous_component_deep_mode_uses_validated_local_plan(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        component_expert,
        "_deep_component_task_plan",
        lambda *_args, **_kwargs: pytest.fail("无歧义部件命令不得等待 LLM"),
    )
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "_tool_request",
        lambda _component, action, *_args, **_kwargs: calls.append(action)
        or {"status": "success", "results_usable": True},
    )

    result = component_expert.component_expert_node(
        {
            "component_id": "turbine",
            "planning_mode": "deep",
            "user_input": (
                "生成3个涡轮气动设计方案并对最优方案进行几何可视化，"
                "不进行CFD、特性线和结构强度"
            ),
            "component_state": {},
            "task_results": {},
        }
    )

    assert calls == ["design", "evaluate", "visualize"]
    assert result["task_queue"] == ["design", "evaluate", "visualize"]


def test_fast_mode_skips_deep_planner_for_every_non_compressor_component(monkeypatch):
    monkeypatch.setattr(
        component_expert,
        "_deep_component_task_plan",
        lambda *_args, **_kwargs: pytest.fail("快速模式不得调用深度规划器"),
    )
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "_tool_request",
        lambda component, action, *_args, **_kwargs: {
            "status_query": True,
            "no_new_run": True,
            "component_id": component,
            "action": action,
        },
    )

    for component in ("performance", "turbine", "combustion"):
        result = component_expert.component_expert_node(
            {
                "component_id": component,
                "planning_mode": "fast",
                "user_input": "查询当前状态",
                "component_state": {},
                "task_results": {},
            }
        )
        assert result["planning_mode"] == "fast"
        assert result["task_queue"] == ["simulate"]


def test_combustion_multi_scheme_parameter_and_performance_tables_are_complete():
    candidates = [_combustion_candidate(1), _combustion_candidate(2)]
    component_state = {
        "selected_scheme_index": 1,
        "candidates": candidates,
        "design_params": candidates[0]["design_params"],
        "cfd_performance_by_scheme": {
            "1": {
                "metrics": {
                    "total_pressure_loss_pct": 4.2,
                    "temperature_rise_k": 905.0,
                    "combustion_efficiency_fraction": 0.982,
                }
            }
        },
    }

    report = component_expert._combustion_existing_report(
        "把所有燃烧室方案的设计参数和实际性能按照表格输出",
        component_state,
    )
    message = component_expert._combustion_summary_message("report", report)

    assert len(report["reported_candidates"]) == 2
    assert report["include_performance"] is True
    assert "| 2 | scheme_02 | 主燃孔 |" in message
    assert "| 方案 | CFD状态 | 全环空气流量 (kg/s) | 总压损失 (%) | 温升 (K) | 燃烧效率 |" in message
    assert "| 1 | 已有实际结果 | — | 4.2 | 905 | 98.2000% |" in message
    assert "| 2 | 尚未仿真 | — | — | — | — |" in message


def test_unified_combustion_table_query_keeps_only_chat_agent_visible(monkeypatch):
    from engine_agent.agents.shared import chat as shared_chat

    candidates = [_combustion_candidate(1), _combustion_candidate(2)]
    updates: list[tuple[str, str]] = []
    monkeypatch.setattr(
        component_expert,
        "_send_thinking",
        lambda message, kind: updates.append((message, kind)),
    )
    monkeypatch.setattr(
        component_expert,
        "_invoke",
        lambda *_args, **_kwargs: pytest.fail("只读表格查询不得调用工程工具"),
    )
    monkeypatch.setattr(
        shared_chat,
        "organize_structured_chat_answer",
        lambda _query, structured, _state: structured,
    )

    result = component_expert.unified_chat_expert_node(
        {
            "component_id": "combustion",
            "user_input": "把燃烧室设计参数按照表格输出",
            "language": "zh",
            "component_state": {
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": candidates[0]["design_params"],
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result["current_agent"] == AgentNames.CHAT_EXPERT
    assert result["task_queue"] == ["chat"]
    assert "| 1 | scheme_01 | 主燃孔 |" in result["final_result"]
    assert [kind for _, kind in updates] == ["plan"]


def test_combustion_multi_scheme_design_and_geometry_are_one_continuous_plan(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        if tool == "combustion_design_tool":
            candidates = [_combustion_candidate(index) for index in range(1, 6)]
            return {
                "run_id": "r_0000000000000401",
                "geometry_id": "scheme_01",
                "generated_count": 5,
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": candidates[0]["design_params"],
                "targets": dict(payload),
            }
        assert tool == "combustion_visualization_tool"
        scheme = int(str(payload["geometry_id"]).rsplit("_", 1)[1])
        return {
            "run_id": f"r_{scheme:016x}",
            "geometry_id": payload["geometry_id"],
            "visualization_path": f"/api/artifacts/a_combustion_{scheme:02d}",
            "visualization_json_path": f"/api/artifacts/a_combustion_scene_{scheme:02d}",
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "燃烧室生成5个方案，均进行几何可视化，不启动仿真",
            "component_state": {},
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result["task_queue"] == ["design", "visualize"]
    assert calls[0][0] == "combustion_design_tool"
    assert calls[0][1]["candidate_count"] == 5
    assert [tool for tool, _ in calls[1:]] == ["combustion_visualization_tool"] * 5
    assert len(result["component_state"]["candidates"]) == 5
    assert len(result["_visualization_all_schemes"]) == 5
    assert result["_component_intermediate_results"][0]["component_action"] == "design"
    intermediate_text = "\n".join(
        item["result"] for item in result["_component_intermediate_results"]
    )
    assert "共生成 5 个" in intermediate_text
    assert "共 5 个方案" in intermediate_text
    assert "所有任务已完成" in result["final_result"]


def test_combustion_followups_read_select_and_compare_without_new_runs(monkeypatch):
    calls: list[str] = []
    candidates = [_combustion_candidate(index) for index in range(1, 6)]
    state = {
        "target": {
            "efficiency_target": 0.98,
            "pressure_loss_target_pct": 5.0,
            "temperature_rise_target_k": 900.0,
            "air_mass_flow_kg_s": 0.17,
        },
        "geometry_id": "scheme_01",
        "selected_scheme_index": 1,
        "candidates": candidates,
        "design_params": candidates[0]["design_params"],
        "last_design_run_id": "r_0000000000000401",
    }
    monkeypatch.setattr(
        component_expert,
        "_invoke",
        lambda _component, tool, _payload, _state: calls.append(tool) or {},
    )
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)

    count = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "现在有几个方案？",
            "component_state": state,
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls == []
    assert "保存了 5 个" in count["final_result"]
    assert count["component_state"]["last_design_run_id"] == "r_0000000000000401"

    selected = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "选择方案2",
            "component_state": count["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls == []
    assert selected["component_state"]["selected_scheme_index"] == 2
    assert selected["component_state"]["geometry_id"] == "scheme_02"

    parameters = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "它的参数呢？",
            "component_state": selected["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls == []
    assert "方案2几何参数" in parameters["final_result"]
    assert "参考孔心" in parameters["final_result"]

    compared = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "方案2和方案4有什么区别？",
            "component_state": parameters["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls == []
    assert "方案2、4" in compared["final_result"]
    assert "方案4几何参数" in compared["final_result"]

    performance = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "当前方案的实际性能是多少？",
            "component_state": compared["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )
    assert calls == []
    assert "尚未执行设计点 Fluent 仿真" in performance["final_result"]
    assert "不会用目标值冒充实际性能" in performance["final_result"]


def test_combustion_simulation_is_explicit_and_uses_fixed_design_point(monkeypatch):
    calls: list[tuple[str, dict]] = []
    candidates = [_combustion_candidate(1), _combustion_candidate(2)]

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        return {
            "run_id": "r_0000000000000501",
            "geometry_id": payload["geometry_id"],
            "results_usable": True,
            "performance": {
                "metrics": {
                    "total_pressure_loss_pct": 4.2,
                    "temperature_rise_k": 905.0,
                    "combustion_efficiency_fraction": 0.982,
                }
            },
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    confirmation = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "对方案2启动固定工况仿真",
            "component_state": {
                "target": {
                    "efficiency_target": 0.98,
                    "pressure_loss_target_pct": 5.0,
                    "temperature_rise_target_k": 900.0,
                    "air_mass_flow_kg_s": 0.88,
                },
                "geometry_id": "scheme_01",
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": candidates[0]["design_params"],
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert confirmation["waiting_for_user"] is True
    assert calls == []
    result = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "确认",
            "component_state": confirmation["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert [tool for tool, _ in calls] == ["combustion_simulation_tool"]
    payload = calls[0][1]
    assert payload["geometry_id"] == "scheme_02"
    assert payload["air_mass_flow_kg_s"] == pytest.approx(0.17)
    assert payload["fuel_mass_flow_kg_s"] == pytest.approx(0.0032)
    assert payload["operating_pressure_pa"] == pytest.approx(183559.0)
    assert payload["cores"] == 24
    assert payload["iterations"] == 10
    assert result["component_state"]["selected_scheme_index"] == 2
    assert "方案2设计点实际性能" in result["final_result"]


def test_combustion_selection_can_continue_into_visualization(monkeypatch):
    calls: list[tuple[str, dict]] = []
    candidates = [_combustion_candidate(1), _combustion_candidate(2)]

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        assert tool == "combustion_visualization_tool"
        return {
            "run_id": "r_0000000000000601",
            "geometry_id": payload["geometry_id"],
            "visualization_path": "/api/artifacts/a_combustion_02",
            "visualization_json_path": "/api/artifacts/a_combustion_scene_02",
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    result = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "选择方案2并进行几何可视化",
            "component_state": {
                "geometry_id": "scheme_01",
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": candidates[0]["design_params"],
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert result["task_queue"] == ["evaluate", "visualize"]
    assert calls == [
        (
            "combustion_visualization_tool",
            {"geometry_id": "scheme_02", "scheme_index": 2},
        )
    ]
    assert result["component_state"]["selected_scheme_index"] == 2
    intermediate_text = "\n".join(
        item["result"] for item in result["_component_intermediate_results"]
    )
    assert "已将燃烧室方案2设为当前方案" in intermediate_text
    assert "燃烧室方案2的完整几何已加载" in intermediate_text
    assert "所有任务已完成" in result["final_result"]


def test_combustion_explicit_simulation_can_continue_into_performance_answer(monkeypatch):
    calls: list[tuple[str, dict]] = []
    candidates = [_combustion_candidate(1), _combustion_candidate(2)]

    def fake_invoke(_component, tool, payload, _state):
        calls.append((tool, dict(payload)))
        assert tool == "combustion_simulation_tool"
        return {
            "run_id": "r_0000000000000701",
            "geometry_id": payload["geometry_id"],
            "results_usable": True,
            "performance": {
                "metrics": {
                    "total_pressure_loss_pct": 4.2,
                    "temperature_rise_k": 905.0,
                    "combustion_efficiency_fraction": 0.982,
                }
            },
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    confirmation = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "对方案2进行固定工况仿真并告诉我实际性能",
            "component_state": {
                "geometry_id": "scheme_01",
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": candidates[0]["design_params"],
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert confirmation["task_queue"] == ["simulate", "evaluate"]
    assert confirmation["waiting_for_user"] is True
    assert calls == []
    result = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "确认",
            "component_state": confirmation["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert [tool for tool, _ in calls] == ["combustion_simulation_tool"]
    assert calls[0][1]["geometry_id"] == "scheme_02"
    assert calls[0][1]["cores"] == 24
    assert calls[0][1]["iterations"] == 10
    intermediate_text = "\n".join(
        item["result"] for item in result["_component_intermediate_results"]
    )
    assert "总压损失：4.2%" in intermediate_text
    assert "燃烧效率：98.2000%" in intermediate_text
    assert "所有任务已完成" in result["final_result"]


def test_combustion_all_scheme_simulation_can_compare_actual_performance(monkeypatch):
    calls: list[dict] = []
    candidates = [_combustion_candidate(1), _combustion_candidate(2)]

    def fake_invoke(_component, tool, payload, _state):
        assert tool == "combustion_simulation_tool"
        calls.append(dict(payload))
        scheme = int(payload["scheme_index"])
        return {
            "run_id": f"r_{scheme:016x}",
            "geometry_id": payload["geometry_id"],
            "performance": {
                "metrics": {
                    "total_pressure_loss_pct": 4.0 + scheme / 10,
                    "temperature_rise_k": 900.0 + scheme,
                    "combustion_efficiency_fraction": 0.98 + scheme / 1000,
                }
            },
        }

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    confirmation = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "全部方案仿真100轮并比较实际性能",
            "component_state": {
                "geometry_id": "scheme_01",
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": candidates[0]["design_params"],
            },
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert confirmation["task_queue"] == ["simulate", "evaluate"]
    assert confirmation["waiting_for_user"] is True
    assert calls == []
    result = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": "确认",
            "component_state": confirmation["component_state"],
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert [payload["scheme_index"] for payload in calls] == [1, 2]
    assert all(payload["cores"] == 24 for payload in calls)
    assert all(payload["iterations"] == 100 for payload in calls)
    intermediate_text = "\n".join(
        item["result"] for item in result["_component_intermediate_results"]
    )
    assert "方案1设计点实际性能" in intermediate_text
    assert "方案2设计点实际性能" in intermediate_text
    assert "所有任务已完成" in result["final_result"]


@pytest.mark.parametrize("requested_count", [0, 11])
def test_combustion_rejects_candidate_counts_outside_catalog(monkeypatch, requested_count):
    calls: list[str] = []
    monkeypatch.setattr(
        component_expert,
        "_invoke",
        lambda _component, tool, _payload, _state: calls.append(tool) or {},
    )
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)

    result = component_expert.component_expert_node(
        {
            "component_id": "combustion",
            "user_input": f"燃烧室生成{requested_count}个方案",
            "component_state": {},
            "task_results": {},
            "performance_by_scheme": {},
        }
    )

    assert calls == []
    assert "1–10" in result["final_result"]


def test_chief_designer_builds_explicit_cross_component_stage_plan() -> None:
    question = (
        "燃烧室生成2个方案并进行几何可视化，然后涡轮生成2个方案并进行性能评估，"
        "不启动CFD、结构强度和特性线"
    )

    assert component_expert._detect_overall_action(question, {}) == "multi_component"
    assert [
        (stage["component_id"], stage["action"])
        for stage in component_expert._cross_component_stage_plan(question)
    ] == [
        ("combustion", "design"),
        ("combustion", "visualize"),
        ("turbine", "design"),
        ("turbine", "evaluate"),
    ]


def test_cross_component_parameter_query_does_not_regenerate_design() -> None:
    question = "燃烧室读取方案1设计参数，然后涡轮执行性能评估，不启动仿真"

    assert component_expert._detect_overall_action(question, {}) == "multi_component"
    assert [
        (stage["component_id"], stage["action"])
        for stage in component_expert._cross_component_stage_plan(question)
    ] == [("combustion", "report"), ("turbine", "evaluate")]


def test_cross_component_plan_excludes_negated_geometry_and_simulation() -> None:
    question = (
        "燃烧室生成1个设计方案，然后涡轮生成1个设计方案并进行性能评估，"
        "不启动仿真、几何可视化、结构强度和特性线"
    )

    assert [
        (stage["component_id"], stage["action"])
        for stage in component_expert._cross_component_stage_plan(question)
    ] == [
        ("combustion", "design"),
        ("turbine", "design"),
        ("turbine", "evaluate"),
    ]


def test_cross_component_read_only_question_stays_unified_chat() -> None:
    question = "比较压气机和涡轮的实际性能并按表格输出，不启动任何任务"

    assert component_expert._is_explicit_multi_component_workflow(question) is False
    assert component_expert._detect_overall_action(question, {}) == "report"


def test_cross_component_workflow_dispatches_each_stage_and_workspace(monkeypatch) -> None:
    question = (
        "燃烧室生成2个方案并进行几何可视化，然后涡轮生成2个方案并进行性能评估，"
        "不启动CFD、结构强度和特性线"
    )
    task_events: list[dict[str, object]] = []
    agent_events: list[dict[str, object]] = []
    routed: list[tuple[str, str]] = []

    def fake_child(state):
        component = str(state["component_id"])
        action = str(state["_forced_component_action"])
        routed.append((component, action))
        index = len(routed)
        child_state = dict(state.get("component_state") or {})
        child_state.update(last_run_id=f"r_cross_{index}", last_action=action)
        return {
            "component_state": child_state,
            "component_workspaces": dict(state.get("component_workspaces") or {}),
            "run_id": f"r_cross_{index}",
            "final_result": f"{component}-{action}-完成",
        }

    monkeypatch.setattr(component_expert, "component_expert_node", fake_child)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    state = {
        "component_id": "performance",
        "execution_id": "cross_component_contract",
        "language": "zh",
        "component_workspaces": {},
        "task_results": {},
    }
    with bind_task_result_callback(task_events.append), bind_agent_status_callback(
        agent_events.append
    ):
        result = component_expert._run_cross_component_workflow(
            state,
            {},
            request_text=question,
        )

    assert routed == [
        ("combustion", "design"),
        ("combustion", "visualize"),
        ("turbine", "design"),
        ("turbine", "evaluate"),
    ]
    stage_events = [event for event in task_events if event.get("stage") == "task_result"]
    assert [event["component_id"] for event in stage_events] == [
        "combustion",
        "combustion",
        "turbine",
        "turbine",
    ]
    assert all(event.get("workspace_update") for event in stage_events)
    assert set(state["component_workspaces"]) == {"combustion", "turbine"}
    assert result["multi_component_workflow"]["status"] == "success"
    assert result["multi_component_workflow"]["task_queue"] == [
        "design",
        "visualize",
        "design_2",
        "evaluate",
    ]
    assert {
        event.get("component_id")
        for event in agent_events
        if event.get("stage") == "agent_status"
    } == {"combustion", "turbine"}


def test_cross_component_top_level_is_not_wrapped_as_overall_physics_task(
    monkeypatch,
) -> None:
    question = "燃烧室生成2个方案并可视化，然后涡轮生成2个方案并评估，不运行CFD"
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    monkeypatch.setattr(
        component_expert,
        "_run_cross_component_workflow",
        lambda state, *_args, **_kwargs: {
            "run_id": "r_cross_done",
            "summary": "跨部件动态任务编排完成",
            "results_usable": True,
            "multi_component_workflow": {
                "task_queue": ["design", "visualize", "design_2", "evaluate"],
                "task_subtypes": {},
                "stages": [{}, {}, {}, {}],
                "intermediate_results": [],
                "status": "success",
            },
        },
    )

    result = component_expert.component_expert_node(
        {
            "component_id": "performance",
            "planning_mode": "deep",
            "user_input": question,
            "component_state": {},
            "component_workspaces": {},
            "task_results": {},
        }
    )

    assert result["task_queue"] == ["design", "visualize", "design_2", "evaluate"]
    assert result["task_subtypes"] == {}
    assert result["current_task_index"] == 4
    assert result["current_agent"] == AgentNames.COORDINATOR
    assert result["last_task"] == "multi_component"


def test_cross_component_top_level_runs_real_child_routing_with_mocked_tools(
    monkeypatch,
) -> None:
    question = (
        "燃烧室生成2个方案并可视化，然后涡轮生成2个方案并评估，"
        "不运行CFD、结构强度和特性线"
    )
    calls: list[tuple[str, str]] = []

    def fake_invoke(component, tool, _payload, _state):
        calls.append((component, tool))
        if tool == "combustion_design_tool":
            candidates = [
                {
                    "scheme_index": index,
                    "geometry_id": f"scheme_{index}",
                    "design_params": {"main_hole_count": 30 + index},
                }
                for index in (1, 2)
            ]
            return {
                "run_id": "r_comb_design",
                "geometry_id": "scheme_1",
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": candidates[0]["design_params"],
            }
        if tool == "combustion_visualization_tool":
            return {
                "run_id": "r_comb_visual",
                "visualization_path": "/api/artifacts/a_comb_image",
                "visualization_json_path": "/api/artifacts/a_comb_json",
            }
        if tool == "turbine_design_tool":
            candidates = [
                {"scheme_index": index, "params_66d": [float(index)] * 66}
                for index in (1, 2)
            ]
            return {
                "run_id": "r_turb_design",
                "selected_scheme_index": 1,
                "params_66d": candidates[0]["params_66d"],
                "candidates": candidates,
            }
        if tool == "turbine_performance_evaluation_tool":
            return {
                "run_id": "r_turb_eval",
                "predicted_performance": {
                    "mass_flow_kg_s": 1.1,
                    "expansion_ratio": 1.8,
                    "isentropic_efficiency": 0.87,
                },
            }
        raise AssertionError(f"unexpected tool: {component}/{tool}")

    monkeypatch.setattr(component_expert, "_invoke", fake_invoke)
    monkeypatch.setattr(component_expert, "_send_thinking", lambda *_args: None)
    events: list[dict[str, object]] = []
    with bind_task_result_callback(events.append):
        result = component_expert.component_expert_node(
            {
                "component_id": "performance",
                "planning_mode": "deep",
                "execution_id": "cross_component_top_level_contract",
                "user_input": question,
                "component_state": {},
                "component_workspaces": {},
                "task_results": {},
            }
        )

    assert calls == [
        ("combustion", "combustion_design_tool"),
        ("combustion", "combustion_visualization_tool"),
        ("turbine", "turbine_design_tool"),
        ("turbine", "turbine_performance_evaluation_tool"),
    ]
    assert result["task_queue"] == ["design", "visualize", "design_2", "evaluate"]
    assert result["current_task_index"] == 4
    assert set(result["component_workspaces"]) == {"combustion", "turbine"}
    assert [
        event["component_id"]
        for event in events
        if event.get("stage") == "task_result"
    ] == ["combustion", "combustion", "turbine", "turbine"]


def test_compressor_design_stage_summary_reports_ranking_and_all_22d_parameters():
    names = list(BLADE_22D_PARAM_NAMES)
    target = {"MassOut": 0.88, "PressRatio": 4.64, "IsEff2": 0.754}
    designs = []
    for rank in range(1, 4):
        values = [rank + index / 1000.0 for index in range(22)]
        designs.append(
            {
                "rank": rank,
                "params_22d": values,
                "params_by_name": dict(zip(names, values, strict=True)),
                "predicted_performance": {
                    "MassOut": 0.82 + rank / 100.0,
                    "PressRatio": 4.64 + rank / 100.0,
                    "IsEff2": 0.74 + rank / 1000.0,
                },
                "MassOut_relative_error": 0.01 * rank,
                "PressRatio_relative_error": 0.002 * rank,
                "IsEff2_target_met": False,
                "feasible": rank == 1,
            }
        )

    summary = component_expert._summary_message(
        "compressor",
        "design",
        {
            "run_id": "r_00000000000000a1",
            "scheme_count": 3,
            "target_performance": target,
            "designs": designs,
        },
    )

    assert "共生成并保留 3 个候选方案" in summary
    assert "候选方案排序及代理模型预测性能" in summary
    assert "方案1（后续采用）" in summary
    assert "流量/压比约束" in summary
    assert "方案1的完整 22 维设计参数" in summary
    assert "方案2的完整 22 维设计参数" in summary
    assert "方案3的完整 22 维设计参数" in summary
    assert summary.count("`camber.coefficient[4]`") == 3
    assert "ViT 代理模型预测值，不是 CFD" in summary
    assert "r_00000000000000a1" in summary


def test_compressor_evaluation_stage_summary_reports_target_errors_and_source():
    summary = component_expert._summary_message(
        "compressor",
        "evaluate",
        {
            "run_id": "r_00000000000000a2",
            "scheme_index": 1,
            "target_performance": {
                "MassOut": 0.88,
                "PressRatio": 4.64,
                "IsEff2": 0.754,
            },
            "predictions": [
                {
                    "rank": 1,
                    "params_22d": [0.5] * 22,
                    "performance": {
                        "MassOut": 0.8358,
                        "PressRatio": 4.671,
                        "IsEff2": 0.748,
                    },
                    "MassOut_relative_error": 0.050227,
                    "PressRatio_relative_error": 0.006681,
                    "IsEff2_target_met": False,
                    "feasible": False,
                }
            ],
        },
    )

    assert "压气机性能评估完成，共复核 1 个方案" in summary
    assert "5.0227%" in summary
    assert "0.6681%" in summary
    assert "74.8000%" in summary
    assert "未达标" in summary
    assert "不满足" in summary
    assert "ViT 代理模型" in summary
    assert "不是 CFD 实际性能" in summary


def test_compressor_visualization_stage_summary_reports_sections_and_instances():
    summary = component_expert._summary_message(
        "compressor",
        "visualize",
        {
            "run_id": "r_00000000000000a3",
            "scheme_index": 1,
            "schema_version": "centrifugal-assembly-v1",
            "components": [
                "imp_main",
                "imp_spl",
                "diff_rad",
                "diff_ax",
                "hub",
                "shroud",
            ],
            "instance_counts": {
                "imp_main": 11,
                "imp_spl": 11,
                "diff_rad": 23,
                "diff_ax": 65,
                "hub": 1,
                "shroud": 1,
            },
            "diagnostic_summary": {
                "displayed_sections": {
                    "imp_main": ["叶根", "叶尖"],
                    "imp_spl": ["叶根", "叶尖"],
                    "diff_rad": ["叶根", "叶尖"],
                    "diff_ax": ["叶根", "叶尖"],
                }
            },
            "views": [
                {"label": "二维叶型截面与子午面"},
                {"label": "完整离心压气机三维造型"},
            ],
        },
    )

    assert "二维叶型截面与子午面" in summary
    assert "完整离心压气机三维造型" in summary
    assert "| 叶轮主叶片 (`imp_main`) | 叶根、叶尖 | 11 |" in summary
    assert "| 径向扩压器 (`diff_rad`) | 叶根、叶尖 | 23 |" in summary
    assert "| 轴向扩压器 (`diff_ax`) | 叶根、叶尖 | 65 |" in summary
    assert "| 机匣流道 (`shroud`) | 完整流道 | 1 |" in summary
    assert "centrifugal-assembly-v1" in summary


def test_compressor_solver_stage_summaries_report_convergence_and_result_scope():
    cfd_summary = component_expert._summary_message(
        "compressor",
        "simulate",
        {
            "run_id": "r_00000000000000a4",
            "scheme_index": 1,
            "results_usable": True,
            "results": {
                "mesh_pre": {
                    "domains": ["impeller", "diff_rad", "diff_ax"],
                    "minimum_iterations": 10,
                    "maximum_iterations": 10,
                },
                "post": {
                    "performance": {
                        "MassOut": 1.246,
                        "PressRatio": 4.342,
                        "IsEff2": 0.7108,
                    }
                },
                "solve": {
                    "usable": True,
                    "convergence_assessment": {
                        "converged": False,
                        "final_iteration": 10,
                        "worst_rms": 0.0036,
                        "worst_max": 0.34,
                    },
                },
            },
        },
    )
    structural_summary = component_expert._summary_message(
        "compressor",
        "structural",
        {
            "run_id": "r_00000000000000a5",
            "scheme_index": 1,
            "results": {
                "structural_solve": {
                    "message": "方案1结构强度分析成功完成",
                    "plt_files": ["artifact-manifest://plot"],
                    "stress_result_file": "artifact-manifest://stress",
                    "stress": {
                        "components": {
                            "Sx": {"maximum": 123.0, "minimum": -45.0},
                            "Seq": {"maximum": 321.5, "minimum": 2.1},
                        },
                        "max_equivalent": 321.5,
                        "min_equivalent": 2.1,
                        "unit": "solver_raw",
                        "verdict": "not_evaluated",
                    },
                    "conditions": {
                        "rotation_speed_rpm": 61000.0,
                        "rotation_speed_rad_s": 6387.905,
                        "density_kg_m3": 7850.0,
                        "youngs_modulus_pa": 2.1e11,
                        "poisson_ratio": 0.3,
                    },
                }
            },
        },
    )

    assert "impeller、diff_rad、diff_ax" in cfd_summary
    assert "流量：1.246" in cfd_summary
    assert "等熵效率：71.0800%" in cfd_summary
    assert "收敛判定：未收敛" in cfd_summary
    assert "最终迭代" not in cfd_summary
    assert "求解结果可用性：可用" in cfd_summary
    assert "结构强度分析成功完成" in structural_summary
    assert "应力结果文件：已生成" in structural_summary
    assert "| 应力分量 | 最大值 | 最小值 | 单位 |" in structural_summary
    assert "| Sx | 123 | -45 | solver_raw |" in structural_summary
    assert "| Seq | 321.5 | 2.1 | solver_raw |" in structural_summary
    assert "转速 61000 rpm / 6387.9 rad/s" in structural_summary
    assert "尚未评估安全裕度" in structural_summary


def test_turbine_design_and_evaluation_stage_summaries_keep_key_results():
    design_summary = component_expert._turbine_summary_message(
        "design",
        {
            "run_id": "r_00000000000000b1",
            "selected_scheme_index": 1,
            "candidate_count": 3,
            "params_66d": [index / 10.0 for index in range(66)],
            "candidates": [
                {
                    "scheme_index": scheme,
                    "params_66d": [scheme + index / 10.0 for index in range(66)],
                }
                for scheme in (1, 2, 3)
            ],
            "target": {
                "mass_flow_kg_s": 1.1,
                "expansion_ratio": 1.8,
                "isentropic_efficiency": 0.87,
            },
            "predicted_performance": {
                "mass_flow_kg_s": 1.09,
                "expansion_ratio": 1.81,
                "isentropic_efficiency": 0.865,
            },
        },
    )
    evaluation_summary = component_expert._turbine_summary_message(
        "evaluate",
        {
            "selected_scheme_index": 1,
            "predicted_performance": {
                "mass_flow_kg_s": 1.09,
                "expansion_ratio": 1.81,
                "isentropic_efficiency": 0.865,
            },
        },
    )
    structural_summary = component_expert._turbine_summary_message(
        "structural",
        {
            "selected_scheme_index": 1,
            "source_cfd_run_id": "r_00000000000000b2",
            "summary": {
                "mesh": {"nodes": 1200, "elements": 5000},
                "loads": {"rotation": True, "temperature": True, "pressure": False},
            },
            "stress": {
                "max_equivalent": 321.5,
                "min_equivalent": 2.1,
                "unit": "solver_raw",
                "verdict": "not_evaluated",
            },
        },
    )

    assert "共生成 3 个候选方案" in design_summary
    assert "完整 66 维气动设计参数" in design_summary
    assert "| 参数 | 方案1 | 方案2 | 方案3 |" in design_summary
    assert "`p66`" in design_summary
    assert "流量：1.09" in design_summary
    assert "流量：1.09" in evaluation_summary
    assert "等熵效率：86.5000%" in evaluation_summary
    assert "1200 个节点" in structural_summary
    assert "离心载荷、温度载荷" in structural_summary
    assert "| 等效应力 | 321.5 | 2.1 | solver_raw |" in structural_summary
    assert "尚未评估安全裕度" in structural_summary


def test_completed_whole_engine_state_drops_redundant_large_stage_payloads():
    oversized = "x" * (9 * 1024 * 1024)
    result = {
        "component_id": "performance",
        "run_id": "r_00000000000000f1",
        "pipeline_status": "success",
        "component_runs": {"turbine": "r_00000000000000f2"},
        "component_performance": {"turbine": {"efficiency": 0.87}},
        "summary": {"redundant_full_result": oversized},
        "whole_engine_pipeline": {
            "pipeline_status": "success",
            "stage_order": ["turbine.pipeline"],
            "stages": {
                "turbine.pipeline": {
                    "component_id": "turbine",
                    "tool": "turbine_simulation_tool",
                    "status": "success",
                    "result": {
                        "run_id": "r_00000000000000f2",
                        "redundant_full_result": oversized,
                    },
                }
            },
            "component_runs": {"turbine": "r_00000000000000f2"},
            "component_performance": {"turbine": {"efficiency": 0.87}},
        },
    }

    projected = component_expert._completed_integrated_result_projection(result)

    assert "summary" not in projected
    stage = projected["whole_engine_pipeline"]["stages"]["turbine.pipeline"]
    assert stage == {
        "component_id": "turbine",
        "tool": "turbine_simulation_tool",
        "status": "success",
        "run_id": "r_00000000000000f2",
    }
    assert projected["component_performance"]["turbine"]["efficiency"] == 0.87
    assert len(json.dumps(projected).encode("utf-8")) < 1024 * 1024
