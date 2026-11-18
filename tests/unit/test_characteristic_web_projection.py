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
from engine_agent.web.blueprints.sessions import (
    _artifact_gallery,
    _chat_image_artifacts,
    _merge_chat_images,
    _state_chat_image_artifacts,
)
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
        "design_speed_rpm": 61000.0,
        "initial_back_pressure": None,
        "pressure_step": 750,
        "min_choke_pressure": 100000,
        "max_stall_pressure": 250000,
        "max_iterations": 50,
        "binary_search_tolerance": 500,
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
            name="wp100_compressor_speed_100.png",
            relative_path="runs/r_char_1/result/wp100_compressor_speed_100.png",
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
    assert [item["label"] for item in gallery[1:]] == [
        "100% 转速特性图",
        "100% 转速特性图",
    ]
    assert all("wp100" not in item["label"].casefold() for item in gallery)


def test_restored_gallery_pairs_turbine_preview_with_scene_json():
    records = [
        _image_record(
            "a_3000000000000001",
            run_id="r_turbine",
            name="turbine_geometry.png",
            relative_path="runs/r_turbine/result/turbine_geometry.png",
            kind="visualization",
        ),
        _image_record(
            "a_3000000000000003",
            run_id="r_turbine",
            name="turbine_performance.png",
            relative_path="runs/r_turbine/result/turbine_performance.png",
            kind="turbine_simulation_file",
        ),
        {
            "artifact_id": "a_3000000000000002",
            "run_id": "r_turbine",
            "status": "ready",
            "is_directory": False,
            "media_type": "application/json",
            "name": "turbine_geometry.json",
            "relative_path": "runs/r_turbine/result/turbine_geometry.json",
            "kind": "visualization",
        },
    ]

    class Repository:
        @staticmethod
        def list_artifacts(*, session_id: str):
            assert session_id == "session-turbine"
            return records

    services = SimpleNamespace(
        container=SimpleNamespace(session_repository=Repository()),
        artifacts=SimpleNamespace(resolve_artifact=lambda artifact_id: (Path(artifact_id), {})),
    )

    gallery = _artifact_gallery(services, "session-turbine")

    assert gallery == [
        {
            "artifact_id": "a_3000000000000001",
            "path": "/api/artifacts/a_3000000000000001",
            "label": "turbine_geometry.png",
            "type": "visualization",
            "json_artifact_id": "a_3000000000000002",
            "jsonPath": "/api/artifacts/a_3000000000000002",
        }
    ]


def test_restored_gallery_hides_all_b2b_contour_images():
    records = [
        _image_record(
            "a_3100000000000001",
            run_id="r_turbine_b2b",
            name="turbine_mach_50span_raw.png",
            relative_path="runs/r_turbine_b2b/result/turbine_mach_50span_raw.png",
            kind="turbine_b2b_postprocess_file",
        ),
        _image_record(
            "a_3100000000000002",
            run_id="r_turbine_b2b",
            name="turbine_mach_50span.png",
            relative_path="runs/r_turbine_b2b/result/turbine_mach_50span.png",
            kind="b2b_contour",
        ),
    ]

    class Repository:
        @staticmethod
        def list_artifacts(*, session_id: str):
            assert session_id == "session-turbine-b2b"
            return records

    services = SimpleNamespace(
        container=SimpleNamespace(session_repository=Repository()),
        artifacts=SimpleNamespace(resolve_artifact=lambda artifact_id: (Path(artifact_id), {})),
    )

    gallery = _artifact_gallery(services, "session-turbine-b2b")

    assert gallery == []
    chat_images = _chat_image_artifacts(services, "session-turbine-b2b")
    assert [item["artifact_id"] for item in chat_images] == [
        "a_3100000000000001",
        "a_3100000000000002",
    ]


def test_combustion_selected_field_image_restores_as_chat_only_and_deduplicates():
    services = SimpleNamespace(
        artifacts=SimpleNamespace(
            resolve_artifact=lambda artifact_id: (Path(artifact_id), {})
        )
    )
    state_images = _state_chat_image_artifacts(
        services,
        {
            "chat_image_history": [
                {
                    "artifact_id": "a_3200000000000001",
                    "label": "燃烧室出口表面流场",
                }
            ]
        },
    )
    merged = _merge_chat_images(
        [
            {
                "artifact_id": "a_3200000000000001",
                "path": "/api/artifacts/a_3200000000000001",
                "label": "已有图片",
            }
        ],
        state_images,
    )

    assert state_images == [
        {
            "artifact_id": "a_3200000000000001",
            "path": "/api/artifacts/a_3200000000000001",
            "label": "燃烧室出口表面流场",
            "turn_id": None,
        }
    ]
    assert len(merged) == 1


