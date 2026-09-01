#!/usr/bin/env python3
"""读取 Fluent 导出的 Tecplot v112 FEPolygon 表面数据。"""

from __future__ import annotations

import struct
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class TecplotFormatError(Exception):
    """Tecplot 文件版本、结构或数据不满足当前读取合同。"""


@dataclass(frozen=True)
class ZoneHeader:
    name: str
    zone_type: int
    point_count: int
    element_count: int
    variable_locations: tuple[int, ...]
    raw_face_neighbors: bool
    miscellaneous_neighbors: int
    face_count: int = 0
    total_face_nodes: int = 0
    boundary_face_count: int = 0
    boundary_connection_count: int = 0


@dataclass(frozen=True)
class TecplotSurface:
    title: str
    zone_name: str
    variables: dict[str, np.ndarray]
    edge_nodes: np.ndarray
    left_elements: np.ndarray
    right_elements: np.ndarray
    element_count: int

    @property
    def point_count(self) -> int:
        first = next(iter(self.variables.values()))
        return len(first)

    def boundary_edges(self) -> np.ndarray:
        mask = (self.left_elements < 0) | (self.right_elements < 0)
        return self.edge_nodes[mask]


class _BinaryReader:
    def __init__(self, path: Path) -> None:
        self.stream = path.open("rb")
        self.endian = "<"

    def close(self) -> None:
        self.stream.close()

    def read_exact(self, size: int) -> bytes:
        value = self.stream.read(size)
        if len(value) != size:
            raise TecplotFormatError(
                f"Tecplot 文件在偏移 {self.stream.tell()} 处意外结束"
            )
        return value

    def int32(self) -> int:
        return struct.unpack(self.endian + "i", self.read_exact(4))[0]

    def float32(self) -> float:
        return struct.unpack(self.endian + "f", self.read_exact(4))[0]

    def float64(self) -> float:
        return struct.unpack(self.endian + "d", self.read_exact(8))[0]

    def string(self) -> str:
        characters: list[str] = []
        while True:
            value = self.int32()
            if value == 0:
                return "".join(characters)
            try:
                characters.append(chr(value))
            except ValueError as exc:
                raise TecplotFormatError(f"无效 Tecplot 字符码：{value}") from exc

    def array(self, dtype: str, count: int) -> np.ndarray:
        data_type = np.dtype(dtype).newbyteorder(self.endian)
        values = np.fromfile(self.stream, dtype=data_type, count=count)
        if len(values) != count:
            raise TecplotFormatError(
                f"Tecplot 数组在偏移 {self.stream.tell()} 处意外结束"
            )
        return values

    def skip(self, byte_count: int) -> None:
        self.stream.seek(byte_count, 1)


_DATA_TYPES = {
    1: np.dtype("f4"),
    2: np.dtype("f8"),
    3: np.dtype("i4"),
    4: np.dtype("i2"),
    5: np.dtype("u1"),
}
_FE_NODES_PER_ELEMENT = {1: 2, 2: 3, 3: 4, 4: 4, 5: 8}


def _read_zone_header(reader: _BinaryReader, variable_count: int) -> ZoneHeader:
    name = reader.string()
    reader.int32()  # parent zone
    reader.int32()  # strand ID
    reader.float64()  # solution time
    reader.int32()  # default color
    zone_type = reader.int32()
    specify_locations = reader.int32()
    locations = (
        tuple(int(value) for value in reader.array("i4", variable_count))
        if specify_locations
        else (0,) * variable_count
    )
    raw_neighbors = bool(reader.int32())
    miscellaneous_neighbors = reader.int32()
    if miscellaneous_neighbors:
        reader.int32()  # neighbor mode
        if zone_type != 0:
            reader.int32()  # neighbors completely specified

    face_count = total_face_nodes = boundary_faces = boundary_connections = 0
    if zone_type == 0:
        dimensions = tuple(reader.int32() for _ in range(3))
        point_count = int(np.prod(dimensions))
        element_count = int(np.prod([max(value - 1, 1) for value in dimensions]))
    else:
        point_count = reader.int32()
        if zone_type in (6, 7):
            face_count = reader.int32()
            total_face_nodes = reader.int32()
            boundary_faces = reader.int32()
            boundary_connections = reader.int32()
        element_count = reader.int32()
        reader.array("i4", 3)  # reserved cell dimensions

    while reader.int32():
        reader.string()
        reader.int32()
        reader.string()

    return ZoneHeader(
        name=name,
        zone_type=zone_type,
        point_count=point_count,
        element_count=element_count,
        variable_locations=locations,
        raw_face_neighbors=raw_neighbors,
        miscellaneous_neighbors=miscellaneous_neighbors,
        face_count=face_count,
        total_face_nodes=total_face_nodes,
        boundary_face_count=boundary_faces,
        boundary_connection_count=boundary_connections,
    )


