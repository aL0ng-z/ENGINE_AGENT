"""Container-owned lifecycle hub for optional CFX monitor Dashboards."""

from __future__ import annotations

import atexit
from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from engine_agent.engineering.compressor.cfd.monitoring import (
    CfxPipelineMonitor,
    MonitorGroupKey,
)
from engine_agent.platform import Settings


def launch_packaged_cfd_monitor(*args: Any, **kwargs: Any) -> Any:
    """Import Flask monitor code only when an engineering runtime requests it."""

    from .cfd_monitor import start_web_monitor

    return start_web_monitor(*args, **kwargs)


def _monitor_public_url(settings: Settings, actual_url: str, port: int) -> str:
    configured = (
        settings.environment_value(
            "ENGINE_AGENT_CFD_MONITOR_PUBLIC_BASE_URL",
            "http://127.0.0.1",
        )
        or "http://127.0.0.1"
    )
    parsed = urlsplit(configured)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return actual_url
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path.rstrip("/"), "", ""))


@dataclass(slots=True)
class _ManagedDashboard:
    key: MonitorGroupKey
    monitor: CfxPipelineMonitor
    stop_event: threading.Event
    ready_event: threading.Event
    base_dir: str
    requested_port: int
    open_browser: bool
    server_thread: threading.Thread | None = None
    server_info: dict[str, Any] | None = None
    launch_error: BaseException | None = None
    lease_count: int = 0
    generation: int = 0
    idle_timer: threading.Timer | None = None


class MonitorLease:
    """One active solver workflow's claim on a shared Dashboard."""

    def __init__(
        self,
        owner: "PackagedCfdMonitorHub",
        managed: _ManagedDashboard,
    ) -> None:
        self._owner = owner
        self._managed = managed
        self._released = False

    @property
    def monitor(self) -> CfxPipelineMonitor:
        return self._managed.monitor

    @property
    def monitor_id(self) -> str:
        return self._managed.monitor.monitor_id

    @property
    def port(self) -> int:
        info = self._managed.server_info or {}
        return int(info.get("port") or 0)

    @property
    def url(self) -> str | None:
        info = self._managed.server_info or {}
        actual_url = str(info.get("url") or "")
        if not actual_url or self.port <= 0:
            return None
        return _monitor_public_url(self._owner.settings, actual_url, self.port)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._owner.release(self._managed.key)

    def __enter__(self) -> "MonitorLease":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.release()


