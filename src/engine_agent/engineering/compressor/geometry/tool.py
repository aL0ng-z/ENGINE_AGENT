"""压气机几何 ToolSpec。"""

from __future__ import annotations

from engine_agent.tooling.contracts import ToolSpec

from ..tool_support import tool_spec_from_function
from .stage import preprocess_geometry


def geometry_preprocessing_tool(design_csv_path: str, output_folder: str = "") -> dict:
    """
    叶片几何前处理工具

    **修改说明**：
    - 封装geometry_generate模块的前处理功能
    - 将22维设计参数转换为CAD系统可用的几何数据

    **为什么需要这个工具**：
    - 完整的设计流程：设计参数 → 几何文件 → CAD建模 → CFD分析
    - 这是从参数到实际几何的桥梁
    - 原模块功能完整，仅需要工具化接口

    参数说明：
    - design_csv_path: blade_design生成的CSV文件路径
    - output_folder: 兼容旧调用的任务目录提示；实际输出遵循项目的版本化目录规范

    返回值：
    包含生成的几何文件路径列表
    """
    return preprocess_geometry(design_csv_path, output_folder)


def build_tool_spec(runtime) -> ToolSpec:
    return tool_spec_from_function(runtime, geometry_preprocessing_tool, capability="geometry")


__all__ = ["build_tool_spec", "geometry_preprocessing_tool"]
