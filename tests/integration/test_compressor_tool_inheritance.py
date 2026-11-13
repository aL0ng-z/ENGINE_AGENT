"""正式压气机工具的身份、Artifact 继承与优化版本合同，数值模型使用替身。"""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from engine_agent.agents.session import ConversationMemory
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
from engine_agent.engineering.compressor.design import service as design
from engine_agent.engineering.compressor.design.references import read_design_version_params
from engine_agent.engineering.compressor.optimization import tool as optimization
from engine_agent.platform import Settings
from engine_agent.tooling.contracts import TaskStatus


@pytest.fixture
def stack(tmp_path, monkeypatch):
    container = create_application_container(Settings.from_env({}, project_root=tmp_path))
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory("inheritance", ConversationMemory(), expected_revision=0)
        uow.begin_turn("inheritance", "turn1", status="running")
    context = container.execution_context(
        session_id="inheritance", execution_id="task_20261112_120000", turn_id="turn1"
    )
    monkeypatch.setattr(design, "_load_generator", lambda *args: (None, {}))
    monkeypatch.setattr(
        design, "_generate_candidates", lambda *args, **kwargs: np.array([BLADE_22D_BASELINE])
    )
    monkeypatch.setattr(
        design, "predict_performance_batch_raw", lambda *args, **kwargs: np.array([[0.8, 0.9, 4.5]])
    )
    yield container, context
    container.close()


def generate(container, context, **kwargs):
    return container.invoke_registered_tool(
        "compressor",
        "blade_design_tool",
        {"IsEff2": 0.8, "MassOut": 0.9, "PressRatio": 4.5, "top_k": 1, "batch_size": 1, **kwargs},
        context=context,
    )


def test_default_design_identity_is_shared_by_run_csv_and_multiple_calls(stack):
    container, context = stack
    results = []
    for call in ("first", "second"):
        result = generate(
            container, replace(context, metadata={**context.metadata, "tool_call_id": call})
        )
        assert result.status is TaskStatus.SUCCESS
        assert result.data["task_id"] == result.data["design_task_id"]
        assert result.data["csv_path"].startswith("/api/artifacts/")
        run = container.session_repository.get_run(result.data["run_id"])
        assert run["design_task_id"] == result.data["task_id"]
        assert run["execution_id"] == context.execution_id
        values = read_design_version_params(
            container.component_runtime("compressor"),
            container.run_manager,
            result.data["task_id"],
            1,
            1,
            session_id=context.session_id,
        )
        assert values == pytest.approx(BLADE_22D_BASELINE)
        results.append(result)
    assert results[0].data["task_id"] != results[1].data["task_id"]


@pytest.mark.parametrize(
    "tool_name,field",
    [
        ("blade_performance_evaluation_tool", "params_22d"),
        ("blade_optimization_tool", "params_22d"),
        ("compressor_geometry_tool", "params_22d"),
        ("geometry_preprocessing_tool", "design_csv_path"),
        ("cfd_simulation_tool", "csv_path"),
        ("structural_simulation_tool", "csv_path"),
    ],
)
def test_native_source_binding_fills_required_inputs_before_strict_validation(
    stack, tool_name, field
):
    container, context = stack
    source = generate(container, context)
    spec = container.tool_registry.get("compressor", tool_name)
    binder = context.metadata["component_operations"]["compressor"]["bind_tool_inputs"]
    payload = binder(spec=spec, payload={}, input_refs={"design_ref": source.data["design_ref"]})
    validated = spec.input_model.model_validate(payload)
    assert getattr(validated, field)
    if field == "params_22d":
        values = (
            validated.params_22d[0]
            if tool_name == "blade_performance_evaluation_tool"
            else validated.params_22d
        )
        assert values == pytest.approx(BLADE_22D_BASELINE)
    else:
        assert Path(getattr(validated, field)).is_file()


