"""结构计算以所选已发布运行的真实条件决定复用，不启动外部程序。"""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from engine_agent.engineering.compressor.structural import stage, step


TASK = "task_20261113_120000"


def publish(container, context, kind, *, conditions=None, version=1, top_level=False, with_presentation=False):
    prior = [row for row in container.session_repository.list_runs(session_id=context.session_id,
        design_task_id=TASK, kind=kind) if row["design_version"] == version]
    if prior:
        run = container.run_manager.rerun(prior[-1]["run_id"], turn_id=context.turn_id, execution_id=context.execution_id)
    else:
        run = container.run_manager.start(session_id=context.session_id, turn_id=context.turn_id,
            execution_id=context.execution_id, design_task_id=TASK, scheme_index=1,
            design_version=version, kind=kind)
    bundle = run.work_path(container.runtime_paths, "bundle")
    bundle.mkdir()
    if kind == "geomturbo":
        (bundle / "blade.geomTurbo").write_text("managed geometry", encoding="utf-8")
    else:
        (bundle / "tecplot.plt").write_text("managed structural result", encoding="utf-8")
        data = ({"conditions": conditions} if top_level else
                {"results": {"structural_solve": {"conditions": conditions}}})
        (bundle / "result.json").write_text(json.dumps({"result": {"data": data}}), encoding="utf-8")
        if with_presentation:
            (bundle / "presentation.json").write_text(json.dumps({"run_id": run.run_id}), encoding="utf-8")
    records = container.run_manager.publish_from_work(run, bundle,
        session_id=context.session_id, turn_id=context.turn_id, execution_id=context.execution_id,
        kind=kind, include_all_files=True)
    return run, next(Path(container.run_manager.verify_artifact_record(row.to_record()))
                     for row in records if row.is_directory)


@pytest.fixture
def model(isolated_container):
    container = isolated_container
    container.session_registry.save("conditions")
    container.session_repository.begin_turn("conditions", "review", status="running")
    context = container.execution_context(session_id="conditions", turn_id="review", execution_id="review")
    runtime = container.component_runtime("compressor")
    with runtime.bind(context):
        defaults = step.resolve_structural_conditions(runtime.settings)
    publish(container, context, "geomturbo")
    return container, context, runtime, defaults


@pytest.mark.parametrize("case", ["same_template", "same_override", "rpm", "density", "youngs", "poisson",
    "template_to_override", "override_to_template", "missing", "missing_mode", "incomplete"])
def test_reuse_depends_on_effective_load_and_material(model, monkeypatch, tmp_path, case):
    container, context, runtime, defaults = model
    previous = deepcopy(defaults)
    values = {}
    if case in {"same_override", "density", "youngs", "poisson", "override_to_template", "incomplete"}:
        previous["material_mode"] = "override"
        values = {"density": previous["density_kg_m3"], "youngs_modulus": previous["youngs_modulus_pa"],
                  "poisson_ratio": previous["poisson_ratio"]}
    if case == "rpm":
        values["rotation_speed"] = previous["rotation_speed_rpm"] + 1000
    elif case == "density":
        values["density"] += 100
    elif case == "youngs":
        values["youngs_modulus"] *= 1.1
    elif case == "poisson":
        values["poisson_ratio"] = 0.25
    elif case == "template_to_override":
        values["density"] = previous["density_kg_m3"]
    elif case == "override_to_template":
        values = {}
    elif case == "missing":
        previous = None
    elif case == "missing_mode":
        previous.pop("material_mode")
    elif case == "incomplete":
        previous.pop("youngs_modulus_pa")
    _, old_root = publish(container, context, "structural", conditions=previous)
    before = {path: path.read_bytes() for path in old_root.iterdir() if path.is_file()}
    calls = []
    output = tmp_path / "new-structural"
    output.mkdir()
    def solve(**kwargs):
        calls.append("solve")
        conditions = step.resolve_structural_conditions(runtime.settings, **{
            key: kwargs[key] for key in ("rotation_speed", "density", "youngs_modulus", "poisson_ratio")})
        return {"status": "success", "output_dir": str(output), "conditions": conditions}
    def view(directory, *args, **kwargs):
        calls.append("view")
        return {"status": "success"}
    def forbidden(*args, **kwargs):
        raise AssertionError("published geometry must be reused")
    monkeypatch.setattr(stage, "_default_steps", lambda: stage.StructuralStageSteps(forbidden, solve, view))
    result = stage.run_full_structural_analysis("unused", 1, task_id=TASK, version=1,
        runtime=runtime, context=context, **values)
    assert result["status"] == "success", result
    expected = ["view"] if case.startswith("same_") else ["solve", "view"]
    assert calls == expected
    assert result["conditions"]["material_mode"] == ("override" if any(k in values for k in ("density", "youngs_modulus", "poisson_ratio")) else "template")
    assert all(path.read_bytes() == content for path, content in before.items())


