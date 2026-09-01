"""Best-effort Dashboard reuse and pipeline-owned service lifecycle."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
import time
import webbrowser

from .client import MonitorClient, NullMonitorClient, create_monitor_client
from .evidence import resolve_cfx_mondata_executable
from .sampling import PerformanceSamplingService
from .service import DashboardService, MACHINE_PROFILES, validate_loopback_host

WarningCallback = Callable[[str], None]


class DashboardLifecycle:
    """One pipeline's monitor client and optional owned Dashboard service."""

    def __init__(
        self,
        client: MonitorClient | NullMonitorClient,
        *,
        url: str,
        machine_type: str,
        run_id: str,
        service: DashboardService | None = None,
        open_browser: bool = False,
        warning_callback: WarningCallback | None = None,
        browser_opener: Callable[[str], Any] = webbrowser.open,
    ) -> None:
        self.client = client
        self.url = url
        self.machine_type = str(machine_type).strip().casefold()
        self.run_id = str(run_id).strip()
        self._service = service
        self.owns_service = service is not None
        self._open_browser = bool(open_browser)
        self._browser_opener = browser_opener
        self._warning_callback = warning_callback
        self._browser_opened = False
        self._closed = False
        self.warnings: list[str] = []

    def warn(self, message: str) -> None:
        text = str(message).strip()
        if not text or text in self.warnings:
            return
        self.warnings.append(text)
        if self._warning_callback is not None:
            self._warning_callback(text)

    def open_browser_once(self) -> None:
        if not self._open_browser or self._browser_opened:
            return
        if isinstance(self.client, NullMonitorClient) or getattr(
            self.client, "disabled", False
        ):
            return
        self._browser_opened = True
        try:
            opened = self._browser_opener(self.url)
            if opened is False:
                self.warn("EngineAgent monitor browser reported that it did not open")
        except Exception as exc:
            self.warn(
                "EngineAgent monitor browser could not be opened: "
                + (str(exc) or exc.__class__.__name__)
            )

    def close(
        self,
        *,
        archive_timeout_seconds: float = 30.0,
        viewer_active_seconds: float = 10.0,
        drain_seconds: float = 0.2,
    ) -> None:
        """Publish the run archive, then close only this pipeline's service."""

        if self._closed:
            return
        self._closed = True
        if self._service is None:
            return
        try:
            publisher = getattr(self._service, "publish_archive", None)
            waiter = getattr(self._service, "wait_for_archive_delivery", None)
            pending_reader = getattr(self._service, "pending_archive_viewer_ids", None)
            had_active_viewers = False
            if callable(publisher):
                publisher(
                    machine_type=self.machine_type,
                    run_id=self.run_id,
                    viewer_active_seconds=viewer_active_seconds,
                )
                if callable(pending_reader):
                    had_active_viewers = bool(
                        pending_reader(
                            machine_type=self.machine_type,
                            run_id=self.run_id,
                        )
                    )
            if callable(waiter):
                delivered = waiter(
                    machine_type=self.machine_type,
                    run_id=self.run_id,
                    timeout=archive_timeout_seconds,
                )
                if not delivered:
                    pending = (
                        pending_reader(
                            machine_type=self.machine_type,
                            run_id=self.run_id,
                        )
                        if callable(pending_reader)
                        else ()
                    )
                    self.warn(
                        "EngineAgent dashboard archive delivery timed out"
                        + (" for viewer(s): " + ", ".join(pending) if pending else "")
                    )
                elif had_active_viewers:
                    time.sleep(max(0.0, float(drain_seconds)))
        except Exception as exc:
            self.warn(
                "EngineAgent dashboard archive could not be finalized: "
                + (str(exc) or exc.__class__.__name__)
            )
        try:
            self._service.stop()
        except Exception as exc:
            self.warn(
                "EngineAgent-owned monitor service could not be stopped: "
                + (str(exc) or exc.__class__.__name__)
            )
        finally:
            warnings = getattr(self._service, "sampling_warnings", lambda: [])()
            for warning in warnings:
                self.warn(warning)


