"""原生模型只能用用户明确指令覆盖工程工具的运行默认值。"""

import re
import unicodedata

from pydantic import Field

from engine_agent.orchestration.parsing.common import CHINESE_DIGITS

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


def _instruction_history(request):
    return request.get("user_parameter_instructions") or [
        request.get("parameter_input", request.get("user_input", ""))
    ]


def user_parameter_instructions(request, *, replay_call=None):
    return [
        entry if isinstance(entry, str) else entry["text"]
        for entry in _instruction_history(request)
        if isinstance(entry, str) or entry["call"] != replay_call
    ]


_COMPONENTS = {
    "performance": r"总体|整机|overall|performance",
    "compressor": r"压气机|compressor",
    "turbine": r"涡轮|turbine",
    "combustion": r"燃烧室|combustor|combustion|fluent",
}
_PART = "|".join(_COMPONENTS.values())
_CN_DIGITS = "零一二两三四五六七八九十百千万"
_INTEGER = rf"(?<![\d.\-负点{_CN_DIGITS}])(?:\d+|[{_CN_DIGITS}]+)(?![\d.点{_CN_DIGITS}])"
_ASSIGN = r"\s*(?:设置为|设为|改为|调整为|为|是|[:=])?\s*"
_RETAIN = r"(?:保留(?:排名)?(?:前)?|排名前|top(?:\s*k)?)"
# 只识别带字段名、数量词或单位的工程控制量。编号、性能指标不属于运行参数。
_FIELD_PHRASES = {
    "count": (
        rf"(?:生成|选取|选出|选|共)\s*({_INTEGER})\s*(?:个|组|套)",
        rf"(?:候选数(?:量)?|方案数(?:量)?){_ASSIGN}({_INTEGER})",
        rf"({_INTEGER})\s*(?:个|组|套)?\s*(?:{_PART})?\s*(?:候选|方案)",
        rf"({_INTEGER})\s+(?:(?:{_PART})\s+)?(?:candidates|designs|schemes)\b",
    ),
    "top_k": (rf"{_RETAIN}{_ASSIGN}({_INTEGER})",),
    "batch_size": (rf"(?:生成批量|批量|batch size){_ASSIGN}({_INTEGER})",),
    "steps": (rf"(?:采样(?:步数)?|sampling steps){_ASSIGN}({_INTEGER})",),
    "seed": (rf"(?:随机种子|种子|\bseed){_ASSIGN}({_INTEGER})",),
    "cores": (rf"({_INTEGER})\s*(?:个?核|cores?\b)", rf"(?:核数|cores\b){_ASSIGN}({_INTEGER})"),
    "iterations": (
        rf"({_INTEGER})\s*(?:次|轮)?\s*(?:迭代|iterations?\b)",
        rf"(?:迭代(?:次数|上限)?|iterations\b){_ASSIGN}({_INTEGER})",
    ),
}
_FIELD_HINTS = {
    "count": r"生成|保留|选取|选出|候选数|方案数|generate|retain",
    "top_k": r"保留|排名|top",
    "batch_size": r"批量|batch",
    "steps": r"采样|sampl",
    "seed": r"种子|seed",
    "cores": r"核|cores?",
    "iterations": r"迭代|iterations?",
}
_FIELD_GROUP = {
    "candidate_count": "count",
    "partition": "cores",
    "sampling_steps": "steps",
    "timesteps": "steps",
    "random_seed": "seed",
    "maximum_iterations": "iterations",
    "max_iterations": "iterations",
}


def _integer(token):
    if token.isdecimal():
        return int(token)
    total = section = digit = 0
    for char in token:
        if char in CHINESE_DIGITS:
            digit = digit * 10 + CHINESE_DIGITS[char]
        elif char == "万":
            total += (section + digit) * 10000
            section = digit = 0
        else:
            section += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            digit = 0
    return total + section + digit


def _component_clauses(text):
    """后续短语沿用本句话的部件；“总体方案5”只是引用，不限制后续部件。"""
    scope = set()
    for clause in re.split(
        r"[,，;；。!！?\n]|然后|随后|并(?=再?生成|保留|完成)|(?<=[个步核])(?:、|和|并|再)(?=压气机|涡轮|燃烧室)",
        text,
    ):
        subject = re.sub(r"(?:根据|采用|使用|用|按)?总体方案\s*(?:编号|号|#)?\s*\d+", "", clause)
        named = {key for key, names in _COMPONENTS.items() if re.search(names, subject, re.I)}
        if named:
            scope = named
        yield scope, clause


