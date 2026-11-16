"""HTTP与服务关闭共用的精确Run停止入口。"""

from engine_agent.agents.session import validate_session_id
from engine_agent.platform.run_manager import validate_run_id
from engine_agent.tooling.adapters.agent_execution import new_execution_task_id
from engine_agent.tooling.contracts import TaskStatus


STOP_TOOLS = {
    "cfd": ("compressor", "cfd_solve_stop_tool"),
    "characteristic": ("compressor", "cfd_solve_stop_tool"),
    "turbine_simulation": ("turbine", "turbine_solve_stop_tool"),
    "turbine_characteristic": ("turbine", "turbine_solve_stop_tool"),
    "combustion_simulation": ("combustion", "combustion_solve_stop_tool"),
}


def request_solve_stop(services, *, session_id, scheme_index=None, run_id=None):
    session_id = validate_session_id(session_id)
    component, tool = STOP_TOOLS["cfd"]
    if run_id is not None:
        run_id = validate_run_id(run_id)
        record = services.container.session_repository.get_run(run_id)
        if (
            record is None
            or record.get("session_id") != session_id
            or record.get("kind") not in STOP_TOOLS
        ):
            raise ValueError("未找到当前会话中的可停止仿真任务")
        component, tool = STOP_TOOLS[record["kind"]]
        if scheme_index is not None and int(record.get("scheme_index") or 0) != scheme_index:
            raise ValueError("scheme_index 与 run_id 不一致")
    # 停止工具使用独立token，不继承已取消工程任务的执行上下文。
    context = services.container.execution_context(
        session_id=session_id, task_id=new_execution_task_id("web_stop")
    )
    tool_payload = {"run_id": run_id}
    if component == "compressor":
        tool_payload["scheme_index"] = scheme_index
    result = services.container.tool_registry.invoke(component, tool, tool_payload, context)
    if result.status is TaskStatus.ERROR:
        raise RuntimeError(result.message or str(result.data.get("error", "停止请求失败")))
    payload = dict(result.data)
    payload.setdefault("component_id", component)
    payload.setdefault("message", result.message)
    payload.setdefault("stop_confirm_timeout_seconds", None)
    try:
        payload["matched_stop_handles"] = max(0, int(payload.get("matched_stop_handles", 0)))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("停止工具返回了无效的命中句柄数") from exc
    return payload
