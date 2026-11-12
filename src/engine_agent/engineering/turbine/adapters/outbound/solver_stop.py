"""涡轮 CFX 停止请求的出站适配器（对 cfx5stop 的直接 subprocess 调用）。"""

from __future__ import annotations

from typing import Any

from engine_agent.engineering.turbine.runtime import TurbineRuntime


def request_turbine_stop_details(
    runtime: TurbineRuntime,
    repository: Any,
    *,
    session_id: str | None,
    run_id: str | None,
) -> dict[str, Any]:
    """Send a best-effort CFX stop request for one owned turbine run."""

    if not run_id or repository is None:
        return {
            "matched_stop_handles": 0,
            "matched_run_ids": [],
            "stop_state": "idle",
            "stop_confirm_timeout_seconds": None,
        }
    record = repository.get_run(run_id)
    if (
        record is None
        or record.get("session_id") != session_id
        or str(record.get("kind") or "") not in {"turbine_simulation", "turbine_characteristic"}
    ):
        return {
            "matched_stop_handles": 0,
            "matched_run_ids": [],
            "stop_state": "idle",
            "stop_confirm_timeout_seconds": None,
        }
    with runtime.control_lock:
        control = runtime.run_controls.get(run_id)
    if control is None:
        return {
            "matched_stop_handles": 0,
            "matched_run_ids": [],
            "stop_state": "idle",
            "stop_confirm_timeout_seconds": None,
            "stopped": 0,
        }
    details = {**control.request_stop(), "matched_run_ids": [run_id]}
    repository.add_run_event(
        run_id,
        "stop_failed" if details["stop_state"] == "stop_error" else "stop_requested",
        session_id=session_id,
        stage="stopping",
        status=details["stop_state"],
        detail=details,
    )
    return details
