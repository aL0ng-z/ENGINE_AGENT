from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from engine_agent.agents.compressor.simulation import (
    _apply_characteristic_presentations,
    _characteristic_plot_warnings,
)
from engine_agent.agents.session import ConversationMemory
from engine_agent.engineering.compressor.run_lifecycle import (
    _logical_result_directories,
)
from engine_agent.web.blueprints.sessions import _artifact_gallery
from engine_agent.web.services.progress import ProgressBroker


def test_characteristic_generate_plots_default_survives_clear_and_old_session_merge():
    memory = ConversationMemory()
    assert memory.get_simulation_config("characteristic")["generate_plots"] is True

    memory.current_state["simulation_config"]["characteristic"]["generate_plots"] = False
    memory.clear()
    assert memory.get_simulation_config("characteristic")["generate_plots"] is True

    restored_old = ConversationMemory.from_dict(
        {
            "current_state": {
                "simulation_config": {
                    "characteristic": {"pressure_step": 750},
                }
            }
        }
    )
    assert restored_old.get_simulation_config("characteristic") == {
        "mode": "line",
        "speed_fractions": [1.0],
        "design_speed_rpm": 22080.0,
        "initial_back_pressure": None,
        "pressure_step": 750,
        "min_choke_pressure": -10000,
        "max_stall_pressure": 20000,
        "max_iterations": 50,
        "binary_search_tolerance": 100,
        "generate_plots": True,
    }

    restored_disabled = ConversationMemory.from_dict(
        {
            "current_state": {
                "simulation_config": {
                    "characteristic": {"generate_plots": False},
                }
            }
        }
    )
    assert restored_disabled.get_simulation_config("characteristic")["generate_plots"] is False


def _speed(plot: str | None, *, success: bool = True) -> dict:
    return {"success": success, "plot_file": plot}


def test_characteristic_presentations_choose_one_plot_per_scheme_deterministically():
    all_results = [
        {
            "scheme_index": 4,
            "version": 1,
            "analysis_type": "characteristic",
            "result": {
                "multi_speed_plot": None,
                "speed_results": {
                    "0.8": _speed("/api/artifacts/a_4444444444444444"),
                    "0.9": _speed("/api/artifacts/a_4999999999999999"),
                },
            },
        },
        {
            "scheme_index": 2,
            "version": 3,
            "analysis_type": "characteristic",
            "result": {
                "multi_speed_plot": None,
                "speed_results": {
                    0.9: _speed("/api/artifacts/a_2999999999999999"),
                    "1.0": _speed("/api/artifacts/a_2222222222222222"),
                },
            },
        },
        {
            "scheme_index": 1,
            "version": 1,
            "analysis_type": "characteristic",
            "result": {
                "multi_speed_plot": "/api/artifacts/a_1111111111111111",
                "speed_results": {
                    1.0: _speed("/api/artifacts/a_1999999999999999"),
                },
            },
        },
        {
            "scheme_index": 3,
            "version": 1,
            "analysis_type": "characteristic",
            "result": {
                "multi_speed_plot": None,
                "speed_results": {1.0: _speed(None)},
            },
        },
    ]
    state = {}

    presentations = _apply_characteristic_presentations(state, all_results)

    assert presentations == [
        {
            "scheme": 1,
            "image_path": "/api/artifacts/a_1111111111111111",
            "json_path": None,
            "type": "characteristic",
        },
        {
            "scheme": 2,
            "image_path": "/api/artifacts/a_2222222222222222",
            "json_path": None,
            "type": "characteristic",
        },
        {
            "scheme": 4,
            "image_path": "/api/artifacts/a_4444444444444444",
            "json_path": None,
            "type": "characteristic",
        },
    ]
    assert state["visualization_path"] == "/api/artifacts/a_1111111111111111"
    assert state["_visualization_all_schemes"] == presentations

    untouched = {"sentinel": True}
    assert _apply_characteristic_presentations(untouched, []) == []
    assert untouched == {"sentinel": True}


def test_characteristic_presentations_fall_back_to_usable_partial_plot():
    state = {}

    presentations = _apply_characteristic_presentations(
        state,
        [
            {
                "scheme_index": 3,
                "version": 1,
                "analysis_type": "characteristic",
                "result": {
                    "status": "partial",
                    "speed_results": {
                        "0.9": {
                            "success": False,
                            "usable": True,
                            "status": "partial",
                            "plot_file": "/api/artifacts/a_3333333333333333",
                        }
                    },
                },
            }
        ],
    )

    assert presentations == [
        {
            "scheme": 3,
            "image_path": "/api/artifacts/a_3333333333333333",
            "json_path": None,
            "type": "characteristic",
        }
    ]


def test_characteristic_plot_warnings_are_sorted_for_user_projection():
    warnings = _characteristic_plot_warnings(
        [
            {
                "scheme_index": 2,
                "version": 1,
                "analysis_type": "characteristic",
                "result": {"plot_warnings": ["second"]},
            },
            {
                "scheme_index": 1,
                "version": 1,
                "analysis_type": "characteristic",
                "result": {"plot_warnings": ["first", " ", 3]},
            },
        ]
    )
    assert warnings == [(1, "first"), (2, "second")]