def test_optimizer_keeps_published_version_when_another_publication_fails(stack, monkeypatch):
    from engine_agent.engineering.compressor.optimization.publication import CompressorServices

    container, context = stack
    source = generate(container, context)
    monkeypatch.setattr(
        optimization,
        "blade_optimization",
        lambda **kwargs: {
            "success": True,
            "status": "success",
            "selected_algorithm": "de",
            "constraint_mode": "soft",
            "optimized_design": list(BLADE_22D_BASELINE),
            "algorithm_results": [
                {
                    "algorithm": name,
                    "status": "success",
                    "objective": objective,
                    "optimized_design": list(BLADE_22D_BASELINE),
                }
                for name, objective in (("ga", -0.8), ("de", -0.9))
            ],
        },
    )
    original = CompressorServices.write_versioned_scheme_csv

    def fail_second(self, execution, task, scheme, version, values):
        if version == 3:
            raise OSError("publication failed")
        return original(self, execution, task, scheme, version, values)

    monkeypatch.setattr(CompressorServices, "write_versioned_scheme_csv", fail_second)
    result = container.invoke_registered_tool(
        "compressor",
        "blade_optimization_tool",
        {
            "params_22d": list(BLADE_22D_BASELINE),
            "design_task_id": source.data["task_id"],
        },
        context=context,
    )
    assert result.status is TaskStatus.PARTIAL
    assert result.data["selected_algorithm"] == "ga"
    assert result.data["selected_version"] == 2
    assert result.data["algorithm_results"][1]["status"] == "error"


def test_standalone_optimization_materializes_source_and_selected_version(stack, monkeypatch):
    container, context = stack

    def optimize(**kwargs):
        assert kwargs["initial_performance"] is None
        return {
            "success": True,
            "status": "success",
            "selected_algorithm": "ga",
            "constraint_mode": "soft",
            "optimized_design": list(BLADE_22D_BASELINE),
        }

    monkeypatch.setattr(optimization, "blade_optimization", optimize)
    result = container.invoke_registered_tool(
        "compressor",
        "blade_optimization_tool",
        {"params_22d": list(BLADE_22D_BASELINE)},
        context=replace(context, metadata={**context.metadata, "tool_call_id": "independent-opt"}),
    )
    assert result.status is TaskStatus.SUCCESS
    assert result.data["selected_version"] == 2
    task_id = result.data["design_task_id"]
    for version in (1, 2):
        assert read_design_version_params(
            container.component_runtime("compressor"),
            container.run_manager,
            task_id,
            1,
            version,
            session_id=context.session_id,
        ) == pytest.approx(BLADE_22D_BASELINE)
    child = container.session_repository.get_run(result.data["committed_versions"][0]["run_id"])
    assert child["metadata"]["source_optimization_run_id"] == result.data["run_id"]
    assert child["metadata"]["algorithm"] == "ga"


@pytest.mark.parametrize(
    "tool_name",
    ["geometry_preprocessing_tool", "cfd_simulation_tool", "structural_simulation_tool"],
)
def test_design_artifact_is_resolved_before_geometry_or_solver(stack, monkeypatch, tool_name):
    from engine_agent.engineering.compressor import run_lifecycle
    from engine_agent.engineering.compressor.geometry import step
    from engine_agent.engineering.compressor.cfd import stage as cfd
    from engine_agent.engineering.compressor.structural import stage as structural

    container, context = stack
    generated = generate(container, context)
    observed = []

    def consume(*args, **kwargs):
        path = Path(args[0] if args else kwargs["csv_path"])
        observed.append(path)
        assert path.is_file()
        return {"status": "success", "completed_steps": [], "results": {}, "geomturbo_files": {}}

    monkeypatch.setattr(step, "generate_geometry_for_schemes", consume)
    monkeypatch.setattr(cfd, "run_full_simulation", consume)
    monkeypatch.setattr(structural, "run_full_structural_analysis", consume)
    monkeypatch.setattr(run_lifecycle, "missing_cfd_configuration", lambda settings: [])
    field = "design_csv_path" if tool_name == "geometry_preprocessing_tool" else "csv_path"
    result = container.invoke_registered_tool(
        "compressor",
        tool_name,
        {field: generated.data["csv_path"]},
        context=context,
    )
    assert result.status is TaskStatus.SUCCESS
    assert len(observed) == 1
    assert result.data["design_task_id"] == generated.data["task_id"]
    foreign = replace(context, session_id="foreign")
    with pytest.raises(ValueError, match="当前会话"):
        container.invoke_registered_tool(
            "compressor", tool_name, {field: generated.data["csv_path"]}, context=foreign
        )


