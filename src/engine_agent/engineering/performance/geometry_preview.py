"""Build the browser scene for the compressor-combustor-turbine assembly."""

from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
from typing import Any, Mapping

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError


WHOLE_ENGINE_SCHEMA_VERSION = "whole-engine-assembly-v1"
WHOLE_ENGINE_COMPOSITE_VERSION = "whole-engine-four-panel-v1"
COMBUSTOR_ASSEMBLY_TRANSLATION_MM = 25.0
TURBINE_ASSEMBLY_INLET_TRIM_MM = 20.0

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


def _mutable_bounds(
    source: dict[str, Any],
) -> tuple[list[float], list[float]]:
    bounds = source["bounds"]
    lower_key = "min" if "min" in bounds else "minimum"
    upper_key = "max" if "max" in bounds else "maximum"
    lower = [float(value) for value in bounds[lower_key]]
    upper = [float(value) for value in bounds[upper_key]]
    bounds[lower_key] = lower
    bounds[upper_key] = upper
    return lower, upper


def _translate_mesh_axis(mesh: dict[str, Any], *, axis: int, delta: float) -> None:
    for vertex in mesh["vertices"]:
        vertex[axis] = float(vertex[axis]) + delta


def _clip_mesh_minimum_axis(
    mesh: dict[str, Any],
    *,
    axis: int,
    minimum: float,
) -> None:
    """Clip one indexed surface at a minimum coordinate without closing the cut."""

    source_vertices = [
        [float(coordinate) for coordinate in vertex]
        for vertex in mesh["vertices"]
    ]
    if min(vertex[axis] for vertex in source_vertices) >= minimum:
        mesh["vertices"] = source_vertices
        return

    vertices: list[list[float]] = []
    indices: list[list[int]] = []
    original_indices: dict[int, int] = {}
    edge_indices: dict[tuple[int, int], int] = {}

    def original_vertex(source_index: int) -> int:
        if source_index not in original_indices:
            original_indices[source_index] = len(vertices)
            vertices.append(source_vertices[source_index])
        return original_indices[source_index]

    def edge_vertex(first: int, second: int) -> int:
        first_point = source_vertices[first]
        second_point = source_vertices[second]
        if math.isclose(first_point[axis], minimum, abs_tol=1e-9):
            return original_vertex(first)
        if math.isclose(second_point[axis], minimum, abs_tol=1e-9):
            return original_vertex(second)
        key = tuple(sorted((first, second)))
        if key not in edge_indices:
            fraction = (minimum - first_point[axis]) / (
                second_point[axis] - first_point[axis]
            )
            point = [
                first_value + fraction * (second_value - first_value)
                for first_value, second_value in zip(
                    first_point,
                    second_point,
                    strict=True,
                )
            ]
            point[axis] = minimum
            edge_indices[key] = len(vertices)
            vertices.append(point)
        return edge_indices[key]

    for face in mesh["indices"]:
        source_face = [int(index) for index in face]
        polygon: list[int] = []
        previous = source_face[-1]
        previous_inside = source_vertices[previous][axis] >= minimum
        for current in source_face:
            current_inside = source_vertices[current][axis] >= minimum
            if current_inside:
                if not previous_inside:
                    polygon.append(edge_vertex(previous, current))
                polygon.append(original_vertex(current))
            elif previous_inside:
                polygon.append(edge_vertex(previous, current))
            previous = current
            previous_inside = current_inside
        for offset in range(1, len(polygon) - 1):
            indices.append([polygon[0], polygon[offset], polygon[offset + 1]])

    if not vertices or not indices:
        raise ValueError("涡轮进口展示裁剪移除了完整几何部件")
    mesh["vertices"] = vertices
    mesh["indices"] = indices


def _apply_assembly_adjustment(
    source: dict[str, Any],
    *,
    component_id: str,
) -> dict[str, Any]:
    """Adjust only the embedded whole-engine display copy of a component."""

    lower, upper = _mutable_bounds(source)
    if component_id == "combustion":
        source_start = lower[0]
        source_end = upper[0]
        _translate_mesh_axis(
            source["mesh"],
            axis=0,
            delta=COMBUSTOR_ASSEMBLY_TRANSLATION_MM,
        )
        lower[0] += COMBUSTOR_ASSEMBLY_TRANSLATION_MM
        upper[0] += COMBUSTOR_ASSEMBLY_TRANSLATION_MM
        return {
            "mode": "assembly-display-only",
            "translation_mm": [0.0, 0.0, COMBUSTOR_ASSEMBLY_TRANSLATION_MM],
            "source_axial_range_mm": [source_start, source_end],
            "assembly_axial_range_mm": [lower[0], upper[0]],
        }

    if component_id == "turbine":
        source_start = lower[2]
        cutoff = source_start + TURBINE_ASSEMBLY_INLET_TRIM_MM
        if cutoff >= upper[2]:
            raise ValueError("涡轮进口展示裁剪量超过涡轮轴向长度")
        for component in source["components"]:
            _clip_mesh_minimum_axis(
                component["mesh"],
                axis=2,
                minimum=cutoff,
            )
        lower[2] = cutoff
        center = source.get("center")
        if isinstance(center, list) and len(center) == 3:
            center[2] = (lower[2] + upper[2]) / 2.0
        return {
            "mode": "assembly-display-only",
            "inlet_trim_mm": TURBINE_ASSEMBLY_INLET_TRIM_MM,
            "source_axial_range_mm": [source_start, upper[2]],
            "assembly_axial_range_mm": [lower[2], upper[2]],
        }

    return {
        "mode": "assembly-display-only",
        "translation_mm": [0.0, 0.0, 0.0],
    }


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
    assembly_adjustments: dict[str, dict[str, Any]] = {}
    for spec in _SOURCE_SPECS:
        source_path = source_paths.get(spec["id"])
        if source_path is None:
            raise ValueError(f"缺少 {spec['id']} 几何场景文件")
        source = deepcopy(
            _load_source(
                Path(source_path),
                expected_schema=spec["schema"],
                label=spec["label"],
            )
        )
        adjustment = _apply_assembly_adjustment(
            source,
            component_id=spec["id"],
        )
        assembly_adjustments[spec["id"]] = adjustment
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
            "assembly_adjustment": adjustment,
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
        "assembly_adjustments": assembly_adjustments,
        "scope": (
            "three-existing-component-geometries with display-only axial placement; "
            "no invented transition casing, shaft, nacelle, bypass duct, or volute"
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