def _field_values(clause, field, group, component):
    result = set()
    phrases = _FIELD_PHRASES[group]
    if component != "performance" and group == "count":
        phrases += _FIELD_PHRASES["top_k"]
    expressions = (rf"(?<![a-z0-9_]){field}\s*[:=]\s*({_INTEGER})", *phrases)
    for expression in expressions:
        for match in re.finditer(expression, clause, re.I):
            prefix = clause[: match.start(1)]
            if re.search(r"第\s*$", prefix):
                continue
            if (
                component == "performance"
                and field == "candidate_count"
                and re.search(_RETAIN + _ASSIGN + "$", prefix, re.I)
            ):
                continue
            result.add(_integer(match[1]))
    return result


def _read_field(instructions, component, field, group, quote):
    for instruction in reversed(instructions):
        found = set()
        default_requested = False
        ambiguous = False
        for scope, clause in _component_clauses(instruction):
            shared = re.search(r"均|各|都|全部|\beach\b|\bboth\b", clause, re.I)
            if scope and component not in scope and not (shared and scope == {"performance"}):
                continue
            if group in {"iterations", "cores"} and re.search(r"优化|optimization", clause, re.I):
                continue
            if re.search(r"已有|之前|上次|previous(?:ly)?|already", clause, re.I):
                continue
            if re.search(r"按配置|用配置|用默认|使用默认|use defaults?", clause, re.I):
                named_fields = {
                    key for key, hint in _FIELD_HINTS.items() if re.search(hint, clause, re.I)
                }
                default_requested |= not named_fields or group in named_fields
            if f"{field}=default" in clause:
                default_requested = True
            numbers = _field_values(clause, field, group, component)
            if numbers:
                found.update(numbers)
                ambiguous |= bool(
                    re.search(r"或|\d\s*[-~至到]\s*\d|\bor\b|~|～|不超过|至多|至少", clause, re.I)
                    or (
                        len(scope) > 1
                        and not re.search(r"均|各|都|\beach\b|\bboth\b", instruction, re.I)
                    )
                    or re.search(r"不要|不用|无需|别用|而非|\bnot\b", clause, re.I)
                )
            elif quote and quote in clause and re.search(_FIELD_HINTS[group], quote, re.I):
                ambiguous |= bool(re.search(_INTEGER, quote))
        if found or ambiguous:
            return found, ambiguous or len(found) > 1
        if default_requested:
            return set(), False
    return set(), False


def _answer_value(reply, component, field, group):
    answer = unicodedata.normalize("NFKC", str(reply)).strip()
    if answer.casefold() in {"按配置", "默认", "default"}:
        return "default"
    if re.fullmatch(_INTEGER, answer):
        return _integer(answer)
    resolved, unclear = _read_field([answer], component, field, group, None)
    return resolved.pop() if len(resolved) == 1 and not unclear else None


def remember_parameter_reply(request, question, reply):
    history = list(_instruction_history(request))
    if question["kind"] == "question":
        history.append(reply)
    elif question["kind"] == "parameter_question":
        component, name = question["component"], question["field"]
        value = _answer_value(reply, component, name, question["group"])
        if value is not None:
            # 当前工具按 LangGraph 原序重放 interrupt；后续工具可继承已澄清的值。
            history.append({"call": question["call"], "text": f"{component} {name}={value}"})
    request["user_parameter_instructions"] = history


def apply_user_parameters(component, tool_name, payload, sources, request, clarify, call_id):
    fields = USER_PARAMETER_FIELDS.get(tool_name, ())
    values = {key: value for key, value in payload.items() if key not in fields}
    instructions = [
        unicodedata.normalize("NFKC", text)
        for text in user_parameter_instructions(request, replay_call=call_id)
    ]
    for name in fields:
        group = (
            "count"
            if (name == "top_k" and component == "compressor")
            else _FIELD_GROUP.get(name, name)
        )
        found, ambiguous = _read_field(instructions, component, name, group, sources.get(name))
        if ambiguous:
            answer = None
            while answer is None:
                reply = clarify(
                    {
                        "kind": "parameter_question",
                        "component": component,
                        "field": name,
                        "group": group,
                        "call": call_id,
                        "question": f"请明确 {component} 的 {name}，回复一个整数，或回复“按配置”。",
                    }
                )
                answer = _answer_value(reply, component, name, group)
            if answer != "default":
                values[name] = answer
        elif found:
            values[name] = found.pop()
    return values
