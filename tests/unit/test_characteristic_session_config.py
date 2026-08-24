from __future__ import annotations

from engine_agent.agents.session.model import ConversationMemory
from engine_agent.agents.shared.chat import (
    _check_and_handle_param_modification,
    _execute_simulation_config_modification,
)
from engine_agent.agents.state import CHARACTERISTIC_CONFIG_DEFAULTS


def test_characteristic_config_update_only_invalidates_characteristic_results() -> None:
    memory = ConversationMemory()
    memory.current_state["scheme_versions"] = {
        "task_20260724_010000::1": {"current_version": 1, "versions": []}
    }
    speeds = [0.7, 0.8, 0.9, 1.0]

    handled, result = _execute_simulation_config_modification(
        {},
        "characteristic",
        {
            "模式": "map",
            "转速比例": speeds,
            "背压步长": 500,
            "二分精度": 50,
        },
        memory,
    )
    speeds.append(1.1)

    assert handled is True
    assert result["success"] is True
    config = memory.get_simulation_config("characteristic")
    assert config["mode"] == "map"
    assert config["speed_fractions"] == [0.7, 0.8, 0.9, 1.0]
    assert config["pressure_step"] == 500
    assert config["binary_search_tolerance"] == 50
    assert set(memory.current_state["pending_recalculation"]) == {"characteristic"}
    assert memory.needs_recalculation(
        "characteristic",
        "task_20260724_010000",
        1,
    )
    assert not memory.needs_recalculation("cfd", "task_20260724_010000", 1)
    assert not memory.needs_recalculation("structural", "task_20260724_010000", 1)


def test_characteristic_speed_map_sentence_is_handled_without_llm() -> None:
    memory = ConversationMemory()

    handled, result = _check_and_handle_param_modification(
        {},
        "将特性图转速设置为70%、80%、90%、100%",
        memory,
    )

    assert handled is True
    assert result["success"] is True
    assert memory.get_simulation_config("characteristic")["speed_fractions"] == [
        0.7,
        0.8,
        0.9,
        1.0,
    ]
    assert memory.get_simulation_config("characteristic")["mode"] == "map"


def test_characteristic_config_rejects_single_speed_map_and_fractional_pressure() -> None:
    memory = ConversationMemory()

    _handled, single_speed = _execute_simulation_config_modification(
        {},
        "characteristic",
        {"mode": "map", "speed_fractions": [1.0]},
        memory,
    )
    _handled, fractional_pressure = _execute_simulation_config_modification(
        {},
        "characteristic",
        {"pressure_step": 100.5},
        memory,
    )

    assert single_speed["success"] is False
    assert "至少需要两个" in single_speed["message"]
    assert fractional_pressure["success"] is False
    assert "整数" in fractional_pressure["message"]


def test_simulation_config_getter_returns_a_detached_snapshot() -> None:
    memory = ConversationMemory()

    snapshot = memory.get_simulation_config("characteristic")
    snapshot["speed_fractions"].append(0.8)
    snapshot["pressure_step"] = 9999

    current = memory.get_simulation_config("characteristic")
    assert current["speed_fractions"] == [1.0]
    assert current["pressure_step"] == 1000


def test_legacy_characteristic_config_migrates_to_canonical_fields() -> None:
    restored = ConversationMemory.from_dict(
        {
            "current_state": {
                "simulation_config": {
                    "characteristic": {
                        "pressure_step": 800,
                        "max_iterations": 40,
                        "speed_fractions": [1.0],
                        "design_angular_velocity": 22500.0,
                        "initial_pressure": 6500,
                        "convergence_target": 1e-5,
                        "generate_plots": False,
                    }
                }
            }
        }
    )

    config = restored.get_simulation_config("characteristic")
    assert set(config) == set(CHARACTERISTIC_CONFIG_DEFAULTS)
    assert config["design_speed_rpm"] == 22500.0
    assert config["initial_back_pressure"] == 6500
    assert config["pressure_step"] == 800
    assert config["generate_plots"] is False
    assert "design_angular_velocity" not in config
    assert "initial_pressure" not in config
    assert "convergence_target" not in config


