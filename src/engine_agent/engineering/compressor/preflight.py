"""压气机 CFD/结构的只读静态预检，不创建运行或调用工程程序。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.engineering.geometry_references import resolve_geometry_reference
from engine_agent.tooling.contracts import TaskResult, TaskStatus, ToolSpec

from .capabilities import (
    CFD_EXECUTABLE_CONFIGURATION,
    _CFX_SEED_ASSETS,
    _GEOMETRY_ASSETS,
    _STRUCTURAL_ASSETS,
    _executable_ready,
)
from .design.references import resolve_design_version_csv
from .structural.step import resolve_structural_conditions


class CompressorPreflightInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    analyses: list[Literal["cfd", "structural"]] = Field(
        default_factory=lambda: ["cfd", "structural"], min_length=1, max_length=2
    )
    task_id: str | None = None
    scheme_index: int = Field(default=1, ge=1)
    version: int | None = Field(default=None, ge=1)
    geometry_reference: str | None = None
    outlet_pressure: float | None = Field(default=None, gt=0, description="出口静压，atm")
    partition: int | None = Field(default=None, ge=1, le=256)
    max_iterations: int | None = Field(default=None, ge=1)
    rotation_speed: float | None = Field(default=None, gt=0, description="转速，rpm")
    density: float | None = Field(default=None, gt=0)
    youngs_modulus: float | None = Field(default=None, gt=0)
    poisson_ratio: float | None = Field(default=None, gt=-1, lt=0.5)


def preflight(payload, context, runtime):
    settings = context.metadata.get("settings") or runtime.settings
    refs = context.metadata.get("input_refs") or {}
    boundaries = refs.get("overall_simulation_boundaries") or {}
    checks = {}

    def item(name, ready, detail):
        checks[name] = {"status": "ready" if ready else "missing", "detail": detail}

    def assets(label, directory, names):
        for name in names:
            path = directory / name
            item(f"{label}.{name}", path.is_file() and path.stat().st_size > 0, f"必需资产：{name}")

    if payload.task_id and payload.version:
        try:
            resolve_design_version_csv(
                runtime,
                context.metadata["run_manager"],
                payload.task_id,
                payload.scheme_index,
                payload.version,
                session_id=context.session_id,
            )
            item("design", True, "当前会话指定方案版本已验证")
        except (KeyError, ValueError, OSError) as exc:
            checks["design"] = {"status": "invalid", "detail": str(exc)}
    elif payload.task_id or payload.version:
        item("design", False, "方案引用需同时提供 task_id、scheme_index 和 version")
    elif not payload.geometry_reference:
        item("design", False, "需要指定当前会话方案版本或已有几何引用")

    if payload.geometry_reference:
        try:
            geometry = resolve_geometry_reference(
                payload.geometry_reference, context, component="compressor"
            )
            item("geometry", geometry.stat().st_size > 0, "已有几何引用已验证；未重新生成")
        except (ValueError, OSError) as exc:
            checks["geometry"] = {"status": "invalid", "detail": str(exc)}
    else:
        checks["geometry"] = {
            "status": "unverified",
            "detail": "未指定已有几何；正式流程可从已验证方案生成，几何质量未验证",
        }

    effective = {
        "task_id": payload.task_id,
        "scheme_index": payload.scheme_index,
        "version": payload.version,
        "geometry_reference": payload.geometry_reference,
        "input_refs": refs,
    }
    assets("geometry_assets", settings.geometry_asset_dir, _GEOMETRY_ASSETS)
    if "cfd" in payload.analyses:
        for variable, _attribute in CFD_EXECUTABLE_CONFIGURATION:
            item(
                variable,
                _executable_ready(settings.environment_value(variable)),
                "仅检查已配置程序文件；未启动程序",
            )
        assets("cfx_seed", settings.cfx_seed_dir, _CFX_SEED_ASSETS)
        effective["cfd"] = {
            "inlet_total_pressure_pa": boundaries.get(
                "inlet_total_pressure_pa", settings.cfx_inlet_total_pressure_atm * 101325
            ),
            "inlet_total_temperature_k": boundaries.get(
                "inlet_total_temperature_k", settings.cfx_inlet_total_temperature_k
            ),
            "outlet_static_pressure_pa": (
                payload.outlet_pressure * 101325
                if payload.outlet_pressure is not None
                else boundaries.get(
                    "outlet_static_pressure_pa", settings.cfx_outlet_pressure_atm * 101325
                )
            ),
            "rotation_speed_rpm": (
                payload.rotation_speed
                if payload.rotation_speed is not None
                else boundaries.get("rotation_speed_rpm", settings.compressor_rotation_speed_rpm)
            ),
            "partition": (
                payload.partition
                if payload.partition is not None
                else settings.cfx_solve_partitions
            ),
            "max_iterations": (
                payload.max_iterations
                if payload.max_iterations is not None
                else settings.cfx_max_iterations
            ),
        }
        item(
            "cfd_inputs",
            True,
            "采用显式覆盖、总体引用或项目配置；输出网格/DEF/RES不要求预先存在，种子initial.res单独检查",
        )
    if "structural" in payload.analyses:
        assets("structural_assets", settings.structural_asset_dir, _STRUCTURAL_ASSETS)
        conditions = resolve_structural_conditions(
            settings,
            rotation_speed=(
                payload.rotation_speed
                if payload.rotation_speed is not None
                else boundaries.get("rotation_speed_rpm")
            ),
            density=payload.density,
            youngs_modulus=payload.youngs_modulus,
            poisson_ratio=payload.poisson_ratio,
        )
        if conditions["material_mode"] == "template":
            for key in ("density_kg_m3", "youngs_modulus_pa", "poisson_ratio"):
                conditions.pop(key)
            conditions["material_source"] = "strmat.dat/Tmat.dat；未解析模板材料数值"
        else:
            conditions["material_source"] = "显式覆盖；未覆盖字段使用结构工具默认值"
        effective["structural"] = conditions
        item("structural_inputs", True, "转速与材料模式已解析；不把默认数值当成模板内容")
    checks["license"] = {"status": "unverified", "detail": "未连接许可证服务或启动工程程序"}
    ready = all(check["status"] not in {"missing", "invalid"} for check in checks.values())
    return TaskResult(
        TaskStatus.SUCCESS,
        message=(
            "静态条件齐备；许可证与实际运行未验证"
            if ready
            else "静态预检发现缺失或无效项；未启动求解"
        ),
        data={
            "component_id": "compressor",
            "static_ready": ready,
            "checks": checks,
            "effective_inputs": effective,
            "license_status": "unverified",
            "solver_started": False,
        },
    )


def build_tool_spec(runtime):
    return ToolSpec(
        "compressor_preflight_tool",
        "compressor",
        "simulation",
        CompressorPreflightInput,
        lambda payload, context: preflight(payload, context, runtime),
        "只读检查压气机CFD/结构的软件文件、模板、方案/几何引用与边界；不创建Run、不生成网格、不启动程序。许可证仅标未验证。",
    )
