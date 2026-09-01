"""Build the browser scene for the compressor-combustor-turbine assembly."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError


WHOLE_ENGINE_SCHEMA_VERSION = "whole-engine-assembly-v1"
WHOLE_ENGINE_COMPOSITE_VERSION = "whole-engine-four-panel-v1"

_SOURCE_SPECS = (
    {
        "id": "compressor",
        "label": "离心压气机",
        "file": "compressor.json",
        "schema": "centrifugal-assembly-v1",
        "mapping": [0, 1, 2],
        "color": "#4f86c6",
    },
    {
        "id": "combustion",
        "label": "燃烧室（5×1/5 扇区）",
        "file": "combustion.json",
        "schema": "combustor-assembly-v1",
        "mapping": [1, 2, 0],
        "color": "#d99148",
    },
    {
        "id": "turbine",
        "label": "涡轮",
        "file": "turbine.json",
        "schema": "turbine-assembly-v1",
        "mapping": [0, 1, 2],
        "color": "#d85c5c",
    },
)


def _finite_triplet(value: Any, *, label: str) -> list[float]:
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{label} 必须包含 3 个坐标")
    result = [float(item) for item in value]
    if not all(math.isfinite(item) for item in result):
        raise ValueError(f"{label} 包含非有限数值")
    return result


def _validate_mesh(mesh: Any, *, label: str) -> None:
    if not isinstance(mesh, Mapping):
        raise ValueError(f"{label} 缺少网格")
    vertices = mesh.get("vertices")
    indices = mesh.get("indices")
    if not isinstance(vertices, list) or not vertices:
        raise ValueError(f"{label} 缺少网格顶点")
    if not isinstance(indices, list) or not indices:
        raise ValueError(f"{label} 缺少网格三角面")
    for index, vertex in enumerate(vertices):
        _finite_triplet(vertex, label=f"{label}.vertices[{index}]")
    vertex_count = len(vertices)
    for index, face in enumerate(indices):
        if not isinstance(face, list) or len(face) != 3:
            raise ValueError(f"{label}.indices[{index}] 不是三角面")
        if any(
            isinstance(item, bool)
            or not isinstance(item, int)
            or item < 0
            or item >= vertex_count
            for item in face
        ):
            raise ValueError(f"{label}.indices[{index}] 引用了无效顶点")


def _bounds(source: Mapping[str, Any], *, label: str) -> tuple[list[float], list[float]]:
    raw = source.get("bounds")
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} 缺少包围盒")
    lower = _finite_triplet(raw.get("min", raw.get("minimum")), label=f"{label}.bounds.min")
    upper = _finite_triplet(raw.get("max", raw.get("maximum")), label=f"{label}.bounds.max")
    if any(low >= high for low, high in zip(lower, upper, strict=True)):
        raise ValueError(f"{label} 包围盒范围无效")
    return lower, upper


def _validate_turbomachinery(source: Mapping[str, Any], *, label: str) -> None:
    components = source.get("components")
    if not isinstance(components, list) or not components:
        raise ValueError(f"{label} 缺少几何部件")
    for component in components:
        if not isinstance(component, Mapping) or not component.get("id"):
            raise ValueError(f"{label} 存在无标识部件")
        component_label = f"{label}.{component['id']}"
        _validate_mesh(component.get("mesh"), label=component_label)
        periodicity = component.get("periodicity")
        instances = component.get("instances")
        if isinstance(periodicity, bool) or not isinstance(periodicity, int) or periodicity < 1:
            raise ValueError(f"{component_label} 周期数无效")
        if not isinstance(instances, list) or len(instances) != periodicity:
            raise ValueError(f"{component_label} 实例数与周期数不一致")
        for matrix in instances:
            if not isinstance(matrix, list) or len(matrix) != 16:
                raise ValueError(f"{component_label} 包含无效实例矩阵")
            values = [float(item) for item in matrix]
            if not all(math.isfinite(item) for item in values):
                raise ValueError(f"{component_label} 实例矩阵包含非有限数值")


def _load_source(path: Path, *, expected_schema: str, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"整机几何源文件不存在：{path}")
    try:
        source = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取整机几何源文件 {path.name}：{exc}") from exc
    if not isinstance(source, dict):
        raise ValueError(f"整机几何源文件 {path.name} 顶层必须是对象")
    if source.get("schema_version") != expected_schema:
        raise ValueError(
            f"{path.name} 场景版本应为 {expected_schema}，实际为 "
            f"{source.get('schema_version')!r}"
        )
    _bounds(source, label=label)
    if expected_schema == "combustor-assembly-v1":
        _validate_mesh(source.get("mesh"), label=label)
    else:
        _validate_turbomachinery(source, label=label)
    return source


def build_whole_engine_scene_from_files(
    source_paths: Mapping[str, Path],
    output_path: Path,
    *,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate three managed component scenes and write one assembly scene."""

    components: list[dict[str, Any]] = []
    mapped_bounds: list[tuple[list[float], list[float]]] = []
    for spec in _SOURCE_SPECS:
        source_path = source_paths.get(spec["id"])
        if source_path is None:
            raise ValueError(f"缺少 {spec['id']} 几何场景文件")
        source = _load_source(
            Path(source_path),
            expected_schema=spec["schema"],
            label=spec["label"],
        )
        lower, upper = _bounds(source, label=spec["label"])
        mapping = list(spec["mapping"])
        mapped_lower = [lower[index] for index in mapping]
        mapped_upper = [upper[index] for index in mapping]
        if spec["id"] == "combustion":
            # The source is one 1/5 sector.  Its five rotations occupy a full
            # annulus, so the assembly bounds must include every rotation.
            radial_extent = math.hypot(
                max(abs(mapped_lower[0]), abs(mapped_upper[0])),
                max(abs(mapped_lower[1]), abs(mapped_upper[1])),
            )
            mapped_lower[:2] = [-radial_extent, -radial_extent]
            mapped_upper[:2] = [radial_extent, radial_extent]
        mapped_bounds.append((mapped_lower, mapped_upper))
        component = {
            "id": spec["id"],
            "label": spec["label"],
            "source_schema": spec["schema"],
            "coordinate_mapping": mapping,
            "color": spec["color"],
            "default_visible": True,
            "assembly_data": source,
        }
        if spec["id"] == "combustion":
            component["sector_instances"] = 5
        components.append(component)

    lower = [min(bounds[0][axis] for bounds in mapped_bounds) for axis in range(3)]
    upper = [max(bounds[1][axis] for bounds in mapped_bounds) for axis in range(3)]
    center = [0.0, 0.0, (lower[2] + upper[2]) / 2.0]
    scene = {
        "schema_version": WHOLE_ENGINE_SCHEMA_VERSION,
        "assembly": "compressor-combustor-turbine",
        "source_mode": "current-session-component-artifacts",
        "provenance": dict(provenance or {}),
        "scope": (
            "three-existing-component-geometries; no invented transition casing, shaft, "
            "nacelle, bypass duct, or volute"
        ),
        "units": "millimeter",
        "coordinate_system": {
            "axis": "z",
            "radial_plane": "xy",
            "component_mappings_embedded": True,
        },
        "bounds": {"min": lower, "max": upper},
        "center": center,
        "components": components,
        "component_order": [item["id"] for item in components],
        "default_view": {
            "mode": "complete",
            "layout": "four-panel-interactive-v1",
            "panels": ["compressor", "combustion", "turbine", "assembly"],
            "camera_direction": [1.55, -1.75, 1.1],
            "combustor_sector_instances": 5,
        },
    }
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(scene, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return scene


def _preview_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/arial.ttf"),
    ):
        if path.is_file():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default()