def test_overall_workspace_hides_standalone_engine_image_but_keeps_assembly():
    records = [
        _image_record(
            "a_3300000000000001",
            run_id="r_overall_image",
            name="engine_cutaway.png",
            relative_path="runs/r_overall_image/result/engine_cutaway.png",
            kind="overall_engine_image",
        ),
        _image_record(
            "a_3300000000000002",
            run_id="r_overall_assembly",
            name="whole_engine_assembly.png",
            relative_path="runs/r_overall_assembly/result/whole_engine_assembly.png",
            kind="overall_engine_geometry_preview",
        ),
    ]

    class Repository:
        @staticmethod
        def list_artifacts(*, session_id: str):
            assert session_id == "session-overall-gallery"
            return records

        @staticmethod
        def list_runs(*, session_id: str):
            assert session_id == "session-overall-gallery"
            return [
                {
                    "run_id": "r_overall_image",
                    "kind": "performance_design",
                    "metadata": {"component_id": "performance"},
                },
                {
                    "run_id": "r_overall_assembly",
                    "kind": "performance_visualization",
                    "metadata": {"component_id": "performance"},
                },
            ]

    services = SimpleNamespace(
        container=SimpleNamespace(session_repository=Repository()),
        artifacts=SimpleNamespace(resolve_artifact=lambda artifact_id: (Path(artifact_id), {})),
    )

    gallery = _artifact_gallery(services, "session-overall-gallery", "performance")

    assert [item["artifact_id"] for item in gallery] == ["a_3300000000000002"]


def test_restored_gallery_keeps_optimization_curve_and_hides_solver_diagnostics():
    records = [
        _image_record(
            "a_3200000000000001",
            run_id="r_simulation",
            name="flow_contour.png",
            relative_path="runs/r_simulation/result/postprocess/flow_contour.png",
            kind="simulation_file",
        ),
        _image_record(
            "a_3200000000000002",
            run_id="r_simulation",
            name="convergence.png",
            relative_path="runs/r_simulation/result/cfd/solve/design_point/convergence.png",
            kind="simulation_file",
        ),
        _image_record(
            "a_3200000000000003",
            run_id="r_simulation",
            name="optimization_convergence.png",
            relative_path="runs/r_simulation/result/optimization/optimization_convergence.png",
            kind="optimization_file",
        ),
        _image_record(
            "a_3200000000000004",
            run_id="r_simulation",
            name="residuals.png",
            relative_path="runs/r_simulation/result/postprocess/residuals.png",
            kind="combustion_simulation_file",
        ),
        _image_record(
            "a_3200000000000005",
            run_id="r_simulation",
            name="scheme1_performance_history.png",
            relative_path="runs/r_simulation/logs/cfd/convergence/case/scheme1_performance_history.png",
            kind="cfd_log_file",
        ),
    ]

    class Repository:
        @staticmethod
        def list_artifacts(*, session_id: str):
            assert session_id == "session-diagnostics"
            return records

    services = SimpleNamespace(
        container=SimpleNamespace(session_repository=Repository()),
        artifacts=SimpleNamespace(resolve_artifact=lambda artifact_id: (Path(artifact_id), {})),
    )

    gallery = _artifact_gallery(services, "session-diagnostics")

    assert [item["artifact_id"] for item in gallery] == [
        "a_3200000000000001",
        "a_3200000000000003",
    ]
    assert gallery[1]["type"] == "optimization"