def test_characteristic_logical_directories_keep_scheme_root_and_speed_leaf(tmp_path: Path):
    bundle = tmp_path / "publication"
    scheme_root = (
        bundle / "engineering" / "characteristic_results" / "task_20260722_120000" / "scheme1_v1"
    )
    speed_root = scheme_root / "speed_90pct"
    speed_root.mkdir(parents=True)
    (scheme_root / "multi_speed_characteristic_1.png").write_bytes(b"merged")
    (speed_root / "characteristic_line_1.png").write_bytes(b"single")

    logical = _logical_result_directories(bundle)

    assert logical[scheme_root.relative_to(bundle).as_posix()] == "characteristic"
    assert logical[speed_root.relative_to(bundle).as_posix()] == "characteristic"


def _image_record(
    artifact_id: str,
    *,
    run_id: str | None,
    name: str,
    relative_path: str,
    kind: str = "characteristic_file",
) -> dict:
    return {
        "artifact_id": artifact_id,
        "run_id": run_id,
        "status": "ready",
        "is_directory": False,
        "media_type": "image/png",
        "name": name,
        "relative_path": relative_path,
        "kind": kind,
    }


def test_restored_gallery_keeps_one_representative_per_characteristic_run():
    records = [
        _image_record(
            "a_0000000000000001",
            run_id="r_other",
            name="blade.png",
            relative_path="runs/r_other/result/blade.png",
            kind="visualization",
        ),
        _image_record(
            "a_1000000000000001",
            run_id="r_char_1",
            name="characteristic_line_1.png",
            relative_path="runs/r_char_1/result/characteristic_line_1.png",
        ),
        _image_record(
            "a_1000000000000002",
            run_id="r_char_1",
            name="multi_speed_characteristic_1.png",
            relative_path="runs/r_char_1/result/multi_speed_characteristic_1.png",
        ),
        _image_record(
            "a_2000000000000001",
            run_id="r_char_2",
            name="characteristic_line_2.png",
            relative_path="runs/r_char_2/result/scheme2_v1/speed_90pct/characteristic_line_2.png",
        ),
        _image_record(
            "a_2000000000000002",
            run_id="r_char_2",
            name="characteristic_line_2.png",
            relative_path="runs/r_char_2/result/scheme2_v1/characteristic_line_2.png",
        ),
    ]

    class Repository:
        @staticmethod
        def list_artifacts(*, session_id: str):
            assert session_id == "session-characteristic"
            return records

    services = SimpleNamespace(
        container=SimpleNamespace(session_repository=Repository()),
        artifacts=SimpleNamespace(resolve_artifact=lambda artifact_id: (Path(artifact_id), {})),
    )

    gallery = _artifact_gallery(services, "session-characteristic")

    assert [item["artifact_id"] for item in gallery] == [
        "a_0000000000000001",
        "a_1000000000000002",
        "a_2000000000000002",
    ]
    assert gallery[0]["type"] == "visualization"
    assert [item["type"] for item in gallery[1:]] == [
        "characteristic",
        "characteristic",
    ]


def test_frontend_uses_characteristic_scheme_type_for_gallery():
    project_root = Path(__file__).resolve().parents[2]
    progress = (
        project_root / "src" / "engine_agent" / "web" / "static" / "js" / "app" / "progress.js"
    ).read_text(encoding="utf-8")

    assert "scheme => scheme.type === 'characteristic'" in progress
    assert "type: scheme.type || galleryTaskType" in progress
    assert "setGalleryImages(galleryItems, galleryTaskType)" in progress


def test_characteristic_progress_projects_plan_point_and_terminal_fields():
    broker = ProgressBroker()
    payload = {
        "stage": "characteristic_progress",
        "event": "point_complete",
        "scheme_index": 2,
        "planned_speeds": [0.7, 0.8, 0.9, 1.0],
        "total_speeds": 4,
        "max_case_budget": 404,
        "speed_index": 2,
        "speed_fraction": 0.8,
        "rpm": 17664,
        "pressure": 7000,
        "direction": "stall",
        "completed_cases": 23,
        "actual_points": 20,
        "cache_hits": 3,
        "num_points": 8,
        "stop_reason": "max_pressure",
        "successful_lines": 1,
        "failed_lines": 1,
        "partial_lines": 1,
        "cancelled_lines": 2,
        "status": "partial",
        "progress": 6,
        "message": "point complete",
    }

    broker.forward_engineering_event("characteristic-fields", payload)

    event = json.loads(broker.backlogs["characteristic-fields"][0])
    for field in (
        "event",
        "scheme_index",
        "planned_speeds",
        "total_speeds",
        "max_case_budget",
        "speed_index",
        "speed_fraction",
        "rpm",
        "pressure",
        "direction",
        "completed_cases",
        "actual_points",
        "cache_hits",
        "num_points",
        "stop_reason",
        "successful_lines",
        "failed_lines",
        "partial_lines",
        "cancelled_lines",
        "status",
    ):
        assert event[field] == payload[field]


def test_frontend_handles_characteristic_execution_events_with_safe_percentages():
    project_root = Path(__file__).resolve().parents[2]
    progress = (
        project_root / "src" / "engine_agent" / "web" / "static" / "js" / "app" / "progress.js"
    ).read_text(encoding="utf-8")

    for event_name in (
        "plan_ready",
        "point_complete",
        "speed_failed",
        "completed",
    ):
        assert f"charEvent === '{event_name}'" in progress
    assert "function characteristicProgressPercent" in progress
    assert "if (safeTotal <= 0)" in progress
    assert "Number.isFinite(numeric)" in progress
    assert "(fraction * 100).toPrecision(12)" in progress
    assert "(fraction * 100).toFixed(0)" not in progress
    assert "successful_lines" in progress
    assert "failed_lines" in progress
    assert "partial_lines" in progress
    assert "cancelled_lines" in progress
    assert "characteristicStatus === 'partial'" in progress
