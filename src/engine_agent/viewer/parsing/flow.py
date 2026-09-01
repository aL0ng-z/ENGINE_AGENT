"""Flow-field file parsing and mesh construction."""

import glob
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Mapping, Optional, Tuple

import numpy as np
import pandas as pd
import pyvista as pv
from engine_agent.engineering.compressor.cfd.performance import (
    read_cfd_performance_tsv,
)
from engine_agent.engineering.compressor.geometry.assembly import (
    read_centrifugal_row_periodicities,
)

MAX_DATA_FILES = 64
MAX_DATA_FILE_BYTES = 256 * 1024 * 1024
MAX_MESH_POINTS = 2_000_000
MAX_MESH_FACES = 2_000_000
CFD_DOMAIN_ORDER = ("impeller", "diff_rad", "diff_ax")
CFD_DOMAIN_IDS = {name: index for index, name in enumerate(CFD_DOMAIN_ORDER)}
DOMAIN_ID_SCALAR = "__engine_agent_domain_id"
_GEOMTURBO_ROW_TO_DOMAIN = {
    "impeller": "impeller",
    "diffuser_radial": "diff_rad",
    "diffuser_axial": "diff_ax",
}


@dataclass(frozen=True, slots=True)
class FlowParserLimits:
    max_data_files: int = MAX_DATA_FILES
    max_data_file_bytes: int = MAX_DATA_FILE_BYTES
    max_mesh_points: int = MAX_MESH_POINTS
    max_mesh_faces: int = MAX_MESH_FACES

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> "FlowParserLimits":
        return cls(
            max_data_files=max(
                1,
                int(environ.get("ENGINE_AGENT_VIZ_MAX_DATA_FILES", str(MAX_DATA_FILES))),
            ),
            max_data_file_bytes=max(
                1024 * 1024,
                int(
                    environ.get(
                        "ENGINE_AGENT_VIZ_MAX_DATA_FILE_BYTES",
                        str(MAX_DATA_FILE_BYTES),
                    )
                ),
            ),
            max_mesh_points=max(
                1000,
                int(environ.get("ENGINE_AGENT_VIZ_MAX_MESH_POINTS", str(MAX_MESH_POINTS))),
            ),
            max_mesh_faces=max(
                1000,
                int(environ.get("ENGINE_AGENT_VIZ_MAX_MESH_FACES", str(MAX_MESH_FACES))),
            ),
        )


DEFAULT_FLOW_PARSER_LIMITS = FlowParserLimits()


