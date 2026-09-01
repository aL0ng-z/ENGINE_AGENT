"""Combustor target-driven design and fixed design-point Fluent component."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
from pathlib import Path
import subprocess
from threading import RLock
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

from .common import (
    COMBUSTION_SECTOR_COUNT,
    CaseSpec,
    GEOMETRY_ID_SET,
    ProjectPaths,
    write_json_atomic,
)
from .design import DesignTargets, choose_geometry_ids, export_design
from .fluent_runner import prepare_cases, run_case, terminate_process_tree
from .geometry_preview import render_step_preview

COMPONENT_ID = "combustion"
IMPLEMENTED = True
TOOL_NAMES = (
    "combustion_design_tool",
    "combustion_visualization_tool",
    "combustion_simulation_tool",
    "combustion_solve_stop_tool",
    "combustion_status_check_tool",
)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CombustionDesignInput(_StrictInput):
    efficiency_target: float = Field(default=0.98, gt=0.0, le=1.0)
    pressure_loss_target_pct: float = Field(default=5.0, ge=0.0)
    temperature_rise_target_k: float = Field(default=900.0, gt=0.0)
    air_mass_flow_kg_s: float = Field(default=0.17, gt=0.0)
    candidate_count: int = Field(default=1, ge=1, le=10)
    seed: int | None = Field(default=None, ge=0)


class CombustionVisualizationInput(_StrictInput):
    geometry_id: str
    scheme_index: int = Field(default=1, ge=1, le=10)

    @field_validator("geometry_id")
    @classmethod
    def _known_geometry(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in GEOMETRY_ID_SET:
            raise ValueError("geometry_id must be scheme_01 through scheme_10")
        return normalized


class CombustionSimulationInput(CombustionVisualizationInput):
    air_mass_flow_kg_s: float = Field(default=0.17, gt=0.0)
    fuel_mass_flow_kg_s: float = Field(default=0.0032, gt=0.0)
    operating_pressure_pa: float = Field(default=183559.0, gt=0.0)
    fuel_temperature_k: float = Field(default=700.0, gt=0.0)
    air_temperature_k: float = Field(default=424.0, gt=0.0)
    fuel_lower_heating_value_j_kg: float = Field(default=43_200_000.0, gt=0.0)
    iterations: int = Field(default=50, ge=1, le=10000)
    cores: int = Field(default=24, ge=1, le=256)


class CombustionRunInput(_StrictInput):
    run_id: str = Field(pattern=r"^r_[0-9a-f]{16}$")


@dataclass(slots=True)
class CombustionRuntime:
    settings: Settings
    runtime_paths: RuntimePaths
    paths: ProjectPaths
    fluent_executable: Path
    _lock: RLock = field(default_factory=RLock, repr=False)
    _processes: dict[str, subprocess.Popen[bytes]] = field(default_factory=dict, repr=False)

    def register_process(self, run_id: str, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._processes[run_id] = process

    def unregister_process(self, run_id: str) -> None:
        with self._lock:
            self._processes.pop(run_id, None)

    def active_process(self, run_id: str) -> subprocess.Popen[bytes] | None:
        with self._lock:
            process = self._processes.get(run_id)
            if process is not None and process.poll() is not None:
                self._processes.pop(run_id, None)
                return None
            return process


@dataclass(frozen=True, slots=True)
class BuiltCombustionComponent:
    module: ComponentModule
    runtime: CombustionRuntime
    tool_specs: tuple[ToolSpec, ...]
    operations: Mapping[str, Callable[..., Any]]


def _resolve_postprocess_artifact(
    context: ExecutionContext,
    run_id: str,
    artifact_name: str,
) -> dict[str, Any] | None:
    """Resolve one published Fluent image by managed run identity."""

    safe_run_id = CombustionRunInput(run_id=run_id).run_id
    allowed_names = {
        "mid_total_temperature.png",
        "surface_fields.png",
        "residuals.png",
        "performance_history.png",
    }
    normalized_name = str(artifact_name or "").strip().casefold()
    if normalized_name not in allowed_names:
        raise ValueError("unsupported combustion postprocess artifact")
    repository = context.metadata.get("session_repository")
    if repository is None or not callable(getattr(repository, "list_artifacts", None)):
        raise RuntimeError("session artifact repository is unavailable")
    for artifact in repository.list_artifacts(run_id=safe_run_id):
        if artifact.get("session_id") != context.session_id:
            continue
        if str(artifact.get("name") or "").casefold() != normalized_name:
            continue
        if artifact.get("status") != "ready" or artifact.get("is_directory"):
            continue
        artifact_id = str(artifact.get("artifact_id") or "")
        if not artifact_id:
            continue
        return {
            "artifact_id": artifact_id,
            "url": f"/api/artifacts/{artifact_id}",
            "name": artifact.get("name"),
            "kind": artifact.get("kind"),
            "run_id": safe_run_id,
        }
    return None


def _with_full_annulus_flow_display(
    performance: Mapping[str, Any] | None,
    *,
    air_mass_flow_sector_kg_s: float,
    fuel_mass_flow_sector_kg_s: float,
) -> dict[str, Any] | None:
    """Add full-annulus display values while preserving sector conservation data."""

    if not isinstance(performance, Mapping):
        return None
    projected = deepcopy(dict(performance))
    raw_values = performance.get("raw_report_values")
    raw_values = raw_values if isinstance(raw_values, Mapping) else {}

    def flow_value(key: str, fallback: float) -> float:
        value = raw_values.get(key)
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(fallback)

    outlet_sector = raw_values.get("mass_flow_out_kg_s")
    try:
        outlet_sector_value = abs(float(outlet_sector))
    except (TypeError, ValueError):
        outlet_sector_value = None
    sector_flows = {
        "air_in": flow_value("mass_flow_air_in_kg_s", air_mass_flow_sector_kg_s),
        "fuel_in": flow_value("mass_flow_fuel_in_kg_s", fuel_mass_flow_sector_kg_s),
        "outlet": outlet_sector_value,
    }
    projected["flow_contract"] = {
        "sector_count": COMBUSTION_SECTOR_COUNT,
        "solver_scope": "one_fifth_sector",
        "display_scope": "full_annulus",
    }
    projected["sector_flow_rates_kg_s"] = sector_flows
    projected["full_annulus_flow_rates_kg_s"] = {
        key: value * COMBUSTION_SECTOR_COUNT if value is not None else None
        for key, value in sector_flows.items()
    }
    return projected


def _catalog_record(runtime: CombustionRuntime, geometry_id: str) -> Mapping[str, Any]:
    payload = json.loads(runtime.paths.geometry_catalog.read_text(encoding="utf-8-sig"))
    records = payload.get("geometries", []) if isinstance(payload, dict) else []
    for record in records:
        if isinstance(record, dict) and record.get("geometry_id") == geometry_id:
            return record
    raise ValueError(f"combustor geometry is not in the catalog: {geometry_id}")


def _geometry_source(runtime: CombustionRuntime, geometry_id: str) -> Path:
    record = _catalog_record(runtime, geometry_id)
    relative = record.get("solid_geometry")
    if not isinstance(relative, str):
        raise ValueError(f"combustor geometry has no solid asset: {geometry_id}")
    source = (runtime.paths.geometry_catalog.parent / Path(relative)).resolve()
    if not source.is_relative_to(runtime.paths.geometry_catalog.parent.resolve()):
        raise ValueError("combustor geometry path escapes the asset catalog")
    if not source.is_file() or source.stat().st_size <= 0:
        raise FileNotFoundError(source)
    return source


def _render_geometry(
    runtime: CombustionRuntime,
    geometry_id: str,
    output_dir: Path,
) -> dict[str, Any]:
    return render_step_preview(
        _geometry_source(runtime, geometry_id),
        output_dir / "combustor_geometry.png",
        output_dir / "combustor_geometry.json",
    )


def _design_handler(
    payload: CombustionDesignInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    run = begin_component_run(context, component_id=COMPONENT_ID, kind="design")
    try:
        context.report(
            type="progress",
            stage="combustion_design",
            progress=15,
            message="正在执行燃烧室目标驱动生成式设计",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
        )
        targets = DesignTargets(
            efficiency_target=payload.efficiency_target,
            pressure_loss_target_pct=payload.pressure_loss_target_pct,
            temperature_rise_target_k=payload.temperature_rise_target_k,
            air_mass_flow=payload.air_mass_flow_kg_s,
        )
        design_dir = run.bundle_dir / "design"
        geometry_ids = choose_geometry_ids(payload.candidate_count, seed=payload.seed)
        candidates: list[dict[str, Any]] = []
        explicit_files: dict[str, str] = {
            "design/design_batch.json": "combustion_design_batch",
            "combustor_geometry.png": "combustion_geometry_preview",
            "combustor_geometry.json": "combustion_geometry_scene",
        }
        for scheme_index, geometry_id in enumerate(geometry_ids, start=1):
            candidate_dir = design_dir / f"candidate_{scheme_index:02d}"
            design = export_design(
                targets,
                geometry_id=geometry_id,
                output=candidate_dir,
                catalog_path=runtime.paths.geometry_catalog,
            )
            design_params = {
                "main_hole_rows": design["main_hole_rows"],
                "dilution_hole_rows": design["dilution_hole_rows"],
                "cooling_hole_diameter_mm": design["cooling_hole_diameter_mm"],
            }
            candidates.append(
                {
                    "scheme_index": scheme_index,
                    "rank": scheme_index,
                    "selected": scheme_index == 1,
                    "geometry_id": geometry_id,
                    "design_params": design_params,
                }
            )
            relative_dir = f"design/candidate_{scheme_index:02d}"
            explicit_files.update(
                {
                    f"{relative_dir}/design.json": "combustion_design",
                    f"{relative_dir}/{geometry_id}_fluid.x_t": "combustion_fluid_geometry",
                    f"{relative_dir}/{geometry_id}_solid.STEP": "combustion_solid_geometry",
                }
            )
        write_json_atomic(
            design_dir / "design_batch.json",
            {
                "targets": targets.as_json(),
                "seed": payload.seed,
                "candidate_count": len(candidates),
                "candidates": candidates,
            },
        )
        selected = candidates[0]
        geometry_id = str(selected["geometry_id"])
        preview = _render_geometry(runtime, geometry_id, run.bundle_dir)
        records = publish_component_run(
            run,
            result_name="combustion_design",
            explicit_files=explicit_files,
        )
        image_url = artifact_url_for_name(records, "combustor_geometry.png")
        json_url = artifact_url_for_name(records, "combustor_geometry.json")
        message = (
            f"燃烧室目标驱动生成式设计完成，共生成 {len(candidates)} 个候选方案，"
            "当前为方案1。"
        )
        context.report(
            type="visualization",
            stage="combustion_design_complete",
            progress=100,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url,
            json_path=json_url,
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "geometry_id": geometry_id,
                "targets": targets.as_json(),
                "candidate_count": len(candidates),
                "generated_count": len(candidates),
                "selected_scheme_index": 1,
                "candidates": candidates,
                "design_params": selected["design_params"],
                "visualization_path": image_url,
                "visualization_json_path": json_url,
                "geometry_summary": preview,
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
            message=f"燃烧室生成式设计失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _visualization_handler(
    payload: CombustionVisualizationInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="visualization",
        scheme_index=payload.scheme_index,
    )
    try:
        summary = _render_geometry(runtime, payload.geometry_id, run.bundle_dir)
        records = publish_component_run(
            run,
            result_name="combustion_visualization",
            explicit_files={
                "combustor_geometry.png": "combustion_geometry_preview",
                "combustor_geometry.json": "combustion_geometry_scene",
            },
        )
        image_url = artifact_url_for_name(records, "combustor_geometry.png")
        json_url = artifact_url_for_name(records, "combustor_geometry.json")
        return TaskResult(
            TaskStatus.SUCCESS,
            message=f"燃烧室方案 {payload.geometry_id} 已载入工作区。",
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "geometry_id": payload.geometry_id,
                "visualization_path": image_url,
                "visualization_json_path": json_url,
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
            message=f"燃烧室几何可视化失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _simulation_paths(runtime: CombustionRuntime, bundle_dir: Path) -> ProjectPaths:
    return ProjectPaths(
        root=runtime.paths.root,
        assets=runtime.paths.assets,
        geometry_catalog=runtime.paths.geometry_catalog,
        design_point_case=runtime.paths.design_point_case,
        design_point_data=runtime.paths.design_point_data,
        journal_template=runtime.paths.journal_template,
        design_outputs=bundle_dir / "design",
        simulation_outputs=bundle_dir / "simulation",
    )


def _simulation_handler(
    payload: CombustionSimulationInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    run = begin_component_run(
        context,
        component_id=COMPONENT_ID,
        kind="simulation",
        scheme_index=payload.scheme_index,
        metadata={
            "analysis_type": "cfd",
            "target_task": "combustion_cfd",
            "solver": "Fluent 21.2",
            "cores": payload.cores,
            "maximum_iterations": payload.iterations,
        },
    )
    output_name = f"combustion_{run.run_id[2:]}"
    paths = _simulation_paths(runtime, run.bundle_dir)
    case = CaseSpec(
        case_id=output_name,
        geometry_id=payload.geometry_id,
        mfr_a=payload.air_mass_flow_kg_s,
        mfr_f=payload.fuel_mass_flow_kg_s,
        p0=payload.operating_pressure_pa,
        t_f=payload.fuel_temperature_k,
        t_a=payload.air_temperature_k,
        fuel_lhv=payload.fuel_lower_heating_value_j_kg,
        iterations=payload.iterations,
        out=output_name,
    )
    output_dir = paths.simulation_outputs / output_name
    try:
        context.report(
            type="simulation_started",
            stage="simulation_start",
            progress=10,
            message=(
                f"Fluent 21.2 燃烧室设计点求解已启动（{payload.cores} 核，"
                f"最多 {payload.iterations} 轮）"
            ),
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="cfd",
            target_task="combustion_cfd",
        )
        prepared = prepare_cases(
            (case,),
            paths=paths,
            fluent_path=runtime.fluent_executable,
            cores=payload.cores,
        )[0]

        def launch(command: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
            process = subprocess.Popen(command, **kwargs)
            runtime.register_process(run.run_id, process)
            return process

        try:
            result = run_case(
                prepared,
                root=runtime.paths.root,
                popen_factory=launch,
            )
        finally:
            runtime.unregister_process(run.run_id)

        summary_path = output_dir / "postprocess" / "summary.json"
        performance_path = output_dir / "postprocess" / "performance.json"
        summary = (
            json.loads(summary_path.read_text(encoding="utf-8-sig"))
            if summary_path.is_file()
            else None
        )
        performance = (
            json.loads(performance_path.read_text(encoding="utf-8-sig"))
            if performance_path.is_file()
            else None
        )
        performance = _with_full_annulus_flow_display(
            performance,
            air_mass_flow_sector_kg_s=payload.air_mass_flow_kg_s,
            fuel_mass_flow_sector_kg_s=payload.fuel_mass_flow_kg_s,
        )
        core_results = all(
            any(path.is_file() and path.stat().st_size > 0 for path in output_dir.glob(pattern))
            for pattern in ("*.cas.h5", "*.dat.h5", "*.plt")
        )
        usable = bool(result.succeeded or core_results)
        domain_status = "success" if result.succeeded else ("partial" if usable else "error")
        records = publish_component_run(
            run,
            result_name="combustion_simulation",
            domain_status=domain_status,
            include_all_files=True,
        )
        image_url = artifact_url_for_name(records, "mid_total_temperature.png")
        geometry_url = artifact_url_for_name(records, "geometry_overview.png")
        report_url = artifact_url_for_name(records, "report.html")
        if result.succeeded:
            status = TaskStatus.SUCCESS
            message = (
                f"燃烧室 {payload.iterations} 轮以内设计点仿真及后处理完成，"
                "结果可用。"
            )
        elif usable:
            status = TaskStatus.PARTIAL
            message = "燃烧室求解未完成全部验收步骤，但已生成可用结果，诊断与产物已保留。"
        else:
            status = TaskStatus.ERROR
            message = "燃烧室仿真失败，未形成完整可用结果；诊断产物已保留。"
        context.report(
            type="simulation_complete" if usable else "error",
            stage="simulation_complete" if usable else "simulation_error",
            progress=100 if usable else 0,
            message=message,
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            image_path=image_url or geometry_url,
            analysis_type="cfd",
            performance=performance or {},
            target_task="combustion_cfd",
        )
        return TaskResult(
            status,
            message=message,
            data={
                "component_id": COMPONENT_ID,
                "run_id": run.run_id,
                "geometry_id": payload.geometry_id,
                "solver": {
                    "name": "Fluent",
                    "version": "21.2",
                    "cores": payload.cores,
                },
                "iterations_requested": case.iterations,
                "results_usable": usable,
                "execution_status": result.status.get("execution_status"),
                "convergence_status": (
                    summary.get("convergence_status") if isinstance(summary, dict) else "not_evaluated"
                ),
                "performance": performance,
                "summary": summary,
                "visualization_path": image_url or geometry_url,
                "report_path": report_url,
                "artifacts": artifact_payload(records),
                "publish_partial": status is TaskStatus.PARTIAL,
            },
            artifacts={
                key: value
                for key, value in {
                    "temperature": image_url,
                    "geometry": geometry_url,
                    "report": report_url,
                }.items()
                if value
            },
        )
    except Exception as exc:
        runtime.unregister_process(run.run_id)
        context.report(
            type="error",
            stage="simulation_error",
            progress=0,
            message=f"燃烧室仿真失败：{exc}",
            component_id=COMPONENT_ID,
            run_id=run.run_id,
            analysis_type="cfd",
            target_task="combustion_cfd",
        )
        if run.bundle_dir.exists() and any(run.bundle_dir.rglob("*")):
            try:
                records = publish_component_run(
                    run,
                    result_name="combustion_simulation",
                    domain_status="error",
                    include_all_files=True,
                )
                return TaskResult(
                    TaskStatus.ERROR,
                    message=f"燃烧室仿真失败：{exc}",
                    data={
                        "component_id": COMPONENT_ID,
                        "run_id": run.run_id,
                        "error": str(exc),
                        "artifacts": artifact_payload(records),
                    },
                )
            except Exception:
                pass
        fail_component_run(run, exc)
        return TaskResult(
            TaskStatus.ERROR,
            message=f"燃烧室仿真失败：{exc}",
            data={"component_id": COMPONENT_ID, "run_id": run.run_id, "error": str(exc)},
        )


def _stop_handler(
    payload: CombustionRunInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    del context
    process = runtime.active_process(payload.run_id)
    if process is None:
        return TaskResult(
            TaskStatus.STOPPED,
            message="该燃烧室任务当前没有活动的 Fluent 进程。",
            data={"component_id": COMPONENT_ID, "run_id": payload.run_id, "matched": False},
        )
    terminate_process_tree(process)
    runtime.unregister_process(payload.run_id)
    return TaskResult(
        TaskStatus.STOPPED,
        message="已向燃烧室 Fluent 任务发送停止请求。",
        data={"component_id": COMPONENT_ID, "run_id": payload.run_id, "matched": True},
    )


def _status_handler(
    payload: CombustionRunInput,
    context: ExecutionContext,
    runtime: CombustionRuntime,
) -> TaskResult:
    process = runtime.active_process(payload.run_id)
    repository = context.metadata.get("session_repository")
    row = repository.get_run(payload.run_id) if repository is not None else None
    persisted_status = str(row.get("status")) if isinstance(row, Mapping) else "unknown"
    if process is not None:
        task_status = TaskStatus.RUNNING
    elif persisted_status in {"failed", "cancelled", "interrupted"}:
        task_status = TaskStatus.ERROR
    elif persisted_status == "waiting":
        task_status = TaskStatus.PENDING
    else:
        task_status = TaskStatus.SUCCESS
    return TaskResult(
        task_status,
        message="燃烧室 Fluent 正在运行。" if process is not None else "燃烧室任务当前未运行。",
        data={
            "component_id": COMPONENT_ID,
            "run_id": payload.run_id,
            "active": process is not None,
            "pid": process.pid if process is not None else None,
            "status": "running" if process is not None else persisted_status,
        },
    )


def build_combustion_component(
    settings: Settings,
    runtime_paths: RuntimePaths,
) -> BuiltCombustionComponent:
    paths = ProjectPaths.from_root(settings.project_root)
    configured = settings.environment_value(
        "ENGINE_AGENT_FLUENT_EXE",
        r"C:\Program Files\ANSYS Inc\v212\fluent\ntbin\win64\fluent.exe",
    )
    runtime = CombustionRuntime(
        settings=settings,
        runtime_paths=runtime_paths,
        paths=paths,
        fluent_executable=Path(str(configured)).expanduser().resolve(),
    )
    specs = (
        ToolSpec(
            "combustion_design_tool",
            COMPONENT_ID,
            "design",
            CombustionDesignInput,
            lambda payload, context: _design_handler(payload, context, runtime),
            "依据燃烧效率、总压损失、温升和空气流量目标生成燃烧室方案。",
        ),
        ToolSpec(
            "combustion_visualization_tool",
            COMPONENT_ID,
            "visualization",
            CombustionVisualizationInput,
            lambda payload, context: _visualization_handler(payload, context, runtime),
            "生成完整燃烧室环形几何预览。",
        ),
        ToolSpec(
            "combustion_simulation_tool",
            COMPONENT_ID,
            "simulation",
            CombustionSimulationInput,
            lambda payload, context: _simulation_handler(payload, context, runtime),
            "使用固定设计点网格执行 Fluent 21.2 仿真和后处理。",
        ),
        ToolSpec(
            "combustion_solve_stop_tool",
            COMPONENT_ID,
            "simulation",
            CombustionRunInput,
            lambda payload, context: _stop_handler(payload, context, runtime),
            "停止指定燃烧室 Fluent 任务。",
        ),
        ToolSpec(
            "combustion_status_check_tool",
            COMPONENT_ID,
            "simulation",
            CombustionRunInput,
            lambda payload, context: _status_handler(payload, context, runtime),
            "查询指定燃烧室 Fluent 任务状态。",
        ),
    )

    def register_tools(registry: ToolRegistry) -> None:
        for spec in specs:
            registry.register(spec)

    module = ComponentModule(
        component_id=COMPONENT_ID,
        display_name="Combustor",
        capabilities=frozenset({"design", "visualization", "simulation"}),
        prompt_config=MappingProxyType(
            {
                "domain": "combustor target-driven generative design",
                "routing": "Route combustor design, geometry, Fluent simulation, and results here.",
            }
        ),
        register_tools=register_tools,
    )
    return BuiltCombustionComponent(
        module,
        runtime,
        specs,
        MappingProxyType(
            {"resolve_postprocess_artifact": _resolve_postprocess_artifact}
        ),
    )


__all__ = [
    "BuiltCombustionComponent",
    "COMPONENT_ID",
    "CombustionDesignInput",
    "CombustionRunInput",
    "CombustionRuntime",
    "CombustionSimulationInput",
    "CombustionVisualizationInput",
    "IMPLEMENTED",
    "TOOL_NAMES",
    "build_combustion_component",
]