def test_formal_optimizer_publishes_versions_for_each_adoptable_algorithm(stack, monkeypatch):
    container, context = stack
    original = generate(container, context)
    task_id = original.data["task_id"]
    first, second = list(BLADE_22D_BASELINE), list(BLADE_22D_BASELINE)
    first[0] += 0.01
    second[0] += 0.02
    monkeypatch.setattr(
        optimization,
        "blade_optimization",
        lambda **kwargs: {
            "success": True,
            "status": "partial",
            "constraint_mode": "hard",
            "optimized_design": second,
            "selected_algorithm": "de",
            "algorithm_results": [
                {
                    "algorithm": "ga",
                    "status": "success",
                    "feasible": True,
                    "optimized_design": first,
                },
                {
                    "algorithm": "de",
                    "status": "success",
                    "feasible": True,
                    "optimized_design": second,
                },
                {"algorithm": "isres", "status": "error", "feasible": False},
            ],
        },
    )
    result = container.invoke_registered_tool(
        "compressor",
        "blade_optimization_tool",
        {
            "params_22d": list(BLADE_22D_BASELINE),
            "initial_performance": {"IsEff2": 0.8, "MassOut": 0.9, "PressRatio": 4.5},
            "design_task_id": task_id,
            "scheme_index": 1,
            "design_version": 1,
            "algorithms": ["ga", "de", "isres"],
        },
        context=context,
    )
    assert result.status is TaskStatus.PARTIAL
    assert result.data["source_version"] == 1
    assert result.data["selected_version"] == 3
    assert len(result.data["committed_versions"]) == 2
    runtime = container.component_runtime("compressor")
    for version, expected in ((1, BLADE_22D_BASELINE), (2, first), (3, second)):
        assert read_design_version_params(
            runtime, container.run_manager, task_id, 1, version, session_id=context.session_id
        ) == pytest.approx(expected)
    assert result.data["design_ref"]["schemes"][0]["design_version"] == 3


def test_explicit_handoff_source_binds_geometry_and_keeps_raw_parameters(stack, monkeypatch):
    from engine_agent.engineering.compressor.geometry import managed_tools

    container, context = stack
    original = generate(container, context)
    captured = []
    monkeypatch.setattr(
        managed_tools,
        "generate_geometry_from_params",
        lambda values, name: (
            captured.append(values)
            or {"status": "error", "message": "captured before external geometry"}
        ),
    )
    inherited = replace(
        context,
        metadata={
            **context.metadata,
            "tool_call_id": "geometry",
            "input_refs": {"design_ref": original.data["design_ref"]},
        },
    )
    result = container.invoke_registered_tool(
        "compressor",
        "compressor_geometry_tool",
        {"params_22d": list(BLADE_22D_BASELINE)},
        context=inherited,
    )
    assert result.data["design_task_id"] == original.data["task_id"]
    changed = list(BLADE_22D_BASELINE)
    changed[0] += 0.01
    result = container.invoke_registered_tool(
        "compressor", "compressor_geometry_tool", {"params_22d": changed}, context=inherited
    )
    assert captured == [list(BLADE_22D_BASELINE), changed]
    assert result.data["design_task_id"] != original.data["task_id"]


def test_overall_cfd_boundary_settings_are_scoped_to_one_invocation(stack, monkeypatch):
    from engine_agent.engineering.compressor import run_lifecycle
    from engine_agent.engineering.compressor.cfd import stage
    from engine_agent.engineering.compressor.context import current_compressor_runtime

    container, context = stack
    runtime = container.component_runtime("compressor")
    original = runtime.settings
    observed = []

    def solve(**kwargs):
        settings = current_compressor_runtime().settings
        observed.append(
            (
                settings.cfx_inlet_total_pressure_atm,
                settings.cfx_inlet_total_temperature_k,
                settings.compressor_rotation_speed_rpm,
            )
        )
        return {"status": "success", "results": {}}

    monkeypatch.setattr(run_lifecycle, "missing_cfd_configuration", lambda settings: [])
    monkeypatch.setattr(stage, "run_full_simulation", solve)
    inherited = replace(
        context,
        metadata={
            **context.metadata,
            "input_refs": {
                "overall_simulation_boundaries": {
                    "inlet_total_pressure_pa": 81060,
                    "inlet_total_temperature_k": 320,
                    "rotation_speed_rpm": 55000,
                }
            },
        },
    )
    for current in (inherited, context):
        container.invoke_registered_tool(
            "compressor", "cfd_simulation_tool", {"csv_path": "unused"}, context=current
        )
    assert observed[0] == (0.8, 320, 55000)
    assert observed[1] == (
        original.cfx_inlet_total_pressure_atm,
        original.cfx_inlet_total_temperature_k,
        original.compressor_rotation_speed_rpm,
    )
    assert runtime.settings is original


