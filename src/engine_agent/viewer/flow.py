"""Stable flow-field processor facade composed from three Viewer layers."""

from typing import Dict, List, Optional, Tuple

import numpy as np
import pyvista as pv

from .analysis.flow import (
    FITTED_LINE_CONFIG,
    LEAKAGE_DETECTION_CONFIG,
    LEAKAGE_VISUALIZATION_CONFIG,
    SHOCK_DETECTION_CONFIG,
    SHOCK_VISUALIZATION_CONFIG,
    FlowAnalysisMixin,
)
from .parsing.flow import (
    DEFAULT_FLOW_PARSER_LIMITS,
    FlowParserLimits,
    MAX_DATA_FILE_BYTES,
    MAX_DATA_FILES,
    MAX_MESH_FACES,
    MAX_MESH_POINTS,
    FlowParsingMixin,
)
from .rendering.flow import FlowRenderingMixin
from .scene import SceneHtmlExporter, add_scalar_meshes, repeat_rotated_mesh


class FlowFieldProcessor(
    FlowParsingMixin,
    FlowAnalysisMixin,
    FlowRenderingMixin,
    SceneHtmlExporter,
):
    """Independent flow processor preserving the original public API."""

    plotter_factory = staticmethod(pv.Plotter)

    def __init__(
        self,
        folder_path: str,
        *,
        parser_limits: FlowParserLimits | None = None,
    ):
        self.folder_path = folder_path
        self.parser_limits = parser_limits or DEFAULT_FLOW_PARSER_LIMITS

        # 数据容器
        self.meshes: Dict[str, pv.PolyData] = {}
        self.domain_meshes: Dict[str, Dict[str, pv.PolyData]] = {}
        self.domain_periodicities: Dict[str, int] = {}
        self.domain_id_scalar = "__engine_agent_domain_id"
        self.height_keys: List[str] = []
        self.scalar_variables: List[str] = []
        self.global_ranges: Dict[str, Tuple[float, float]] = {}
        self.performance_data: Dict[str, str] = {}

        # 默认选择
        self.default_height: Optional[str] = None
        self.default_variable: Optional[str] = None

        # 计算缓存
        self.shock_meshes: Dict[str, pv.PolyData] = {}
        self.shock_centers: Dict[str, List[np.ndarray]] = {}
        self.leakage_meshes: Dict[str, pv.PolyData] = {}
        self.leakage_centers: Dict[str, List[np.ndarray]] = {}

        # 拟合缓存
        self.fitted_shock_lines = {}
        self.fitted_leakage_lines = {}
        self.fitted_shock_points = {}
        self.fitted_leakage_points = {}

        # 参数引用
        self.shock_params = SHOCK_DETECTION_CONFIG.copy()
        self.leakage_params = LEAKAGE_DETECTION_CONFIG.copy()
        self.visual_shock_params = SHOCK_VISUALIZATION_CONFIG.copy()
        self.visual_leakage_params = LEAKAGE_VISUALIZATION_CONFIG.copy()
        self.fitted_line_params = FITTED_LINE_CONFIG.copy()

        self.load_data()


__all__ = [
    "FITTED_LINE_CONFIG",
    "FlowParserLimits",
    "FlowFieldProcessor",
    "LEAKAGE_DETECTION_CONFIG",
    "LEAKAGE_VISUALIZATION_CONFIG",
    "MAX_DATA_FILE_BYTES",
    "MAX_DATA_FILES",
    "MAX_MESH_FACES",
    "MAX_MESH_POINTS",
    "SHOCK_DETECTION_CONFIG",
    "SHOCK_VISUALIZATION_CONFIG",
    "add_scalar_meshes",
    "repeat_rotated_mesh",
]
