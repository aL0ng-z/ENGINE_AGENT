"""正式工程工具的专业归属与求解授权策略。"""

# 逐工具指定权限，不能仅凭 capability 标签将复合工具交给展示专家。
TOOL_OWNERS = {
    ("compressor", "blade_design_tool"): "design",
    ("compressor", "blade_performance_evaluation_tool"): "evaluation",
    ("compressor", "blade_optimization_tool"): "optimization",
    ("compressor", "geometry_preprocessing_tool"): "geometry",
    ("compressor", "compressor_geometry_tool"): "geometry",
    ("compressor", "compressor_geometry_import_tool"): "geometry",
    ("compressor", "blade_visualization_tool"): "visualization",
    ("compressor", "compressor_b2b_tool"): "visualization",
    ("compressor", "cfd_simulation_tool"): "simulation",
    ("compressor", "cfd_solve_stop_tool"): "simulation",
    ("compressor", "cfd_status_check_tool"): "simulation",
    ("compressor", "characteristic_line_tool"): "simulation",
    ("compressor", "structural_simulation_tool"): "simulation",
    ("compressor", "structural_status_check_tool"): "simulation",
    ("compressor", "compressor_preflight_tool"): "simulation",
    ("turbine", "turbine_design_tool"): "design",
    ("turbine", "turbine_performance_evaluation_tool"): "evaluation",
    ("turbine", "turbine_optimization_tool"): "optimization",
    ("turbine", "turbine_geometry_tool"): "geometry",
    ("turbine", "turbine_visualization_tool"): "visualization",
    ("turbine", "turbine_b2b_tool"): "visualization",
    ("turbine", "turbine_simulation_tool"): "simulation",
    ("turbine", "turbine_characteristic_line_tool"): "simulation",
    ("turbine", "turbine_solve_stop_tool"): "simulation",
    ("turbine", "turbine_status_check_tool"): "simulation",
    ("turbine", "turbine_structural_simulation_tool"): "simulation",
    ("turbine", "turbine_structural_status_check_tool"): "simulation",
    ("combustion", "combustion_design_tool"): "design",
    ("combustion", "combustion_geometry_tool"): "geometry",
    ("combustion", "combustion_visualization_tool"): "visualization",
    ("combustion", "combustion_simulation_tool"): "simulation",
    ("combustion", "combustion_solve_stop_tool"): "simulation",
    ("combustion", "combustion_status_check_tool"): "simulation",
    ("combustion", "combustion_preflight_tool"): "simulation",
    ("performance", "overall_design_tool"): "design",
    ("performance", "overall_visualization_tool"): "visualization",
    ("performance", "overall_weak_coupling_tool"): "simulation",
    ("performance", "overall_pipeline_summary_tool"): "visualization",
}


def starts_solver(component, name, payload):
    if name in {"characteristic_line_tool", "turbine_characteristic_line_tool"}:
        return not payload.get("reference_map_only", False)
    if name == "cfd_simulation_tool":
        # 旧复合 CFD 入口可能自动补前置求解，所有分支按可启动求解处理。
        return True
    return (component, name) in {
        ("compressor", "structural_simulation_tool"),
        ("turbine", "turbine_simulation_tool"),
        ("turbine", "turbine_structural_simulation_tool"),
        ("combustion", "combustion_simulation_tool"),
    }