def start_dashboard_lifecycle(
    environment: Mapping[str, str],
    *,
    machine_type: str,
    run_id: str,
    base_dir: str | Path | None = None,
    machine_mondata_executable: str | Path | None = None,
    solver_executable: str | Path | None = None,
    warning_callback: WarningCallback | None = None,
    browser_opener: Callable[[str], Any] = webbrowser.open,
    client_factory: Callable[
        ..., MonitorClient | NullMonitorClient
    ] = create_monitor_client,
    service_factory: Callable[..., DashboardService] = DashboardService,
    sampler_factory: Callable[
        ..., PerformanceSamplingService
    ] = PerformanceSamplingService,
) -> DashboardLifecycle:
    """Prepare a healthy Dashboard; the Solver boundary opens its browser."""

    env = dict(environment)
    normalized_machine = str(machine_type).strip().casefold()
    normalized_run_id = str(run_id).strip()
    root = Path(base_dir or Path.cwd()).expanduser().resolve()
    url = str(
        env.get("ENGINE_AGENT_TURBINE_MONITOR_URL") or "http://127.0.0.1:8765"
    ).strip()
    lifecycle = DashboardLifecycle(
        NullMonitorClient(),
        url=url,
        machine_type=normalized_machine,
        run_id=normalized_run_id,
        open_browser=False,
        warning_callback=warning_callback,
        browser_opener=browser_opener,
    )
    try:
        if normalized_machine not in MACHINE_PROFILES:
            choices = ", ".join(sorted(MACHINE_PROFILES))
            raise ValueError(f"machine_type must be one of: {choices}")
        if not normalized_run_id:
            raise ValueError("run_id must not be empty")
        host, port = _monitor_address(url)
        auto_start = _boolean(env, "ENGINE_AGENT_TURBINE_MONITOR_AUTO_START", True)
        open_browser = _boolean(env, "ENGINE_AGENT_TURBINE_MONITOR_OPEN_BROWSER", False)
    except Exception as exc:
        lifecycle.warn(
            "EngineAgent monitor configuration is invalid; continuing without "
            f"monitoring: {str(exc) or exc.__class__.__name__}"
        )
        return lifecycle

    lifecycle._open_browser = open_browser
    probe_warnings: list[str] = []
    client = client_factory(url, warning_callback=probe_warnings.append)
    if not isinstance(client, NullMonitorClient):
        lifecycle.client = client
        return lifecycle
    if not auto_start:
        for warning in probe_warnings:
            lifecycle.warn(warning)
        return lifecycle

    sampler = _build_sampler(
        env,
        root,
        machine_mondata_executable,
        solver_executable,
        sampler_factory,
        lifecycle.warn,
    )
    state_dir = _state_dir(env, root)
    service: DashboardService | None = None
    try:
        service = service_factory(
            host=host,
            port=port,
            state_dir=state_dir,
            open_browser=False,
            sampler=sampler,
        )
        service.start()
        client = client_factory(url, warning_callback=lifecycle.warn)
        if isinstance(client, NullMonitorClient):
            raise RuntimeError("auto-started monitor service failed its health check")
    except Exception as exc:
        if service is not None:
            try:
                service.stop()
            except Exception:
                pass
        lifecycle.warn(
            "EngineAgent monitor service could not be auto-started; continuing without "
            f"monitoring: {str(exc) or exc.__class__.__name__}"
        )
        return lifecycle

    lifecycle.client = client
    lifecycle._service = service
    lifecycle.owns_service = True
    return lifecycle


def _monitor_address(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError("ENGINE_AGENT_TURBINE_MONITOR_URL must be a local http:// URL")
    validate_loopback_host(parsed.hostname)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("monitor URL must not contain credentials, query, or fragment")
    if parsed.path not in {"", "/"}:
        raise ValueError("monitor URL must not contain a path")
    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise ValueError("monitor URL has an invalid port") from exc
    return parsed.hostname, port


def _boolean(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    normalized = str(raw).strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{key} must be a boolean")


def _number(
    env: Mapping[str, str], key: str, default: float, *, minimum: float = 0.0
) -> float:
    raw = env.get(key)
    value = float(raw) if raw is not None and str(raw).strip() else float(default)
    if value <= minimum:
        raise ValueError(f"{key} must be greater than {minimum:g}")
    return value


def _state_dir(env: Mapping[str, str], root: Path) -> Path:
    raw = str(
        env.get("ENGINE_AGENT_TURBINE_MONITOR_STATE_DIR") or "./runs/.monitor"
    ).strip()
    path = Path(raw).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


def _build_sampler(
    env: Mapping[str, str],
    root: Path,
    machine_mondata_executable: str | Path | None,
    solver_executable: str | Path | None,
    sampler_factory: Callable[..., PerformanceSamplingService],
    warn: WarningCallback,
) -> PerformanceSamplingService | None:
    try:
        tool = resolve_cfx_mondata_executable(
            env.get("ENGINE_AGENT_TURBINE_MONITOR_CFX_MONDATA_EXE") or None,
            machine_mondata_executable,
            solver_executable,
            base_dir=root,
        )
    except Exception as exc:
        warn(
            "EngineAgent live performance sampling is unavailable: "
            + (str(exc) or exc.__class__.__name__)
        )
        return None
    try:
        final_raw = env.get("ENGINE_AGENT_TURBINE_MONITOR_FINAL_WAIT_SECONDS")
        final_wait = (
            float(final_raw) if final_raw is not None and final_raw.strip() else None
        )
        return sampler_factory(
            tool,
            interval_seconds=_number(
                env, "ENGINE_AGENT_TURBINE_MONITOR_PERFORMANCE_INTERVAL_SECONDS", 3.0
            ),
            timeout_seconds=_number(
                env, "ENGINE_AGENT_TURBINE_MONITOR_COMMAND_TIMEOUT_SECONDS", 30.0
            ),
            max_dashboard_points=int(
                _number(
                    env,
                    "ENGINE_AGENT_TURBINE_MONITOR_MAX_DASHBOARD_POINTS",
                    1500.0,
                )
            ),
            plot_dpi=int(
                _number(env, "ENGINE_AGENT_TURBINE_MONITOR_PLOT_DPI", 150.0)
            ),
            final_wait_seconds=final_wait,
        )
    except Exception as exc:
        warn(
            "EngineAgent live performance sampler could not be configured: "
            + (str(exc) or exc.__class__.__name__)
        )
        return None


__all__ = ["DashboardLifecycle", "start_dashboard_lifecycle"]
