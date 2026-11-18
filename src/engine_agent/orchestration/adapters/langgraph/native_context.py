"""原生 Agent 的模型输入投影；不改写工程事实、会话历史或 checkpoint。"""

from __future__ import annotations

import json
import math
from copy import deepcopy

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

_BULK_FIELDS = frozenset(
    {
        "params_22d",
        "params_66d",
        "design_params",
        "population",
        "evaluation_records",
        "history",
        "mesh",
        "vertices",
        "faces",
    }
)
_CANDIDATE_FIELDS = frozenset({"candidates", "ranked_candidates", "designs"})
_REFERENCE_FIELDS = frozenset(
    {"input_refs", "active_design_ref", "design_ref", "source_design_ref"}
)
_CANDIDATE_EXACT_FIELDS = frozenset({"target", "targets", "performance", "predicted_performance"})
_CANDIDATE_DERIVED_FIELDS = frozenset({"component_interfaces"})
_BRIDGE_FIELDS = frozenset({
    "bridge_version", "compressor", "turbine", "combustion",
    "component_simulation_boundaries", "component_simulation_controls",
    "component_simulation_boundary_sources",
})
REPORT_REMINDER = "engine_agent_report_reminder"


def compact_target_bridge(value):
    """保留正式目标和求解边界，去掉易与其混淆的原始站位及重复派生数据。"""
    if not isinstance(value, dict):
        return value
    return {key: deepcopy(item) for key, item in value.items() if key in _BRIDGE_FIELDS}


def compact_data(value):
    """保留精确标量、来源及指标，大数组由已有方案/产物引用在程序边界解析。"""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in _BULK_FIELDS or key.startswith("_"):
                continue
            if key in _REFERENCE_FIELDS:
                result[key] = deepcopy(item)
            elif key == "target_bridge":
                result[key] = compact_target_bridge(item)
            elif key == "best_design" and isinstance(item, dict):
                result[key] = compact_candidate(item)
            elif key in _CANDIDATE_FIELDS and isinstance(item, (list, tuple)):
                # 候选索引是模型比较、选型的依据；保留全部候选的指标与身份，
                # 仅移除其参数向量，不按普通大数组折叠为条数。
                result[key] = [
                    compact_candidate(candidate)
                    for candidate in item
                    if isinstance(candidate, dict)
                ]
            else:
                result[key] = compact_data(item)
        return result
    if isinstance(value, (list, tuple)):
        if len(value) > 8:
            return {"item_count": len(value), "detail": "完整数据保存在对应方案或产物中"}
        return [compact_data(item) for item in value]
    if isinstance(value, str) and len(value) > 2000:
        return value[:2000] + "…（完整内容见对应产物）"
    return value


def compact_candidate(candidate):
    """候选保留选型指标及精确引用；派生边界由工程层按引用读取。"""
    return {
        key: (
            compact_target_bridge(value)
            if key == "target_bridge"
            else deepcopy(value)
            if key in _CANDIDATE_EXACT_FIELDS or key in _REFERENCE_FIELDS
            else compact_data(value)
        )
        for key, value in candidate.items()
        if key not in _BULK_FIELDS
        and key not in _CANDIDATE_DERIVED_FIELDS
        and not key.startswith("_")
    }


def compact_fact(fact):
    return {
        key: compact_data(fact[key])
        for key in (
            "component",
            "tool",
            "status",
            "message",
            "request_id",
            "fact_id",
            "data",
            "artifacts",
        )
        if key in fact
    }


def compact_workspaces(workspaces):
    return {
        component: {
            "active_design_ref": workspace.get("active_design_ref"),
            "selected_scheme_indices": workspace.get("selected_scheme_indices", []),
            "tool_results": {
                name: compact_fact(fact)
                for name, fact in (workspace.get("tool_results") or {}).items()
            },
        }
        for component, workspace in workspaces.items()
    }


RECENT_TERMINAL_TASKS = 8


def compact_tasks(tasks):
    # 仓库按创建时间倒序返回；保留全部活动任务及最近八条终态通知。
    selected = []
    terminal_count = 0
    for task in tasks:
        if "older_terminal_task_count" in task:
            terminal_count += task["older_terminal_task_count"]
            continue
        if task.get("status") not in {"queued", "running", "waiting", "stopping"}:
            terminal_count += 1
            if terminal_count > RECENT_TERMINAL_TASKS:
                continue
        selected.append(
            {
                key: compact_data(task[key])
                for key in ("task_id", "goal", "status", "message", "event")
                if key in task
            }
        )
    if terminal_count > RECENT_TERMINAL_TASKS:
        selected.append({"older_terminal_task_count": terminal_count - RECENT_TERMINAL_TASKS})
    return selected


def _model_message(message):
    if not isinstance(message, ToolMessage) or not isinstance(message.content, str):
        return message
    try:
        value = json.loads(message.content)
    except (ValueError, TypeError):
        return message
    if not isinstance(value, dict):
        return message
    if "tool_fact" in value:
        value["tool_fact"] = compact_fact(value["tool_fact"])
    if "facts" in value:
        value["facts"] = [compact_fact(fact) for fact in value["facts"]]
    return message.model_copy(
        update={"content": json.dumps(value, ensure_ascii=False, default=str)}
    )


def estimate_tokens(value):
    """保守计入 CJK 与工具 Schema；不采用中文四字符一 token 的低估。"""
    text = json.dumps(value, ensure_ascii=False, default=str)
    non_ascii = sum(ord(char) > 127 for char in text)
    return non_ascii + math.ceil((len(text) - non_ascii) / 3)


class NativeContextBudget(AgentMiddleware):
    def __init__(self, window_tokens):
        self.window_tokens = int(window_tokens)

    def wrap_model_call(self, request, handler):
        return handler(self._budgeted(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._budgeted(request))

    def _budgeted(self, request):
        messages = [_model_message(message) for message in request.messages]
        tools = [convert_to_openai_tool(tool) for tool in request.tools]
        schema = getattr(request.response_format, "schema", None)
        response_schema = (
            schema.model_json_schema()
            if hasattr(schema, "model_json_schema")
            else str(schema or "")
        )
        fixed = estimate_tokens(
            {
                "system": request.system_message.content if request.system_message else "",
                "tools": tools,
                "response_schema": response_schema,
            }
        )
        reserve = min(2048, self.window_tokens // 5)
        budget = self.window_tokens - fixed - reserve
        # 以用户请求为边界丢弃完整旧轮次，当前请求及工具调用/回复始终成组保留。
        starts = [
            index
            for index, message in enumerate(messages)
            if isinstance(message, HumanMessage)
            and not message.additional_kwargs.get(REPORT_REMINDER)
        ]
        while len(starts) > 1 and self._size(messages) > budget:
            messages = messages[starts[1] :]
            starts = [index - starts[1] for index in starts[1:]]
        if self._size(messages) > budget:
            raise ValueError(
                "当前请求、约束及工具上下文超过配置的上下文预算，请缩小任务范围或提高有效窗口配置"
            )
        return request.override(messages=messages)

    @staticmethod
    def _size(messages):
        return estimate_tokens([message.model_dump() for message in messages])