def test_selected_run_conditions_do_not_leak_from_another_version(model):
    container, context, runtime, defaults = model
    _, old_root = publish(container, context, "structural", conditions={**defaults, "rotation_speed_rpm": 40000})
    _, selected_root = publish(container, context, "structural", conditions=defaults, top_level=True)
    publish(container, context, "structural", conditions={**defaults, "rotation_speed_rpm": 80000}, version=2)
    with runtime.bind(context):
        selected = stage._versioned_state(TASK, 1, 1)
    assert Path(selected["structural_dir"]) == selected_root
    assert selected["conditions"] == defaults
    assert selected_root != old_root


def test_template_default_uses_scoped_settings_and_explicit_rpm_wins(model):
    _, context, runtime, _ = model
    scoped = replace(context, metadata={**context.metadata,
        "compressor_settings": replace(runtime.settings, compressor_rotation_speed_rpm=57000)})
    with runtime.bind(scoped) as active:
        assert step.resolve_structural_conditions(active.runtime.settings)["rotation_speed_rpm"] == 57000
        assert step.resolve_structural_conditions(active.runtime.settings, rotation_speed=63000)["rotation_speed_rpm"] == 63000


def test_legacy_artifact_remains_readable_without_conditions(model):
    container, context, _, _ = model
    run, _ = publish(container, context, "structural")
    artifact = next(item for item in container.session_repository.list_artifacts(run_id=run.run_id)
                    if item["name"] == "tecplot.plt")
    path = container.run_manager.verify_artifact_record(artifact)
    assert Path(path).read_text(encoding="utf-8") == "managed structural result"


def test_managed_reuse_preserves_real_viewer_event_and_republishes_conditions(model, monkeypatch):
    container, context, runtime, defaults = model
    source, old_root = publish(container, context, "structural", conditions=defaults,
                               with_presentation=True)
    before = {path: path.read_bytes() for path in old_root.iterdir() if path.is_file()}
    def forbidden(*args, **kwargs):
        raise AssertionError("same-condition reuse must not start a solver or regenerate geometry")
    # 保留真实 run_structural_visualization、BufferedProgressSink 和发布边界。
    monkeypatch.setattr(step, "run_geometry_generation", forbidden)
    monkeypatch.setattr(step, "run_structural_strength_solve", forbidden)
    activated = []
    runtime.viewer_launcher = lambda **kwargs: activated.append(kwargs) or True
    previous_run = source.run_id
    for _ in range(2):
        result = container.invoke_registered_tool("compressor", "structural_simulation_tool",
            {"csv_path": "unused", "task_id": TASK, "scheme_index": 1, "version": 1},
            context=context)
        assert result.status.value == "success", result.message
        assert result.data["completed_steps"] == ["structural_visualization"]
        assert result.data["conditions"] == defaults
        assert result.data["run_id"] != previous_run
        previous_run = result.data["run_id"]
        artifacts = container.session_repository.list_artifacts(run_id=previous_run)
        manifest = next(row for row in artifacts if row["name"] == "result.json")
        document = json.loads(Path(container.run_manager.verify_artifact_record(manifest)).read_text(encoding="utf-8"))
        assert document["result"]["data"]["conditions"] == defaults
        presentation_id = activated[-1]["artifact_id"]
        presentation = container.session_repository.get_artifact(presentation_id)
        directory = Path(container.run_manager.verify_artifact_record(presentation))
        assert previous_run in str(directory)
        assert (directory / "tecplot.plt").read_text(encoding="utf-8") == "managed structural result"
        assert json.loads((directory / "presentation.json").read_text(encoding="utf-8"))["run_id"] == previous_run
    assert len(activated) == 2
    assert all(path.read_bytes() == content for path, content in before.items())
