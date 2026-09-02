from __future__ import annotations

import json
import shutil

import pytest
from PIL import Image

from engine_agent.agents import component_expert
from engine_agent.agents.session.repository import SqliteSessionRepository
from engine_agent.engineering.performance.component import build_performance_component
from engine_agent.engineering.performance.geometry_preview import (
    WHOLE_ENGINE_COMPOSITE_VERSION,
    WHOLE_ENGINE_SCHEMA_VERSION,
    build_whole_engine_composite_preview,
    build_whole_engine_scene_from_files,
)
from engine_agent.engineering.component_runtime import (
    begin_component_run,
    publish_component_run,
)
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.platform.run_manager import RunManager
from engine_agent.tooling import ExecutionContext, TaskStatus


def _mesh(*, z_max: float = 1.0) -> dict:
    return {
        "vertices": [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, z_max],
        ],
        "indices": [[0, 1, 2]],
    }


def _rotation_identity() -> list[float]:
    return [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]


def _write_sources(root) -> dict[str, object]:
    data_root = root / "data"
    data_root.mkdir(parents=True)
    for filename, schema in (
        ("compressor.json", "centrifugal-assembly-v1"),
        ("turbine.json", "turbine-assembly-v1"),
    ):
        is_turbine = filename == "turbine.json"
        (data_root / filename).write_text(
            json.dumps(
                {
                    "schema_version": schema,
                    "bounds": {
                        "min": [0.0, 0.0, 0.0],
                        "max": [1.0, 1.0, 40.0 if is_turbine else 1.0],
                    },
                    "components": [
                        {
                            "id": "row",
                            "mesh": _mesh(z_max=40.0 if is_turbine else 1.0),
                            "periodicity": 1,
                            "instances": [_rotation_identity()],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
    (data_root / "combustion.json").write_text(
        json.dumps(
            {
                "schema_version": "combustor-assembly-v1",
                "bounds": {
                    "minimum": [2.0, -1.0, -1.0],
                    "maximum": [3.0, 1.0, 1.0],
                },
                "mesh": {
                    "vertices": [
                        [2.0, -1.0, -1.0],
                        [3.0, -1.0, -1.0],
                        [2.0, 1.0, 1.0],
                    ],
                    "indices": [[0, 1, 2]],
                },
            }
        ),
        encoding="utf-8",
    )
    return {
        "compressor": data_root / "compressor.json",
        "combustion": data_root / "combustion.json",
        "turbine": data_root / "turbine.json",
    }


def test_whole_engine_scene_embeds_three_validated_component_scenes(tmp_path):
    source_root = tmp_path / "preview"
    source_paths = _write_sources(source_root)
    original_sources = {
        component: path.read_bytes()
        for component, path in source_paths.items()
    }
    output = tmp_path / "result" / "whole_engine_assembly.json"

    scene = build_whole_engine_scene_from_files(
        source_paths,
        output,
        provenance={"overall_run_id": "r_0123456789abcdef"},
    )

    assert scene["schema_version"] == WHOLE_ENGINE_SCHEMA_VERSION
    assert scene["source_mode"] == "current-session-component-artifacts"
    assert [item["id"] for item in scene["components"]] == [
        "compressor",
        "combustion",
        "turbine",
    ]
    assert scene["components"][1]["coordinate_mapping"] == [1, 2, 0]
    assert scene["components"][1]["sector_instances"] == 5
    assert scene["assembly_adjustments"]["combustion"] == {
        "mode": "assembly-display-only",
        "translation_mm": [0.0, 0.0, 25.0],
        "source_axial_range_mm": [2.0, 3.0],
        "assembly_axial_range_mm": [27.0, 28.0],
    }
    assert scene["assembly_adjustments"]["turbine"] == {
        "mode": "assembly-display-only",
        "inlet_trim_mm": 20.0,
        "source_axial_range_mm": [0.0, 40.0],
        "assembly_axial_range_mm": [20.0, 40.0],
    }
    turbine_source = scene["components"][2]["assembly_data"]
    assert turbine_source["bounds"]["min"][2] == pytest.approx(20.0)
    assert min(
        vertex[2]
        for component in turbine_source["components"]
        for vertex in component["mesh"]["vertices"]
    ) == pytest.approx(20.0)
    assert scene["default_view"]["layout"] == "four-panel-interactive-v1"
    assert scene["default_view"]["panels"] == [
        "compressor",
        "combustion",
        "turbine",
        "assembly",
    ]
    assert scene["bounds"]["min"] == pytest.approx([-2**0.5, -2**0.5, 0.0])
    assert scene["bounds"]["max"] == pytest.approx([2**0.5, 2**0.5, 40.0])
    assert json.loads(output.read_text(encoding="utf-8")) == scene
    assert {
        component: path.read_bytes()
        for component, path in source_paths.items()
    } == original_sources


def test_whole_engine_scene_rejects_a_broken_source_mesh(tmp_path):
    source_root = tmp_path / "preview"
    source_paths = _write_sources(source_root)
    compressor_path = source_root / "data" / "compressor.json"
    compressor = json.loads(compressor_path.read_text(encoding="utf-8"))
    compressor["components"][0]["mesh"]["indices"] = [[0, 1, 99]]
    compressor_path.write_text(json.dumps(compressor), encoding="utf-8")

    with pytest.raises(ValueError, match="无效顶点"):
        build_whole_engine_scene_from_files(source_paths, tmp_path / "scene.json")


def test_whole_engine_static_preview_uses_three_top_panels_and_bottom_assembly(
    tmp_path,
):
    colors = {
        "compressor": "#2463a5",
        "combustion": "#d58432",
        "turbine": "#c94343",
    }
    component_images = {}
    for component, color in colors.items():
        path = tmp_path / f"{component}.png"
        Image.new("RGB", (320, 220), color).save(path)
        component_images[component] = path
    assembly = tmp_path / "assembly.png"
    Image.new("RGB", (900, 360), "#59706f").save(assembly)
    output = tmp_path / "whole_engine_assembly.png"

    result = build_whole_engine_composite_preview(
        component_images,
        assembly,
        output,
    )

    assert result["layout_version"] == WHOLE_ENGINE_COMPOSITE_VERSION
    assert result["size"] == [1800, 1200]
    assert [panel["id"] for panel in result["panels"]] == [
        "compressor",
        "combustion",
        "turbine",
        "assembly",
    ]
    assert all(panel["box"][1] == 24 for panel in result["panels"][:3])
    assert result["panels"][3]["box"][1] > result["panels"][0]["box"][3]
    assert output.is_file()
    with Image.open(output) as preview:
        assert preview.size == (1800, 1200)


def test_overall_visualization_tool_publishes_paired_image_and_scene(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime_paths = RuntimePaths.from_settings(settings)
    runtime_paths.ensure_layout()
    source_paths = _write_sources(tmp_path / "sources")
    repository = SqliteSessionRepository(
        runtime_paths.state_db,
        runtime_root=runtime_paths.data_dir,
    )
    repository.begin_turn("session-whole-engine", "turn_0001")
    manager = RunManager(runtime_paths, repository)
    context = ExecutionContext(
        session_id="session-whole-engine",
        execution_id="exec_0001",
        turn_id="turn_0001",
        metadata={"run_manager": manager},
    )
    artifact_ids = {}
    image_artifact_ids = {}
    for component_id, source_path in source_paths.items():
        source_run = begin_component_run(
            context,
            component_id=component_id,
            kind="visualization",
        )
        target = source_run.bundle_dir / f"{component_id}.json"
        shutil.copy2(source_path, target)
        preview = source_run.bundle_dir / f"{component_id}.png"
        Image.new("RGB", (320, 220), "#6688aa").save(preview)
        records = publish_component_run(
            source_run,
            result_name=f"{component_id}_geometry",
            explicit_files={
                target.name: f"{component_id}_geometry_scene",
                preview.name: f"{component_id}_geometry_preview",
            },
        )
        artifact_ids[component_id] = next(
            record.artifact_id for record in records if record.name == target.name
        )
        image_artifact_ids[component_id] = next(
            record.artifact_id for record in records if record.name == preview.name
        )
    built = build_performance_component(settings, runtime_paths)
    tool = next(
        spec for spec in built.tool_specs if spec.name == "overall_visualization_tool"
    )

    payload = {
        "overall_run_id": "r_0123456789abcdef",
        "overall_scheme_index": 1,
        "compressor_json_artifact_id": artifact_ids["compressor"],
        "combustion_json_artifact_id": artifact_ids["combustion"],
        "turbine_json_artifact_id": artifact_ids["turbine"],
        "compressor_image_artifact_id": image_artifact_ids["compressor"],
        "combustion_image_artifact_id": image_artifact_ids["combustion"],
        "turbine_image_artifact_id": image_artifact_ids["turbine"],
        "component_provenance": {
            component: {"component_scheme_index": 1}
            for component in artifact_ids
        },
    }
    result = tool.invoke(payload, context)

    assert result.status is TaskStatus.SUCCESS
    assert result.data["schema_version"] == WHOLE_ENGINE_SCHEMA_VERSION
    assert result.data["interactive_geometry"] is True
    assert result.data["preview_layout_version"] == WHOLE_ENGINE_COMPOSITE_VERSION
    assert [panel["id"] for panel in result.data["preview_panels"]] == [
        "compressor",
        "combustion",
        "turbine",
        "assembly",
    ]
    assert result.data["overall_run_id"] == "r_0123456789abcdef"
    assert result.data["visualization_path"].startswith("/api/artifacts/")
    assert result.data["visualization_json_path"].startswith("/api/artifacts/")
    artifacts = repository.list_artifacts(session_id="session-whole-engine")
    assert {artifact["name"] for artifact in artifacts} >= {
        "whole_engine_assembly.png",
        "whole_engine_assembly.json",
    }

    repository.begin_turn("session-other", "turn_other")
    cross_session = tool.invoke(
        payload,
        ExecutionContext(
            session_id="session-other",
            execution_id="exec_other",
            turn_id="turn_other",
            metadata={"run_manager": manager},
        ),
    )
    assert cross_session.status is TaskStatus.ERROR
    assert "不属于当前会话" in cross_session.data["error"]


def _ready_workspaces() -> dict:
    overall_source = {
        "overall_run_id": "r_0123456789abcdef",
        "overall_scheme_index": 1,
    }
    return {
        "compressor": {
            "component_state": {"overall_requirement_source": overall_source},
            "active_design_ref": {
                "design_task_id": "design-compressor",
                "schemes": [{"scheme_index": 1, "design_version": 2}],
            },
            "selected_scheme_indices": [1],
            "geometry_provenance": {
                "overall_run_id": overall_source["overall_run_id"],
                "overall_scheme_index": 1,
                "design_task_id": "design-compressor",
                "design_version": 2,
                "component_scheme_index": 1,
                "visualization_json_path": "/api/artifacts/a_1111111111111111",
                "visualization_path": "/api/artifacts/a_aaaaaaaaaaaaaaaa",
            },
        },
        "combustion": {
            "component_state": {
                "overall_requirement_source": overall_source,
                "last_design_run_id": "r_2222222222222222",
                "selected_scheme_index": 1,
                "candidates": [{"rank": 1, "geometry_id": "scheme_01"}],
                "geometry_provenance": {
                    "overall_run_id": overall_source["overall_run_id"],
                    "overall_scheme_index": 1,
                    "component_design_run_id": "r_2222222222222222",
                    "component_scheme_index": 1,
                    "geometry_id": "scheme_01",
                    "visualization_json_path": "/api/artifacts/a_2222222222222222",
                    "visualization_path": "/api/artifacts/a_bbbbbbbbbbbbbbbb",
                },
            }
        },
        "turbine": {
            "component_state": {
                "overall_requirement_source": overall_source,
                "last_design_run_id": "r_3333333333333333",
                "selected_scheme_index": 1,
                "geometry_provenance": {
                    "overall_run_id": overall_source["overall_run_id"],
                    "overall_scheme_index": 1,
                    "component_design_run_id": "r_3333333333333333",
                    "component_scheme_index": 1,
                    "visualization_json_path": "/api/artifacts/a_3333333333333333",
                    "visualization_path": "/api/artifacts/a_cccccccccccccccc",
                },
            }
        },
    }


def test_whole_engine_payload_requires_all_current_component_geometries():
    overall = {
        "last_design_run_id": "r_0123456789abcdef",
        "selected_scheme_index": 1,
    }
    workspaces = _ready_workspaces()

    payload, readiness = component_expert._whole_engine_geometry_payload(
        overall, {"component_workspaces": workspaces}
    )

    assert readiness["ready"] is True
    assert payload["compressor_json_artifact_id"] == "a_1111111111111111"
    assert payload["combustion_json_artifact_id"] == "a_2222222222222222"
    assert payload["turbine_json_artifact_id"] == "a_3333333333333333"
    assert payload["compressor_image_artifact_id"] == "a_aaaaaaaaaaaaaaaa"
    assert payload["combustion_image_artifact_id"] == "a_bbbbbbbbbbbbbbbb"
    assert payload["turbine_image_artifact_id"] == "a_cccccccccccccccc"

    del workspaces["turbine"]["component_state"]["geometry_provenance"]
    payload, readiness = component_expert._whole_engine_geometry_payload(
        overall, {"component_workspaces": workspaces}
    )
    assert payload is None
    assert readiness["ready"] is False
    assert readiness["components"]["turbine"]["ready"] is False


def test_whole_engine_payload_rejects_stale_component_design_geometry():
    overall = {
        "last_design_run_id": "r_0123456789abcdef",
        "selected_scheme_index": 1,
    }
    workspaces = _ready_workspaces()
    workspaces["combustion"]["component_state"]["last_design_run_id"] = (
        "r_4444444444444444"
    )

    payload, readiness = component_expert._whole_engine_geometry_payload(
        overall, {"component_workspaces": workspaces}
    )

    assert payload is None
    assert "重新设计" in readiness["components"]["combustion"]["reason"]
