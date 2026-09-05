"""Stable structural processor facade composed from parsing and rendering layers."""

from typing import Dict, List, Optional, Tuple

import pyvista as pv

from .parsing.structural import (
    DEFAULT_STRUCTURAL_PARSER_LIMITS,
    MAX_DATA_FILE_BYTES,
    MAX_DATA_FILES,
    MAX_MESH_ELEMENTS,
    MAX_MESH_POINTS,
    StructuralParsingMixin,
    StructuralParserLimits,
)
from .rendering.structural import StructuralRenderingMixin
from .scene import SceneHtmlExporter, add_scalar_meshes


class StructuralStrengthProcessor(
    StructuralParsingMixin,
    StructuralRenderingMixin,
    SceneHtmlExporter,
):
    """Independent structural-strength processor preserving its public API."""

    plotter_factory = staticmethod(pv.Plotter)

    def __init__(
        self,
        folder_path: str,
        *,
        parser_limits: StructuralParserLimits | None = None,
    ):
        self.folder_path = folder_path
        self.parser_limits = parser_limits or DEFAULT_STRUCTURAL_PARSER_LIMITS

        # 数据容器
        self.meshes: Dict[str, pv.UnstructuredGrid] = {}
        self.height_keys: List[str] = []
        self.scalar_variables: List[str] = []
        self.global_ranges: Dict[str, Tuple[float, float]] = {}
        self.stress_stats: Dict[str, Dict[str, float]] = {}
        self.blade_periodicity = 1

        # 默认选择
        self.default_height: Optional[str] = None
        self.default_variable: Optional[str] = None

        self.load_data()


__all__ = [
    "MAX_DATA_FILE_BYTES",
    "MAX_DATA_FILES",
    "MAX_MESH_ELEMENTS",
    "MAX_MESH_POINTS",
    "StructuralStrengthProcessor",
    "StructuralParserLimits",
    "add_scalar_meshes",
]
