"""燃烧室几何目录与 STEP 预览的出站适配器。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from engine_agent.engineering.combustion.geometry_preview import render_step_preview
from engine_agent.engineering.combustion.runtime import CombustionRuntime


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
