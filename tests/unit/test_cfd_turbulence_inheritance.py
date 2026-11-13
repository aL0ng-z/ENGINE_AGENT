"""设计点 CFX 的私有 CCL 与复用条件使用实际湍流模型。"""

from dataclasses import replace
from pathlib import Path
import re

import pytest

from engine_agent.engineering.compressor.cfd import stage, step_mesh, step_solve
from engine_agent.engineering.compressor.cfd.centrifugal import read_centrifugal_ccl_config
from test_compressor_cfd_reuse import stack, _context, _invoke, _publish_case


def configure(runtime, model):
    runtime.config = replace(runtime.config, settings=replace(runtime.settings,
        cfx_turbulence_model=model, cfx_inlet_total_pressure_atm=.4,
        cfx_inlet_total_temperature_k=251, cfx_outlet_pressure_atm=1.8,
        compressor_rotation_speed_rpm=61000, cfx_min_iterations=100, cfx_max_iterations=100))


def test_mesh_private_ccl_applies_model_to_every_domain(stack, monkeypatch, tmp_path):
    container, runtime = stack
    configure(runtime, "k epsilon")
    assets = Path(runtime.paths.cfx_seed_dir)
    for name in ("WP100_Comp_170W.trb", "WP100_Comp_base.def"):
        (assets / name).write_text("seed", encoding="utf-8")
    original = (assets / "centrifugal_template.ccl").read_bytes()
    geometry = tmp_path / "geometry.geomTurbo"
    geometry.write_text("geometry", encoding="utf-8")
    monkeypatch.setattr(step_mesh, "is_geomturbo_based_on_cfx_seed", lambda path: True)
    result = step_mesh.run_mesh_preprocessing(str(geometry), 1, "20261113_120000",
        runtime=runtime, context=_context(container, "mesh"))
    assert result["status"] == "success", result
    rendered = Path(result["ccl_path"]).read_text(encoding="utf-8")
    assert rendered.count("Option = k epsilon") == 3
    assert result["config"]["turbulence_model"] == "k epsilon"
    assert (assets / "centrifugal_template.ccl").read_bytes() == original


@pytest.mark.parametrize("case", ["same", "changed", "unknown", "post_only"])
def test_published_cfd_model_controls_reuse(stack, monkeypatch, tmp_path, case):
    import test_compressor_cfd_reuse as helpers

    container, runtime = stack
    configure(runtime, "SST" if case == "same" else "k epsilon")
    if case == "unknown":
        monkeypatch.setattr(helpers, "_CCL", re.sub(
            r"    TURBULENCE MODEL:\n      Option = SST\n    END\n", "", helpers._CCL))
    source, _ = _publish_case(container)
    source_root = source.result_path(container.runtime_paths)
    before = {path: path.read_bytes() for path in source_root.rglob("*") if path.is_file()}
    calls = []
    def solve(*args, **kwargs):
        calls.append("solve")
        return step_solve.run_cfd_solve(*args, **kwargs)
    def post(*args, **kwargs):
        from engine_agent.engineering.compressor.paths import current_versioned_paths

        calls.append("post")
        flowfield = Path(current_versioned_paths.get_versioned_cfd_flowfield_dir("task_20261111_120000", 1, 1))
        flowfield.mkdir(parents=True, exist_ok=True)
        (flowfield / "flow.plt").write_text("post output", encoding="utf-8")
        return {"status": "success", "flowfield_dir": str(flowfield)}
    def view(*args, **kwargs):
        calls.append("view")
        return {"status": "success"}
    def forbidden(*args, **kwargs):
        raise AssertionError("published definition must be reused")
    monkeypatch.setattr(stage, "_default_steps", lambda:
        stage.CfdStageSteps(forbidden, forbidden, solve, post, view))
    result = _invoke(container, runtime, monkeypatch, "model-request", force_recalculate=False,
        target_task="post" if case == "post_only" else "cfd_visualization", outlet_pressure=1.8,
        max_iterations=100)
    assert result.status.value == "success", result.message
    assert ("solve" in calls) is (case in {"changed", "unknown"})
    expected = "SST" if case in {"same", "post_only"} else "k epsilon"
    assert result.data["config"]["turbulence_model"] == expected
    if "solve" in calls:
        ccl_record = next(item for item in container.session_repository.list_artifacts(run_id=result.data["run_id"])
                          if item["name"].endswith(".ccl"))
        assert read_centrifugal_ccl_config(container.run_manager.verify_artifact_record(ccl_record))["turbulence_model"] == expected
    assert all(path.read_bytes() == content for path, content in before.items())
