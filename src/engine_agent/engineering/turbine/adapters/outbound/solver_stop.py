"""涡轮 CFX 停止请求的出站适配器（对 cfx5stop 的直接 subprocess 调用）。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from engine_agent.engineering.turbine.runtime import TurbineRuntime, _path, _run_root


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
            "stop_confirm_timeout_seconds": (runtime.settings.cfx_stop_confirm_timeout_seconds),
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
            "stop_confirm_timeout_seconds": (runtime.settings.cfx_stop_confirm_timeout_seconds),
        }
    directories = sorted(_run_root(runtime, run_id).glob("cfd/solve/**/*.dir"))
    executable = _path(
        runtime.settings.cfx_stop_executable,
        r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5stop.exe",
    )
    stopped = 0
    for directory in directories:
        try:
            completed = subprocess.run(
                [str(executable), "-directory", str(directory)],
                capture_output=True,
                timeout=runtime.settings.cfx_stop_confirm_timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        stopped += int(completed.returncode == 0)
    return {
        "matched_stop_handles": len(directories),
        "matched_run_ids": [run_id] if directories else [],
        "stop_state": (
            "graceful_stopping" if stopped else ("stop_requested" if directories else "idle")
        ),
        "stop_confirm_timeout_seconds": (runtime.settings.cfx_stop_confirm_timeout_seconds),
        "stopped": stopped,
    }
