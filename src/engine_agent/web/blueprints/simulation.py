"""Simulation control Blueprint."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from engine_agent.agents.session import validate_session_id
from engine_agent.tooling.adapters.agent_execution import new_execution_task_id
from engine_agent.platform.run_manager import validate_run_id
from engine_agent.tooling.contracts import TaskStatus
from engine_agent.web.services import get_web_services
from engine_agent.web.services.monitor_activation import MonitorActivationError
from engine_agent.platform.public_payload import sanitize_public_text

blueprint = Blueprint("engine_agent_simulation", __name__)

_STOP_TOOLS = {
    "cfd": ("compressor", "cfd_solve_stop_tool"),
    "characteristic": ("compressor", "cfd_solve_stop_tool"),
    "turbine_simulation": ("turbine", "turbine_solve_stop_tool"),
    "turbine_characteristic": ("turbine", "turbine_solve_stop_tool"),
    "combustion_simulation": ("combustion", "combustion_solve_stop_tool"),
}


@blueprint.route(
    "/api/sessions/<session_id>/simulation-runs/<run_id>/monitor/activate",
    methods=["POST"],
)
def activate_simulation_monitor(session_id: str, run_id: str):
    services = get_web_services()
    try:
        monitor = services.monitor_activation.activate(session_id, run_id)
        return jsonify({"status": "success", **monitor})
    except MonitorActivationError as exc:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": sanitize_public_text(str(exc)),
                }
            ),
            exc.status_code,
        )


def request_solve_stop(
    *,
    scheme_index: int | None = None,
    run_id: str | None = None,
) -> dict:
    """Invoke the registered stop tool without dropping exact-run controls."""

    services = get_web_services()
    session_id = services.state.active_job_session_id
    if session_id is None:
        raise RuntimeError("当前没有可停止的活动工程任务")
    context = services.container.execution_context(
        session_id=session_id,
        task_id=new_execution_task_id("web_stop"),
    )
    component, tool = _STOP_TOOLS["cfd"]
    if run_id:
        record = services.container.session_repository.get_run(run_id)
        if (
            record is None
            or record.get("session_id") != session_id
            or record.get("kind") not in _STOP_TOOLS
        ):
            raise ValueError("未找到当前会话中的可停止仿真任务")
        component, tool = _STOP_TOOLS[record["kind"]]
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
        payload["matched_stop_handles"] = max(
            0,
            int(payload.get("matched_stop_handles", 0)),
        )
    except (TypeError, ValueError) as exc:
        raise RuntimeError("停止工具返回了无效的命中句柄数") from exc
    return payload


@blueprint.route("/api/simulation/stop", methods=["POST"])
def stop_simulation():
    try:
        services = get_web_services()
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"status": "error", "message": "JSON 对象请求体必填"}), 400
        if "force" in data:
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": "force 参数已移除；停止超时后将自动强制终止",
                    }
                ),
                400,
            )
        try:
            session_id = validate_session_id(data.get("session_id", ""))
        except ValueError as exc:
            return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
        if services.state.active_job_session_id != session_id:
            return (
                jsonify(
                    {
                        "status": "idle",
                        "message": "当前会话没有可停止的活动工程任务",
                        "matched_stop_handles": 0,
                    }
                ),
                409,
            )
        run_id = data.get("run_id")
        if run_id is not None:
            try:
                run_id = validate_run_id(run_id)
            except ValueError as exc:
                return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 400
            run = services.container.session_repository.get_run(run_id)
            if (
                run is None
                or run.get("session_id") != session_id
                or run.get("kind") not in _STOP_TOOLS
            ):
                return (
                    jsonify(
                        {
                            "status": "idle",
                            "message": "run_id 必须指向当前会话中正在运行的 CFX 求解任务",
                            "matched_stop_handles": 0,
                        }
                    ),
                    409,
                )
            # The in-memory SimulationController owns the live CFX handle.
            # A second Web process or restart recovery can conservatively mark
            # the persisted row interrupted while that solver handle is still
            # alive.  Do not reject the safe-stop request before consulting the
            # authoritative controller; an old run with no handle still returns
            # the normal zero-match 409 below.
        else:
            run = None
        scheme_index = data.get("scheme_index")
        if scheme_index is not None:
            if (
                isinstance(scheme_index, bool)
                or not isinstance(scheme_index, int)
                or not 1 <= scheme_index <= 9999
            ):
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "scheme_index 必须是 1 到 9999 的整数",
                        }
                    ),
                    400,
                )
        if run is not None:
            run_scheme = int(run.get("scheme_index") or 0)
            if scheme_index is not None and scheme_index != run_scheme:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "scheme_index 与 run_id 不一致",
                        }
                    ),
                    400,
                )
            scheme_index = run_scheme
        raw_stop_result = request_solve_stop(
            scheme_index=scheme_index,
            run_id=run_id,
        )
        stop_result = (
            raw_stop_result
            if isinstance(raw_stop_result, dict)
            else {
                "matched_stop_handles": int(raw_stop_result or 0),
                "matched_run_ids": [],
                "stop_state": "stop_requested" if raw_stop_result else "idle",
                "stop_confirm_timeout_seconds": 60.0,
            }
        )
        timeout = stop_result.get("stop_confirm_timeout_seconds")
        stop_confirm_timeout = float(timeout) if timeout is not None else None
        matched_stop_handles = int(stop_result["matched_stop_handles"])
        if matched_stop_handles <= 0:
            return (
                jsonify(
                    {
                        "status": "idle",
                        "message": "当前没有匹配的活动 CFX 求解",
                        "scheme_index": scheme_index,
                        "run_id": run_id,
                        "matched_stop_handles": 0,
                        "matched_run_ids": stop_result.get("matched_run_ids", []),
                        "stop_state": stop_result.get("stop_state", "idle"),
                        "stop_confirm_timeout_seconds": stop_confirm_timeout,
                    }
                ),
                409,
            )
        message = str(stop_result.get("message") or "停止请求已接受，正在等待求解器结束。")
        if stop_confirm_timeout is not None:
            message = (
                "正在安全停止 CFX；" f"若 {stop_confirm_timeout:g} 秒内未退出，将自动强制终止。"
            )
        print(f"[Web] ✅ CFX提前结束请求: {message}")
        return (
            jsonify(
                {
                    "status": "accepted",
                    "message": message,
                    "scheme_index": scheme_index,
                    "run_id": run_id,
                    "matched_stop_handles": matched_stop_handles,
                    "matched_run_ids": stop_result.get("matched_run_ids", []),
                    "stop_state": stop_result.get("stop_state", "stop_requested"),
                    "stop_confirm_timeout_seconds": stop_confirm_timeout,
                }
            ),
            202,
        )
    except Exception as exc:
        print(f"[Web] ❌ CFD停止请求失败: {exc}")
        return jsonify({"status": "error", "message": sanitize_public_text(str(exc))}), 500


__all__ = ["blueprint"]
