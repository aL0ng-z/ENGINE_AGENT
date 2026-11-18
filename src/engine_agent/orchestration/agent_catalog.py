"""四角色、六专业的执行权限与提示词共用定义。"""

from dataclasses import dataclass

from engine_agent.tooling.engineering_catalog import TOOL_OWNERS, starts_solver

SPECIALTIES = {
    "design": "设计：根据目标生成候选；燃烧室仅支持库选型。",
    "geometry": "几何：从已有参数或指定文件生成、导入几何，保持输入数值。",
    "evaluation": "评估：调用现有数值模型，不能自行估算工程指标。",
    "optimization": "优化：调用现有优化算法；不能虚构尚未实现的算法。",
    "simulation": "仿真：网格、求解、结构、特性及运行查询，遵守执行授权。",
    "visualization": "可视化：仅消费已有几何或结果，不生成设计、不启动求解。",
}
ROLES = {"chief": "总师", "compressor": "压气机", "combustion": "燃烧室", "turbine": "涡轮"}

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
    owners = {
        key: getattr(spec, "specialty", TOOL_OWNERS.get(key))
        for key, spec in registry.tools.items()
    }
    unknown = {key for key, specialty in owners.items() if specialty not in SPECIALTIES}
    if unknown:
        raise ValueError(f"正式工具尚未指定专家：{sorted(unknown)}")
    definitions = {}
    for role in ROLES:
        component = "performance" if role == "chief" else role
        delegates = []
        for specialty in SPECIALTIES:
            identity = f"{role}.{specialty}"
            tools = tuple(k for k in registry.tools if k[0] == component and owners[k] == specialty)
            definitions[identity] = AgentDefinition(identity, role, specialty, tools)
            if tools:
                delegates.append(identity)
        if role == "chief":
            delegates += ["compressor", "combustion", "turbine"]
        definitions[role] = AgentDefinition(role, role, None, delegates=tuple(delegates))
    return definitions
