"""几何生成、导入、展示分离及已发布来源合同；所有工程进程均被替换。"""

from pathlib import Path
from types import SimpleNamespace
import json

import pytest

from engine_agent.agents.session import ConversationMemory
from engine_agent.engineering.compressor.geometry import managed_tools
from engine_agent.engineering.compressor.visualization import service
from engine_agent.engineering.geometry_references import resolve_geometry_reference
from engine_agent.tooling import TaskStatus


def context_for(container, session="geometry_session"):
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session, ConversationMemory(), expected_revision=0)
        uow.begin_turn(session, "geometry_turn", status="running")
    return container.execution_context(
        session_id=session, execution_id="geometry_execution", turn_id="geometry_turn"
    )


def test_parameter_geometry_then_visualization_publishes_independent_results(
    isolated_container, monkeypatch
):
    container = isolated_container
    context = context_for(container)
    observed = []

    def generate(params, name):
        from engine_agent.engineering.compressor.context import current_compressor_runtime

        observed.append((list(params), name))
        output = Path(current_compressor_runtime().paths.geometry_dir) / "exact.geomTurbo"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("exact existing geometry", encoding="utf-8")
        return {"status": "success", "geomturbo_file": str(output)}

    monkeypatch.setattr(managed_tools, "generate_geometry_from_params", generate)
    params = [float(i) + 0.123456789 for i in range(22)]
    generated = container.registry.invoke(
        "compressor", "compressor_geometry_tool", {"params_22d": params}, context
    )
    assert generated.status is TaskStatus.SUCCESS
    assert generated.data["params_22d"] == params
    reference = generated.data["geometry_reference"]
    source = resolve_geometry_reference(reference, context, component="compressor")
    original = source.read_bytes()

    def render(path, *, context, runtime):
        assert Path(path) == source
        folder = Path(context.metadata["run_scratch_root"])
        folder.mkdir(parents=True, exist_ok=True)
        image = folder / "existing.png"
        scene = folder / "existing.json"
        image.write_bytes(b"image")
        scene.write_text("{}")
        return {
            "status": "success",
            "message": "rendered",
            "geomturbo_path": str(path),
            "image_path": context.publish_artifact(image, category="images"),
            "json_path": context.publish_artifact(scene, category="images"),
        }

    monkeypatch.setattr(service, "_render_assembly", render)
    monkeypatch.setattr(
        service, "_render_section_meridional", lambda *a, **kw: {"message": "2D", "image_path": ""}
    )
    displayed = container.registry.invoke(
        "compressor", "blade_visualization_tool", {"geometry_reference": reference}, context
    )
    assert displayed.status is TaskStatus.SUCCESS
    assert displayed.data["image_path"].startswith("/api/artifacts/")
    assert displayed.data["json_path"].startswith("/api/artifacts/")
    assert displayed.data["solver_started"] is False
    assert source.read_bytes() == original
    assert observed == [(params, "custom")]
    assert len(container.session_repository.list_runs(session_id=context.session_id)) == 2


def test_import_preserves_source_and_rejects_foreign_session(
    isolated_container, tmp_path, monkeypatch
):
    container = isolated_container
    context = context_for(container)
    source = tmp_path / "original.geomTurbo"
    source.write_bytes(b"unchanged")
    monkeypatch.setattr(
        managed_tools,
        "parse_centrifugal_assembly",
        lambda _: {"schema_version": "centrifugal-assembly-v1", "component_order": ["imp_main"]},
    )
    result = container.registry.invoke(
        "compressor", "compressor_geometry_import_tool", {"geomturbo_path": str(source)}, context
    )
    assert result.status is TaskStatus.SUCCESS
    assert source.read_bytes() == b"unchanged"
    reference = result.data["geometry_reference"]
    assert (
        resolve_geometry_reference(reference, context, component="compressor").read_bytes()
        == source.read_bytes()
    )
    foreign = container.execution_context(session_id="other", execution_id="other_execution")
    with pytest.raises(ValueError, match="会话"):
        resolve_geometry_reference(reference, foreign, component="compressor")
    with pytest.raises(ValueError, match="部件"):
        resolve_geometry_reference(reference, context, component="turbine")


