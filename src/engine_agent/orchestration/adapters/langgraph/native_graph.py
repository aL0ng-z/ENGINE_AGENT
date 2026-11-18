"""官方 Agent 子图执行四角色层级；SQLite 是唯一的图恢复位置。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Annotated, Any, Literal, TypedDict
from uuid import uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import after_model
from langchain.agents.structured_output import ToolStrategy
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import InjectedToolCallId, StructuredTool
from langchain.tools import ToolRuntime
import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from engine_agent.application.ports.workflow_runner import WorkflowDetached
from engine_agent.platform.async_loop import AsyncLoop
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.config import get_config, get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field, create_model

from .native_context import (
    NativeContextBudget,
    REPORT_REMINDER,
    compact_fact,
    compact_tasks,
    compact_workspaces,
)
from .native_parameters import (
    PARAMETER_POLICY,
    USER_PARAMETER_FIELDS,
    apply_user_parameters,
    parameter_sources_field,
    remember_parameter_reply,
    user_parameter_instructions,
)

from engine_agent.core.immutable import thaw
from engine_agent.tooling.adapters.agent_execution import current_tool_execution
from engine_agent.tooling.contracts import ExecutionCancelled
from engine_agent.orchestration.agent_catalog import (
    ROLES,
    SPECIALTIES,
    build_agent_catalog,
    starts_solver,
)


class Handoff(BaseModel):
    goal: str = Field(description="本次委派的具体目标")
    constraints: list[str] = Field(default_factory=list, description="包括禁止求解等用户约束")
    input_refs: dict[str, Any] = Field(
        default_factory=dict, description="原样传递已有方案/版本/产物和工具数据，不重新计算数值"
    )
    expected_output: str = ""
    allow_solver: bool = Field(
        default=False, description="仅用户明确请求求解时为true；展示、已有结果、禁止求解始终为false"
    )


class HandoffResult(BaseModel):
    """完成委派后必须调用的最终报告；无需再次执行已完成的工程工具。"""

    status: Literal["completed", "needs_input", "needs_support", "failed"]
    summary: str
    missing: list[str] = Field(default_factory=list)


class Question(BaseModel):
    question: str


class BackgroundTaskRequest(BaseModel):
    goal: str = Field(description="完整工程任务；仅保留用户明确约束。继承总体候选时传来源引用，不将原始总体目标改写为部件硬约束")
    input_refs: dict[str, Any] = Field(
        default_factory=dict,
        description="仅绑定用户明确指定的设计/方案/版本、Run、Artifact或参数；未指定对象时留空，执行时使用最新结果",
    )


class BackgroundTaskReference(BaseModel):
    task_id: str = Field(description="任务列表中实际存在的 task_id")


class TurnResult(BaseModel):
    """总师对本次逻辑请求的最终结论，不把中间重试当成最终失败。"""

    status: Literal["completed", "partial", "failed"]
    summary: str = Field(description="面向用户的 Markdown 答复：简短结论、分节与列表，多方案指标用表格；使用真实换行")
    issues: list[str] = Field(default_factory=list)
    technical_details_requested: bool = Field(
        default=False, description="仅用户本轮明确索取任务/运行编号、路径等技术信息时为true"
    )


class NativeWorkflowError(RuntimeError):
    def __init__(self, cause, recovery_state):
        super().__init__(str(cause))
        self.cause = cause
        self.recovery_state = recovery_state


class NativeWorkflowCancelled(ExecutionCancelled):
    def __init__(self, recovery_state):
        super().__init__("已取消任务的后续步骤。")
        self.recovery_state = recovery_state


_REPORT_FORMAT = (
    "答复使用清晰的Markdown：先用一两句说明结论，再按需要用三级标题、短段落和列表展开。"
    "比较多个方案时用表格列出共同指标与单位，不把每个方案的全部指标堆在长段落里。"
    "面向用户的常规工程指标带单位，通常保留约5位有效数字，去掉多余尾零，如推力约413.11 N。"
    "微小残差或偏差用科学计数法。展示舍入后数值相同的候选，用原始差值说明差异。"
    "常规指标用普通文本；用户指定精度、索要原值或需要核对公差时，用行内代码给出所需位数。"
    "委派参数、求解确认、排序和验收使用完整原值。"
    "关键结论适度加粗。面向用户的最终答复默认不展示内部任务/Run/Artifact/candidate编号、运行目录、"
    "参数契约名和原始文件路径；用总体方案1、压气机方案2等名称及有含义的下载链接。"
    "只有用户本轮明确索取技术信息时，最终报告technical_details_requested才为true并提供对应引用。"
    "内部工具调用和专业交接仍保留完整精确引用。任务提交成功只需一句确认，不展开报告或重复参数。"
    "使用真实换行及空行，不输出字面量\\n，不用【标题】代替Markdown标题。简单问答无需强行分节。"
)

_OVERALL_INHERITANCE = (
    "总体设计的输入目标与候选计算结果必须区分：按总体候选派生部件设计时，"
    "设计指标及边界来自选中候选的target_bridge，不得把原始总体目标再次当作部件固定指标。"
    "不得自行添加‘跨部件一致性约束’或‘必须沿用原始流量’等用户未提出的约束。"
    "继承时传overall_run_id与candidate_id并省略继承字段；设计工具以该候选的计算指标为准。"
    "用户另设部件目标时作为独立部件设计，不同时绑定总体候选并声称完整继承。"
)


@after_model(can_jump_to=["model"])
def sequential_calls(state, runtime):
    """供应商忽略 parallel_tool_calls 时由官方 Agent 回到模型重新选择。

    不执行批量调用，也不拆成项目自建任务队列；一次工程副作用对应一个
    原生工具节点，保证后续确认中断不会重放同节点内先前完成的调用。
    """
    calls = getattr(state["messages"][-1], "tool_calls", [])
    if len(calls) > 1:
        return {
            "messages": [
                ToolMessage(
                    content="本次调用未执行：系统按顺序处理任务。请只选择一个工具调用，等待它的反馈后再决定下一步。",
                    tool_call_id=call["id"],
                    status="error",
                )
                for call in calls
            ],
            "jump_to": "model",
        }


def _report_fallback(state, *, handoff):
    reminders = 0
    for message in reversed(state["messages"]):
        if isinstance(message, HumanMessage):
            if message.additional_kwargs.get(REPORT_REMINDER):
                reminders += 1
            else:
                break
        elif isinstance(message, ToolMessage):
            break
    if reminders < 2:
        return None
    summary = "模型未能按约定报告结果，已停止重试；已完成的工程结果仍保留。"
    request_id = get_config().get("configurable", {}).get("engineering_request_id")
    successful = request_id is not None and any(
        fact.get("request_id") == request_id and fact.get("status") in {"success", "partial"}
        for fact in _facts(state["messages"])
    )
    result = (
        HandoffResult(status="failed", summary=summary, missing=["缺少结构化交接报告"])
        if handoff
        else TurnResult(
            status="partial" if successful else "failed",
            summary=summary,
            issues=["缺少结构化最终报告"],
        )
    )
    return {"structured_response": result, "jump_to": "end"}


@after_model(can_jump_to=["model", "end"])
def require_handoff_result(state, runtime):
    """思考模式不能强制 tool_choice，使用官方节点补齐结构化交接。"""
    if not state.get("structured_response") and not getattr(
        state["messages"][-1], "tool_calls", []
    ):
        fallback = _report_fallback(state, handoff=True)
        if fallback is not None:
            return fallback
        return {
            "messages": [
                HumanMessage(
                    additional_kwargs={REPORT_REMINDER: True},
                    content=(
                        "请调用 HandoffResult 工具报告本次委派结果，填写 status、summary 和 missing。"
                        "已有工程结果仍然有效，不要重新执行已经完成的工程工具。"
                    ),
                )
            ],
            "jump_to": "model",
        }


@after_model(can_jump_to=["model", "end"])
def require_turn_result(state, runtime):
    if not state.get("structured_response") and not getattr(
        state["messages"][-1], "tool_calls", []
    ):
        fallback = _report_fallback(state, handoff=False)
        if fallback is not None:
            return fallback
        return {
            "messages": [
                HumanMessage(
                    additional_kwargs={REPORT_REMINDER: True},
                    content=(
                        "请调用 TurnResult 报告本次请求最终状态、完整答复 summary 和未解决的 issues。"
                        "全部完成为 completed，部分完成为 partial，全部失败为 failed。"
                        "成功重试已经解决的错误不算未解决问题；不要重跑已完成工具。"
                        "仍需用户回答时先调用 ask_user。"
                    ),
                )
            ],
            "jump_to": "model",
        }


def _replace_request(_previous, current):
    return current


class GraphState(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    request: Annotated[dict, _replace_request]
    facts: list[dict]
    answer: str
    outcome: dict


def _json(value):
    return json.dumps(thaw(value), ensure_ascii=False, default=str)


def _facts(messages):
    facts = []
    for message in messages:
        if isinstance(message, ToolMessage) and isinstance(message.content, str):
            try:
                value = json.loads(message.content)
            except (ValueError, TypeError):
                continue
            if isinstance(value, dict):
                if "tool_fact" in value:
                    facts.append(value["tool_fact"])
                facts.extend(value.get("facts", []))
    return facts


def _merge_facts(*groups):
    facts = {}
    for group in groups:
        for fact in group:
            key = (fact.get("request_id"), fact.get("fact_id"))
            if key[1] is None:
                key = ("legacy", len(facts))
            facts[key] = fact
    return list(facts.values())


def _exact_parameters(text):
    """只解析显式参数赋值语法，不据文本判断意图或部件。"""
    from engine_agent.core.blade import BLADE_22D_PARAM_NAMES

    values = {}
    number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
    for name in BLADE_22D_PARAM_NAMES:
        matches = re.findall(
            r"(?<![\w])" + re.escape(name) + r"[\"']?\s*[:=：]\s*(" + number + r")", text
        )
        if len(matches) == 1:
            values[name] = float(matches[0])
    if len(values) == len(BLADE_22D_PARAM_NAMES):
        return [values[name] for name in BLADE_22D_PARAM_NAMES]
    # 也支持明确标注的 JSON 参数向量；未标注数字不猜测含义。
    match = re.search(r"params_22d[\"']?\s*[:=：]\s*(\[[^\]]+\])", text)
    if match:
        try:
            values = json.loads(match[1])
            if len(values) == 22 and all(type(v) in (int, float) for v in values):
                return values
        except (ValueError, TypeError):
            pass
    return None


class NativeAgentWorkflow:
    native_checkpointing = True

    def __init__(self, *, settings, checkpoint_path, model_factory=None, loop_runner=None):
        self.settings = settings
        path = Path(checkpoint_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.loop_runner = loop_runner or AsyncLoop()
        self._owns_loop = loop_runner is None

        async def initialize():
            self.connection = await aiosqlite.connect(str(path))
            self.checkpointer = AsyncSqliteSaver(
                self.connection,
                serde=JsonPlusSerializer(
                    allowed_msgpack_modules=[
                        (HandoffResult.__module__, HandoffResult.__name__),
                        (TurnResult.__module__, TurnResult.__name__),
                    ]
                ),
            )
            await self.checkpointer.setup()

        self.loop_runner.run(initialize())
        self.model_factory = model_factory
        self._active = {}
        self._lock = threading.RLock()
        self._closing = False

    def close(self):
        with self._lock:
            if self.connection is None:
                return
            connection = self.connection
            self.connection = None
        self.loop_runner.run(connection.close())
        if self._owns_loop:
            self.loop_runner.close()

    def request_shutdown(self):
        """取消活动工程图，保留不在执行中的等待checkpoint。"""
        with self._lock:
            self._closing = True
            for token in self._active.values():
                token.cancel()

    def cancel_active(self, thread_id):
        with self._lock:
            token = self._active.get(thread_id)
            if token is None:
                return False
            token.cancel()
        return True

    def discard_checkpoint(self, thread_id):
        with self._lock:
            try:
                self.checkpointer.delete_thread(thread_id)
            except sqlite3.Error as exc:
                print(f"[NativeGraph] 停止后的图清理失败: {type(exc).__name__}")
                return False
        return True

    def cancel(self, session_id):
        with self._lock:
            return self.cancel_active(session_id) or self.discard_checkpoint(session_id)

    def _model(self, identity, mode):
        if self.model_factory is not None:
            return self.model_factory(identity, mode)
        from engine_agent.platform.chat_models import ConfiguredChatModelFactory

        return ConfiguredChatModelFactory(self.settings).create_agent_model(planning_mode=mode)

    def _context_budget(self):
        return NativeContextBudget(getattr(self.settings, "context_window_tokens", 200_000))

    def converse(self, state, *, history, submit_task, list_tasks, reply_to_task) -> TurnResult:
        """前台总师只交流和提交任务；工程图由后台服务独立运行。"""
        tools = [
            StructuredTool(
                name="submit_background_task",
                description="提交工程任务并立即返回任务编号，不等待工程完成。相关步骤及跨部件依赖放在同一任务。",
                args_schema=BackgroundTaskRequest,
                func=lambda goal, input_refs=None: _json(
                    submit_task(goal, input_refs=input_refs) if input_refs else submit_task(goal)
                ),
            ),
            StructuredTool(
                name="reply_to_background_task",
                description="将用户本轮原话转交给指定的待回答任务；不得自行生成求解确认。",
                args_schema=BackgroundTaskReference,
                func=lambda task_id: _json(reply_to_task(task_id)),
            ),
        ]
        agent = create_agent(
            self._model("conversation", state.get("planning_mode", "fast")),
            tools,
            system_prompt=(
                "你是 EngineAgent 的对话总师。主对话可在工程任务运行时继续交流。"
                "普通问答直接回答；需要生成、优化、仿真、绘图或读取工程数据时提交后台任务。"
                "一次任务保留所有相关步骤、精确参数、禁止求解等约束及跨部件依赖，交给后台总师协调专家。"
                "提交成功仅表示已排队，不能声称工程已完成或伪造结果。已有任务运行时不重复提交它。"
                "成功提交后本轮TurnResult状态为completed（表示受理完成），后台工程有独立状态；仅用一句话确认。"
                "回答进度以提供的任务记录为准。用户明确回答某个待输入任务时，调用回复工具转交本轮原话；"
                "对象不明确则先询问，普通聊天不能当成求解确认。任务完成和待回答通知会自动展示。"
                "每次只调用一个工具；最后调用 TurnResult 给出本轮对话答复。使用用户语言。"
                + _OVERALL_INHERITANCE
                + PARAMETER_POLICY
                + _REPORT_FORMAT
                + "当前工作区与工程结果："
                + _json(compact_workspaces(state.get("component_workspaces", {})))
                + "；当前部件："
                + state.get("workspace_component_id", "performance")
                + "；后台任务："
                + _json(compact_tasks(list_tasks()))
            ),
            response_format=ToolStrategy(TurnResult),
            middleware=[self._context_budget(), sequential_calls, require_turn_result],
        )
        messages = [
            (HumanMessage if item["role"] == "user" else AIMessage)(content=str(item["content"]))
            for item in history
            if item.get("content") and item.get("role") in {"user", "assistant"}
        ]
        result = self.loop_runner.run(agent.ainvoke(
            {"messages": messages},
            config={
                "recursion_limit": 128,
                "configurable": {"engineering_request_id": uuid4().hex},
            },
        ))
        return result["structured_response"]

    def _build(self, execution, request, completed_facts=None, *, pending_solver=None):
        catalog = build_agent_catalog(execution.registry)
        agents = {}
        locked = _exact_parameters(request.get("parameter_input", request.get("user_input", "")))
        shared_model = (
            self._model("chief", request.get("planning_mode", "fast"))
            if self.model_factory is None
            else None
        )

        def emit(identity, phase, message, **extra):
            execution.context.check_cancelled()
            role, _, expert = identity.partition(".")
            get_stream_writer()(
                {
                    "event_id": "event_" + uuid4().hex,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "stage": "agent_status",
                    "role": role,
                    "expert": expert,
                    "active_agent": identity,
                    "phase": phase,
                    "message": message,
                    **extra,
                }
            )

        def engineering_tool(spec, identity):
            if hasattr(spec, "arguments_schema"):
                from .remote_tool import remote_engineering_tool

                return remote_engineering_tool(
                    spec, identity, execution, request, completed_facts, locked, emit, _json, lambda: self._closing
                )
            # 原生委派可只携带精确来源；正式 registry 仍使用原 schema 严格校验。
            bound_fields = {
                "blade_design_tool": {
                    "IsEff2",
                    "MassOut",
                    "PressRatio",
                    "top_k",
                    "batch_size",
                    "timesteps",
                },
                "blade_performance_evaluation_tool": {"params_22d"},
                "blade_optimization_tool": {"params_22d"},
                "compressor_geometry_tool": {"params_22d"},
                "geometry_preprocessing_tool": {"design_csv_path"},
                "cfd_simulation_tool": {"csv_path"},
                "compressor_preflight_tool": {
                    "task_id", "scheme_index", "version", "outlet_pressure",
                    "partition", "max_iterations",
                },
                "structural_simulation_tool": {"csv_path"},
                "turbine_performance_evaluation_tool": {"params_66d"},
                "turbine_optimization_tool": {"params_66d"},
                "turbine_geometry_tool": {"params_66d", "scheme_index"},
            }.get(spec.name, set())
            if spec.name in {
                "turbine_design_tool",
                "turbine_optimization_tool",
                "turbine_geometry_tool",
                "turbine_simulation_tool",
                "turbine_characteristic_line_tool",
            }:
                bound_fields |= {"mass_flow_kg_s", "expansion_ratio", "isentropic_efficiency"}
            if spec.name in {"turbine_simulation_tool", "turbine_characteristic_line_tool"}:
                bound_fields |= {
                    "inlet_total_temperature_k",
                    "inlet_total_pressure_pa",
                    "outlet_static_pressure_pa",
                    "rotation_speed_rpm",
                    "cores",
                    "maximum_iterations",
                }
            if spec.name == "combustion_design_tool":
                bound_fields |= {
                    "efficiency_target",
                    "pressure_loss_target_pct",
                    "temperature_rise_target_k",
                    "air_mass_flow_kg_s",
                }
            if spec.name in {"combustion_simulation_tool", "combustion_preflight_tool"}:
                bound_fields |= {
                    "air_mass_flow_kg_s",
                    "fuel_mass_flow_kg_s",
                    "air_temperature_k",
                    "operating_pressure_pa",
                    "fuel_temperature_k",
                    "fuel_lower_heating_value_j_kg",
                    "iterations",
                    "cores",
                }
                if spec.name == "combustion_preflight_tool":
                    bound_fields |= {"geometry_id", "scheme_index"}
            if spec.name == "cfd_simulation_tool":
                bound_fields |= {
                    "target_mass_flow",
                    "target_pressure_ratio",
                    "target_efficiency",
                    "outlet_pressure",
                }
            parameter_fields = set(USER_PARAMETER_FIELDS.get(spec.name, ()))
            optional_fields = {}
            for name, field in spec.input_model.model_fields.items():
                if name in bound_fields or name in parameter_fields:
                    optional_field = deepcopy(field)
                    optional_field.default = None
                    if name in parameter_fields:
                        # 先按原文校正模型建议值，正式工程输入模型再检查有效值的范围。
                        optional_field = Field(
                            default=None,
                            description=(field.description or "")
                            + " 仅用户明确指定时填写，并在user_parameter_sources引用用户原话；"
                            "省略时由程序采用当前配置默认值。",
                        )
                    optional_fields[name] = (field.annotation | None, optional_field)
            fields = {
                name: optional_fields.get(name, (field.annotation, deepcopy(field)))
                for name, field in spec.input_model.model_fields.items()
            }
            if parameter_fields:
                fields["user_parameter_sources"] = parameter_sources_field()
            agent_input = (
                create_model(
                    spec.input_model.__name__ + "FromSource",
                    __config__=spec.input_model.model_config,
                    **fields,
                )
                if optional_fields
                else spec.input_model
            )

            def invoke(tool_call_id: Annotated[str, InjectedToolCallId], **payload):
                nonlocal pending_solver
                execution.context.check_cancelled()
                parameter_sources = payload.pop("user_parameter_sources", {})
                payload = {
                    key: value
                    for key, value in payload.items()
                    if key not in optional_fields or value is not None
                }
                from engine_agent.orchestration.presentation.overall_inputs import (
                    bind_overall_inputs,
                )

                # 原生 interrupt 必须位于普通工具错误处理之外，才能保留可续接位置。
                payload = apply_user_parameters(
                    spec.component, spec.name, payload, parameter_sources, request, interrupt,
                    f"{identity}:{tool_call_id}",
                )
                try:
                    explicit_parameters = parameter_fields.intersection(payload)
                    configurable = get_config()["configurable"]
                    input_refs = configurable.get("engineering_input_refs", {})
                    upstream = []
                    for workspace in request.get("component_workspaces", {}).values():
                        workspace_facts = workspace.get("tool_results") or {}
                        if isinstance(workspace_facts, dict):
                            upstream.extend(workspace_facts.values())
                    upstream.extend(
                        [*configurable.get("engineering_facts", []), *(completed_facts or [])]
                    )
                    upstream.extend(execution.request_execution.source_candidate_facts(input_refs))
                    payload, input_refs = bind_overall_inputs(
                        spec.component, spec.name, payload, input_refs, upstream
                    )
                    # 总体目标及工况仍继承；候选附带的旧运行默认值不覆盖当前配置。
                    payload = {
                        key: value
                        for key, value in payload.items()
                        if key not in parameter_fields or key in explicit_parameters
                    }
                    has_selected_source = any(
                        key in input_refs
                        for key in (
                            spec.component,
                            "source_design_ref",
                            "design_ref",
                            "design_task_id",
                            "artifact_id",
                            "source_run_id",
                            "run_id",
                        )
                    )
                    has_new_design = any(
                        fact.get("component") == spec.component
                        and fact.get("status") in {"success", "partial"}
                        and (
                            (fact.get("data") or {}).get("active_design_ref")
                            or (fact.get("data") or {}).get("design_ref")
                        )
                        for fact in completed_facts or []
                    )
                    if (
                        spec.name
                        not in {
                            "blade_design_tool",
                            "turbine_design_tool",
                            "combustion_design_tool",
                        }
                        and bound_fields
                        and not any(
                            key in input_refs
                            for key in (
                                spec.component,
                                "source_design_ref",
                                "design_ref",
                                "design_task_id",
                                "artifact_id",
                                "source_run_id",
                                "run_id",
                            )
                        )
                    ):
                        source = (
                            request.get("component_workspaces", {})
                            .get(spec.component, {})
                            .get("active_design_ref")
                        )
                        for fact in completed_facts or []:
                            if fact.get("component") == spec.component and fact.get("status") in {
                                "success",
                                "partial",
                            }:
                                data = fact.get("data") or {}
                                source = (
                                    data.get("active_design_ref")
                                    or data.get("design_ref")
                                    or source
                                )
                        if source:
                            input_refs = {**input_refs, spec.component: source}
                    # 原始参数仅初始化未指定来源的输入；后续新方案按引用读取。
                    if (
                        locked is not None
                        and not has_selected_source
                        and not has_new_design
                        and spec.component == "compressor"
                        and "params_22d" in spec.input_model.model_fields
                    ):
                        payload["params_22d"] = (
                            [list(locked)]
                            if spec.name == "blade_performance_evaluation_tool"
                            else list(locked)
                        )
                    # 来源补全后、求解确认前使用正式模型校验；无来源缺参不得进入工程边界。
                    payload = execution.request_execution.prepare_tool_input(
                        spec.component, spec.name, payload, input_refs=input_refs
                    )
                except Exception as exc:
                    fact = {
                        "component": spec.component,
                        "tool": spec.name,
                        "status": "error",
                        "message": str(exc),
                        "data": {},
                        "request_id": request["request_id"],
                        "fact_id": f"{identity}:{tool_call_id}",
                    }
                    if completed_facts is not None:
                        completed_facts.append(fact)
                    emit(identity, "tool_end", fact["message"], tool=spec.name, status="error")
                    return _json({"tool_fact": fact})
                if starts_solver(spec.component, spec.name, payload):
                    if not get_config()["configurable"].get("solver_allowed", False):
                        return _json({"status": "failed", "error": "委派约束禁止启动求解。"})
                    resuming_confirmation = pending_solver == (identity, spec.name)
                    if resuming_confirmation or not request.get("full_access_mode", False):
                        approval = interrupt(
                            {
                                "kind": "solver_confirmation",
                                "role": catalog[identity].role,
                                "expert": identity,
                                "tool": spec.name,
                                "payload": payload,
                                "question": f"是否启动 {spec.name}？请确认或取消。",
                            }
                        )
                        if resuming_confirmation:
                            pending_solver = None
                        # 确认恢复只接受明确同意，不把任意追问当成授权。
                        if not (
                            approval is True
                            or (
                                isinstance(approval, str)
                                and approval.strip().lower()
                                in {"确认", "同意", "确认启动", "是", "yes", "approve"}
                            )
                        ):
                            return _json(
                                {"status": "failed", "error": "用户未授权此次求解，未启动。"}
                            )
                emit(identity, "tool_start", f"执行 {spec.name}", tool=spec.name)
                try:
                    result = execution.request_execution.invoke_tool(
                        spec.component,
                        spec.name,
                        payload,
                        state=request,
                        tool_call_id=f"{request['request_id']}:{identity}:{tool_call_id}",
                        input_refs=input_refs,
                    )
                    fact = {
                        "component": spec.component,
                        "tool": spec.name,
                        "status": result.status.value,
                        "message": result.message,
                        "data": thaw(result.data),
                        "artifacts": thaw(result.artifacts),
                    }
                except ExecutionCancelled as exc:
                    result = getattr(exc, "completed_result", None)
                    if result is None:
                        raise
                    fact = {
                        "component": spec.component,
                        "tool": spec.name,
                        "status": result.status.value,
                        "message": result.message,
                        "data": thaw(result.data),
                        "artifacts": thaw(result.artifacts),
                    }
                except Exception as exc:
                    fact = {
                        "component": spec.component,
                        "tool": spec.name,
                        "status": "error",
                        "message": str(exc),
                        "data": {},
                    }
                fact.update(
                    request_id=request["request_id"],
                    fact_id=f"{identity}:{tool_call_id}",
                )
                if completed_facts is not None:
                    completed_facts.append(fact)
                emit(
                    identity,
                    "tool_end",
                    fact["message"] or fact["status"],
                    tool=spec.name,
                    status=fact["status"],
                )
                return _json({"tool_fact": fact})

            return StructuredTool(
                name=spec.name,
                description=spec.description,
                args_schema=agent_input,
                func=invoke,
            )

        def delegate_tool(target):
            async def delegate(
                goal,
                runtime: ToolRuntime,
                constraints=None,
                input_refs=None,
                expected_output="",
                allow_solver=False,
            ):
                emit(target, "delegation", goal)
                handoff = Handoff(
                    goal=goal,
                    constraints=constraints or [],
                    input_refs={
                        **request.get("input_refs", {}),
                        **get_config()["configurable"].get("engineering_input_refs", {}),
                        **(input_refs or {}),
                    },
                    expected_output=expected_output,
                    allow_solver=allow_solver,
                )
                allowed = allow_solver and get_config()["configurable"].get("solver_allowed", True)
                # 程序原样传递已完成结果，模型不需要重抄目标、边界与方案身份。
                upstream = list(get_config()["configurable"].get("engineering_facts", []))
                upstream.extend(_facts(runtime.state.get("messages", [])))
                child = await agents[target].ainvoke(
                    {
                        "messages": [
                            HumanMessage(
                                content=_json(
                                    {
                                        "original_request": request.get("user_input"),
                                        "user_parameter_instructions": user_parameter_instructions(
                                            request
                                        ),
                                        "handoff": handoff.model_dump(),
                                        "original_params_22d": locked,
                                        "completed_context": compact_workspaces(
                                            request.get("component_workspaces", {})
                                        ),
                                        "active_design_ref": request.get("component_workspaces", {})
                                        .get(
                                            (
                                                "performance"
                                                if catalog[target].role == "chief"
                                                else catalog[target].role
                                            ),
                                            {},
                                        )
                                        .get("active_design_ref"),
                                        "authoritative_tool_facts": [
                                            compact_fact(fact) for fact in upstream
                                        ],
                                    }
                                )
                            )
                        ]
                    },
                    config={
                        "recursion_limit": 128,
                        "configurable": {
                            "engineering_request_id": request["request_id"],
                            "solver_allowed": allowed,
                            "engineering_facts": upstream,
                            "engineering_input_refs": handoff.input_refs,
                        },
                    },
                )
                result = child.get("structured_response")
                if result is None:
                    raise RuntimeError(f"{target} 未返回委派结果")
                emit(target, "result", result.summary)
                return _json({**result.model_dump(), "facts": _facts(child["messages"])})

            return StructuredTool(
                name="delegate_" + target.replace(".", "_"),
                description=catalog[target].description,
                args_schema=Handoff,
                coroutine=delegate,
            )

        def ask_user(question):
            emit("chief", "waiting", question)
            return _json(
                {"answer": interrupt({"kind": "question", "role": "chief", "question": question})}
            )

        common = (
            "你是 EngineAgent 工程系统。依据实际工具反馈逐步决策，每次只调用一个工具。"
            "不得同时发起多个工具调用。不得伪造工程数值、产物或成功；工具失败应返回事实。"
            "完整参数是已有设计；除用户明确要求外，不再调用设计或优化。新几何先由几何专家生成，再由可视化读取引用。"
            "用户已给出明确现有几何路径时按工具输入合同直接展示；仅需要受管理导入时先委派几何专家。"
            "二维叶型、子午面和参数名中的span不代表CFD后处理。已有结果云图仅使用B2B工具；缺结果应报告缺失，不能补求解。"
            "用户的禁止求解和所有约束必须原样传递。跨部件边界数值使用工具返回的 input_refs，不能自行重新计算。"
            "authoritative_tool_facts是上游结果摘要，保留精确目标、边界及方案身份；完整参数由程序按引用读取。"
            "总体方案派生部件时，必须在input_refs原样传递选中候选的overall_run_id与candidate_id；程序会绑定目标及边界。"
            "引用来源时省略要继承的目标、参数及工况字段，不要重新抄写；优化或仿真的独立覆盖值须由用户明确要求。"
            "报告求解边界时逐项读取target_bridge.component_simulation_boundaries的字段名和值，"
            "出口静压outlet_static_pressure_pa不能替换成站位出口总压。"
            "未提供的必要参数应返回needs_input，由总师统一追问；需要其他专业则返回needs_support。"
            "本专业没有工具不代表系统没有该能力；总体非设计点计算由chief.simulation的"
            "overall_weak_coupling_tool完成。上级收到needs_support或missing后须按能力继续委派，"
            "按用户要求的先后顺序完成；无法补齐则在最终issues列出，不能宣称已完成。"
            "状态查询只说明已有运行或产物，不能代替软件、模板及许可证的环境预检。"
            "CFD失败按failed_stage、mesh_generated、definition_generated解释，不能把导入失败说成未生成网格；"
            "相同输入的同一失败应报告阻塞，不直接force_recalculate重复执行。"
            "几何quality_summary仅证明scope对应的检查，不扩大到未检查的三维或网格质量。"
            "无对应工具的能力如总体优化、燃烧室代理评估尚未实现，必须如实说明。燃烧室design仅从库中选型。"
            "所有几何与结果引用、run_id、方案版本必须来自用户或工具。使用用户语言回答。"
            + _OVERALL_INHERITANCE
            + PARAMETER_POLICY
            + _REPORT_FORMAT
        )
        for identity, definition in catalog.items():
            tools = [
                engineering_tool(execution.registry.get(*key), identity) for key in definition.tools
            ]
            tools += [delegate_tool(target) for target in definition.delegates]
            if identity == "chief":
                tools.append(
                    StructuredTool(
                        name="ask_user",
                        description="向用户追问并等待回答",
                        args_schema=Question,
                        func=ask_user,
                    )
                )
            missing = [s for s in SPECIALTIES if not catalog[f"{definition.role}.{s}"].tools]
            workspace_context = ""
            if identity == "chief":
                component = request.get("workspace_component_id", "performance")
                workspace = request.get("component_workspaces", {}).get(component, {})
                workspace_context = (
                    " 当前工作区上下文："
                    + _json(
                        {
                            "workspace_component_id": component,
                            "user_parameter_instructions": user_parameter_instructions(request),
                            "explicit_input_refs": request.get("input_refs", {}),
                            "active_design_ref": workspace.get("active_design_ref"),
                            "selected_scheme_indices": workspace.get("selected_scheme_indices", []),
                            "existing_results": {
                                name: {
                                    "status": fact.get("status"),
                                    "run_id": (fact.get("data") or {}).get("run_id"),
                                }
                                for name, fact in (workspace.get("tool_results") or {}).items()
                            },
                        }
                    )
                    + "。用户未指定部件时采用当前工作区；明确指定部件或跨部件任务时以用户请求为准。"
                    "工作区切换不改变已等待批准的工具参数。最后用 TurnResult 报告结果；"
                    "只有部分要求完成时报告 partial 并列出未解决的 issues。"
                )
            agents[identity] = create_agent(
                (
                    shared_model
                    if shared_model is not None
                    else self._model(identity, request.get("planning_mode", "fast"))
                ),
                tools,
                system_prompt=common
                + definition.description
                + " 仅本角色（"
                + definition.role
                + "）未提供工具的专业："
                + ", ".join(missing)
                + "；这不代表其他部件缺少相应能力。总师遇到部件请求应先委派部件角色，再由该角色委派所属专家。"
                + workspace_context,
                response_format=ToolStrategy(TurnResult if identity == "chief" else HandoffResult),
                name=identity.replace(".", "_"),
                middleware=[self._context_budget(), sequential_calls]
                + ([require_turn_result] if identity == "chief" else [require_handoff_result]),
            )

        async def chief(state):
            execution.context.check_cancelled()
            result = await agents["chief"].ainvoke(
                {"messages": state["messages"]},
                config={
                    "recursion_limit": 128,
                    "configurable": {"engineering_request_id": request["request_id"]},
                },
            )
            outcome = result["structured_response"].model_dump()
            facts = _merge_facts(
                [
                    fact
                    for fact in _facts(result["messages"])
                    if fact.get("request_id") == request["request_id"]
                ]
            )
            if facts and all(fact.get("status") == "error" for fact in facts):
                outcome["status"] = "failed"
                outcome["issues"] = outcome["issues"] or [
                    fact.get("message") or "工程工具执行失败" for fact in facts
                ]
            return {
                "messages": result["messages"],
                "answer": outcome["summary"],
                "facts": facts,
                "outcome": outcome,
            }

        graph = StateGraph(GraphState)
        graph.add_node("chief", chief)
        graph.add_edge(START, "chief")
        graph.add_edge("chief", END)
        return graph.compile(checkpointer=self.checkpointer)

    def run_turn(self, initial_state, *, history=None, recursion_limit=128):
        return self.loop_runner.run(self.arun_turn(initial_state, history=history, recursion_limit=recursion_limit))

    async def arun_turn(self, initial_state, *, history=None, recursion_limit=128):
        execution = current_tool_execution()
        if execution is None:
            raise RuntimeError("原生图必须在请求级工具执行作用域中运行")
        session_id = execution.context.session_id
        thread_id = execution.context.metadata.get("graph_thread_id", session_id)
        config = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": min(recursion_limit, 128),
        }
        # 先从原生 checkpoint 读取中断上下文；业务库的旧队列不参与恢复。
        saved = await self.checkpointer.aget_tuple(config)
        request = deepcopy(dict(initial_state))
        completed_facts = []
        # get_state 才是判断原生待恢复任务的权威接口。
        graph = self._build(execution, request, completed_facts)
        snapshot = await graph.aget_state(config)
        pending = bool(snapshot.interrupts)
        recovered = []
        prior_failure = []
        restore_task = bool(initial_state.get("resume_pending") or execution.context.metadata.get("resume_pending"))
        saved_turn = (snapshot.values.get("request") or {}).get("turn_id")
        checkpoint_result = restore_task and saved_turn == initial_state.get("turn_id") and (
            pending or (not snapshot.next and bool(snapshot.values.get("outcome")))
        )
        if checkpoint_result:
            request = deepcopy(snapshot.values["request"])
            graph_input = None
        elif pending:
            request = deepcopy(snapshot.values.get("request") or request)
            request.setdefault("request_id", uuid4().hex)
            for item in snapshot.interrupts:
                if item.value.get("kind") in {"question", "parameter_question"}:
                    remember_parameter_reply(request, item.value, initial_state.get("user_input", ""))
            recovered = await self._checkpoint_facts(config, snapshot, request["request_id"])
            completed_facts.extend(recovered)
            request["planning_mode"] = initial_state.get(
                "planning_mode", request.get("planning_mode", "fast")
            )
            request["full_access_mode"] = initial_state.get("full_access_mode", False)
            request["workspace_component_id"] = initial_state.get(
                "workspace_component_id", request.get("workspace_component_id", "performance")
            )
            if _exact_parameters(initial_state.get("user_input", "")) is not None:
                request["parameter_input"] = initial_state["user_input"]
            # 恢复仍使用新请求的执行标识，工程数据引用保持原样。
            for key in ("session_id", "turn_id", "execution_id"):
                request[key] = initial_state.get(key)
            pending_solver = next(
                (
                    (item.value["expert"], item.value["tool"])
                    for item in snapshot.interrupts
                    if item.value.get("kind") == "solver_confirmation"
                ),
                None,
            )
            graph = self._build(execution, request, completed_facts, pending_solver=pending_solver)
            graph_input = Command(
                resume=initial_state.get("user_input", ""), update={"request": request}
            )
        elif snapshot.next and hasattr(execution.registry, "client"):
            # 原生子图从已持久化的模型消息重放同一 tool_call_id。
            request = deepcopy(snapshot.values["request"])
            recovered = await self._checkpoint_facts(config, snapshot, request["request_id"])
            completed_facts.extend(recovered)
            graph = self._build(execution, request, completed_facts)
            graph_input = None
        else:
            if snapshot.next:
                previous_request = snapshot.values.get("request") or {}
                recovered = await self._checkpoint_facts(
                    config, snapshot, previous_request.get("request_id")
                )
                self._project_facts(request, recovered)
                request["workspace_component_id"] = initial_state.get(
                    "workspace_component_id", "performance"
                )
                await graph.aupdate_state(config, None, as_node=END)
                prior_failure = [
                    AIMessage(
                        content=(
                            "上次请求因异常中止，未完成步骤已取消。已完成的工程结果仍有效："
                            + _json(recovered)
                        )
                    )
                ]
            request["request_id"] = uuid4().hex
            request["source_turn_id"] = execution.context.turn_id
            request["source_execution_id"] = execution.context.execution_id
            graph = self._build(execution, request, completed_facts)
            messages = []
            if not saved:
                for item in history or []:
                    if item.get("content") and item.get("role") in {"user", "assistant"}:
                        cls = HumanMessage if item["role"] == "user" else AIMessage
                        messages.append(cls(content=str(item["content"])))
            messages.extend(prior_failure)
            user_input = initial_state.get("user_input", "")
            if not messages or messages[-1].content != user_input:
                messages.append(HumanMessage(content=user_input))
            graph_input = {
                "messages": messages,
                "request": request,
                "facts": [],
                "answer": "",
                "outcome": {},
            }
        config["configurable"]["engineering_request_id"] = request["request_id"]
        with self._lock:
            self._active[thread_id] = execution.context.cancellation_token
            if self._closing:
                execution.context.cancellation_token.cancel()
        interrupts = list(snapshot.interrupts) if checkpoint_result else []
        events = []
        observed = [fact for fact in recovered if fact.get("request_id") == request["request_id"]]
        try:
            execution.context.check_cancelled()
            if not checkpoint_result:
                async for _namespace, mode, event in graph.astream(
                    graph_input, config, stream_mode=["updates", "custom"], subgraphs=True, durability="sync"
                ):
                    if execution.context.cancellation_token.is_cancelled and hasattr(execution.registry, "client"):
                        # 让执行中的工具退出并提交子图 checkpoint，流消费者等待其结束。
                        continue
                    execution.context.check_cancelled()
                    if mode == "custom":
                        execution.context.report(**event)
                        events.append(event)
                    elif mode == "updates":
                        interrupts.extend(event.get("__interrupt__", []))
                        previous_facts = observed
                        for update in event.values():
                            if isinstance(update, dict):
                                observed = _merge_facts(
                                    observed,
                                    [
                                        fact
                                        for fact in _facts(update.get("messages", []))
                                        if fact.get("request_id") == request["request_id"]
                                    ],
                                )
                        on_tool_results = execution.context.metadata.get("on_tool_results")
                        if on_tool_results is not None and observed != previous_facts:
                            # 子工具已返回即可发布业务事实，不等待各层模型完成总结。
                            partial = deepcopy(dict(initial_state))
                            self._project_facts(partial, observed)
                            on_tool_results(partial)
            snapshot = await graph.aget_state(config)
            output = deepcopy(dict(initial_state))
            output.update(
                component_id="chief",
                current_agent="chief",
                waiting_for_user=False,
                pending_interaction=None,
                final_result=snapshot.values.get("answer", ""),
                error_message=None,
                native_graph=True,
                native_checkpointing=True,
            )
            output["collaboration_log"] = events
            self._project_facts(output, _merge_facts(observed, snapshot.values.get("facts", [])))
            outcome = snapshot.values.get("outcome") or {}
            output["technical_details_requested"] = outcome.get("technical_details_requested", False)
            output["workflow_status"] = outcome.get("status", "completed")
            output["issues"] = outcome.get("issues", [])
            if output["workflow_status"] == "failed":
                output["error_message"] = (
                    "；".join(output["issues"]) or output["final_result"] or "任务执行失败"
                )
            if interrupts:
                value = interrupts[0].value
                output.update(
                    waiting_for_user=True,
                    workflow_status="waiting_for_user",
                    user_question=value.get("question", "请提供更多信息"),
                    pending_agent=value.get("expert", "chief"),
                    pending_interaction=value,
                )
            return output
        except ExecutionCancelled:
            if self._closing and hasattr(execution.registry, "client"):
                raise WorkflowDetached("已保存图执行位置") from None
            snapshot = await graph.aget_state(config)
            recovery = deepcopy(dict(initial_state))
            self._project_facts(
                recovery,
                _merge_facts(
                    observed,
                    await self._checkpoint_facts(config, snapshot, request["request_id"]),
                    completed_facts,
                ),
            )
            recovery.update(
                component_id="chief",
                native_checkpointing=True,
                workflow_status="stopped",
                waiting_for_user=False,
                final_result="已取消任务的后续步骤。",
                collaboration_log=events,
            )
            raise NativeWorkflowCancelled(recovery) from None
        except Exception as exc:
            snapshot = await graph.aget_state(config)
            facts = _merge_facts(
                observed, await self._checkpoint_facts(config, snapshot, request["request_id"])
            )
            recovery = deepcopy(dict(initial_state))
            self._project_facts(recovery, facts)
            recovery.update(
                error_message=str(exc),
                waiting_for_user=False,
                collaboration_log=events,
                workflow_status="failed",
                issues=[str(exc)],
            )
            raise NativeWorkflowError(exc, recovery) from exc
        finally:
            with self._lock:
                self._active.pop(thread_id, None)

    async def _checkpoint_facts(self, config, snapshot, request_id):
        """读取本次未完成外层节点下已提交的子工具结果，支持进程重开。"""
        if not request_id:
            return []
        cutoff = snapshot.config["configurable"].get("checkpoint_id", "")
        namespaces = set()
        facts = []
        async for saved in self.checkpointer.alist(config):
            checkpoint_config = saved.config["configurable"]
            if checkpoint_config["checkpoint_id"] < cutoff:
                break
            namespace = checkpoint_config.get("checkpoint_ns", "")
            if namespace in namespaces:
                continue
            namespaces.add(namespace)
            messages = saved.checkpoint.get("channel_values", {}).get("messages", [])
            facts.extend(fact for fact in _facts(messages) if fact.get("request_id") == request_id)
        return _merge_facts(facts)

    @staticmethod
    def _project_facts(output, facts):
        """只保存业务事实和公开产物，模型协议消息留在图数据库。"""
        from engine_agent.orchestration.presentation.tool_views import tool_visualizations

        workspaces = deepcopy(output.get("component_workspaces") or {})
        output["tool_results"] = facts
        all_views = []
        component_views = {}
        for fact in facts:
            component = fact["component"]
            data = fact.get("data") or {}
            workspace = workspaces.setdefault(component, {})
            workspace.setdefault("tool_results", {})[fact["tool"]] = fact
            output["workspace_component_id"] = component
            if fact.get("status") in {"success", "partial"}:
                component_state = workspace.setdefault("component_state", {})
                for key, value in data.items():
                    if not key.startswith("_") and value is not None:
                        component_state[key] = deepcopy(value)
                output["component_state"] = component_state
                design_ref = data.get("active_design_ref") or data.get("design_ref")
                if design_ref:
                    workspace["active_design_ref"] = deepcopy(design_ref)
                    output["active_design_ref"] = deepcopy(design_ref)
            views = tool_visualizations(
                data,
                component_id=component,
                run_id=data.get("run_id"),
                display_target="chat_only" if "b2b" in fact["tool"] else None,
            )
            if views:
                component_views.setdefault(component, []).extend(views)
                all_views.extend(views)
            for key in (
                "visualization_path",
                "visualization_json_path",
                "active_design_ref",
                "design_params",
            ):
                if data.get(key):
                    output[key] = data[key]
                    workspace[key] = data[key]
            # 工程工具通常使用 image/json_path，映射至现有展示接口。
            for source, target in (
                ("image_path", "visualization_path"),
                ("json_path", "visualization_json_path"),
            ):
                if data.get(source):
                    output[target] = data[source]
                    workspace[target] = data[source]
        output["component_workspaces"] = workspaces
        for component, views in component_views.items():
            workspaces[component]["_visualization_all_schemes"] = views
        if all_views:
            output["_visualization_all_schemes"] = all_views
