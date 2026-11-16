"""燃烧室固定设计点 Fluent 的只读静态预检。"""

from engine_agent.core.component_contracts import COMBUSTION_SECTOR_COUNT
from engine_agent.platform.public_payload import sanitize_public_text
from engine_agent.tooling.contracts import TaskResult, TaskStatus

from ..common import CaseSpec, ValidationError, validate_simulation_assets
from ..fluent_runner import _validate_fluent_executable, load_template, render_journal


def bind_preflight_inputs(context, *, spec, payload, input_refs):
    """只读预检可直接消费交接的库方案身份，显式字段保持优先。"""
    values = dict(payload)
    if spec.name == "combustion_preflight_tool":
        source = input_refs.get("combustion") or input_refs.get("design_ref") or input_refs
        for field in ("geometry_id", "scheme_index"):
            if source.get(field) is not None:
                values.setdefault(field, source[field])
    return values


def preflight_handler(payload, context, runtime):
    settings = context.metadata.get("settings") or runtime.settings
    defaults = {
        "cores": settings.fluent_solve_cores,
        "iterations": settings.fluent_iterations,
    }
    payload = payload.model_copy(
        update={
            key: value for key, value in defaults.items() if key not in payload.model_fields_set
        }
    )
    checks = {}
    paths = runtime.paths
    for name, path in (
        ("fixed_case", paths.design_point_case),
        ("fixed_data", paths.design_point_data),
        ("journal_template", paths.journal_template),
        ("geometry_catalog", paths.geometry_catalog),
    ):
        checks[name] = {
            "status": "ready" if path.is_file() and path.stat().st_size > 0 else "missing",
            "detail": "固定设计点资产；不会在提交时重新生成",
        }
    try:
        _validate_fluent_executable(runtime.fluent_executable)
        checks["fluent_executable"] = {"status": "ready", "detail": "程序文件存在且非空；未启动"}
    except (ValidationError, ValueError) as exc:
        checks["fluent_executable"] = {
            "status": "missing",
            "detail": sanitize_public_text(str(exc)),
        }
    try:
        catalog = validate_simulation_assets(paths)
        if payload.geometry_id not in catalog:
            raise ValueError("指定几何不在有效目录中")
        checks["geometry_and_assets"] = {
            "status": "ready",
            "detail": "库目录及固定Case/Data/模板已校验",
        }
    except (ValidationError, ValueError, OSError) as exc:
        checks["geometry_and_assets"] = {
            "status": "invalid",
            "detail": sanitize_public_text(str(exc)),
        }
    try:
        case = CaseSpec(
            case_id="preflight",
            geometry_id=payload.geometry_id,
            mfr_a=payload.air_mass_flow_kg_s,
            mfr_f=payload.fuel_mass_flow_kg_s,
            p0=payload.operating_pressure_pa,
            t_f=payload.fuel_temperature_k,
            t_a=payload.air_temperature_k,
            fuel_lhv=payload.fuel_lower_heating_value_j_kg,
            iterations=payload.iterations,
            out="preflight",
        )
        render_journal(load_template(paths.journal_template), case, paths)
        checks["journal_inputs"] = {
            "status": "ready",
            "detail": "边界与Journal占位符在内存中校验；未写出文件",
        }
    except (ValidationError, ValueError, OSError) as exc:
        checks["journal_inputs"] = {"status": "invalid", "detail": sanitize_public_text(str(exc))}
    checks["periodic_mesh"] = {
        "status": "unverified",
        "detail": "沿用固定1/5扇区网格；未启动Fluent核验周期边界及网格质量",
    }
    checks["license"] = {"status": "unverified", "detail": "未连接许可证服务或启动Fluent"}
    ready = all(check["status"] not in {"missing", "invalid"} for check in checks.values())
    return TaskResult(
        TaskStatus.SUCCESS,
        message=(
            "静态条件齐备；许可证、周期网格与实际运行未验证"
            if ready
            else "静态预检发现缺失或无效项；未启动Fluent"
        ),
        data={
            "component_id": "combustion",
            "static_ready": ready,
            "checks": checks,
            "effective_inputs": {
                **payload.model_dump(),
                "input_refs": context.metadata.get("input_refs") or {},
                "sector_count": COMBUSTION_SECTOR_COUNT,
                "solver_scope": "one_fifth_sector",
                "display_scope": "full_annulus",
                "mesh_source": "fixed_design_point",
            },
            "license_status": "unverified",
            "solver_started": False,
        },
    )