def _read_header(
    reader: _BinaryReader,
) -> tuple[int, str, list[str], list[ZoneHeader]]:
    magic = reader.read_exact(8)
    if magic != b"#!TDV112":
        raise TecplotFormatError(
            f"仅支持 Tecplot v112，实际 magic={magic!r}"
        )
    byte_order = reader.read_exact(4)
    if struct.unpack("<i", byte_order)[0] == 1:
        reader.endian = "<"
    elif struct.unpack(">i", byte_order)[0] == 1:
        reader.endian = ">"
    else:
        raise TecplotFormatError("Tecplot byte-order 标记无效")

    file_type = reader.int32()
    title = reader.string()
    variable_count = reader.int32()
    if variable_count <= 0:
        raise TecplotFormatError("Tecplot 文件不包含变量")
    variables = [reader.string() for _ in range(variable_count)]
    zones: list[ZoneHeader] = []
    while True:
        marker = reader.float32()
        if marker == 357.0:
            break
        if marker != 299.0:
            raise TecplotFormatError(f"不支持的 Tecplot header marker：{marker}")
        zones.append(_read_zone_header(reader, variable_count))
    return file_type, title, variables, zones


def _skip_miscellaneous_neighbors(
    reader: _BinaryReader, header: ZoneHeader
) -> None:
    if header.raw_face_neighbors or header.miscellaneous_neighbors:
        raise TecplotFormatError(
            f"zone {header.name!r} 含当前读取器不支持的额外邻接数据"
        )


def _read_zone_data(
    reader: _BinaryReader,
    file_type: int,
    variables: list[str],
    header: ZoneHeader,
    selected: bool,
) -> TecplotSurface | None:
    marker = reader.float32()
    if marker != 299.0:
        raise TecplotFormatError(
            f"zone {header.name!r} 的 data marker 应为 299，实际为 {marker}"
        )
    variable_count = len(variables)
    formats = [int(value) for value in reader.array("i4", variable_count)]
    if any(value not in _DATA_TYPES for value in formats):
        raise TecplotFormatError(f"zone {header.name!r} 含不支持的变量数据类型")

    has_passive = reader.int32()
    passive = (
        [int(value) for value in reader.array("i4", variable_count)]
        if has_passive
        else [0] * variable_count
    )
    has_sharing = reader.int32()
    sharing = (
        [int(value) for value in reader.array("i4", variable_count)]
        if has_sharing
        else [-1] * variable_count
    )
    connectivity_share_zone = reader.int32()

    for index in range(variable_count):
        if not passive[index] and sharing[index] < 0:
            reader.float64()
            reader.float64()

    blocks: dict[str, np.ndarray] = {}
    for index, name in enumerate(variables):
        if passive[index] or sharing[index] >= 0:
            if selected and sharing[index] >= 0:
                raise TecplotFormatError(
                    f"目标 zone {header.name!r} 的变量 {name!r} 使用共享数据"
                )
            continue
        count = (
            header.point_count
            if header.variable_locations[index] == 0
            else header.element_count
        )
        dtype = _DATA_TYPES[formats[index]]
        if selected:
            blocks[name] = reader.array(dtype.str, count).astype(float, copy=False)
        else:
            reader.skip(dtype.itemsize * count)

    edge_nodes = left = right = np.empty(0, dtype=np.int32)
    if header.zone_type in (6, 7) and connectivity_share_zone < 0:
        if header.zone_type == 7:
            reader.array("i4", header.face_count + 1)
        face_nodes = reader.array("i4", header.total_face_nodes).astype(
            np.int64, copy=False
        )
        left = reader.array("i4", header.face_count).astype(np.int64, copy=False)
        right = reader.array("i4", header.face_count).astype(np.int64, copy=False)
        if header.boundary_face_count:
            reader.array("i4", header.boundary_face_count + 1)
            reader.array("i4", header.boundary_connection_count)
            reader.array("i4", header.boundary_connection_count)
        if header.zone_type == 6:
            if header.total_face_nodes != 2 * header.face_count:
                raise TecplotFormatError(
                    f"FEPolygon zone {header.name!r} 的 edge-node 数量无效"
                )
            edge_nodes = face_nodes.reshape(-1, 2)
    elif (
        file_type != 2
        and header.zone_type in _FE_NODES_PER_ELEMENT
        and connectivity_share_zone < 0
    ):
        reader.array(
            "i4",
            _FE_NODES_PER_ELEMENT[header.zone_type] * header.element_count,
        )

    _skip_miscellaneous_neighbors(reader, header)
    if not selected:
        return None
    if header.zone_type != 6:
        raise TecplotFormatError(
            f"目标 zone {header.name!r} 不是 FEPolygon：{header.zone_type}"
        )
    if connectivity_share_zone >= 0:
        raise TecplotFormatError(
            f"目标 zone {header.name!r} 使用共享 connectivity"
        )
    if edge_nodes.size == 0:
        raise TecplotFormatError(f"目标 zone {header.name!r} 缺少 edge map")
    return TecplotSurface(
        title="",
        zone_name=header.name,
        variables=blocks,
        edge_nodes=edge_nodes,
        left_elements=left,
        right_elements=right,
        element_count=header.element_count,
    )


