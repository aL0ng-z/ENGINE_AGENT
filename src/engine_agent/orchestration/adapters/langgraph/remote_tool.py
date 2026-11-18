"""将发现的工程合同绑定到单个专家；LangGraph checkpoint 提供稳定工具调用编号。"""

from copy import deepcopy

from langchain.tools import ToolRuntime
from langchain_core.tools import StructuredTool
from langgraph.config import get_config
from langgraph.types import interrupt

from engine_agent.tooling.contracts import ExecutionCancelled
from .native_parameters import USER_PARAMETER_FIELDS, apply_user_parameters, parameter_sources_field


def _source_refs(spec, request, completed_facts, delegated):
    refs = dict(delegated)
    selected = any(
        key in refs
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
    if selected or spec.specialty == "design" or not spec.source_fields:
        return refs
    source = (
        request.get("component_workspaces", {}).get(spec.component, {}).get("active_design_ref")
    )
    for fact in completed_facts:
        if fact.get("component") == spec.component and fact.get("status") in {"success", "partial"}:
            data = fact.get("data") or {}
            source = data.get("active_design_ref") or data.get("design_ref") or source
    if source:
        refs[spec.component] = source
    return refs


def remote_engineering_tool(
    spec, identity, execution, request, completed_facts, locked, emit, serialize, detaching
):
    schema = deepcopy(spec.arguments_schema)
    if "$ref" in schema:
        defs = schema["$defs"]
        schema = {**deepcopy(defs[schema["$ref"].split("/")[-1]]), "$defs": defs}
    fields = schema.setdefault("properties", {})
    if USER_PARAMETER_FIELDS.get(spec.name):
        fields["user_parameter_sources"] = {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "description": parameter_sources_field()[1].description,
        }

    async def invoke(runtime: ToolRuntime, **arguments):
        identity_key = f"{identity}:{runtime.tool_call_id}"
        request_id = f"{request['request_id']}:{identity_key}"
        context = execution.context
        context.check_cancelled()
        arguments = apply_user_parameters(
            spec.component,
            spec.name,
            arguments,
            arguments.pop("user_parameter_sources", {}),
            request,
            interrupt,
            identity_key,
        )
        configurable = get_config()["configurable"]
        refs = _source_refs(
            spec, request, completed_facts, configurable.get("engineering_input_refs", {})
        )
        if locked and not refs and spec.component == "compressor" and "params_22d" in fields:
            arguments["params_22d"] = (
                [locked] if spec.name == "blade_performance_evaluation_tool" else locked
            )

        def confirm(call):
            answer = interrupt(
                {
                    "kind": "solver_confirmation",
                    "role": identity.split(".")[0],
                    "expert": identity,
                    "tool": spec.name,
                    "call_id": call["call_id"],
                    "payload": call["resolved_inputs"],
                    "question": f"是否启动 {spec.name}？请确认或取消。",
                }
            )
            return answer is True or str(answer).strip().lower() in {
                "确认",
                "同意",
                "确认启动",
                "是",
                "yes",
                "approve",
            }

        emit(identity, "tool_start", f"执行 {spec.name}", tool=spec.name)
        try:
            result = await execution.registry.execute(
                spec,
                arguments,
                context=context,
                request_id=request_id,
                input_refs=refs,
                constraints={
                    "allow_solver": configurable.get("solver_allowed", False),
                    "turn_id": request.get("source_turn_id") or context.turn_id,
                    "execution_id": request.get("source_execution_id") or context.execution_id,
                },
                confirm=confirm,
                detaching=detaching,
            )
            execution.request_execution.append_turn_run_id(request, result.data)
            fact = result.to_dict()
        except ExecutionCancelled as exc:
            if not hasattr(exc, "completed_result"):
                raise
            result = exc.completed_result
            execution.request_execution.append_turn_run_id(request, result.data)
            fact = result.to_dict()
        except ValueError as exc:
            fact = {"status": "error", "message": str(exc), "data": {}, "artifacts": {}}
        fact.update(
            component=spec.component,
            tool=spec.name,
            request_id=request["request_id"],
            fact_id=identity_key,
        )
        completed_facts.append(fact)
        emit(
            identity,
            "tool_end",
            fact["message"] or fact["status"],
            tool=spec.name,
            status=fact["status"],
        )
        return serialize({"tool_fact": fact})

    return StructuredTool(
        name=spec.name, description=spec.description, args_schema=schema, coroutine=invoke
    )
