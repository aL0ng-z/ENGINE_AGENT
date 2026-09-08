"""Fluent 原生进程的创建、停止和请求级所有权。"""

from __future__ import annotations

import os
import subprocess
from threading import Event

from engine_agent.tooling.contracts import ExecutionCancelled


class FluentStopped(RuntimeError):
    """Fluent 主进程或 probe 的停止请求。"""


def launch_fluent(command, **kwargs):
    return subprocess.Popen(command, **kwargs)


def terminate_process_tree(process):
    if process.poll() is not None:
        return
    if os.name == "nt" and getattr(process, "pid", None):
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                shell=False,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    if process.poll() is None:
        raise RuntimeError("Fluent process did not exit after termination")


class FluentProcessScope:
    def __init__(self, runtime, run_id, check_cancelled):
        self.runtime = runtime
        self.run_id = run_id
        self._external_check = check_cancelled
        self._stopped = Event()
        with runtime._lock:
            runtime._stop_events[run_id] = self._stopped

    def check_cancelled(self):
        try:
            self._external_check()
        except ExecutionCancelled as exc:
            raise FluentStopped("tool execution was cancelled") from exc
        if self._stopped.is_set():
            raise FluentStopped("Fluent stop requested")

    def launch(self, command, **kwargs):
        # 启动与登记同一临界区，停止请求不能落在二者之间。
        with self.runtime._lock:
            self.check_cancelled()
            process = launch_fluent(command, **kwargs)
            self.runtime.register_process(self.run_id, process)
            return process

    def close(self):
        process = self.runtime.active_process(self.run_id)
        if process is not None:
            terminate_process_tree(process)
        self.runtime.unregister_process(self.run_id)
        with self.runtime._lock:
            self.runtime._stop_events.pop(self.run_id, None)


def stop_fluent(runtime, run_id):
    with runtime._lock:
        stop = runtime._stop_events.get(run_id)
        if stop is not None:
            stop.set()
    process = runtime.active_process(run_id)
    if process is not None:
        terminate_process_tree(process)
    return stop is not None or process is not None


__all__ = [
    "FluentProcessScope",
    "FluentStopped",
    "launch_fluent",
    "stop_fluent",
    "terminate_process_tree",
]
