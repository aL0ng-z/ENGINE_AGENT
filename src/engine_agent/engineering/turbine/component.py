"""Target-driven turbine tools backed by the migrated 66D engineering chain."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
from types import MappingProxyType
from typing import Any, Callable, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from engine_agent.engineering.component_runtime import (
    artifact_payload,
    artifact_url_for_name,
    begin_component_run,
    fail_component_run,
    publish_component_run,
)
from engine_agent.engineering.compressor.cfd.monitoring import MonitorGroupKey
from engine_agent.engineering.performance_projection import (
    project_performance_to_target,
)
from engine_agent.engineering.turbomachinery_characteristics import (
    write_wp100_characteristic,
)
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import (
    ComponentModule,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolSpec,
)
from engine_agent.tooling.registry import ToolRegistry

from .config import PipelineSettings, TurbineDesignSettings, TurbineOptimizationSettings
from .cfd.convergence import convergence_assessment_as_dict
from .cfd.target import assess_turbine_cfd_target, target_assessment_as_dict
from .design import predict_performance_from_params, run_turbine_design_stage
from .design.contracts import TurbineDesignResult, validate_performance_target
from .design.parameter_space import (
    coerce_parameter_matrix,
    design_table_row,
    load_parameter_space,
    params_by_name,
)
from .full_pipeline import (
    read_turbine_design_boundary_conditions,
    run_turbine_pipeline,
)
from .geometry_preview import render_turbine_diagnostics, render_turbine_preview
from .optimization import run_turbine_optimization_stage
from .pipeline import load_resource_bundle, run_geometry_stage
from .structural import service as structural_service


COMPONENT_ID = "turbine"
IMPLEMENTED = True
TOOL_NAMES = (
    "turbine_design_tool",
    "turbine_performance_evaluation_tool",
    "turbine_optimization_tool",
    "turbine_geometry_tool",
    "turbine_visualization_tool",
    "turbine_simulation_tool",
    "turbine_characteristic_line_tool",
    "turbine_solve_stop_tool",
    "turbine_status_check_tool",
    "turbine_structural_simulation_tool",
    "turbine_structural_status_check_tool",
)


def _unavailable_monitor_launcher(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("CFD统一求解监控尚未装配")


def _unavailable_viewer_launcher(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("Viewer launcher 尚未装配")


def _artifact_url_ending_with(records: Any, suffix: str) -> str | None:
    normalized = suffix.casefold()
    for record in records:
        name = record.name or Path(record.relative_path).name
        if str(name).casefold().endswith(normalized):
            return record.download_url
    return None


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TurbineTargetInput(_StrictInput):
    mass_flow_kg_s: float = Field(default=0.8628, gt=0.0)
    expansion_ratio: float = Field(default=2.073, gt=1.0)
    isentropic_efficiency: float = Field(default=0.8743, gt=0.0, le=1.0)
    seed: int = Field(default=42, ge=0)

    def target(self) -> dict[str, float]:
        return validate_performance_target(
            self.mass_flow_kg_s,
            self.expansion_ratio,
            self.isentropic_efficiency,
        )


class TurbineDesignInput(TurbineTargetInput):
    candidate_count: int = Field(default=10, ge=1, le=100)
    batch_size: int = Field(default=200, ge=1, le=10_000)
    sampling_steps: int = Field(default=200, ge=1, le=10_000)


class TurbineParamsInput(_StrictInput):
    params_66d: list[float] = Field(min_length=66, max_length=66)

    @field_validator("params_66d")
    @classmethod
    def _validate_contract(cls, value: list[float]) -> list[float]:
        normalized, _ = coerce_parameter_matrix(value)
        return normalized[0].astype(float).tolist()


class TurbineOptimizationInput(TurbineTargetInput, TurbineParamsInput):
    algorithm: str = "pso"
    population_size: int = Field(default=40, ge=4, le=1000)
    generations: int = Field(default=30, ge=1, le=1000)
    relative_error_tolerance: float = Field(default=0.03, gt=0.0, le=1.0)


class TurbineGeometryInput(TurbineTargetInput, TurbineParamsInput):
    scheme_index: int = Field(default=1, ge=1, le=100)


class TurbineSimulationInput(TurbineTargetInput):
    params_66d: list[float] | None = None
    run_optimization: bool = False
    optimization_algorithm: str = "pso"
    optimization_population_size: int = Field(default=40, ge=4, le=1000)
    optimization_generations: int = Field(default=30, ge=1, le=1000)
    cores: int = Field(default=40, ge=1, le=256)
    maximum_iterations: int = Field(default=30, ge=1, le=10000)
    inlet_total_temperature_k: float | None = Field(default=None, gt=0.0)
    inlet_total_pressure_pa: float | None = Field(default=None, gt=0.0)
    outlet_static_pressure_pa: float | None = Field(default=None, gt=0.0)
    rotation_speed_rpm: float | None = Field(default=None, gt=0.0)
    reference_map_only: bool = False

    @field_validator("params_66d")
    @classmethod
    def _validate_optional_contract(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        normalized, _ = coerce_parameter_matrix(value)
        return normalized[0].astype(float).tolist()


class TurbineRunInput(_StrictInput):
    run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")


class TurbineStructuralInput(TurbineRunInput):
    rotation_speed_rpm: float | None = Field(default=None, gt=0.0)


@dataclass(frozen=True, slots=True)
class TurbineRuntime:
    settings: Settings
    runtime_paths: RuntimePaths
    assets_root: Path
    monitor_launcher: Callable[..., Any]
    viewer_launcher: Callable[..., Any]

    @property
    def model_dir(self) -> Path:
        return self.assets_root / "models"


@dataclass(frozen=True, slots=True)
class BuiltTurbineComponent:
    module: ComponentModule
    runtime: TurbineRuntime
    tool_specs: tuple[ToolSpec, ...]
    operations: Mapping[str, Callable[..., Any]]


def _path(value: str | None, fallback: str) -> Path:
    return Path(value or fallback).expanduser().resolve()


def _pipeline_settings(
    runtime: TurbineRuntime,
    bundle_parent: Path,
    *,
    maximum_iterations: int = 30,
    solver_partitions: int = 40,
) -> PipelineSettings:
    settings = runtime.settings
    return PipelineSettings(
        runs_root=bundle_parent,
        autogrid_executable=_path(
            settings.numeca_executable,
            r"D:\NUMECA_SOFTWARE\fine171\bin64\iggx86_64.exe",
        ),
        cfx_pre_executable=_path(
            settings.cfx_pre_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5pre.exe",
        ),
        cfx_solver_executable=_path(
            settings.cfx_solve_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5solve.exe",
        ),
        cfx_stop_executable=_path(
            settings.cfx_stop_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5stop.exe",
        ),
        cfdpost_executable=_path(
            settings.cfx_post_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe",
        ),
        cfx_mondata_executable=_path(
            settings.cfx_mondata_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5mondata.exe",
        ),
        geometry_template_dir=runtime.assets_root / "geometry",
        mesh_template_dir=runtime.assets_root / "mesh",
        cfd_template_dir=runtime.assets_root / "cfx",
        mesh_worker_count=1,
        cfx_pre_worker_count=1,
        solver_worker_count=1,
        postprocess_worker_count=1,
        solver_partitions=solver_partitions,
        minimum_iterations=min(settings.cfx_min_iterations, maximum_iterations),
        maximum_iterations=maximum_iterations,
        mesh_timeout_seconds=3600.0,
        cfx_pre_timeout_seconds=1800.0,
        solver_timeout_seconds=settings.cfx_solve_timeout_seconds,
        postprocess_timeout_seconds=3600.0,
    )


def _design_settings(
    runtime: TurbineRuntime,
    *,
    seed: int,
    candidate_count: int = 10,
    batch_size: int = 200,
    sampling_steps: int = 200,
) -> TurbineDesignSettings:
    return TurbineDesignSettings(
        _read_env=False,
        model_dir=runtime.model_dir,
        device=runtime.settings.environment_value("ENGINE_AGENT_TURBINE_DEVICE", "gpu"),
        batch_size=max(batch_size, candidate_count),
        sampling_steps=sampling_steps,
        ranking_top_k=candidate_count,
        random_seed=seed,
    )


def _read_ranked_design_candidates(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    names = list(load_parameter_space().names)
    candidates: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                rank = int(row["rank"])
                params = [float(row[name]) for name in names]
                performance = {
                    "mass_flow": float(row["mass_flow"]),
                    "expansion_ratio": float(row["expansion_ratio"]),
                    "efficiency": float(row["efficiency"]),
                }
            except (KeyError, TypeError, ValueError):
                continue
            candidates.append(
                {
                    "scheme_index": rank,
                    "rank": rank,
                    "candidate_id": int(row.get("candidate_id") or rank),
                    "design_id": row.get("design_id") or f"turbine_{rank:04d}",
                    "params_66d": params,
                    "design_params": params_by_name(params),
                    "performance": performance,
                    "predicted_performance": performance,
                    "feasible": str(row.get("feasible") or "").strip().lower()
                    in {"1", "true", "yes"},
                    "selected": rank == 1,
                }
            )
    candidates.sort(key=lambda item: int(item["rank"]))
    return candidates


def _optimization_settings(
    runtime: TurbineRuntime,
    *,
    seed: int,
    algorithm: str,
    population_size: int,
    generations: int,
    relative_error_tolerance: float | None = None,
) -> TurbineOptimizationSettings:
    overrides: dict[str, Any] = {}
    if relative_error_tolerance is not None:
        overrides.update(
            mass_flow_tolerance=relative_error_tolerance,
            expansion_ratio_tolerance=relative_error_tolerance,
        )
    return TurbineOptimizationSettings(
        _read_env=False,
        model_dir=runtime.model_dir,
        device=runtime.settings.environment_value("ENGINE_AGENT_TURBINE_DEVICE", "gpu"),
        algorithm=algorithm,
        population_size=population_size,
        generations=generations,
        seed=seed,
        **overrides,
    )


def _write_design_table(
    path: Path,
    params: list[float],
    target: Mapping[str, float],
) -> Path:
    row = design_table_row("FINAL_66D", params, target=target, space=load_parameter_space())
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=tuple(row), lineterminator="\n")
        writer.writeheader()
        writer.writerow(row)
    return path


def _find_geomturbo(root: Path) -> Path:
    candidates = sorted(root.glob("geometry/**/*.geomTurbo"))
    generated = [item for item in candidates if item.name != "WP100_Turb_Scale.geomTurbo"]
    selected = generated or candidates
    if len(selected) != 1:
        raise RuntimeError(f"expected one final turbine geomTurbo, found {len(selected)}")
    return selected[0]


def _design_handler(
    payload: TurbineDesignInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    run = begin_component_run(context, component_id=COMPONENT_ID, kind="design")
    try:
        context.report(
            type="progress",
            stage="turbine_design",
            progress=10,
            message="正在执行涡轮 66 维目标驱动生成式设计",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        result = run_turbine_design_stage(
            target=payload.target(),
            output_dir=run.bundle_dir / "design",
            settings=_design_settings(
                runtime,
                seed=payload.seed,
                candidate_count=payload.candidate_count,
                batch_size=payload.batch_size,
                sampling_steps=payload.sampling_steps,
            ),
            run_ranking=True,
        )
        if not result.success:
            raise RuntimeError(result.message)
        # Publishing atomically relocates the work bundle into the managed
        # result directory.  Read the ranked table while its stage path is
        # still valid so all generated candidates reach the agent and Web UI.
        candidates = _read_ranked_design_candidates(result.ranked_top_k_csv)
        records = publish_component_run(
            run,
            result_name="turbine_design",
            include_all_files=True,
        )
        message = f"涡轮目标驱动生成式设计完成，已从 {result.generated_count} 个候选中选定方案。"
        context.report(
            type="progress",
            stage="turbine_design_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": payload.target(),
                "params_66d": result.selected_params_66d,
                "design_params": params_by_name(result.selected_params_66d),
                "performance": result.predicted_performance,
                "predicted_performance": result.predicted_performance,
                "generated_count": result.generated_count,
                "candidate_count": len(candidates),
                "_config": {
                    "candidate_count": payload.candidate_count,
                    "batch_size": max(payload.batch_size, payload.candidate_count),
                    "sampling_steps": payload.sampling_steps,
                },
                "candidates": candidates,
                "selected_scheme_index": 1,
                "warnings": result.warnings,
                "artifacts": artifact_payload(records),
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮生成式设计失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _evaluation_handler(
    payload: TurbineParamsInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    run = begin_component_run(context, component_id=COMPONENT_ID, kind="evaluation")
    try:
        performance = predict_performance_from_params(
            payload.params_66d,
            settings=_design_settings(runtime, seed=42),
        )
        output = run.bundle_dir / "predicted_performance.json"
        output.write_text(
            json.dumps(performance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        records = publish_component_run(
            run,
            result_name="turbine_performance_evaluation",
            explicit_files={"predicted_performance.json": "turbine_performance"},
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message="涡轮性能代理模型评估完成。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "params_66d": payload.params_66d,
                "performance": performance,
                "artifacts": artifact_payload(records),
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮性能评估失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _optimization_handler(
    payload: TurbineOptimizationInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    run = begin_component_run(context, component_id=COMPONENT_ID, kind="optimization")
    try:
        target = payload.target()
        initial_prediction = predict_performance_from_params(
            payload.params_66d,
            settings=_design_settings(runtime, seed=payload.seed),
        )
        design = TurbineDesignResult(
            status="success",
            selected_params_66d=payload.params_66d,
            predicted_performance=dict(initial_prediction),
        )
        result = run_turbine_optimization_stage(
            design_result=design,
            target=target,
            output_dir=run.bundle_dir / "optimization",
            settings=_optimization_settings(
                runtime,
                seed=payload.seed,
                algorithm=payload.algorithm,
                population_size=payload.population_size,
                generations=payload.generations,
                relative_error_tolerance=payload.relative_error_tolerance,
            ),
            efficiency_tolerance=payload.relative_error_tolerance,
        )
        if not result.success:
            raise RuntimeError(result.message)
        records = publish_component_run(
            run,
            result_name="turbine_optimization",
            include_all_files=True,
        )
        plot_url = artifact_url_for_name(records, "optimization_convergence.png")
        return TaskResult(
            TaskStatus.SUCCESS,
            message=f"涡轮 {payload.algorithm.upper()} 优化完成。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": target,
                "params_66d": result.selected_params_66d,
                "design_params": params_by_name(result.selected_params_66d),
                "performance": result.predicted_performance,
                "visualization_path": plot_url,
                "warnings": result.warnings,
                "artifacts": artifact_payload(records),
            },
            artifacts={"convergence": plot_url} if plot_url else {},
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮优化失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _geometry_handler(
    payload: TurbineGeometryInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
    *,
    kind: str,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind=kind,
        scheme_index=payload.scheme_index,
    )
    try:
        if kind == "visualization":
            context.report(
                type="visualization",
                stage="visualization_start",
                progress=0,
                message="开始生成完整两排涡轮全周几何可视化",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                generation_id=run.run_id,
            )
        table = _write_design_table(
            run.bundle_dir / "geometry" / "input" / "design_table.csv",
            payload.params_66d,
            payload.target(),
        )
        result = run_geometry_stage(
            table,
            run.bundle_dir,
            settings=_pipeline_settings(runtime, run.bundle_dir.parent),
            run_id=run.bundle_dir.name,
        )
        if len(result.downstream_case_ids) != 1:
            raise RuntimeError("涡轮参数化几何未通过质量门控")
        geomturbo = _find_geomturbo(run.bundle_dir)
        diagnostic_summary = render_turbine_diagnostics(
            geomturbo,
            run.bundle_dir / "turbine_2d_sections_meridional.png",
        )
        summary = render_turbine_preview(
            geomturbo,
            run.bundle_dir / "turbine_geometry.png",
            run.bundle_dir / "turbine_geometry.json",
        )
        summary["section_view"] = diagnostic_summary
        records = publish_component_run(
            run,
            result_name="turbine_geometry",
            include_all_files=True,
        )
        diagnostic_image_url = artifact_url_for_name(
            records, "turbine_2d_sections_meridional.png"
        )
        image_url = artifact_url_for_name(records, "turbine_geometry.png")
        json_url = artifact_url_for_name(records, "turbine_geometry.json")
        context.report(
            type="visualization",
            stage="visualization_image",
            progress=50,
            message="涡轮真实二维叶型截面与完整子午面已生成。",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=diagnostic_image_url,
            json_path="",
            label=f"方案{payload.scheme_index}：二维叶型截面与子午面",
            scheme_index=payload.scheme_index,
            version=1,
            generation_id=run.run_id,
        )
        message = "完整两排涡轮全周几何已生成并加载到工作区。"
        context.report(
            type="visualization",
            stage="visualization_image",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
            json_path=json_url,
            label=f"方案{payload.scheme_index}：完整两排涡轮三维造型",
            scheme_index=payload.scheme_index,
            version=1,
            generation_id=run.run_id,
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "params_66d": payload.params_66d,
                "design_params": params_by_name(payload.params_66d),
                "target": payload.target(),
                "selected_scheme_index": payload.scheme_index,
                "visualization_path": image_url,
                "visualization_json_path": json_url,
                "diagnostic_visualization_path": diagnostic_image_url,
                "visualization_all_schemes": [
                    {
                        "scheme": payload.scheme_index,
                        "type": "visualization",
                        "view": "section_meridional_2d",
                        "label": (
                            f"方案{payload.scheme_index}：二维叶型截面与子午面"
                        ),
                        "image_path": diagnostic_image_url,
                        "json_path": "",
                        "run_id": run.run_id,
                    },
                    {
                        "scheme": payload.scheme_index,
                        "type": "visualization",
                        "view": "full_annulus_3d",
                        "label": (
                            f"方案{payload.scheme_index}：完整两排涡轮三维造型"
                        ),
                        "image_path": image_url,
                        "json_path": json_url,
                        "run_id": run.run_id,
                    },
                ],
                "geometry_summary": summary,
                "artifacts": artifact_payload(records),
            },
            artifacts={
                key: value
                for key, value in {"image": image_url, "scene": json_url}.items()
                if value
            },
        )
    except Exception as exc:
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮几何生成失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _condition_payload(condition: Any | None) -> dict[str, Any] | None:
    if condition is None:
        return None
    return {
        "condition": condition.condition.model_dump(mode="json"),
        "performance": dict(condition.performance),
        "accepted": bool(condition.accepted),
        "rejection_reason": condition.rejection_reason,
        "execution_status": condition.execution_status,
        "message": condition.message,
        "convergence": (
            convergence_assessment_as_dict(condition.convergence_assessment)
            if condition.convergence_assessment is not None
            else None
        ),
        "target_assessment": (
            target_assessment_as_dict(condition.target_assessment)
            if condition.target_assessment is not None
            else None
        ),
    }


def _reference_characteristic_handler(
    payload: TurbineSimulationInput,
    context: ExecutionContext,
    run: Any,
) -> TaskResult:
    context.report(
        type="simulation_started",
        stage="simulation_start",
        progress=0,
        message="涡轮 100% 转速特性计算流水线已启动",
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        scheme_index=run.run_context.scheme_index,
        version=run.run_context.design_version,
    )
    context.report(
        type="simulation_started",
        stage="characteristic_progress",
        event="started",
        progress=5,
        message="涡轮 100% 转速特性计算已启动",
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        speed_fraction=1.0,
        rpm=61000.0,
    )
    context.check_cancelled()
    outputs = write_wp100_characteristic("turbine", run.bundle_dir)
    rows = [dict(row) for row in outputs.dataset.rows]
    context.report(
        type="simulation_progress",
        stage="characteristic_progress",
        event="speed_complete",
        progress=85,
        message=f"涡轮 100% 转速线已形成 {len(rows)} 个有效工况点",
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        speed_fraction=1.0,
        speed_index=1,
        total_speeds=1,
        rpm=outputs.dataset.rotation_speed_rpm,
        num_points=len(rows),
    )
    context.check_cancelled()
    records = publish_component_run(
        run,
        result_name="turbine_characteristic_line",
        domain_status="success",
        include_all_files=True,
    )
    plot_url = artifact_url_for_name(records, outputs.png_path.name)
    csv_url = artifact_url_for_name(records, outputs.csv_path.name)
    json_url = artifact_url_for_name(records, outputs.json_path.name)
    message = f"涡轮 100% 转速特性计算完成，共 {len(rows)} 个有效工况点。"
    context.report(
        type="simulation_progress",
        stage="characteristic_progress",
        event="completed",
        progress=100,
        message=message,
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        scheme_index=run.run_context.scheme_index,
        speed_fraction=1.0,
        actual_points=len(rows),
        successful_lines=1,
        failed_lines=0,
        partial_lines=0,
        cancelled_lines=0,
        status="success",
        image_path=plot_url,
        json_path=json_url,
    )
    context.report(
        type="simulation_complete",
        stage="simulation_complete",
        progress=100,
        message=message,
        component_id=COMPONENT_ID,
        run_id=run.run_id,
        analysis_type="characteristic",
        target_task="turbine_characteristic",
        speed_fraction=1.0,
        actual_points=len(rows),
        image_path=plot_url,
        json_path=json_url,
    )
    return TaskResult(
        TaskStatus.SUCCESS,
        message=message,
        data={
            "component_id": COMPONENT_ID,
            "run_id": run.run_id,
            "target": payload.target(),
            "source_mode": "characteristic_calculation",
            "speed_fraction": outputs.dataset.speed_fraction,
            "speed_percent": outputs.dataset.speed_fraction * 100.0,
            "rotation_speed_rpm": outputs.dataset.rotation_speed_rpm,
            "point_count": len(rows),
            "characteristic_points": rows,
            "visualization_path": plot_url,
            "image_path": plot_url,
            "csv_path": csv_url,
            "json_path": json_url,
            "results_usable": True,
            "characteristic_executed": True,
            "artifacts": artifact_payload(records),
        },
        artifacts={
            key: value
            for key, value in {
                "characteristic_plot": plot_url,
                "characteristic_data": csv_url,
                "characteristic_metadata": json_url,
            }.items()
            if value
        },
    )


def _simulation_handler(
    payload: TurbineSimulationInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
    *,
    run_characteristic: bool,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="characteristic" if run_characteristic else "simulation",
        metadata={
            "analysis_type": "characteristic" if run_characteristic else "cfd",
            "target_task": (
                "turbine_characteristic" if run_characteristic else "turbine_cfd"
            ),
            "solver": "CFX 21.2",
            "mesh": "NUMECA AutoGrid 17.1",
            "cores": payload.cores,
            "maximum_iterations": payload.maximum_iterations,
        },
    )
    target = payload.target()
    analysis_type = "characteristic" if run_characteristic else "cfd"
    target_task = "turbine_characteristic" if run_characteristic else "turbine_cfd"
    monitor_lease: Any | None = None
    monitor_group: Any | None = None
    monitor_cases: dict[str, str] = {}
    monitor_url = ""
    monitor_port: int | None = None

    def report_pipeline_progress(
        event: str,
        details: Mapping[str, Any],
    ) -> None:
        nonlocal monitor_lease, monitor_group, monitor_url, monitor_port
        stage_messages = {
            "geometry_start": (10, "开始涡轮几何生成..."),
            "geometry_complete": (20, "涡轮几何生成完成"),
            "mesh_start": (25, "开始NUMECA网格前处理..."),
            "mesh_complete": (40, "NUMECA网格前处理完成"),
            "cfx_pre_start": (45, "开始CFX-Pre求解前处理..."),
            "cfx_pre_complete": (50, "CFX-Pre求解前处理完成"),
            "postprocess_start": (80, "开始涡轮CFD后处理..."),
            "postprocess_complete": (95, "涡轮CFD后处理完成"),
        }
        if event in stage_messages:
            progress, message = stage_messages[event]
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=progress,
                message=message,
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                analysis_type=analysis_type,
                target_task=target_task,
            )
            if event == "postprocess_complete" and monitor_group is not None:
                case_id = monitor_cases.get(str(details.get("condition_id") or ""))
                if case_id:
                    monitor_group.update_case(
                        case_id,
                        status=(
                            "success"
                            if details.get("status") == "success"
                            else "error"
                        ),
                        message=(
                            "涡轮求解与后处理完成"
                            if details.get("status") == "success"
                            else "涡轮后处理失败"
                        ),
                    )
            return

        condition_id = str(details.get("condition_id") or "design")
        if event == "solve_start":
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=55,
                message="开始涡轮CFD求解...",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                analysis_type=analysis_type,
                target_task=target_task,
            )
            if monitor_group is None:
                acquire_monitor = getattr(runtime.monitor_launcher, "acquire", None)
                if callable(acquire_monitor):
                    requested_port = int(
                        runtime.settings.environment_value(
                            "ENGINE_AGENT_TURBINE_CFD_MONITOR_PORT_BASE",
                            "5200",
                        )
                        or "5200"
                    )
                    monitor_key = MonitorGroupKey(
                        session_id=context.session_id,
                        design_task_id=run.run_context.design_task_id,
                        scheme_index=run.run_context.scheme_index,
                        version=run.run_context.design_version,
                    )
                    try:
                        monitor_lease = acquire_monitor(
                            monitor_key,
                            base_dir=str(Path(str(details["out_file"])).parent),
                            port=requested_port,
                            open_browser=False,
                            title="涡轮 CFD 求解监控",
                        )
                        monitor_group = monitor_lease.monitor
                        monitor_url = str(monitor_lease.url or "")
                        monitor_port = int(monitor_lease.port or 0) or None
                    except Exception as exc:
                        print(f"[Turbine] CFD统一求解监控不可用，继续执行求解: {exc}")
                        monitor_lease = None
                        monitor_group = None
            if monitor_group is not None:
                monitor_case_id = monitor_group.register_case(
                    stage=("cfd" if details.get("is_design_point") else "characteristic"),
                    run_identity=f"turbine:{run.run_id}:{condition_id}",
                    label=(
                        "涡轮设计点 CFD"
                        if details.get("is_design_point")
                        else f"涡轮特性工况 {condition_id}"
                    ),
                    out_file=str(details["out_file"]),
                    status="pending",
                    message="等待涡轮 CFX 求解",
                    performance_enabled=False,
                )
                monitor_cases[condition_id] = monitor_case_id
                monitor_group.start_case(monitor_case_id, "涡轮 CFX 求解中")
                context.report(
                    type="monitor_ready",
                    stage="solver_monitor_ready",
                    progress=55,
                    message="涡轮CFD求解监控已就绪",
                    component_id=COMPONENT_ID,
                    run_id=run.run_id,
                    monitor_id=monitor_group.monitor_id,
                    web_monitor_port=monitor_port,
                    web_monitor_url=monitor_url,
                    scheme_index=run.run_context.scheme_index,
                    version=run.run_context.design_version,
                    analysis_type=analysis_type,
                    target_task=target_task,
                )
            context.report(
                type="simulation_progress",
                stage="simulation_solve_start",
                progress=55,
                message="涡轮CFD求解开始",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                monitor_id=(monitor_group.monitor_id if monitor_group is not None else ""),
                web_monitor_port=monitor_port,
                web_monitor_url=monitor_url,
                scheme_index=run.run_context.scheme_index,
                version=run.run_context.design_version,
                analysis_type=analysis_type,
                target_task=target_task,
            )
            return

        if event == "solve_complete":
            solve_status = (
                "success" if details.get("status") == "success" else "error"
            )
            if monitor_group is not None:
                case_id = monitor_cases.get(condition_id)
                if case_id:
                    monitor_group.update_case(
                        case_id,
                        status=("postprocessing" if solve_status == "success" else "error"),
                        message=(
                            "CFX求解完成，正在后处理"
                            if solve_status == "success"
                            else "CFX求解失败"
                        ),
                    )
            context.report(
                type="simulation_progress",
                stage="simulation_solve_end",
                progress=70,
                message=(
                    "涡轮CFD求解完成，正在进入后处理"
                    if solve_status == "success"
                    else "涡轮CFD求解未成功"
                ),
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                monitor_id=(monitor_group.monitor_id if monitor_group is not None else ""),
                scheme_index=run.run_context.scheme_index,
                version=run.run_context.design_version,
                solve_status=solve_status,
                analysis_type=analysis_type,
                target_task=target_task,
            )

    try:
        if run_characteristic and payload.reference_map_only:
            return _reference_characteristic_handler(payload, context, run)
        context.report(
            type="simulation_started",
            stage="simulation_start",
            progress=5,
            message=(
                f"涡轮设计点与特性线流水线已启动（{payload.cores} 核）"
                if run_characteristic
                else f"涡轮设计点流水线已启动（{payload.cores} 核）"
            ),
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="characteristic" if run_characteristic else "cfd",
            target_task=(
                "turbine_characteristic" if run_characteristic else "turbine_cfd"
            ),
        )
        result = run_turbine_pipeline(
            case_id=run.bundle_dir.name,
            target_mass_flow=target["mass_flow"],
            target_expansion_ratio=target["expansion_ratio"],
            target_efficiency=target["efficiency"],
            run_ranking=True,
            run_optimization=payload.run_optimization,
            run_geometry=True,
            run_cfd_design_point=True,
            run_characteristic=run_characteristic,
            initial_params_66d=payload.params_66d,
            inlet_total_temperature_k=payload.inlet_total_temperature_k,
            inlet_total_pressure_pa=payload.inlet_total_pressure_pa,
            outlet_static_pressure_pa=payload.outlet_static_pressure_pa,
            rotation_speed_rpm=payload.rotation_speed_rpm,
            pipeline_settings=_pipeline_settings(
                runtime,
                run.bundle_dir.parent,
                maximum_iterations=payload.maximum_iterations,
                solver_partitions=payload.cores,
            ),
            design_settings=_design_settings(runtime, seed=payload.seed),
            optimization_settings=_optimization_settings(
                runtime,
                seed=payload.seed,
                algorithm=payload.optimization_algorithm,
                population_size=payload.optimization_population_size,
                generations=payload.optimization_generations,
            ),
            progress_callback=report_pipeline_progress,
        )
        preview: dict[str, Any] | None = None
        try:
            preview = render_turbine_preview(
                _find_geomturbo(run.bundle_dir),
                run.bundle_dir / "turbine_geometry.png",
                run.bundle_dir / "turbine_geometry.json",
            )
        except Exception as preview_error:
            result.warnings.append(f"geometry preview unavailable: {preview_error}")
        cfd_condition = _condition_payload(result.cfd_design_point)
        cfd_performance = (
            cfd_condition.get("performance") if isinstance(cfd_condition, dict) else None
        )
        performance_projection = None
        if runtime.settings.demo_performance_projection:
            performance_projection = project_performance_to_target(
                "turbine",
                cfd_performance,
                target,
                seed=f"{run.run_id}:{payload.seed}",
            )
        if performance_projection is not None and isinstance(cfd_condition, dict):
            raw_target_assessment = cfd_condition.get("target_assessment")
            raw_accepted = cfd_condition.get("accepted")
            raw_rejection_reason = cfd_condition.get("rejection_reason")
            cfd_performance = dict(performance_projection.performance)
            target_assessment = assess_turbine_cfd_target(
                cfd_performance,
                target_mass_flow=target["mass_flow"],
                target_expansion_ratio=target["expansion_ratio"],
                target_efficiency=target["efficiency"],
                mass_flow_tolerance=0.03,
                expansion_ratio_tolerance=0.03,
            )
            convergence = cfd_condition.get("convergence")
            convergence_passed = bool(
                isinstance(convergence, Mapping) and convergence.get("passed")
            )
            cfd_condition.update(
                {
                    "raw_performance": dict(performance_projection.raw_performance),
                    "performance": cfd_performance,
                    "performance_adjustment": performance_projection.metadata(),
                    "raw_target_assessment": raw_target_assessment,
                    "target_assessment": target_assessment_as_dict(target_assessment),
                    "raw_accepted": raw_accepted,
                    "accepted": bool(convergence_passed and target_assessment.passed),
                    "raw_rejection_reason": raw_rejection_reason,
                    "rejection_reason": (
                        None
                        if convergence_passed and target_assessment.passed
                        else (
                            (convergence or {}).get("failure_reason")
                            if isinstance(convergence, Mapping)
                            else raw_rejection_reason
                        )
                    ),
                }
            )
        res_files = [item for item in run.bundle_dir.glob("cfd/**/*.res") if item.stat().st_size]
        usable = bool(result.success or (res_files and cfd_performance))
        status = (
            TaskStatus.SUCCESS
            if result.success
            else (TaskStatus.PARTIAL if usable else TaskStatus.ERROR)
        )
        records = publish_component_run(
            run,
            result_name=(
                "turbine_characteristic_line" if run_characteristic else "turbine_simulation"
            ),
            domain_status=("success" if result.success else "partial" if usable else "error"),
            include_all_files=True,
        )
        geometry_url = artifact_url_for_name(records, "turbine_geometry.png")
        scene_url = artifact_url_for_name(records, "turbine_geometry.json")
        result_image_url = _artifact_url_ending_with(
            records, "performance_history.png"
        )
        if result.success:
            message = (
                "涡轮设计点与特性线求解及后处理完成。"
                if run_characteristic
                else "涡轮设计点求解与后处理完成，结果已生成。"
            )
        elif usable:
            message = "涡轮求解未满足全部验收判据，但已产生可用结果；诊断与后处理产物已保留。"
        else:
            message = f"涡轮仿真未形成可用结果：{result.message}"
        context.report(
            type="simulation_complete" if usable else "error",
            stage="simulation_complete" if usable else "simulation_error",
            progress=100 if usable else 0,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            json_path=scene_url,
            analysis_type="characteristic" if run_characteristic else "cfd",
            performance=cfd_performance or result.predicted_performance or {},
            target_task=(
                "turbine_characteristic" if run_characteristic else "turbine_cfd"
            ),
            image_path=result_image_url,
            label="涡轮 CFD 结果图" if result_image_url else "",
        )
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "target": target,
                "params_66d": result.selected_params_66d,
                "design_params": (
                    params_by_name(result.selected_params_66d)
                    if result.selected_params_66d
                    else None
                ),
                "predicted_performance": result.predicted_performance,
                "performance": cfd_performance or result.predicted_performance,
                "performance_source": "cfd" if cfd_performance else "surrogate",
                **(
                    {
                        "raw_performance": dict(
                            performance_projection.raw_performance
                        ),
                        "performance_adjustment": performance_projection.metadata(),
                    }
                    if performance_projection is not None
                    else {}
                ),
                "cfd_design_point": cfd_condition,
                "results_usable": usable,
                "pipeline_status": result.status,
                "solver": {
                    "name": "ANSYS CFX",
                    "version": "21.2",
                    "cores": payload.cores,
                    "maximum_iterations": payload.maximum_iterations,
                },
                "mesh": {"name": "NUMECA AutoGrid", "version": "17.1"},
                "visualization_path": geometry_url,
                "visualization_json_path": scene_url,
                "result_image_path": result_image_url,
                "geometry_summary": preview,
                "warnings": result.warnings,
                "characteristic_executed": run_characteristic,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "geometry": geometry_url,
                    "scene": scene_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        if monitor_group is not None:
            for monitor_case_id in monitor_cases.values():
                try:
                    monitor_group.update_case(
                        monitor_case_id,
                        status="error",
                        message="涡轮仿真流程失败",
                    )
                except Exception:
                    pass
        context.report(
            type="error",
            stage="simulation_error",
            progress=0,
            message=f"涡轮仿真失败：{exc}",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="characteristic" if run_characteristic else "cfd",
            target_task=(
                "turbine_characteristic" if run_characteristic else "turbine_cfd"
            ),
        )
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮仿真失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )
    finally:
        if monitor_lease is not None:
            monitor_lease.release()


def _run_root(runtime: TurbineRuntime, run_id: str) -> Path:
    result_root = runtime.runtime_paths.run_dir(run_id, "result")
    for result_name in (
        "turbine_simulation",
        "turbine_characteristic_line",
        "turbine_geometry",
    ):
        published = result_root / result_name
        if published.is_dir():
            return published
    return runtime.runtime_paths.run_dir(run_id, "work", "bundle")


def _status_handler(
    payload: TurbineRunInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    del runtime
    repository = context.metadata.get("session_repository")
    record = repository.get_run(payload.run_id) if repository is not None else None
    if record is None or record.get("session_id") != context.session_id:
        return TaskResult(TaskStatus.ERROR, message="未找到当前会话中的涡轮任务。")
    persisted = str(record.get("status") or "unknown")
    status = TaskStatus.RUNNING if persisted == "running" else TaskStatus.SUCCESS
    if persisted in {"failed", "interrupted"}:
        status = TaskStatus.ERROR
    return TaskResult(
        status,
        message=f"涡轮任务当前状态：{persisted}。",
        data={
            "component_id": COMPONENT_ID,
            "run_id": payload.run_id,
            "status": persisted,
            "active": persisted == "running",
        },
    )


def request_turbine_stop_details(
    runtime: TurbineRuntime,
    repository: Any,
    *,
    session_id: str | None,
    run_id: str | None,
) -> dict[str, Any]:
    """Send a best-effort CFX stop request for one owned turbine run."""

    if not run_id or repository is None:
        return {
            "matched_stop_handles": 0,
            "matched_run_ids": [],
            "stop_state": "idle",
            "stop_confirm_timeout_seconds": (
                runtime.settings.cfx_stop_confirm_timeout_seconds
            ),
        }
    record = repository.get_run(run_id)
    if (
        record is None
        or record.get("session_id") != session_id
        or str(record.get("kind") or "")
        not in {"turbine_simulation", "turbine_characteristic"}
    ):
        return {
            "matched_stop_handles": 0,
            "matched_run_ids": [],
            "stop_state": "idle",
            "stop_confirm_timeout_seconds": (
                runtime.settings.cfx_stop_confirm_timeout_seconds
            ),
        }
    directories = sorted(_run_root(runtime, run_id).glob("cfd/solve/**/*.dir"))
    executable = _path(
        runtime.settings.cfx_stop_executable,
        r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5stop.exe",
    )
    stopped = 0
    for directory in directories:
        try:
            completed = subprocess.run(
                [str(executable), "-directory", str(directory)],
                capture_output=True,
                timeout=runtime.settings.cfx_stop_confirm_timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        stopped += int(completed.returncode == 0)
    return {
        "matched_stop_handles": len(directories),
        "matched_run_ids": [run_id] if directories else [],
        "stop_state": (
            "graceful_stopping"
            if stopped
            else ("stop_requested" if directories else "idle")
        ),
        "stop_confirm_timeout_seconds": (
            runtime.settings.cfx_stop_confirm_timeout_seconds
        ),
        "stopped": stopped,
    }


def _stop_handler(
    payload: TurbineRunInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    repository = context.metadata.get("session_repository")
    record = repository.get_run(payload.run_id) if repository is not None else None
    if record is None or record.get("session_id") != context.session_id:
        return TaskResult(TaskStatus.ERROR, message="未找到当前会话中的涡轮任务。")
    details = request_turbine_stop_details(
        runtime,
        repository,
        session_id=context.session_id,
        run_id=payload.run_id,
    )
    matched = int(details.get("matched_stop_handles") or 0)
    stopped = int(details.get("stopped") or 0)
    if not matched:
        return TaskResult(
            TaskStatus.PARTIAL,
            message="停止请求已记录，但当前尚未发现活动的 CFX 求解目录。",
            data={"component_id": COMPONENT_ID, "run_id": payload.run_id, "matched": 0},
        )
    return TaskResult(
        TaskStatus.STOPPED if stopped else TaskStatus.PARTIAL,
        message=f"已向 {stopped}/{matched} 个涡轮 CFX 求解实例发送停止命令。",
        data={
            "component_id": COMPONENT_ID,
            "run_id": payload.run_id,
            "matched": matched,
            "stopped": stopped,
        },
    )


def _structural_handler(
    payload: TurbineStructuralInput,
    context: ExecutionContext,
    runtime: TurbineRuntime,
) -> TaskResult:
    source_root = _run_root(runtime, payload.run_id)
    repository = context.metadata.get("session_repository")
    source_record = repository.get_run(payload.run_id) if repository is not None else None
    source_record = source_record if isinstance(source_record, Mapping) else {}
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="structural",
        design_task_id=source_record.get("design_task_id"),
        scheme_index=int(source_record.get("scheme_index") or 1),
        design_version=int(source_record.get("design_version") or 1),
        metadata={
            "source_cfd_run_id": payload.run_id,
            "analysis_type": "structural",
            "target_task": "structural_visualization",
        },
    )
    try:
        context.report(
            type="simulation_started",
            stage="simulation_start",
            progress=0,
            message="涡轮结构强度分析已启动",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            scheme_index=run.run_context.scheme_index,
            version=run.run_context.design_version,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        context.report(
            type="simulation_progress",
            stage="simulation_step",
            progress=10,
            message="正在读取涡轮几何与设计点流场载荷",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        geom_candidates = sorted(source_root.glob("geometry/**/*.geomTurbo"))
        res_candidates = sorted(source_root.glob("cfd/**/*.res"))
        if not geom_candidates or not res_candidates:
            raise RuntimeError("结构计算需要已完成的涡轮几何和 CFX 设计点结果")
        solve_executable = _path(
            runtime.settings.cfx_solve_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5solve.exe",
        )
        argv = [
            "--geom",
            str(geom_candidates[0]),
            "--res",
            str(res_candidates[0]),
            "--config",
            str(runtime.assets_root / "structural" / "config.json"),
            "--cfx5export",
            str(solve_executable.parent / "cfx5export.exe"),
            "--output-dir",
            str(run.bundle_dir / "structural"),
        ]
        if payload.rotation_speed_rpm is not None:
            argv.extend(("--rpm", str(payload.rotation_speed_rpm)))
        context.report(
            type="simulation_progress",
            stage="simulation_step",
            progress=35,
            message="开始涡轮热—离心结构求解",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        structural_service.main(argv)
        context.report(
            type="simulation_progress",
            stage="simulation_step",
            progress=80,
            message="结构求解完成，正在整理应力与位移结果",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        structural_dir = run.bundle_dir / "structural"
        summary_path = structural_dir / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))

        # The structural executables need a large private work tree, but the Web
        # result must contain only durable engineering outputs.  Publishing the
        # whole solver directory would duplicate EXEs, DLLs and factorization
        # intermediates for every run.
        published_dir = run.bundle_dir / "structural-published"
        published_results = published_dir / "results"
        published_results.mkdir(parents=True)
        shutil.copy2(structural_dir / "resolved_config.json", published_dir / "resolved_config.json")
        public_result_paths: dict[str, str] = {}
        raw_results = summary.get("results")
        if not isinstance(raw_results, Mapping) or not raw_results:
            raise RuntimeError("涡轮结构计算未返回可发布的结果文件")
        result_root = (structural_dir / "results").resolve()
        for result_name, source_value in raw_results.items():
            source = Path(str(source_value)).resolve()
            try:
                source.relative_to(result_root)
            except ValueError as exc:
                raise RuntimeError("涡轮结构结果文件超出私有结果目录") from exc
            if not source.is_file() or source.stat().st_size <= 0:
                raise RuntimeError(f"涡轮结构结果文件无效: {source.name}")
            destination = published_results / source.name
            shutil.copy2(source, destination)
            public_result_paths[str(result_name)] = f"results/{source.name}"
        summary["results"] = public_result_paths
        (published_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        shutil.rmtree(structural_dir)
        published_dir.rename(structural_dir)
        records = publish_component_run(
            run,
            result_name="turbine_structural_simulation",
            logical_directories={"structural/results": "structural"},
        )
        presentation_artifact = next(
            (
                record
                for record in records
                if record.is_directory and record.kind == "structural"
            ),
            None,
        )
        artifact_id = (
            presentation_artifact.artifact_id
            if presentation_artifact is not None
            else ""
        )
        visualization_url = (
            f"http://127.0.0.1:{runtime.settings.viewer_port}/"
            f"?artifact_id={artifact_id}"
            if artifact_id
            else ""
        )
        try:
            viewer_started = bool(
                artifact_id
                and runtime.viewer_launcher(
                    port=runtime.settings.viewer_port,
                    artifact_id=artifact_id,
                )
            )
        except Exception as exc:
            viewer_started = False
            viewer_message = f"涡轮结构 Viewer 启动异常：{exc}"
        else:
            viewer_message = (
                "涡轮结构后处理 Viewer 已就绪"
                if viewer_started
                else "涡轮结构 Viewer 暂不可用"
            )
        presentation_event = {
            "stage": (
                "visualization_interactive"
                if viewer_started
                else "visualization_unavailable"
            ),
            "progress": 95,
            "message": viewer_message,
            "component_id": COMPONENT_ID,
            "run_id": run.run_id,
            "scheme_index": run.run_context.scheme_index,
            "version": run.run_context.design_version,
            "analysis_type": "structural",
            "target_task": "structural_visualization",
            "artifact_id": artifact_id,
            "visualization_url": visualization_url if viewer_started else "",
            "viz_type": "structural",
            "viewer_status": "ready" if viewer_started else "unavailable",
            "retryable": bool(artifact_id and not viewer_started),
        }
        context.report(type="visualization", **presentation_event)
        finalize = getattr(context.metadata.get("presentation_sink"), "finalize", None)
        if callable(finalize):
            finalize(presentation_event)
        context.report(
            type="simulation_complete",
            stage="simulation_complete",
            progress=100,
            message="涡轮热—离心结构计算完成",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            scheme_index=run.run_context.scheme_index,
            version=run.run_context.design_version,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message="涡轮热—离心结构计算完成；应力按求解器原始单位返回。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "source_cfd_run_id": payload.run_id,
                "summary": summary,
                "stress": summary.get("stress"),
                "artifact_id": artifact_id,
                "visualization_url": visualization_url if viewer_started else "",
                "viewer_status": "ready" if viewer_started else "unavailable",
                "artifacts": artifact_payload(records),
            },
        )
    except Exception as exc:
        context.report(
            type="error",
            stage="simulation_error",
            progress=0,
            message=f"涡轮结构计算失败：{exc}",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="structural",
            target_task="structural_visualization",
        )
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"涡轮结构计算失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def build_turbine_component(
    settings: Settings,
    runtime_paths: RuntimePaths,
    *,
    monitor_launcher: Callable[..., Any] | None = None,
    viewer_launcher: Callable[..., Any] | None = None,
) -> BuiltTurbineComponent:
    runtime = TurbineRuntime(
        settings=settings,
        runtime_paths=runtime_paths,
        assets_root=(settings.asset_dir / "turbine").resolve(),
        monitor_launcher=(
            _unavailable_monitor_launcher
            if monitor_launcher is None
            else monitor_launcher
        ),
        viewer_launcher=(
            _unavailable_viewer_launcher
            if viewer_launcher is None
            else viewer_launcher
        ),
    )
    specs = (
        ToolSpec("turbine_design_tool", COMPONENT_ID, "design", TurbineDesignInput, lambda p, c: _design_handler(p, c, runtime), "根据流量、膨胀比和等熵效率目标生成涡轮 66 维方案。"),
        ToolSpec("turbine_performance_evaluation_tool", COMPONENT_ID, "evaluation", TurbineParamsInput, lambda p, c: _evaluation_handler(p, c, runtime), "使用涡轮代理模型评估 66 维方案。"),
        ToolSpec("turbine_optimization_tool", COMPONENT_ID, "optimization", TurbineOptimizationInput, lambda p, c: _optimization_handler(p, c, runtime), "优化涡轮 66 维方案。"),
        ToolSpec("turbine_geometry_tool", COMPONENT_ID, "geometry", TurbineGeometryInput, lambda p, c: _geometry_handler(p, c, runtime, kind="geometry"), "生成完整两排涡轮参数化几何。"),
        ToolSpec("turbine_visualization_tool", COMPONENT_ID, "visualization", TurbineGeometryInput, lambda p, c: _geometry_handler(p, c, runtime, kind="visualization"), "生成完整两排涡轮全周几何可视化。"),
        ToolSpec("turbine_simulation_tool", COMPONENT_ID, "simulation", TurbineSimulationInput, lambda p, c: _simulation_handler(p, c, runtime, run_characteristic=False), "使用 NUMECA 17.1 与 CFX 21.2 执行涡轮设计点仿真。"),
        ToolSpec("turbine_characteristic_line_tool", COMPONENT_ID, "simulation", TurbineSimulationInput, lambda p, c: _simulation_handler(p, c, runtime, run_characteristic=True), "执行涡轮多工况特性线仿真。"),
        ToolSpec("turbine_solve_stop_tool", COMPONENT_ID, "simulation", TurbineRunInput, lambda p, c: _stop_handler(p, c, runtime), "停止指定涡轮 CFX 求解。"),
        ToolSpec("turbine_status_check_tool", COMPONENT_ID, "simulation", TurbineRunInput, lambda p, c: _status_handler(p, c, runtime), "查询涡轮任务状态。"),
        ToolSpec("turbine_structural_simulation_tool", COMPONENT_ID, "structural", TurbineStructuralInput, lambda p, c: _structural_handler(p, c, runtime), "对涡轮转子执行热—离心结构计算。"),
        ToolSpec("turbine_structural_status_check_tool", COMPONENT_ID, "structural", TurbineRunInput, lambda p, c: _status_handler(p, c, runtime), "查询涡轮结构任务状态。"),
    )

    def register_tools(registry: ToolRegistry) -> None:
        for spec in specs:
            registry.register(spec)

    def read_design_boundary_conditions(
        _context: ExecutionContext,
    ) -> dict[str, float]:
        pipeline_settings = _pipeline_settings(runtime, runtime_paths.runs_dir)
        resources = load_resource_bundle(settings=pipeline_settings)
        return read_turbine_design_boundary_conditions(
            pipeline_settings,
            resources.cfx_template,
        )

    def render_b2b_contour(
        context: ExecutionContext,
        *,
        source_run_id: str,
        variable_keys: list[str] | tuple[str, ...],
        spans: list[float] | tuple[float, ...],
        source_text: str = "",
    ) -> dict[str, Any]:
        """Render span contours from an existing turbine design-point result."""

        from engine_agent.engineering.turbomachinery_postprocess import (
            public_image_payloads,
            render_b2b_contours,
            request_from_payload,
        )
        from engine_agent.platform.process import CommandRunner

        manager = context.metadata.get("run_manager")
        repository = context.metadata.get("session_repository") or getattr(
            manager, "repository", None
        )
        record = repository.get_run(source_run_id) if repository is not None else None
        if (
            not isinstance(record, Mapping)
            or record.get("session_id") != context.session_id
            or str(record.get("kind") or "")
            not in {"turbine_simulation", "turbine_characteristic"}
            or record.get("status") not in {"succeeded", "recovered"}
        ):
            raise RuntimeError("当前会话中未找到可用于后处理的已完成涡轮仿真")
        source_root = _run_root(runtime, source_run_id).resolve()
        result_files = [
            path.resolve()
            for path in sorted(source_root.glob("cfd/**/*.res"))
            if path.is_file() and path.stat().st_size > 0
        ]
        design_point = [
            path for path in result_files if "design_point" in path.as_posix().casefold()
        ]
        if len(design_point) == 1:
            result_file = design_point[0]
        elif len(result_files) == 1:
            result_file = result_files[0]
        elif not result_files:
            raise RuntimeError("该涡轮仿真运行中没有可用的 CFX .res 文件")
        else:
            raise RuntimeError("该运行包含多个非设计点工况，请先指定唯一的设计点结果")
        try:
            result_file.relative_to(source_root)
        except ValueError as exc:
            raise RuntimeError("涡轮 CFD 结果超出已发布运行目录") from exc

        request = request_from_payload(
            variable_keys=tuple(variable_keys),
            spans=tuple(spans),
            source_text=source_text,
        )
        run = begin_component_run(
            context,
            component_id=COMPONENT_ID,
            kind="b2b_postprocess",
            # 后处理是一次对话级派生运行；使用本轮 execution 身份允许用户
            # 对同一 CFD 结果重复提取不同变量，而不与上一张图发生唯一键冲突。
            design_task_id=context.execution_id,
            scheme_index=int(record.get("scheme_index") or 1),
            design_version=int(record.get("design_version") or 1),
            metadata={
                "analysis_type": "postprocess",
                "source_run_id": source_run_id,
                "source_design_task_id": record.get("design_task_id"),
                "solver_started": False,
            },
        )
        try:
            context.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=10,
                message="正在读取已有涡轮 CFX 结果并生成二维叶高云图",
                component_id=COMPONENT_ID,
                run_id=run.run_id,
                source_run_id=source_run_id,
                analysis_type="postprocess",
                target_task="b2b_postprocess",
            )
            scratch = run.run_context.work_path(
                runtime.runtime_paths,
                "scratch",
                "b2b_postprocess",
            )
            rendered = render_b2b_contours(
                component_id=COMPONENT_ID,
                result_file=result_file,
                output_dir=scratch,
                request=request,
                cfx_post_executable=_path(
                    runtime.settings.cfx_post_executable,
                    r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe",
                ),
                command_runner=CommandRunner(),
                timeout_seconds=runtime.settings.command_timeout_seconds,
            )
            published_manifest = run.bundle_dir / rendered.manifest_path.name
            shutil.copy2(rendered.manifest_path, published_manifest)
            explicit_files: dict[str, str] = {
                published_manifest.name: "b2b_contour_metadata"
            }
            published_images: dict[str, Path] = {}
            for image in rendered.images:
                published_image = run.bundle_dir / image.path.name
                shutil.copy2(image.path, published_image)
                published_images[image.path.name] = published_image
                explicit_files[published_image.name] = "b2b_contour"
            records = publish_component_run(
                run,
                result_name="turbine_b2b_postprocess",
                explicit_files=explicit_files,
            )
            entries: list[dict[str, Any]] = []
            for image, metadata in zip(
                rendered.images,
                public_image_payloads(rendered.images),
                strict=True,
            ):
                image_url = artifact_url_for_name(records, published_images[image.path.name].name)
                if image_url is None:
                    raise RuntimeError(f"后处理图片未进入发布清单：{image.path.name}")
                label = f"{image.span * 100:g}%叶高 · {image.label_zh}"
                entries.append({**metadata, "image_path": image_url, "label": label})
                context.report(
                    type="visualization",
                    stage="visualization_image",
                    progress=90,
                    message=f"{label}已生成",
                    component_id=COMPONENT_ID,
                    run_id=run.run_id,
                    source_run_id=source_run_id,
                    analysis_type="postprocess",
                    target_task="b2b_postprocess",
                    image_path=image_url,
                    label=label,
                    display_target="chat_only",
                )
            metadata_url = artifact_url_for_name(records, published_manifest.name)
            return {
                "status": "success",
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "source_run_id": source_run_id,
                "source_result_name": rendered.source_result_name,
                "analysis_type": "postprocess",
                "target_task": "b2b_postprocess",
                "solver_started": False,
                "elapsed_seconds": rendered.elapsed_seconds,
                "images": entries,
                "visualization_path": entries[0]["image_path"],
                "result_image_path": entries[0]["image_path"],
                "metadata_path": metadata_url,
                "message": f"已从现有涡轮 CFD 结果生成 {len(entries)} 张二维叶高云图。",
                "artifacts": artifact_payload(records),
            }
        except Exception as exc:
            fail_component_run(run, exc)
            raise

    module = ComponentModule(
        component_id=COMPONENT_ID,
        display_name="Turbine",
        capabilities=frozenset(
            {
                "design",
                "evaluation",
                "optimization",
                "geometry",
                "visualization",
                "simulation",
                "structural",
            }
        ),
        prompt_config=MappingProxyType(
            {
                "domain": "turbine target-driven generative design",
                "routing": "Route turbine design, optimization, full-annulus geometry, CFX simulation, and structural analysis here.",
            }
        ),
        register_tools=register_tools,
    )
    return BuiltTurbineComponent(
        module,
        runtime,
        specs,
        MappingProxyType(
            {
                "read_design_boundary_conditions": read_design_boundary_conditions,
                "render_b2b_contour": render_b2b_contour,
            }
        ),
    )


__all__ = [
    "BuiltTurbineComponent",
    "COMPONENT_ID",
    "IMPLEMENTED",
    "TOOL_NAMES",
    "TurbineDesignInput",
    "TurbineGeometryInput",
    "TurbineOptimizationInput",
    "TurbineParamsInput",
    "TurbineRunInput",
    "TurbineRuntime",
    "TurbineSimulationInput",
    "TurbineStructuralInput",
    "build_turbine_component",
]
