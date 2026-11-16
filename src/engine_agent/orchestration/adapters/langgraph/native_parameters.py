"""原生模型只能用用户明确指令覆盖工程工具的运行默认值。"""

from pydantic import Field

_DESIGN_FIELDS = ("candidate_count", "batch_size", "sampling_steps", "seed")
_CFX_FIELDS = ("cores", "maximum_iterations")
_FLUENT_FIELDS = ("cores", "iterations")
USER_PARAMETER_FIELDS = {
    "overall_design_tool": (*_DESIGN_FIELDS, "top_k"),
    "blade_design_tool": ("top_k", "batch_size", "timesteps", "random_seed"),
    "turbine_design_tool": _DESIGN_FIELDS,
    "combustion_design_tool": ("candidate_count", "seed"),
    "cfd_simulation_tool": ("partition", "max_iterations"),
    "compressor_preflight_tool": ("partition", "max_iterations"),
    "turbine_simulation_tool": _CFX_FIELDS,
    "turbine_characteristic_line_tool": _CFX_FIELDS,
    "combustion_simulation_tool": _FLUENT_FIELDS,
    "combustion_preflight_tool": _FLUENT_FIELDS,
}

PARAMETER_POLICY = (
    "候选数量、生成批量、采样步数及求解核数/迭代数由程序读取当前配置默认值。"
    "随机种子默认由每次生成自动选取，未指定时省略种子字段。"
    "只有用户明确要求覆盖本部件的对应参数时才传值，并在user_parameter_sources中按字段名"
    "引用包含参数要求的用户原话；未指定的字段必须省略，不抄工具schema默认值，不自行决定。"
    "总体候选数量、方案编号、历史结果数量、其他部件的数量或模型改写的工程任务都不是覆盖依据。"
    "继承总体方案仅继承设计指标及工况，不自动继承生成数量或求解控制默认值。"
)


def parameter_sources_field():
    return (
        dict[str, str],
        Field(
            default_factory=dict,
            description=(
                "仅对用户明确要求覆盖的运行参数填写：字段名 -> 包含该参数要求的用户原文片段。"
                "依据必须来自user_parameter_instructions，不得引用工程任务改写、历史方案或工具结果；"
                "用户未指定时省略参数及此项，由程序使用当前配置。"
            ),
        ),
    )


def user_parameter_instructions(request):
    return request.get("user_parameter_instructions") or [
        request.get("parameter_input", request.get("user_input", ""))
    ]


def apply_user_parameters(tool_name, payload, sources, request):
    """仅保留有用户原文依据的模型运行参数覆盖。

    参数含义及部件范围仍由原生Agent理解；这里只校验引用确实来自用户，
    不把模型改写任务或上游事实当成用户指令，也不在编排层复制Settings默认值。
    """
    values = dict(payload)
    instructions = user_parameter_instructions(request)
    for name in USER_PARAMETER_FIELDS.get(tool_name, ()):
        quote = (sources.get(name) or "").strip()
        if not quote or not any(quote in text for text in instructions):
            values.pop(name, None)
    return values