def test_combustion_restore_keeps_only_latest_geometry_batch_and_scheme_labels():
    records = [
        _image_record(
            "a_4000000000000001",
            run_id="r_combustion_design",
            name="combustor_geometry.png",
            relative_path="runs/r_combustion_design/result/combustor_geometry.png",
            kind="combustion_geometry_preview",
        ),
        _image_record(
            "a_4000000000000002",
            run_id="r_combustion_old",
            name="combustor_geometry.png",
            relative_path="runs/r_combustion_old/result/combustor_geometry.png",
            kind="combustion_geometry_preview",
        ),
        _image_record(
            "a_4000000000000003",
            run_id="r_combustion_latest_1",
            name="combustor_geometry.png",
            relative_path="runs/r_combustion_latest_1/result/combustor_geometry.png",
            kind="combustion_geometry_preview",
        ),
        _image_record(
            "a_4000000000000004",
            run_id="r_combustion_latest_2",
            name="combustor_geometry.png",
            relative_path="runs/r_combustion_latest_2/result/combustor_geometry.png",
            kind="combustion_geometry_preview",
        ),
    ]
    runs = [
        {
            "run_id": "r_combustion_latest_2",
            "kind": "combustion_visualization",
            "turn_id": "turn_latest",
            "scheme_index": 2,
            "status": "succeeded",
            "created_at": "2026-08-30T13:01:00+00:00",
            "metadata": {"component_id": "combustion"},
        },
        {
            "run_id": "r_combustion_latest_1",
            "kind": "combustion_visualization",
            "turn_id": "turn_latest",
            "scheme_index": 1,
            "status": "succeeded",
            "created_at": "2026-08-30T13:00:00+00:00",
            "metadata": {"component_id": "combustion"},
        },
        {
            "run_id": "r_combustion_old",
            "kind": "combustion_visualization",
            "turn_id": "turn_old",
            "scheme_index": 1,
            "status": "succeeded",
            "created_at": "2026-08-30T12:00:00+00:00",
            "metadata": {"component_id": "combustion"},
        },
        {
            "run_id": "r_combustion_design",
            "kind": "combustion_design",
            "turn_id": "turn_design",
            "scheme_index": 1,
            "status": "succeeded",
            "created_at": "2026-08-30T11:00:00+00:00",
            "metadata": {"component_id": "combustion"},
        },
    ]

    class Repository:
        @staticmethod
        def list_artifacts(*, session_id: str):
            assert session_id == "session-combustion"
            return records

        @staticmethod
        def list_runs(*, session_id: str):
            assert session_id == "session-combustion"
            return runs

    services = SimpleNamespace(
        container=SimpleNamespace(session_repository=Repository()),
        artifacts=SimpleNamespace(resolve_artifact=lambda artifact_id: (Path(artifact_id), {})),
    )

    gallery = _artifact_gallery(services, "session-combustion", "combustion")

    assert [item["artifact_id"] for item in gallery] == [
        "a_4000000000000003",
        "a_4000000000000004",
    ]
    assert [item["label"] for item in gallery] == ["方案1", "方案2"]
    assert all(item["type"] == "visualization" for item in gallery)


def test_combustion_cfd_contours_restore_under_simulation_not_geometry():
    records = [
        _image_record(
            "a_4100000000000001",
            run_id="r_combustion_simulation",
            name="mid_total_temperature.png",
            relative_path="runs/r_combustion_simulation/postprocess/mid_total_temperature.png",
            kind="combustion_simulation_file",
        ),
        _image_record(
            "a_4100000000000002",
            run_id="r_combustion_simulation",
            name="surface_fields.png",
            relative_path="runs/r_combustion_simulation/postprocess/surface_fields.png",
            kind="combustion_simulation_file",
        ),
    ]
    runs = [
        {
            "run_id": "r_combustion_simulation",
            "kind": "combustion_simulation",
            "turn_id": "turn_cfd",
            "scheme_index": 1,
            "status": "succeeded",
            "created_at": "2026-09-01T10:00:00+00:00",
            "metadata": {"component_id": "combustion"},
        }
    ]

    class Repository:
        @staticmethod
        def list_artifacts(*, session_id: str):
            assert session_id == "session-combustion-cfd"
            return records

        @staticmethod
        def list_runs(*, session_id: str):
            assert session_id == "session-combustion-cfd"
            return runs

    services = SimpleNamespace(
        container=SimpleNamespace(session_repository=Repository()),
        artifacts=SimpleNamespace(resolve_artifact=lambda artifact_id: (Path(artifact_id), {})),
    )

    gallery = _artifact_gallery(services, "session-combustion-cfd", "combustion")

    assert [item["artifact_id"] for item in gallery] == [
        "a_4100000000000001",
        "a_4100000000000002",
    ]
    assert all(item["type"] == "simulation" for item in gallery)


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
    assert "formatEngineeringNumber(fraction * 100)" in progress
    assert "(fraction * 100).toFixed(0)" not in progress
    assert "successful_lines" in progress
    assert "failed_lines" in progress
    assert "partial_lines" in progress
    assert "cancelled_lines" in progress
    assert "characteristicStatus === 'partial'" in progress