class FlowParsingMixin:
    """Parse flow files and populate the stable processor data model."""

    def parse_performance_file(self) -> None:
        perf_path = os.path.join(self.folder_path, "performance.txt")
        if not os.path.exists(perf_path):
            return
        try:
            parsed = read_cfd_performance_tsv(
                perf_path,
                require_complete=False,
            )
            self.performance_data.update(
                {metric: str(value) for metric, value in parsed.items()}
            )
        except Exception as e:
            print(f"[Error] 解析 performance.txt 失败: {e}")

    def _parse_single_block_file(
        self, file_path: str
    ) -> Tuple[Optional[pv.PolyData], List[str]]:
        if os.path.getsize(file_path) > self.parser_limits.max_data_file_bytes:
            raise ValueError(f"流场文件超过大小上限: {os.path.basename(file_path)}")
        with open(file_path, "r", encoding="utf-8") as f:
            lines = [line.strip() for line in f.readlines()]
        try:
            data_start = lines.index("[Data]")
            faces_start = lines.index("[Faces]")
        except ValueError:
            return None, []

        data_lines = [line for line in lines[data_start + 1 : faces_start] if line]
        if len(data_lines) < 2:
            return None, []
        header = [h.strip() for h in data_lines[0].split(",") if h.strip()]
        if len(header) < 4:
            return None, []
        data_values = [
            list(map(float, [p.strip() for p in line.split(",") if p.strip()]))
            for line in data_lines[1:]
            if line.strip()
        ]
        if not data_values or any(len(row) != len(header) for row in data_values):
            return None, []
        if len(data_values) > self.parser_limits.max_mesh_points:
            raise ValueError(f"流场点数超过上限 {self.parser_limits.max_mesh_points}")
        df = pd.DataFrame(data_values, columns=header)
        coords = df.iloc[:, :3].values
        if not np.isfinite(coords).all():
            raise ValueError("流场坐标包含 NaN 或无穷值")

        faces_lines = [line for line in lines[faces_start + 1 :] if line]
        if len(faces_lines) > self.parser_limits.max_mesh_faces:
            raise ValueError(f"流场面数超过上限 {self.parser_limits.max_mesh_faces}")
        faces_list = []
        for line in faces_lines:
            indices = [int(i) for i in line.split(",") if i.strip()]
            if len(indices) < 3:
                raise ValueError("流场面至少需要三个节点")
            if min(indices) < 0 or max(indices) >= len(coords):
                raise ValueError("流场面包含越界节点索引")
            faces_list.extend([len(indices)] + indices)
        faces_array = np.array(faces_list, dtype=np.int64)

        mesh = pv.PolyData(coords, faces_array)
        vars_found = [col for col in df.columns if col not in df.columns[:3]]
        for var in vars_found:
            mesh[var] = df[var].values
        return mesh, vars_found

    @staticmethod
    def _domain_name_for_block(
        lines: list[str], data_start: int, block_number: int
    ) -> str:
        name_markers = [
            index for index in range(data_start) if lines[index] == "[Name]"
        ]
        if not name_markers:
            return f"domain_{block_number}"
        marker = name_markers[-1]
        label = next(
            (
                lines[index]
                for index in range(marker + 1, data_start)
                if lines[index] and not lines[index].startswith("[")
            ),
            "",
        )
        candidate = label.split()[-1].casefold() if label else ""
        aliases = {
            "diffuser_radial": "diff_rad",
            "diffuser_axial": "diff_ax",
        }
        return aliases.get(candidate, candidate) or f"domain_{block_number}"

    @staticmethod
    def _validated_domain_periodicities(raw: object) -> dict[str, int]:
        if not isinstance(raw, Mapping):
            return {}
        result: dict[str, int] = {}
        for domain in CFD_DOMAIN_ORDER:
            value = raw.get(domain)
            if value is None:
                continue
            if isinstance(value, bool):
                raise ValueError(f"Invalid CFD periodicity for {domain}")
            periodicity = int(value)
            if not 1 <= periodicity <= 512:
                raise ValueError(f"Invalid CFD periodicity for {domain}: {periodicity}")
            result[domain] = periodicity
        return result

    def _load_domain_periodicities(self) -> dict[str, int]:
        folder = Path(self.folder_path)
        manifest_path = folder / "presentation.json"
        if manifest_path.is_file() and manifest_path.stat().st_size <= 256 * 1024:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError("CFD presentation manifest is invalid") from exc
            periodicities = self._validated_domain_periodicities(
                manifest.get("domain_periodicities") if isinstance(manifest, Mapping) else None
            )
            if periodicities:
                return periodicities

        mesh_directory = folder.parent / "mesh"
        for geomturbo_path in sorted(mesh_directory.glob("*.geomTurbo")):
            row_periodicities = read_centrifugal_row_periodicities(geomturbo_path)
            periodicities = self._validated_domain_periodicities(
                {
                    domain: row_periodicities[row]
                    for row, domain in _GEOMTURBO_ROW_TO_DOMAIN.items()
                    if row in row_periodicities
                }
            )
            if periodicities:
                return periodicities
        return {}

    def _parse_file_with_domains(
        self, file_path: str
    ) -> tuple[Optional[pv.PolyData], List[str], dict[str, pv.PolyData]]:
        """Parse one span file while retaining each centrifugal domain mesh."""

        if os.path.getsize(file_path) > self.parser_limits.max_data_file_bytes:
            raise ValueError(
                f"Flow file exceeds size limit: {os.path.basename(file_path)}"
            )
        with open(file_path, "r", encoding="utf-8") as handle:
            lines = [line.strip() for line in handle]
        data_starts = [index for index, line in enumerate(lines) if line == "[Data]"]
        if not data_starts:
            return None, [], {}

        header: list[str] | None = None
        values: list[list[float]] = []
        faces: list[int] = []
        domain_ids: list[int] = []
        domain_meshes: dict[str, pv.PolyData] = {}
        face_count = 0
        point_offset = 0
        for block_number, data_start in enumerate(data_starts, start=1):
            try:
                faces_start = lines.index("[Faces]", data_start + 1)
            except ValueError as exc:
                raise ValueError(
                    f"Flow block {block_number} is missing [Faces]"
                ) from exc
            next_name = next(
                (
                    index
                    for index in range(faces_start + 1, len(lines))
                    if lines[index] == "[Name]"
                ),
                len(lines),
            )
            data_lines = [
                line for line in lines[data_start + 1 : faces_start] if line
            ]
            if len(data_lines) < 2:
                return None, [], {}
            block_header = [
                item.strip() for item in data_lines[0].split(",") if item.strip()
            ]
            if len(block_header) < 4:
                return None, [], {}
            if header is None:
                header = block_header
            elif block_header != header:
                raise ValueError("Flow-domain blocks have inconsistent headers")

            block_values = [
                list(
                    map(
                        float,
                        [part.strip() for part in line.split(",") if part.strip()],
                    )
                )
                for line in data_lines[1:]
                if line
            ]
            if not block_values or any(
                len(row) != len(block_header) for row in block_values
            ):
                return None, [], {}
            if len(values) + len(block_values) > self.parser_limits.max_mesh_points:
                raise ValueError(
                    f"Flow point count exceeds {self.parser_limits.max_mesh_points}"
                )

            face_lines = [
                line
                for line in lines[faces_start + 1 : next_name]
                if line and not line.startswith("[")
            ]
            if face_count + len(face_lines) > self.parser_limits.max_mesh_faces:
                raise ValueError(
                    f"Flow face count exceeds {self.parser_limits.max_mesh_faces}"
                )
            block_faces: list[int] = []
            for line in face_lines:
                indices = [int(index) for index in line.split(",") if index.strip()]
                if len(indices) < 3:
                    raise ValueError("Flow faces require at least three nodes")
                if min(indices) < 0 or max(indices) >= len(block_values):
                    raise ValueError("Flow face contains an out-of-range node index")
                block_faces.extend([len(indices), *indices])
                faces.extend(
                    [len(indices), *(index + point_offset for index in indices)]
                )
            domain_name = self._domain_name_for_block(lines, data_start, block_number)
            if domain_name in domain_meshes:
                raise ValueError(f"Flow file contains duplicate domain block: {domain_name}")
            block_frame = pd.DataFrame(block_values, columns=block_header)
            block_mesh = pv.PolyData(
                block_frame.iloc[:, :3].values,
                np.asarray(block_faces, dtype=np.int64),
            )
            block_variables = [column for column in block_frame.columns[3:]]
            for variable in block_variables:
                block_mesh[variable] = block_frame[variable].values
            domain_meshes[domain_name] = block_mesh
            domain_id = CFD_DOMAIN_IDS.get(domain_name, len(CFD_DOMAIN_IDS) + block_number)
            domain_ids.extend([domain_id] * len(block_values))
            face_count += len(face_lines)
            values.extend(block_values)
            point_offset += len(block_values)

        if header is None:
            return None, [], {}
        frame = pd.DataFrame(values, columns=header)
        coordinates = frame.iloc[:, :3].values
        if not np.isfinite(coordinates).all():
            raise ValueError("Flow coordinates contain NaN or infinite values")
        mesh = pv.PolyData(coordinates, np.asarray(faces, dtype=np.int64))
        variables = [column for column in frame.columns[3:]]
        for variable in variables:
            mesh[variable] = frame[variable].values
        mesh[DOMAIN_ID_SCALAR] = np.asarray(domain_ids, dtype=np.int16)
        return mesh, variables, domain_meshes

    def parse_file(self, file_path: str) -> Tuple[Optional[pv.PolyData], List[str]]:
        """Parse one span file, combining all blocks for analysis compatibility."""

        mesh, variables, _ = self._parse_file_with_domains(file_path)
        return mesh, variables

    def load_data(self) -> None:
        self.parse_performance_file()
        print(f"[Info] Loading data from: {self.folder_path} ...")
        files = glob.glob(os.path.join(self.folder_path, "*_flow.csv"))
        if len(files) > self.parser_limits.max_data_files:
            raise ValueError(f"流场文件数超过上限 {self.parser_limits.max_data_files}")

        temp_data = []
        seen_keys = set()
        for fp in files:
            fname = os.path.basename(fp)
            base_name = os.path.splitext(fname)[0].replace("_flow", "")
            try:
                sort_key = float(base_name)
                display_name = f"{sort_key}"
            except ValueError:
                sort_key = base_name
                display_name = base_name

            if display_name in seen_keys:
                raise ValueError(f"多个流场文件映射到相同叶高键: {display_name}")
            seen_keys.add(display_name)

            try:
                mesh, vars_list, domain_meshes = self._parse_file_with_domains(fp)
                if mesh:
                    temp_data.append(
                        {
                            "key": display_name,
                            "sort_val": sort_key,
                            "mesh": mesh,
                            "vars": vars_list,
                            "domain_meshes": domain_meshes,
                        }
                    )
            except Exception as exc:
                print(f"[Warning] 跳过无法解析的流场文件 {fname}: {exc}")

        temp_data.sort(key=lambda x: (isinstance(x["sort_val"], str), x["sort_val"]))
        self.height_keys = [d["key"] for d in temp_data]
        self.meshes = {d["key"]: d["mesh"] for d in temp_data}
        self.domain_meshes = {d["key"]: d["domain_meshes"] for d in temp_data}
        self.domain_periodicities = self._load_domain_periodicities()

        if temp_data:
            # 仅公开所有切片共同拥有的变量，避免切换切片时 add_mesh 失败。
            self.scalar_variables = [
                var
                for var in temp_data[0]["vars"]
                if all(var in item["mesh"].point_data for item in temp_data)
            ]
            for var in self.scalar_variables:
                all_vals = []
                for d in temp_data:
                    if var in d["mesh"].point_data:
                        all_vals.append(d["mesh"][var])
                if all_vals:
                    concat = np.concatenate(all_vals)
                    finite = concat[np.isfinite(concat)]
                    self.global_ranges[var] = (
                        (np.min(finite), np.max(finite)) if finite.size else (0, 1)
                    )
                else:
                    self.global_ranges[var] = (0, 1)

        # 设置默认选择：0.5叶高和马赫数流场
        self._set_default_selections()

    def _set_default_selections(self) -> None:
        """设置默认的叶高位置和流场变量选择"""
        # 默认选择0.5叶高（或最接近的值）
        if self.height_keys:
            # 寻找最接近0.5的叶高
            target_height = 0.5
            best_key = None
            min_diff = float("inf")

            for key in self.height_keys:
                try:
                    height_val = float(key)
                    diff = abs(height_val - target_height)
                    if diff < min_diff:
                        min_diff = diff
                        best_key = key
                except ValueError:
                    # 如果无法转换为数字，检查是否包含"0.5"
                    if "0.5" in key:
                        best_key = key
                        break

            # 如果找到了最佳匹配，设置为默认选择
            if best_key:
                self.default_height = best_key
                print(f"[Info] 设置默认叶高: {best_key}")
            else:
                # 如果没有找到0.5附近的值，选择中间的位置
                self.default_height = self.height_keys[len(self.height_keys) // 2]
                print(f"[Info] 未找到0.5叶高，使用中间位置: {self.default_height}")
        else:
            self.default_height = None

        # 默认选择马赫数流场变量
        if self.scalar_variables:
            mach_variables = [var for var in self.scalar_variables if "mach" in var.lower()]
            if mach_variables:
                self.default_variable = mach_variables[0]
                print(f"[Info] 设置默认变量: {self.default_variable}")
            else:
                # 如果没有马赫数变量，使用第一个变量
                self.default_variable = self.scalar_variables[0]
                print(f"[Info] 未找到马赫数变量，使用第一个变量: {self.default_variable}")
        else:
            self.default_variable = None


__all__ = [
    "CFD_DOMAIN_IDS",
    "CFD_DOMAIN_ORDER",
    "DEFAULT_FLOW_PARSER_LIMITS",
    "DOMAIN_ID_SCALAR",
    "FlowParserLimits",
    "FlowParsingMixin",
    "MAX_DATA_FILES",
    "MAX_DATA_FILE_BYTES",
    "MAX_MESH_FACES",
    "MAX_MESH_POINTS",
]