def test_legacy_multi_speed_config_is_migrated_to_map_mode() -> None:
    restored = ConversationMemory.from_dict(
        {
            "current_state": {
                "simulation_config": {
                    "characteristic": {
                        "speed_fractions": [0.7, 0.8, 0.9, 1.0],
                    }
                }
            }
        }
    )

    config = restored.get_simulation_config("characteristic")
    assert config["mode"] == "map"
    assert config["speed_fractions"] == [0.7, 0.8, 0.9, 1.0]


def test_characteristic_history_preserves_partial_line_status_and_stop_reasons() -> None:
    memory = ConversationMemory()

    memory.record_characteristic_task(
        scheme_index=1,
        status="partial",
        config_used={"mode": "line", "speed_fractions": [1.0]},
        speed_results={
            "1.0": {
                "success": False,
                "usable": True,
                "status": "partial",
                "data": [{"BackPressure": 6000, "MassFlow": 2.0}],
                "stop_reasons": {"stall": "stopped", "choke": "min_pressure"},
            }
        },
        task_id="task_20260724_010000",
        version=1,
    )

    line = memory.current_state["characteristic_results"]["task_20260724_010000::scheme1_v1"][
        "speed_results"
    ]["1.0"]
    assert line["status"] == "partial"
    assert line["success"] is False
    assert line["usable"] is True
    assert line["stop_reasons"] == {
        "stall": "stopped",
        "choke": "min_pressure",
    }


def test_characteristic_history_is_isolated_by_design_task_identity() -> None:
    memory = ConversationMemory()
    memory.current_state.update(
        {
            "cfd_performance::task_20260724_010000::scheme1_v1": {"mass_flow_rate": 2.0},
            "cfd_performance::task_20260724_020000::scheme1_v1": {"mass_flow_rate": 3.0},
            "structural_stress::task_20260724_010000::scheme1_v1": {"Seq": {"max": 100.0}},
            "structural_stress::task_20260724_020000::scheme1_v1": {"Seq": {"max": 200.0}},
        }
    )

    for task_id, mass_flow in (
        ("task_20260724_010000", 2.0),
        ("task_20260724_020000", 3.0),
    ):
        memory.record_characteristic_task(
            scheme_index=1,
            status="success",
            config_used={"mode": "line", "speed_fractions": [1.0]},
            speed_results={
                "1.0": {
                    "success": True,
                    "usable": True,
                    "status": "success",
                    "data": [{"BackPressure": 6000, "MassFlow": mass_flow}],
                }
            },
            task_id=task_id,
            version=1,
        )

    characteristic_results = memory.current_state["characteristic_results"]
    assert set(characteristic_results) == {
        "task_20260724_010000::scheme1_v1",
        "task_20260724_020000::scheme1_v1",
    }
    assert (
        characteristic_results["task_20260724_010000::scheme1_v1"]["speed_results"]["1.0"][
            "operating_points"
        ][0]["MassFlow"]
        == 2.0
    )
    assert (
        characteristic_results["task_20260724_020000::scheme1_v1"]["speed_results"]["1.0"][
            "operating_points"
        ][0]["MassFlow"]
        == 3.0
    )
    assert set(memory.current_state["performance_comparison"]) == {
        "task_20260724_010000::scheme1_v1",
        "task_20260724_020000::scheme1_v1",
    }
    first_comparison = memory.current_state["performance_comparison"][
        "task_20260724_010000::scheme1_v1"
    ]
    second_comparison = memory.current_state["performance_comparison"][
        "task_20260724_020000::scheme1_v1"
    ]
    assert first_comparison["cfd_result"]["mass_flow_rate"] == 2.0
    assert second_comparison["cfd_result"]["mass_flow_rate"] == 3.0
    assert first_comparison["structural"]["Seq"]["max"] == 100.0
    assert second_comparison["structural"]["Seq"]["max"] == 200.0
