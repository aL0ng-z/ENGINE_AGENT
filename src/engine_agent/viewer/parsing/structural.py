"""Structural result parsing and unstructured-grid construction."""

import glob
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Mapping, Optional, Tuple

import numpy as np
import pyvista as pv
from engine_agent.engineering.compressor.geometry.assembly import (
    read_centrifugal_row_periodicities,
)

MAX_DATA_FILES = 64
MAX_DATA_FILE_BYTES = 256 * 1024 * 1024
MAX_MESH_POINTS = 2_000_000
MAX_MESH_ELEMENTS = 2_000_000


@dataclass(frozen=True, slots=True)
class StructuralParserLimits:
    max_data_files: int = MAX_DATA_FILES
    max_data_file_bytes: int = MAX_DATA_FILE_BYTES
    max_mesh_points: int = MAX_MESH_POINTS
    max_mesh_elements: int = MAX_MESH_ELEMENTS

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> "StructuralParserLimits":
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
            max_mesh_elements=max(
                1000,
                int(
                    environ.get(
                        "ENGINE_AGENT_VIZ_MAX_MESH_ELEMENTS",
                        str(MAX_MESH_ELEMENTS),
                    )
                ),
            ),
        )


DEFAULT_STRUCTURAL_PARSER_LIMITS = StructuralParserLimits()


