"""Flow-field file parsing and mesh construction."""

import glob
import os
from dataclasses import dataclass
from typing import List, Mapping, Optional, Tuple

import numpy as np
import pandas as pd
import pyvista as pv
from engine_agent.engineering.compressor.cfd.performance import (
    read_cfd_performance_tsv,
)

MAX_DATA_FILES = 64
MAX_DATA_FILE_BYTES = 256 * 1024 * 1024
MAX_MESH_POINTS = 2_000_000
MAX_MESH_FACES = 2_000_000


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
            display_names = {
                "flow_rate": "MassFlow",
                "efficiency": "Efficiency",
                "pressure_ratio": "PressureRatio",
            }
            self.performance_data.update(
                {display_names[metric]: str(value) for metric, value in parsed.items()}
            )
        except Exception as e:
            print(f"[Error] 解析 performance.txt 失败: {e}")

    def parse_file(self, file_path: str) -> Tuple[Optional[pv.PolyData], List[str]]:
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
                mesh, vars_list = self.parse_file(fp)
                if mesh:
                    temp_data.append(
                        {"key": display_name, "sort_val": sort_key, "mesh": mesh, "vars": vars_list}
                    )
            except Exception as exc:
                print(f"[Warning] 跳过无法解析的流场文件 {fname}: {exc}")

        temp_data.sort(key=lambda x: (isinstance(x["sort_val"], str), x["sort_val"]))
        self.height_keys = [d["key"] for d in temp_data]
        self.meshes = {d["key"]: d["mesh"] for d in temp_data}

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
    "DEFAULT_FLOW_PARSER_LIMITS",
    "FlowParserLimits",
    "FlowParsingMixin",
    "MAX_DATA_FILES",
    "MAX_DATA_FILE_BYTES",
    "MAX_MESH_FACES",
    "MAX_MESH_POINTS",
]