def read_surface_zone(path: Path | str, zone_name: str) -> TecplotSurface:
    """读取名称位于 ``Step`` 前的指定 FEPolygon surface zone。"""

    source = Path(path)
    reader = _BinaryReader(source)
    try:
        file_type, title, variables, headers = _read_header(reader)
        matches = [
            index
            for index, header in enumerate(headers)
            if header.name.split(" Step", 1)[0].casefold() == zone_name.casefold()
        ]
        if len(matches) != 1:
            available = ", ".join(header.name for header in headers)
            raise TecplotFormatError(
                f"应唯一找到 zone {zone_name!r}，实际 {len(matches)} 个；可用：{available}"
            )
        selected_index = matches[0]
        selected: TecplotSurface | None = None
        for index, header in enumerate(headers):
            value = _read_zone_data(
                reader,
                file_type,
                variables,
                header,
                selected=index == selected_index,
            )
            if value is not None:
                selected = value
        if selected is None:
            raise TecplotFormatError(f"未读取到 zone {zone_name!r}")
        return TecplotSurface(
            title=title,
            zone_name=selected.zone_name,
            variables=selected.variables,
            edge_nodes=selected.edge_nodes,
            left_elements=selected.left_elements,
            right_elements=selected.right_elements,
            element_count=selected.element_count,
        )
    finally:
        reader.close()


def build_polygon_faces(surface: TecplotSurface) -> tuple[np.ndarray, np.ndarray]:
    """由 FEPolygon edge map 恢复每个元素的有序节点环。"""

    element_edges: list[Counter[tuple[int, int]]] = [
        Counter() for _ in range(surface.element_count)
    ]
    for (first, second), left, right in zip(
        surface.edge_nodes,
        surface.left_elements,
        surface.right_elements,
        strict=True,
    ):
        first_node, second_node = int(first), int(second)
        edge = (min(first_node, second_node), max(first_node, second_node))
        if left >= 0:
            element_edges[int(left)][edge] += 1
        if right >= 0:
            element_edges[int(right)][edge] += 1

    sizes = np.empty(surface.element_count, dtype=np.int64)
    polygons: list[int] = []
    for element, edge_counts in enumerate(element_edges):
        edges = [edge for edge, count in edge_counts.items() if count % 2]
        if len(edges) < 3:
            raise TecplotFormatError(f"FEPolygon 元素 {element} 少于 3 条边")
        adjacency: dict[int, list[int]] = {}
        for first, second in edges:
            adjacency.setdefault(first, []).append(second)
            adjacency.setdefault(second, []).append(first)
        if any(len(neighbors) != 2 for neighbors in adjacency.values()):
            raise TecplotFormatError(f"FEPolygon 元素 {element} 不是单一闭合环")

        start = next(iter(edges))[0]
        polygon = [start]
        previous: int | None = None
        current = start
        for _ in range(len(edges)):
            neighbors = adjacency[current]
            following = neighbors[0] if neighbors[0] != previous else neighbors[1]
            if following == start:
                break
            polygon.append(following)
            previous, current = current, following
        if len(polygon) != len(edges):
            raise TecplotFormatError(f"FEPolygon 元素 {element} 的节点环不完整")
        sizes[element] = len(polygon)
        polygons.extend(polygon)
    return sizes, np.asarray(polygons, dtype=np.int64)