class StructuralParsingMixin:
    """Parse structural files and populate the stable processor data model."""

    @staticmethod
    def _validated_blade_periodicity(value: object) -> int:
        if isinstance(value, bool):
            raise ValueError("structural blade periodicity must be an integer")
        periodicity = int(value)
        if not 1 <= periodicity <= 512:
            raise ValueError(
                f"structural blade periodicity must be between 1 and 512: {periodicity}"
            )
        return periodicity

    def _load_blade_periodicity(self) -> int:
        folder = Path(self.folder_path)
        manifest_path = folder / "presentation.json"
        if manifest_path.is_file() and manifest_path.stat().st_size <= 256 * 1024:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError("structural presentation manifest is invalid") from exc
            if isinstance(manifest, Mapping) and manifest.get("blade_periodicity") is not None:
                return self._validated_blade_periodicity(manifest["blade_periodicity"])

        geometry_files = sorted(folder.glob("scheme*_scaled.geomTurbo"))
        if not geometry_files:
            geometry_files = sorted(folder.glob("*.geomTurbo"))
        for geometry_path in geometry_files:
            try:
                periodicity = read_centrifugal_row_periodicities(geometry_path).get("impeller")
            except (OSError, UnicodeError, ValueError):
                continue
            if periodicity is not None:
                return self._validated_blade_periodicity(periodicity)
        return 1

    def parse_stress_dat(self) -> None:
        """解析 '应力计算结果.dat' 文件获取全局统计数据"""
        target_name = "应力计算结果.dat"
        dat_path = os.path.join(self.folder_path, target_name)

        if not os.path.exists(dat_path):
            print(f"[Warning] 未找到统计文件: {target_name}")
            return

        id_map = {1: "Sx", 2: "Sy", 3: "Sz", 4: "Sxy", 5: "Syz", 6: "Sxz", 7: "Seq"}

        content = []
        for enc in ["gbk", "utf-8", "utf-16", "ANSI"]:
            try:
                with open(dat_path, "r", encoding=enc) as f:
                    content = f.readlines()
                print(f"[Info] 已读取统计文件 ({enc})")
                break
            except:
                continue

        count = 0
        for line in content:
            parts = line.strip().split()
            if len(parts) < 3:
                continue
            try:
                idx = int(parts[0])
                if idx in id_map:
                    var_name = id_map[idx]
                    val_max = float(parts[1])
                    val_min = float(parts[2])
                    self.stress_stats[var_name] = {"max": val_max, "min": val_min}
                    # Seq 和 Smises 是同一个变量
                    if var_name == "Seq":
                        self.stress_stats["Smises"] = {"max": val_max, "min": val_min}
                    count += 1
            except:
                continue

        if count > 0:
            print(f"[Info] 解析到 {count} 项应力统计数据")

    def parse_plt_file(self, file_path: str) -> Tuple[Optional[pv.UnstructuredGrid], List[str]]:
        """解析 .plt 格式的应力数据文件"""
        try:
            if os.path.getsize(file_path) > self.parser_limits.max_data_file_bytes:
                raise ValueError(f"PLT 文件超过大小上限: {os.path.basename(file_path)}")
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                variables = []
                n_nodes = 0
                n_elements = 0
                while True:
                    line = f.readline()
                    if not line:
                        break
                    line_strip = line.strip()
                    if not line_strip:
                        continue
                    if line_strip.upper().startswith("VARIABLES"):
                        raw_vars = re.split(r'[,\s"\']+', line_strip.split("=", 1)[1])
                        variables = [v for v in raw_vars if v]
                    if line_strip.upper().startswith("ZONE"):
                        n_match = re.search(r"N\s*=\s*(\d+)", line_strip, re.IGNORECASE)
                        e_match = re.search(r"E\s*=\s*(\d+)", line_strip, re.IGNORECASE)
                        if n_match:
                            n_nodes = int(n_match.group(1))
                        if e_match:
                            n_elements = int(e_match.group(1))
                        break

                if n_nodes == 0 or n_elements == 0 or len(variables) < 4:
                    return None, []
                if (
                    n_nodes > self.parser_limits.max_mesh_points
                    or n_elements > self.parser_limits.max_mesh_elements
                ):
                    raise ValueError("PLT 节点或单元数量超过配置上限")
                content = f.read()

            all_numbers = np.fromstring(content, sep=" ")
            len_node = n_nodes * len(variables)
            len_elem = n_elements * 8
            if all_numbers.size < len_node + len_elem:
                return None, []

            data_matrix = all_numbers[:len_node].reshape((n_nodes, len(variables)))
            if not np.isfinite(data_matrix[:, :3]).all():
                raise ValueError("PLT 坐标包含 NaN 或无穷值")
            connectivity = all_numbers[len_node : len_node + len_elem]
            if (
                not np.isfinite(connectivity).all()
                or not np.equal(connectivity, np.floor(connectivity)).all()
            ):
                raise ValueError("PLT 单元连接必须是有限整数")
            cells_raw = connectivity.reshape((n_elements, 8)).astype(np.int64) - 1
            if cells_raw.size and (cells_raw.min() < 0 or cells_raw.max() >= n_nodes):
                raise ValueError("PLT element connectivity contains an out-of-range node index")
            vtk_cells = np.hstack((np.full((n_elements, 1), 8, dtype=np.int64), cells_raw)).ravel()

            try:
                col_map = {v.lower(): i for i, v in enumerate(variables)}
                coords = data_matrix[:, [col_map["x"], col_map["y"], col_map["z"]]]
            except:
                coords = data_matrix[:, :3]

            grid = pv.UnstructuredGrid(vtk_cells, np.full(n_elements, 12, dtype=np.uint8), coords)
            vars_found = []
            for i, var in enumerate(variables):
                if var.lower() not in ["x", "y", "z"]:
                    grid.point_data[var] = data_matrix[:, i]
                    vars_found.append(var)
            return grid, vars_found
        except Exception as e:
            print(f"[Error] 解析PLT文件失败: {e}")
            return None, []

    def load_data(self) -> None:
        """加载所有应力数据文件"""
        self.blade_periodicity = self._load_blade_periodicity()
        self.parse_stress_dat()
        print(f"[Info] Loading structural strength data from: {self.folder_path} ...")
        files = glob.glob(os.path.join(self.folder_path, "*.plt"))

        if not files:
            raise FileNotFoundError(f"No .plt files found in {self.folder_path}")
        if len(files) > self.parser_limits.max_data_files:
            raise ValueError(f"PLT 文件数超过上限 {self.parser_limits.max_data_files}")

        temp_data = []
        for fp in files:
            fname = os.path.basename(fp)
            try:
                nums = re.findall(r"\d+\.?\d*", fname)
                sort_key = float(nums[-1]) if nums else fname
            except:
                sort_key = fname
            mesh, vars_list = self.parse_plt_file(fp)
            if mesh:
                temp_data.append(
                    {"key": fname, "sort_val": sort_key, "mesh": mesh, "vars": vars_list}
                )

        temp_data.sort(key=lambda x: (isinstance(x["sort_val"], str), x["sort_val"]))
        self.height_keys = [d["key"] for d in temp_data]
        self.meshes = {d["key"]: d["mesh"] for d in temp_data}

        if temp_data:
            self.scalar_variables = [
                var
                for var in temp_data[0]["vars"]
                if all(var in item["mesh"].point_data for item in temp_data)
            ]
            # 计算全局范围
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

        # 设置默认选择
        self._set_default_selections()

    def _set_default_selections(self) -> None:
        """设置默认的叶高位置和应力变量选择"""
        # 默认选择中间的叶高
        if self.height_keys:
            self.default_height = self.height_keys[len(self.height_keys) // 2]
            print(f"[Info] 设置默认叶高: {self.default_height}")
        else:
            self.default_height = None

        # 默认选择Smises（米塞斯应力）
        if self.scalar_variables:
            smises_variables = [
                var
                for var in self.scalar_variables
                if "smises" in var.lower() or "seq" in var.lower()
            ]
            if smises_variables:
                self.default_variable = smises_variables[0]
                print(f"[Info] 设置默认变量: {self.default_variable}")
            else:
                # 如果没有Smises变量，使用第一个变量
                self.default_variable = self.scalar_variables[0]
                print(f"[Info] 未找到Smises变量，使用第一个变量: {self.default_variable}")
        else:
            self.default_variable = None


__all__ = [
    "DEFAULT_STRUCTURAL_PARSER_LIMITS",
    "MAX_DATA_FILES",
    "MAX_DATA_FILE_BYTES",
    "MAX_MESH_ELEMENTS",
    "MAX_MESH_POINTS",
    "StructuralParsingMixin",
    "StructuralParserLimits",
]