@pytest.mark.parametrize("explicit_source", [True, False])
def test_characteristic_inherits_exact_published_ccl_not_seed_or_new_settings(stack, explicit_source):
    from engine_agent.engineering.compressor.cfd.centrifugal import read_centrifugal_ccl_config

    container, context = stack
    runtime = container.component_runtime("compressor")
    runtime.config = replace(
        runtime.config,
        settings=replace(
            runtime.settings,
            cfd_dry_run=True,
            cfx_inlet_total_pressure_atm=1.2,
            cfx_inlet_total_temperature_k=390,
        ),
    )
    context = replace(context, metadata={**context.metadata, "settings": runtime.settings})
    template = """FLOW: Flow Analysis 1
  DOMAIN: impeller
  END
  DOMAIN: diff_rad
  END
  DOMAIN: diff_ax
  END
  SOLVER CONTROL:
    CONVERGENCE CONTROL:
      Minimum Number of Iterations = 100
      Maximum Number of Iterations = 100
    END
  END
END
BCPsOut = 1.8 [atm]
BCPtIn = 0.8 [atm]
BCTtIn = 320 [K]
BCRotSpeed = 55000 [rev min^-1]
"""
    task_id = "task_20261112_130000"
    first = container.run_manager.start(
        session_id=context.session_id,
        turn_id=context.turn_id,
        execution_id=context.execution_id,
        design_task_id=task_id,
        scheme_index=2,
        design_version=4,
        kind="cfd",
    )
    bundle = first.work_path(container.runtime_paths, "bundle")
    bundle.mkdir()
    (bundle / "case.def").write_bytes(b"definition")
    (bundle / "case.res").write_bytes(b"result")
    (bundle / "case.ccl").write_text(template, encoding="utf-8")
    records = container.run_manager.publish_from_work(
        first,
        bundle,
        session_id=context.session_id,
        turn_id=context.turn_id,
        execution_id=context.execution_id,
        kind="cfd",
    )
    source_root = container.runtime_paths.data_dir / records[0].relative_path
    original = (source_root / "case.ccl").read_bytes()
    payload = (
        {"source_run_id": first.run_id}
        if explicit_source
        else {"task_id": task_id, "scheme_index": 2, "version": 4,
              "design_speed_rpm": None, "design_angular_velocity": None}
    )
    result = container.invoke_registered_tool(
        "compressor",
        "characteristic_line_tool",
        payload,
        context=context,
    )
    assert result.status is TaskStatus.SUCCESS
    assert result.data["design_task_id"] == task_id
    assert result.data["scheme_index"] == 2
    assert result.data["source_cfd_identity"]["run_id"] == first.run_id
    assert result.data["parameters"]["design_speed_rpm"] == 55000
    published = container.run_manager.verify_artifact_record(
        container.session_repository.get_artifact(result.artifacts["run_result"].rsplit("/", 1)[-1])
    )
    cases = list(published.rglob("speed_*.ccl"))
    assert len(cases) == 3
    assert all(
        read_centrifugal_ccl_config(path)["inlet_total_pressure_atm"] == 0.8 for path in cases
    )
    assert all(
        read_centrifugal_ccl_config(path)["inlet_total_temperature_k"] == 320 for path in cases
    )
    assert (source_root / "case.ccl").read_bytes() == original
    with pytest.raises(ValueError, match="当前会话"):
        container.invoke_registered_tool(
            "compressor",
            "characteristic_line_tool",
            {"source_run_id": first.run_id},
            context=replace(context, session_id="foreign"),
        )