class PackagedCfdMonitorHub:
    """Atomically acquire/reuse monitor groups and reap them after an idle TTL."""

    def __init__(
        self,
        settings: Settings,
        *,
        stop_request: Callable[..., Any] | None,
    ) -> None:
        self.settings = settings
        self.stop_request = stop_request
        self._lock = threading.RLock()
        self._dashboards: dict[MonitorGroupKey, _ManagedDashboard] = {}
        self._closed = False
        atexit.register(self.close_all)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Preserve the historic standalone monitor launcher contract."""

        return launch_packaged_cfd_monitor(
            *args,
            **kwargs,
            settings=self.settings,
            stop_request=self.stop_request,
        )

    def _start_dashboard(self, managed: _ManagedDashboard) -> None:
        def ready(server_info: dict[str, Any]) -> None:
            managed.server_info = dict(server_info)
            managed.ready_event.set()

        try:
            launch_packaged_cfd_monitor(
                managed.base_dir,
                port=managed.requested_port,
                settings=self.settings,
                stop_request=self.stop_request,
                session_id=managed.key.session_id,
                scheme_index=managed.key.scheme_index,
                monitor=managed.monitor,
                stop_event=managed.stop_event,
                ready_callback=ready,
                open_browser=managed.open_browser,
            )
        except BaseException as exc:
            managed.launch_error = exc
            managed.ready_event.set()

    def acquire(
        self,
        key: MonitorGroupKey,
        *,
        base_dir: str,
        port: int = 5001,
        open_browser: bool = False,
        title: str | None = None,
    ) -> MonitorLease:
        """Acquire an existing design-version Dashboard or start one."""

        with self._lock:
            if self._closed:
                raise RuntimeError("CFX monitor hub is closed")
            managed = self._dashboards.get(key)
            if managed is None:
                monitor = CfxPipelineMonitor(
                    key,
                    title=title,
                    log_tail_chars=self.settings.cfd_monitor_log_tail_chars,
                    rms_limit=self.settings.cfx_convergence_rms_limit,
                    max_limit=self.settings.cfx_convergence_max_limit,
                    cfx_mondata_executable=self.settings.cfx_mondata_executable,
                    cfx_solve_executable=self.settings.cfx_solve_executable,
                    performance_environ=self.settings.environment,
                )
                managed = _ManagedDashboard(
                    key=key,
                    monitor=monitor,
                    stop_event=threading.Event(),
                    ready_event=threading.Event(),
                    base_dir=str(base_dir),
                    requested_port=int(port),
                    open_browser=bool(open_browser),
                )
                self._dashboards[key] = managed
                thread = threading.Thread(
                    target=self._start_dashboard,
                    args=(managed,),
                    name=f"CFXMonitor-{monitor.monitor_id}",
                    daemon=True,
                )
                managed.server_thread = thread
                thread.start()
            if managed.idle_timer is not None:
                managed.idle_timer.cancel()
                managed.idle_timer = None
            managed.generation += 1
            managed.lease_count += 1

        raw_timeout = self.settings.environment_value(
            "ENGINE_AGENT_CFD_MONITOR_READY_TIMEOUT",
            "5",
        )
        try:
            ready_timeout = min(30.0, max(0.1, float(raw_timeout or "5")))
        except ValueError:
            ready_timeout = 5.0
        if not managed.ready_event.wait(timeout=ready_timeout):
            self._discard_unavailable(key, managed)
            raise TimeoutError("CFX monitor Dashboard startup timed out")
        if managed.launch_error is not None:
            self._discard_unavailable(key, managed)
            raise RuntimeError("CFX monitor Dashboard failed to start") from managed.launch_error
        if managed.server_info is None:
            self._discard_unavailable(key, managed)
            raise RuntimeError("CFX monitor Dashboard returned no endpoint")
        return MonitorLease(self, managed)

    def _discard_unavailable(
        self,
        key: MonitorGroupKey,
        managed: _ManagedDashboard,
    ) -> None:
        """Remove a failed startup so a later workflow can retry cleanly."""

        with self._lock:
            current = self._dashboards.get(key)
            if current is managed:
                self._dashboards.pop(key, None)
            if managed.idle_timer is not None:
                managed.idle_timer.cancel()
                managed.idle_timer = None
            managed.lease_count = 0
            managed.generation += 1
            managed.stop_event.set()
        managed.monitor.close()

    def find(self, key: MonitorGroupKey) -> CfxPipelineMonitor | None:
        with self._lock:
            managed = self._dashboards.get(key)
            return managed.monitor if managed is not None else None

    def describe(self, key: MonitorGroupKey) -> dict[str, Any] | None:
        """Return a live endpoint only while this process owns the Dashboard."""

        with self._lock:
            managed = self._dashboards.get(key)
            if managed is None or managed.launch_error is not None or managed.server_info is None:
                return None
            info = dict(managed.server_info)
            actual_url = str(info.get("url") or "")
            port = int(info.get("port") or 0)
            if not actual_url or port <= 0:
                return None
            return {
                "monitor_id": managed.monitor.monitor_id,
                "port": port,
                "url": _monitor_public_url(self.settings, actual_url, port),
            }

    def release(self, key: MonitorGroupKey) -> None:
        with self._lock:
            managed = self._dashboards.get(key)
            if managed is None:
                return
            managed.lease_count = max(0, managed.lease_count - 1)
            managed.generation += 1
            generation = managed.generation
            if managed.lease_count > 0 or self._closed:
                return
            timer = threading.Timer(
                self.settings.cfd_monitor_idle_ttl_seconds,
                self._reap_if_idle,
                args=(key, generation),
            )
            timer.daemon = True
            managed.idle_timer = timer
            timer.start()

    def _reap_if_idle(self, key: MonitorGroupKey, generation: int) -> None:
        with self._lock:
            managed = self._dashboards.get(key)
            if managed is None or managed.lease_count or managed.generation != generation:
                return
            idle_ttl = float(self.settings.cfd_monitor_idle_ttl_seconds)
            idle_seconds = max(0.0, time.monotonic() - managed.monitor.last_activity)
            if idle_seconds < idle_ttl:
                timer = threading.Timer(
                    max(0.01, idle_ttl - idle_seconds),
                    self._reap_if_idle,
                    args=(key, generation),
                )
                timer.daemon = True
                managed.idle_timer = timer
                timer.start()
                return
            self._dashboards.pop(key, None)
            managed.idle_timer = None
            managed.stop_event.set()
        managed.monitor.close()
        thread = managed.server_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

    def close_session(self, session_id: str) -> None:
        """Synchronously invalidate every Dashboard owned by one Session."""

        with self._lock:
            keys = [key for key in tuple(self._dashboards) if key.session_id == session_id]
        for key in keys:
            self.close(key)

    def close(self, key: MonitorGroupKey) -> None:
        """Synchronously invalidate one process-local Dashboard."""

        with self._lock:
            managed = self._dashboards.pop(key, None)
            if managed is None:
                return
            if managed.idle_timer is not None:
                managed.idle_timer.cancel()
                managed.idle_timer = None
            managed.generation += 1
            managed.stop_event.set()
        managed.monitor.close()
        managed_items = [managed]
        for managed in managed_items:
            thread = managed.server_thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=3.0)

    def close_all(self) -> None:
        with self._lock:
            if self._closed and not self._dashboards:
                return
            self._closed = True
            managed_items = list(self._dashboards.values())
            self._dashboards.clear()
            for managed in managed_items:
                if managed.idle_timer is not None:
                    managed.idle_timer.cancel()
                managed.stop_event.set()
        for managed in managed_items:
            managed.monitor.close()
            thread = managed.server_thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=3.0)


def build_packaged_cfd_monitor_launcher(
    settings: Settings | None = None,
    *,
    stop_request: Callable[..., Any] | None = None,
) -> Callable[..., Any]:
    """Return the container-owned legacy launcher plus shared Hub capabilities."""

    selected_settings = settings or Settings.from_env()
    return PackagedCfdMonitorHub(
        selected_settings,
        stop_request=stop_request,
    )


__all__ = [
    "MonitorLease",
    "PackagedCfdMonitorHub",
    "build_packaged_cfd_monitor_launcher",
    "launch_packaged_cfd_monitor",
]