def build_whole_engine_composite_preview(
    component_images: Mapping[str, Path],
    assembly_image: Path,
    output_path: Path,
) -> dict[str, Any]:
    """Build a four-panel preview: three components above one assembly view."""

    required = ("compressor", "combustion", "turbine")
    missing = [component for component in required if component not in component_images]
    if missing:
        raise ValueError("整机组合预览缺少部件图片：" + "、".join(missing))

    paths = {component: Path(component_images[component]) for component in required}
    paths["assembly"] = Path(assembly_image)
    loaded: dict[str, Image.Image] = {}
    try:
        for component, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{component} 预览图片不存在：{path}")
            loaded[component] = Image.open(path).convert("RGB")
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError(f"无法读取整机组合预览图片：{exc}") from exc

    canvas_width, canvas_height = 1800, 1200
    margin, gap, title_height = 24, 18, 52
    top_height = 430
    top_width = (canvas_width - 2 * margin - 2 * gap) // 3
    bottom_y = margin + top_height + gap
    bottom_height = canvas_height - bottom_y - margin
    canvas = Image.new("RGB", (canvas_width, canvas_height), "#eef2f7")
    draw = ImageDraw.Draw(canvas)
    font = _preview_font(25)
    panels = (
        ("compressor", "压气机 / COMPRESSOR", (margin, margin, top_width, top_height)),
        (
            "combustion",
            "燃烧室 / COMBUSTOR",
            (margin + top_width + gap, margin, top_width, top_height),
        ),
        (
            "turbine",
            "涡轮 / TURBINE",
            (margin + 2 * (top_width + gap), margin, top_width, top_height),
        ),
        (
            "assembly",
            "三部件整机装配 / WHOLE ENGINE ASSEMBLY",
            (margin, bottom_y, canvas_width - 2 * margin, bottom_height),
        ),
    )
    layout: list[dict[str, Any]] = []
    for component, label, (left, top, width, height) in panels:
        right, bottom = left + width, top + height
        draw.rectangle((left, top, right, bottom), fill="#ffffff", outline="#cbd5e1", width=3)
        draw.rectangle((left, top, right, top + title_height), fill="#16324f")
        draw.text((left + 18, top + 11), label, fill="#ffffff", font=font)
        available = (width - 28, height - title_height - 28)
        fitted = ImageOps.contain(loaded[component], available, Image.Resampling.LANCZOS)
        image_left = left + (width - fitted.width) // 2
        image_top = top + title_height + (height - title_height - fitted.height) // 2
        canvas.paste(fitted, (image_left, image_top))
        layout.append(
            {
                "id": component,
                "label": label,
                "box": [left, top, right, bottom],
            }
        )

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output, format="PNG", optimize=True)
    for image in loaded.values():
        image.close()
    return {
        "layout_version": WHOLE_ENGINE_COMPOSITE_VERSION,
        "size": [canvas_width, canvas_height],
        "panels": layout,
        "output_path": str(output),
    }


__all__ = [
    "WHOLE_ENGINE_SCHEMA_VERSION",
    "WHOLE_ENGINE_COMPOSITE_VERSION",
    "build_whole_engine_composite_preview",
    "build_whole_engine_scene_from_files",
]
