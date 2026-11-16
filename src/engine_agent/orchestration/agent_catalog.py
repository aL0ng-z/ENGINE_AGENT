"""四角色、六专业的执行权限与提示词共用定义。"""

from dataclasses import dataclass

SPECIALTIES = {
    "design": "设计：根据目标生成候选；燃烧室仅支持库选型。",
    "geometry": "几何：从已有参数或指定文件生成、导入几何，保持输入数值。",
    "evaluation": "评估：调用现有数值模型，不能自行估算工程指标。",
    "optimization": "优化：调用现有优化算法；不能虚构尚未实现的算法。",
    "simulation": "仿真：网格、求解、结构、特性及运行查询，遵守执行授权。",
    "visualization": "可视化：仅消费已有几何或结果，不生成设计、不启动求解。",
}
ROLES = {"chief": "总师", "compressor": "压气机", "combustion": "燃烧室", "turbine": "涡轮"}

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


@dataclass(frozen=True)
class AgentDefinition:
    identity: str
    role: str
    specialty: str | None
    tools: tuple[tuple[str, str], ...] = ()
    delegates: tuple[str, ...] = ()

    @property
    def description(self):
        domain = "总体性能（performance，非压气机/燃烧室/涡轮部件）" if self.role == "chief" else ROLES[self.role]
        if self.role == "chief" and self.specialty == "simulation":
            return domain + "仿真：依据已有总体候选，在指定高度、马赫数和转速下进行0D非设计点弱耦合计算。"
        if self.specialty:
            return domain + SPECIALTIES[self.specialty]
        if self.role == "chief":
            return "总师：用户唯一入口；压气机必须委派compressor，燃烧室委派combustion，涡轮委派turbine；自己的专家仅处理总体性能performance。"
        return domain + "：管理本部件六类专家；读取工具事实后决定下一步；跨部件依赖返回总师。"


def build_agent_catalog(registry):
    unknown = set(registry.tools) - TOOL_OWNERS.keys()
    if unknown:
        raise ValueError(f"正式工具尚未指定专家：{sorted(unknown)}")
    definitions = {}
    for role in ROLES:
        component = "performance" if role == "chief" else role
        delegates = []
        for specialty in SPECIALTIES:
            identity = f"{role}.{specialty}"
            tools = tuple(k for k in registry.tools if k[0] == component and TOOL_OWNERS[k] == specialty)
            definitions[identity] = AgentDefinition(identity, role, specialty, tools)
            if tools:
                delegates.append(identity)
        if role == "chief":
            delegates += ["compressor", "combustion", "turbine"]
        definitions[role] = AgentDefinition(role, role, None, delegates=tuple(delegates))
    return definitions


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
