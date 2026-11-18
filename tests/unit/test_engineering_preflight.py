"""真实预检工具只读检查文件与输入，不把历史结果缺失当成环境缺失。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine_agent.engineering.compressor.capabilities import (
    CFD_EXECUTABLE_CONFIGURATION,
    _CFX_SEED_ASSETS,
    _GEOMETRY_ASSETS,
    _STRUCTURAL_ASSETS,
)
from engine_agent.engineering.compressor.component import build_compressor_component
from engine_agent.engineering.combustion.component import build_combustion_component
from engine_agent.engineering.combustion.common import ProjectPaths
from engine_agent.engineering.combustion.fluent_runner import JOURNAL_FIELDS
from engine_agent.orchestration.agent_catalog import starts_solver
from engine_agent.orchestration.presentation.overall_inputs import bind_overall_inputs
from engine_agent.platform import Settings, RuntimePaths
from engine_agent.tooling.contracts import ExecutionContext, TaskStatus


def write(path, content="fixture"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def compressor(tmp_path):
    executable = tmp_path / "solver.exe"
    write(executable)
    settings = Settings.from_env(
        {key: str(executable) for key, _ in CFD_EXECUTABLE_CONFIGURATION},
        project_root=tmp_path,
        warn_legacy=False,
    )
    for folder, names in (
        (settings.geometry_asset_dir, _GEOMETRY_ASSETS),
        (settings.cfx_seed_dir, _CFX_SEED_ASSETS),
        (settings.structural_asset_dir, _STRUCTURAL_ASSETS),
    ):
        for name in names:
            write(folder / name)
    geometry = tmp_path / "input.geomTurbo"
    write(geometry)
    component = build_compressor_component(settings, RuntimePaths.from_settings(settings))
    tool = next(s for s in component.tool_specs if s.name == "compressor_preflight_tool")
    return settings, tool, geometry


def prohibit_writes(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("只读预检不允许写入或启动程序")

    monkeypatch.setattr(Path, "mkdir", denied)
    monkeypatch.setattr(Path, "write_text", denied)
    monkeypatch.setattr(Path, "write_bytes", denied)
    monkeypatch.setattr("subprocess.Popen", denied)
    from engine_agent.platform.process import CommandRunner

    monkeypatch.setattr(CommandRunner, "run", denied)
    from engine_agent.engineering import component_runtime

    monkeypatch.setattr(component_runtime, "begin_component_run", denied)


def test_compressor_preflight_has_no_run_or_solver_and_does_not_require_outputs(
    tmp_path, monkeypatch
):
    settings, tool, geometry = compressor(tmp_path)
    prohibit_writes(monkeypatch)
    result = tool.invoke(
        {"geometry_reference": str(geometry)},
        ExecutionContext(session_id="test", task_id="preflight"),
    )
    assert result.status == TaskStatus.SUCCESS
    assert result.data["static_ready"] is True
    assert result.data["solver_started"] is False
    assert result.data["license_status"] == "unverified"
    assert not starts_solver("compressor", tool.name, {})
    assert result.data["effective_inputs"]["structural"]["material_mode"] == "template"
    assert "density_kg_m3" not in result.data["effective_inputs"]["structural"]
    assert "cfx_seed.initial.res" in result.data["checks"]
    assert not any(k.endswith(".def") and "base" not in k for k in result.data["checks"])
    assert not settings.data_dir.exists()


def test_compressor_preflight_missing_seed_and_executable_are_normal_findings(tmp_path):
    settings, tool, geometry = compressor(tmp_path)
    (settings.cfx_seed_dir / "initial.res").unlink()
    (tmp_path / "solver.exe").unlink()
    result = tool.invoke(
        {"analyses": ["cfd"], "geometry_reference": str(geometry)},
        ExecutionContext(session_id="test", task_id="preflight"),
    )
    assert result.status == TaskStatus.SUCCESS
    assert result.data["static_ready"] is False
    assert result.data["checks"]["cfx_seed.initial.res"]["status"] == "missing"
    assert result.data["checks"]["ENGINE_AGENT_CFX_PRE_EXE"]["status"] == "missing"
    assert not any(k.startswith("structural") for k in result.data["checks"])


def test_compressor_preflight_uses_inherited_boundaries_and_explicit_material(tmp_path):
    _, tool, geometry = compressor(tmp_path)
    context = ExecutionContext(
        session_id="test",
        task_id="preflight",
        metadata={
            "input_refs": {
                "overall_simulation_boundaries": {
                    "rotation_speed_rpm": 58000,
                    "inlet_total_pressure_pa": 39980.468,
                    "outlet_static_pressure_pa": 166886.168,
                }
            }
        },
    )
    result = tool.invoke(
        {"geometry_reference": str(geometry), "density": 9000, "outlet_pressure": 2.0}, context
    )
    effective = result.data["effective_inputs"]
    assert effective["cfd"]["outlet_static_pressure_pa"] == 202650
    assert effective["cfd"]["inlet_total_pressure_pa"] == 39980.468
    assert effective["structural"]["rotation_speed_rpm"] == 58000
    assert effective["structural"]["density_kg_m3"] == 9000
    assert effective["structural"]["material_mode"] == "override"


def combustion(tmp_path, *, environment=None):
    executable = tmp_path / "fluent.exe"
    write(executable)
    settings = Settings.from_env(
        {"ENGINE_AGENT_FLUENT_EXE": str(executable), **(environment or {})},
        project_root=tmp_path,
        warn_legacy=False,
    )
    component = build_combustion_component(settings, RuntimePaths.from_settings(settings))
    paths = component.runtime.paths
    records = []
    row = {"diameter_mm": 1, "reference_center_xyz_mm": [0, 0, 0], "count": 1}
    for i in range(1, 11):
        geometry_id = f"scheme_{i:02d}"
        record = {
            "geometry_id": geometry_id,
            "main_hole_rows": [row],
            "dilution_hole_rows": [row],
            "cooling_hole_diameter_mm": 1,
            "fluid_geometry": f"geometries/{geometry_id}/fluid.x_t",
            "solid_geometry": f"geometries/{geometry_id}/solid.STEP",
        }
        for key in ("fluid_geometry", "solid_geometry"):
            write(paths.geometry_catalog.parent / record[key])
        records.append(record)
    write(paths.geometry_catalog, json.dumps(records))
    write(paths.design_point_case)
    write(paths.design_point_data)
    write(paths.journal_template, "\n".join("{{" + name + "}}" for name in JOURNAL_FIELDS))
    return paths, next(s for s in component.tool_specs if s.name == "combustion_preflight_tool")


def test_fluent_preflight_checks_fixed_assets_and_sector_without_running(tmp_path, monkeypatch):
    paths, tool = combustion(tmp_path)
    prohibit_writes(monkeypatch)
    result = tool.invoke(
        {"geometry_id": "scheme_01", "air_mass_flow_kg_s": 0.176},
        ExecutionContext(session_id="test", task_id="preflight"),
    )
    assert result.status == TaskStatus.SUCCESS
    assert result.data["static_ready"] is True
    assert result.data["license_status"] == "unverified"
    assert result.data["checks"]["periodic_mesh"]["status"] == "unverified"
    assert result.data["effective_inputs"]["sector_count"] == 5
    assert result.data["effective_inputs"]["air_mass_flow_kg_s"] == 0.176
    assert not starts_solver("combustion", tool.name, {})
    assert not paths.simulation_outputs.exists()


@pytest.mark.parametrize(
    "request_defaults, overrides, expected",
    [
        (None, {}, (12, 80)),
        ((8, 60), {}, (8, 60)),
        ((8, 60), {"cores": 4, "iterations": 20}, (4, 20)),
        ((8, 60), {"cores": 4}, (4, 60)),
        ((8, 60), {"iterations": 20}, (8, 20)),
        ((8, 60), {"cores": 24, "iterations": 10}, (24, 10)),
    ],
)
def test_fluent_preflight_reports_the_controls_validated_for_execution(
    tmp_path, monkeypatch, request_defaults, overrides, expected
):
    from engine_agent.engineering.combustion.application import preflight

    paths, tool = combustion(
        tmp_path,
        environment={
            "ENGINE_AGENT_FLUENT_SOLVE_CORES": "12",
            "ENGINE_AGENT_FLUENT_ITERATIONS": "80",
        },
    )
    metadata = {}
    if request_defaults is not None:
        metadata["settings"] = Settings.from_env(
            {
                "ENGINE_AGENT_FLUENT_SOLVE_CORES": str(request_defaults[0]),
                "ENGINE_AGENT_FLUENT_ITERATIONS": str(request_defaults[1]),
            },
            project_root=tmp_path,
            warn_legacy=False,
        )
    journal_iterations = []
    render = preflight.render_journal

    def capture_journal(template, case, project_paths):
        journal_iterations.append(case.iterations)
        return render(template, case, project_paths)

    monkeypatch.setattr(preflight, "render_journal", capture_journal)
    prohibit_writes(monkeypatch)
    result = tool.invoke(
        {"geometry_id": "scheme_01", **overrides},
        ExecutionContext(session_id="test", task_id="preflight", metadata=metadata),
    )

    assert result.status == TaskStatus.SUCCESS
    assert result.data["static_ready"] is True
    effective = result.data["effective_inputs"]
    assert (effective["cores"], effective["iterations"]) == expected
    assert journal_iterations == [expected[1]]
    assert result.data["solver_started"] is False
    assert not paths.simulation_outputs.exists()
    assert not (tmp_path / "var" / "runtime").exists()


@pytest.mark.parametrize("missing", ["design_point_case", "journal_template"])
def test_fluent_preflight_missing_asset_is_a_finding(tmp_path, missing):
    paths, tool = combustion(tmp_path)
    getattr(paths, missing).unlink()
    result = tool.invoke(
        {"geometry_id": "scheme_01"}, ExecutionContext(session_id="test", task_id="preflight")
    )
    assert result.status == TaskStatus.SUCCESS
    assert result.data["static_ready"] is False
    assert result.data["checks"]["geometry_and_assets"]["status"] == "invalid"


def test_preflight_inherits_overall_boundary_without_changing_source():
    refs = {"overall_run_id": "overall", "candidate_id": 4}
    facts = [
        {
            "component": "performance",
            "tool": "overall_design_tool",
            "data": {
                "run_id": "overall",
                "candidates": [
                    {
                        "candidate_id": 4,
                        "target_bridge": {
                            "component_simulation_boundaries": {
                                "combustion": {"air_mass_flow_kg_s": 0.176}
                            },
                            "component_simulation_controls": {"combustion": {"cores": 24}},
                        },
                    }
                ],
            },
        }
    ]
    values, bound = bind_overall_inputs(
        "combustion", "combustion_preflight_tool", {"geometry_id": "scheme_01"}, refs, facts
    )
    assert values == {"geometry_id": "scheme_01", "air_mass_flow_kg_s": 0.176, "cores": 24}
    assert bound["overall_simulation_boundaries"]["air_mass_flow_kg_s"] == 0.176


@pytest.mark.parametrize("explicit_cores", [None, 8])
def test_native_preflight_inherits_published_overall_and_geometry_without_new_runs(
    isolated_container, tmp_path, monkeypatch, explicit_cores
):
    from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
    from test_native_graph import ScriptedModel, call, report, state, turn_report

    container = isolated_container
    container.session_registry.save("s_test")
    container.session_repository.begin_turn("s_test", "t_test", status="running")
    source = container.run_manager.start(
        session_id="s_test",
        turn_id="t_test",
        execution_id="e_source",
        design_task_id="source",
        scheme_index=1,
        design_version=1,
        kind="performance_design",
    )
    bundle = source.work_path(container.runtime_paths, "bundle")
    bundle.mkdir()
    candidate = {
        "candidate_id": 41,
        "rank": 1,
        "target_bridge": {
            "compressor": {"MassOut": 0.88, "PressRatio": 4.6, "IsEff2": 0.74},
            "component_simulation_boundaries": {
                "compressor": {
                    "inlet_total_pressure_pa": 39980.468,
                    "outlet_static_pressure_pa": 166886.168,
                    "rotation_speed_rpm": 58000,
                },
                "combustion": {
                    "air_mass_flow_kg_s": 0.176,
                    "fuel_lower_heating_value_j_kg": 43080000,
                },
            },
            "component_simulation_controls": {"combustion": {"cores": 17}},
        },
    }
    (bundle / "candidate_targets.json").write_text(json.dumps([candidate]), encoding="utf-8")
    container.run_manager.publish_from_work(
        source,
        bundle,
        session_id="s_test",
        turn_id="t_test",
        execution_id="e_source",
        kind="performance_design",
        include_all_files=True,
    )
    geometry = tmp_path / "selected.geomTurbo"
    geometry.write_text("geometry")
    refs = {
        "overall_run_id": source.run_id,
        "candidate_id": 41,
        "combustion": {"geometry_id": "scheme_09", "scheme_index": 2},
    }
    scripts = {
        "chief": [
            call("delegate_compressor", {"goal": "只读预检", "input_refs": refs}),
            call("delegate_combustion", {"goal": "只读预检", "input_refs": refs}),
            turn_report(),
        ],
        "compressor": [call("delegate_compressor_simulation", {"goal": "只读预检"}), report()],
        "compressor.simulation": [
            call("compressor_preflight_tool", {"geometry_reference": str(geometry)}),
            report(),
        ],
        "combustion": [call("delegate_combustion_simulation", {"goal": "只读预检"}), report()],
        "combustion.simulation": [call("combustion_preflight_tool", {
            "cores": explicit_cores, "user_parameter_sources": {"cores": "燃烧室用8核"}
        } if explicit_cores else {}), report()],
    }
    models = {name: ScriptedModel(responses=script) for name, script in scripts.items()}
    workflow = NativeAgentWorkflow(
        settings=container.settings,
        checkpoint_path=tmp_path / "preflight-graph.sqlite3",
        model_factory=lambda name, mode: models.get(name, ScriptedModel(responses=[report()])),
    )
    before = container.session_repository.list_runs(session_id="s_test")

    def denied(*args, **kwargs):
        raise AssertionError("预检不得创建工程Run或调用程序")

    monkeypatch.setattr(type(container.run_manager), "start", denied)
    from engine_agent.platform.process import CommandRunner

    monkeypatch.setattr(CommandRunner, "run", denied)
    try:
        with container.agent_execution_scope(
            session_id="s_test", execution_id="e_test", turn_id="t_test"
        ):
            message = "按选定总体边界只读预检压气机与燃烧室"
            result = workflow.run_turn(state(message + ("，燃烧室用8核" if explicit_cores else "")))
        facts = {fact["tool"]: fact for fact in result["tool_results"]}
        comp = facts["compressor_preflight_tool"]
        comb = facts["combustion_preflight_tool"]
        assert comp["status"] == comb["status"] == "success"
        assert comp["data"]["effective_inputs"]["cfd"][
            "outlet_static_pressure_pa"
        ] == pytest.approx(166886.168)
        assert comp["data"]["effective_inputs"]["structural"]["rotation_speed_rpm"] == 58000
        assert comb["data"]["effective_inputs"]["geometry_id"] == "scheme_09"
        assert comb["data"]["effective_inputs"]["scheme_index"] == 2
        assert comb["data"]["effective_inputs"]["air_mass_flow_kg_s"] == 0.176
        assert comb["data"]["effective_inputs"]["cores"] == (
            explicit_cores or container.settings.fluent_solve_cores
        )
        assert comp["data"]["license_status"] == comb["data"]["license_status"] == "unverified"
        assert not comp["data"]["static_ready"]  # 隔离目录无真实机器资产。
        assert not comb["data"]["static_ready"]
        assert container.session_repository.list_runs(session_id="s_test") == before
    finally:
        workflow.close()