@pytest.mark.parametrize(
    "component,tool", [("compressor", "compressor_b2b_tool"), ("turbine", "turbine_b2b_tool")]
)
def test_explicit_missing_cfd_result_returns_error_without_fallback(
    isolated_container, component, tool
):
    context = context_for(isolated_container)
    result = isolated_container.registry.invoke(
        component,
        tool,
        {"source_run_id": "r_0000000000000000", "variable_keys": ["pressure"], "spans": [0.5]},
        context,
    )
    assert result.status is TaskStatus.ERROR
    assert result.data["solver_started"] is False
    assert isolated_container.session_repository.list_runs(session_id=context.session_id) == []


def test_turbine_visualization_does_not_build_geometry(isolated_container, tmp_path, monkeypatch):
    from engine_agent.engineering.turbine.application import geometry

    context = context_for(isolated_container)
    source = tmp_path / "turbine.geomTurbo"
    source.write_bytes(b"existing turbine")
    monkeypatch.setattr(
        geometry, "run_geometry_stage", lambda *a, **kw: pytest.fail("展示不得重新生成几何")
    )
    monkeypatch.setattr(
        geometry, "render_turbine_diagnostics", lambda source, png: (png.write_bytes(b"png"), {})[1]
    )

    def preview(source, png, scene):
        png.write_bytes(b"png")
        scene.write_text("{}")
        return {}

    monkeypatch.setattr(geometry, "render_turbine_preview", preview)
    result = isolated_container.registry.invoke(
        "turbine", "turbine_visualization_tool", {"geometry_reference": str(source)}, context
    )
    assert result.status is TaskStatus.SUCCESS
    assert result.data["visualization_json_path"].startswith("/api/artifacts/")
    assert source.read_bytes() == b"existing turbine"


def test_turbine_existing_geometry_skips_design_and_geometry_models(tmp_path, monkeypatch):
    from engine_agent.engineering.turbine import full_pipeline as pipeline
    from engine_agent.engineering.turbine.config import (
        PipelineSettings,
        TurbineDesignSettings,
        TurbineOptimizationSettings,
    )

    source = tmp_path / "original" / "geometry"
    source.mkdir(parents=True)
    manifest = {
        "schema_version": "wp100_geometry_stage_v1",
        "run_id": "original",
        "case_ids": ["case1"],
        "downstream_case_ids": ["case1"],
    }
    (source / "geometry_stage_manifest.json").write_text(json.dumps(manifest))
    (source / "geometry_cases.csv").write_text(
        "case_id,status,geomturbo_path\ncase1,success,geometry/case1.geomTurbo\n"
    )
    for name in [
        "case_mapping.csv",
        "design_parameters.csv",
        "quality_2d.json",
        "geometry_case_manifest.json",
        "case1.geomTurbo",
    ]:
        (source / name).write_text("preserved")
    for name in [
        "run_geometry_stage",
        "run_turbine_design_stage",
        "predict_performance_from_params",
        "run_turbine_optimization_stage",
    ]:
        monkeypatch.setattr(
            pipeline, name, lambda *a, **kw: pytest.fail("已有几何不得调用设计或生成算法")
        )
    result = pipeline.run_turbine_pipeline(
        case_id="reused",
        target_mass_flow=0.86,
        target_expansion_ratio=2.07,
        target_efficiency=0.87,
        run_optimization=False,
        geometry_source=source,
        run_cfd_design_point=False,
        run_characteristic=False,
        pipeline_settings=PipelineSettings(runs_root=tmp_path / "runs", _environment={}),
        design_settings=TurbineDesignSettings(_read_env=False),
        optimization_settings=TurbineOptimizationSettings(_read_env=False),
    )
    assert result.status == "success", result.message
    assert result.geometry.downstream_case_ids == ("case1",)
    assert (result.run_dir / "geometry" / "case1.geomTurbo").read_bytes() == (
        source / "case1.geomTurbo"
    ).read_bytes()
    assert json.loads((source / "geometry_stage_manifest.json").read_text())["run_id"] == "original"


def test_combustion_geometry_exports_library_without_generation(
    isolated_container, tmp_path, monkeypatch
):
    from engine_agent.engineering.combustion.application import geometry

    context = context_for(isolated_container)
    source = tmp_path / "library.step"
    source.write_bytes(b"existing library STEP")
    monkeypatch.setattr(geometry, "_geometry_source", lambda *a: source)
    result = isolated_container.registry.invoke(
        "combustion", "combustion_geometry_tool", {"geometry_id": "scheme_01"}, context
    )
    assert result.status is TaskStatus.SUCCESS
    assert result.data["source_mode"] == "geometry_library"
    assert result.data["geometry_reference"].startswith("/api/artifacts/")
    assert source.read_bytes() == b"existing library STEP"
