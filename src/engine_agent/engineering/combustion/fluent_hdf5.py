#!/usr/bin/env python3
"""Fluent CFF HDF5 的拓扑、场数据和残差读取。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Iterable

import h5py
import numpy as np

ADJACENT_CELL_FIELDS = ("SV_P", "SV_T", "SV_U", "SV_V", "SV_W", "SV_FMEAN")
_NUMBER_RE = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][-+]?\d+)?")


class PostprocessError(Exception):
    """后处理输入或数据结构不满足要求。"""


@dataclass(frozen=True)
class FaceZone:
    name: str
    zone_id: int
    min_id: int
    max_id: int

    @property
    def face_count(self) -> int:
        return self.max_id - self.min_id + 1


@dataclass
class SurfaceData:
    zone: FaceZone
    centroids: np.ndarray
    areas: np.ndarray
    fields: dict[str, np.ndarray]


@dataclass
class SurfaceMesh:
    """一个 face zone 的去重节点和零基扁平面连接。"""

    zone: FaceZone
    points: np.ndarray
    face_sizes: np.ndarray
    connectivity: np.ndarray


def _decode_text(value: object) -> str:
    if isinstance(value, np.ndarray):
        value = value.reshape(-1)[0]
    if isinstance(value, np.bytes_):
        value = bytes(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _semicolon_values(dataset: h5py.Dataset) -> list[str]:
    return [part for part in _decode_text(dataset[()]).split(";") if part]


def _attribute_int(obj: h5py.Dataset | h5py.Group, name: str) -> int:
    try:
        return int(np.asarray(obj.attrs[name]).reshape(-1)[0])
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise PostprocessError(f"HDF5 对象 {obj.name} 缺少整数属性 {name}") from exc


def read_face_zones(case_file: h5py.File) -> dict[str, FaceZone]:
    """读取 Fluent CFF face zone 名称和一基 ID 范围。"""

    try:
        topology = case_file["meshes/1/faces/zoneTopology"]
        names = _semicolon_values(topology["name"])
        zone_ids = np.asarray(topology["id"], dtype=np.int64)
        min_ids = np.asarray(topology["minId"], dtype=np.int64)
        max_ids = np.asarray(topology["maxId"], dtype=np.int64)
    except KeyError as exc:
        raise PostprocessError(f"case HDF5 缺少 face zone 拓扑：{exc}") from exc
    if not (len(names) == len(zone_ids) == len(min_ids) == len(max_ids)):
        raise PostprocessError("face zone 名称与拓扑数组长度不一致")
    return {
        name: FaceZone(name, int(zone_id), int(min_id), int(max_id))
        for name, zone_id, min_id, max_id in zip(
            names, zone_ids, min_ids, max_ids, strict=True
        )
    }


def read_case_metadata(case_file: h5py.File) -> dict[str, object]:
    """读取报告需要的 Fluent 版本和全局网格规模。"""

    try:
        mesh = case_file["meshes/1"]
        version = _decode_text(case_file["settings/Version"][()])
    except KeyError as exc:
        raise PostprocessError(f"case HDF5 缺少版本或网格元数据：{exc}") from exc
    return {
        "fluent_version": version,
        "cell_count": _attribute_int(mesh, "cellCount"),
        "face_count": _attribute_int(mesh, "faceCount"),
        "node_count": _attribute_int(mesh, "nodeCount"),
    }


def read_sectioned_values(
    group: h5py.Group, min_id: int, max_id: int
) -> tuple[np.ndarray, np.ndarray]:
    """按一基 ID 从多个 Fluent section dataset 合并读取连续区间。"""

    if min_id <= 0 or max_id < min_id:
        raise PostprocessError(f"无效 ID 区间：{min_id}..{max_id}")
    sections = [item for item in group.values() if isinstance(item, h5py.Dataset)]
    overlaps = [
        dataset
        for dataset in sections
        if _attribute_int(dataset, "maxId") >= min_id
        and _attribute_int(dataset, "minId") <= max_id
    ]
    if not overlaps:
        return np.full(max_id - min_id + 1, np.nan), np.zeros(
            max_id - min_id + 1, dtype=bool
        )

    trailing_shape = overlaps[0].shape[1:]
    result = np.full((max_id - min_id + 1, *trailing_shape), np.nan, dtype=float)
    coverage = np.zeros(max_id - min_id + 1, dtype=bool)
    for dataset in overlaps:
        section_min = _attribute_int(dataset, "minId")
        section_max = _attribute_int(dataset, "maxId")
        if dataset.shape[0] != section_max - section_min + 1:
            raise PostprocessError(f"数据段 {dataset.name} 的长度与 ID 属性不一致")
        overlap_min = max(min_id, section_min)
        overlap_max = min(max_id, section_max)
        source = slice(overlap_min - section_min, overlap_max - section_min + 1)
        target = slice(overlap_min - min_id, overlap_max - min_id + 1)
        if coverage[target].any():
            raise PostprocessError(f"数据段 {dataset.name} 与其他 section 重叠")
        result[target] = np.asarray(dataset[source], dtype=float)
        coverage[target] = True
    return result, coverage


def read_values_at_ids(group: h5py.Group, ids: np.ndarray) -> np.ndarray:
    """从 section datasets 中读取任意一基 ID，保留输入顺序和重复项。"""

    unique_ids, inverse = np.unique(np.asarray(ids, dtype=np.int64), return_inverse=True)
    if not len(unique_ids) or unique_ids[0] <= 0:
        raise PostprocessError(f"{group.name} 收到无效 ID")
    sections = [item for item in group.values() if isinstance(item, h5py.Dataset)]
    if not sections:
        raise PostprocessError(f"{group.name} 不包含数据段")
    trailing_shape = sections[0].shape[1:]
    values = np.full((len(unique_ids), *trailing_shape), np.nan, dtype=float)
    covered = np.zeros(len(unique_ids), dtype=bool)
    for dataset in sections:
        section_min = _attribute_int(dataset, "minId")
        section_max = _attribute_int(dataset, "maxId")
        mask = (unique_ids >= section_min) & (unique_ids <= section_max)
        if not mask.any():
            continue
        if covered[mask].any():
            raise PostprocessError(f"{group.name} 的 section ID 范围重叠")
        local_ids = unique_ids[mask] - section_min
        values[mask] = np.asarray(dataset[local_ids], dtype=float)
        covered[mask] = True
    if not covered.all():
        missing = unique_ids[~covered]
        raise PostprocessError(f"{group.name} 缺少 ID：{missing[:5].tolist()}")
    return values[inverse]


def _read_zone_connectivity(
    case_file: h5py.File, zone: FaceZone
) -> tuple[np.ndarray, np.ndarray]:
    try:
        sections = case_file["meshes/1/faces/nodes"]
    except KeyError as exc:
        raise PostprocessError("case HDF5 缺少 face-node connectivity") from exc

    for section in sections.values():
        if not isinstance(section, h5py.Group):
            continue
        section_min = _attribute_int(section, "minId")
        section_max = _attribute_int(section, "maxId")
        if not (section_min <= zone.min_id and zone.max_id <= section_max):
            continue
        try:
            nnodes_dataset = section["nnodes"]
            nodes_dataset = section["nodes"]
        except KeyError as exc:
            raise PostprocessError(f"连接段 {section.name} 缺少 nnodes/nodes") from exc
        local_start = zone.min_id - section_min
        local_stop = zone.max_id - section_min + 1
        counts_prefix = np.asarray(nnodes_dataset[:local_stop], dtype=np.int64)
        connectivity_start = int(counts_prefix[:local_start].sum())
        connectivity_stop = int(counts_prefix.sum())
        counts = counts_prefix[local_start:local_stop]
        node_ids = np.asarray(
            nodes_dataset[connectivity_start:connectivity_stop], dtype=np.int64
        )
        if int(counts.sum()) != len(node_ids):
            raise PostprocessError(f"zone {zone.name} 的 face-node 数量不一致")
        return counts, node_ids
    raise PostprocessError(f"找不到完整覆盖 zone {zone.name} 的连接段")


def _read_node_coordinates(case_file: h5py.File, node_ids: np.ndarray) -> np.ndarray:
    unique_ids, inverse = np.unique(node_ids, return_inverse=True)
    coordinates = np.full((len(unique_ids), 3), np.nan, dtype=float)
    covered = np.zeros(len(unique_ids), dtype=bool)
    try:
        sections = case_file["meshes/1/nodes/coords"]
    except KeyError as exc:
        raise PostprocessError("case HDF5 缺少 node coordinates") from exc

    for dataset in sections.values():
        if not isinstance(dataset, h5py.Dataset):
            continue
        section_min = _attribute_int(dataset, "minId")
        section_max = _attribute_int(dataset, "maxId")
        mask = (unique_ids >= section_min) & (unique_ids <= section_max)
        if not mask.any():
            continue
        local_ids = unique_ids[mask] - section_min
        coordinates[mask] = np.asarray(dataset[local_ids, :], dtype=float)
        covered[mask] = True
    if not covered.all() or not np.isfinite(coordinates).all():
        missing = unique_ids[~covered]
        raise PostprocessError(f"存在无法定位坐标的 node ID：{missing[:5].tolist()}")
    return coordinates[inverse]


def read_surface_mesh(case_file: h5py.File, zone: FaceZone) -> SurfaceMesh:
    """读取可直接转换为多边形网格的去重节点与连接。"""

    counts, node_ids = _read_zone_connectivity(case_file, zone)
    unique_ids, inverse = np.unique(node_ids, return_inverse=True)
    points = _read_node_coordinates(case_file, unique_ids)
    return SurfaceMesh(zone, points, counts, inverse.astype(np.int64, copy=False))


def read_surface_geometry(case_file: h5py.File, zone: FaceZone) -> tuple[np.ndarray, np.ndarray]:
    """计算多边形面的顶点平均中心和面积。"""

    mesh = read_surface_mesh(case_file, zone)
    vertices = mesh.points[mesh.connectivity]
    centroids = np.empty((zone.face_count, 3), dtype=float)
    areas = np.empty(zone.face_count, dtype=float)
    offset = 0
    for index, count_value in enumerate(mesh.face_sizes):
        count = int(count_value)
        if count < 3:
            raise PostprocessError(f"zone {zone.name} 第 {index} 个面少于 3 个节点")
        polygon = vertices[offset : offset + count]
        offset += count
        centroids[index] = polygon.mean(axis=0)
        area_vector = 0.5 * np.cross(polygon, np.roll(polygon, -1, axis=0)).sum(axis=0)
        areas[index] = np.linalg.norm(area_vector)
    if not np.isfinite(centroids).all() or not np.isfinite(areas).all():
        raise PostprocessError(f"zone {zone.name} 几何含非有限数")
    if np.any(areas <= 0):
        raise PostprocessError(f"zone {zone.name} 含零面积或负面积面")
    return centroids, areas


def load_surfaces(
    case_file: h5py.File,
    data_file: h5py.File,
    surface_names: Iterable[str],
) -> dict[str, SurfaceData]:
    zones = read_face_zones(case_file)
    try:
        face_results = data_file["results/1/phase-1/faces"]
        cell_results = data_file["results/1/phase-1/cells"]
        face_to_cell = case_file["meshes/1/faces/c0"]
    except KeyError as exc:
        raise PostprocessError("HDF5 缺少 face/cell results 或 face-to-cell 拓扑") from exc

    surfaces: dict[str, SurfaceData] = {}
    for name in dict.fromkeys(surface_names):
        if name not in zones:
            available = ", ".join(zones)
            raise PostprocessError(f"找不到表面 {name!r}；可用表面：{available}")
        zone = zones[name]
        centroids, areas = read_surface_geometry(case_file, zone)
        fields: dict[str, np.ndarray] = {}
        cell_ids_raw, cell_coverage = read_sectioned_values(
            face_to_cell, zone.min_id, zone.max_id
        )
        if not cell_coverage.all() or not np.isfinite(cell_ids_raw).all():
            raise PostprocessError(f"zone {name} 缺少 c0 邻接单元")
        cell_ids = cell_ids_raw.astype(np.int64)
        for field_name in ADJACENT_CELL_FIELDS:
            if field_name in cell_results:
                fields[field_name] = read_values_at_ids(cell_results[field_name], cell_ids)
        if "SV_FLUX" in face_results:
            flux, coverage = read_sectioned_values(
                face_results["SV_FLUX"], zone.min_id, zone.max_id
            )
            if coverage.all():
                fields["SV_FLUX"] = flux
        surfaces[name] = SurfaceData(zone, centroids, areas, fields)
    return surfaces


def read_residuals(data_file: h5py.File) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """读取 Fluent 残差，并用 raw/normalization 恢复终端显示的 scaled residual。"""

    try:
        root = data_file["results/residuals/phase-1"]
    except KeyError as exc:
        raise PostprocessError("data HDF5 缺少 residual history") from exc
    residuals: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for name, group in root.items():
        if not isinstance(group, h5py.Group) or "data" not in group or "iterations" not in group:
            continue
        iterations = np.asarray(group["iterations"], dtype=float)
        data = np.asarray(group["data"], dtype=float)
        if data.ndim != 2 or len(data) != len(iterations) or data.shape[1] == 0:
            raise PostprocessError(f"残差 {name} 的 data/iterations 形状不一致")
        values = np.abs(data[:, 0])
        if data.shape[1] >= 2:
            normalizer = np.abs(data[:, 1])
            values = np.divide(
                values,
                normalizer,
                out=np.full_like(values, np.nan),
                where=normalizer > 0,
            )
        valid = np.isfinite(iterations) & np.isfinite(values) & (values > 0)
        if valid.any():
            residuals[name] = (iterations[valid], values[valid])
    if not residuals:
        raise PostprocessError("未读取到有效残差序列")
    return residuals


def read_operating_pressure(data_file: h5py.File) -> float | None:
    """从 Fluent Data Variables 中读取 Operating Pressure。"""

    try:
        text = _decode_text(data_file["settings/Data Variables"][()])
    except KeyError:
        return None
    match = re.search(r"\(operating-pressure\s+(" + _NUMBER_RE.pattern + r")\)", text)
    if not match:
        return None
    value = float(match.group(1).replace("D", "E").replace("d", "e"))
    return value if math.isfinite(value) else None
