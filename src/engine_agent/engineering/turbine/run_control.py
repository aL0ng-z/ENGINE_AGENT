"""涡轮单次运行的停止意图与当前工况；不把任务取消升级为进程终止。"""

from pathlib import Path
from threading import Event, RLock
import subprocess

from engine_agent.tooling.contracts import ExecutionCancelled


class TurbineRunControl:
    def __init__(self, stop_executable, timeout, record_event=lambda details: None):
        self.lock = RLock()
        self.requested = Event()
        self.directory = None
        self.condition_id = None
        self.stop_state = "idle"
        self.error = ""
        self.stop_executable = stop_executable
        self.timeout = timeout
        self.record_event = record_event

    def activate(self, condition_id, directory):
        with self.lock:
            self.check_start()
            self.condition_id = condition_id
            self.directory = Path(directory)

    def check_start(self):
        if self.requested.is_set():
            raise ExecutionCancelled("涡轮仿真停止请求已接受，不再启动后续工况")

    def clear_active(self):
        with self.lock:
            self.directory = None
            self.condition_id = None

    def request_stop(self):
        with self.lock:
            self.requested.set()
            if self.stop_state in {"idle", "stop_error"}:
                self.stop_state = "stop_requested"
                self.error = ""
            self.deliver_stop()
            return self.details()

    def deliver_stop(self):
        # .dir 在 CFX 启动后才出现；保留请求，由执行线程轮询投递。
        with self.lock:
            if (
                not self.requested.is_set()
                or self.stop_state != "stop_requested"
                or self.directory is None
                or not self.directory.is_dir()
            ):
                return
            try:
                result = subprocess.run(
                    [str(self.stop_executable), "-directory", str(self.directory)],
                    capture_output=True,
                    timeout=self.timeout,
                    check=False,
                )
                if result.returncode:
                    raise RuntimeError(f"cfx5stop exited with code {result.returncode}")
                self.stop_state = "graceful_stopping"
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                self.stop_state = "stop_error"
                self.error = str(exc)
            self.record_event(self.details())

    def details(self):
        return {
            "matched_stop_handles": 1,
            "stopped": int(self.stop_state == "graceful_stopping"),
            "stop_state": self.stop_state,
            "stop_confirm_timeout_seconds": None,
            "condition_id": self.condition_id,
            "error": self.error,
        }
